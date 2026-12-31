"""Кэш текстовых тегов. Обложки и исходные аудиофайлы в базу не попадают."""
from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from ..audiotags import AudioTags
from ..cache import CacheManager

log = logging.getLogger("silven.audio")
_FIELDS = ("title", "artist", "album", "album_artist", "date", "track", "genre")
MAX_TRACKS = 50_000
MAX_AGE = 180 * 86400


def signature(path: Path):
    try:
        st = path.stat()
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _encode(tags: AudioTags) -> str:
    data = {field: getattr(tags, field) for field in _FIELDS}
    return json.dumps(dict(data, duration=tags.duration), ensure_ascii=False, allow_nan=False)


def _decode(raw: str) -> AudioTags | None:
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not all(isinstance(data.get(k), str) for k in _FIELDS):
            return None
        duration = float(data["duration"])
        if not math.isfinite(duration) or duration < 0:
            return None
        return AudioTags(**{k: data[k] for k in _FIELDS}, duration=duration)
    except (TypeError, ValueError, KeyError, OverflowError):
        return None


class TrackCache:
    def __init__(self, manager: CacheManager):
        self.manager = manager

    @contextmanager
    def _open(self):
        with self.manager.guard("tags"):
            self.manager.root.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.manager.tags, timeout=0.5)) as db:
                db.execute("PRAGMA synchronous=NORMAL")
                db.execute("CREATE TABLE IF NOT EXISTS tracks ("
                           "path TEXT PRIMARY KEY, bytes INTEGER, mtime INTEGER, "
                           "payload TEXT NOT NULL, last_used INTEGER NOT NULL, full INTEGER NOT NULL)")
                columns = {r[1] for r in db.execute("PRAGMA table_info(tracks)")}
                if "full" not in columns:
                    db.execute("ALTER TABLE tracks ADD COLUMN full INTEGER NOT NULL DEFAULT 0")
                ver_row = db.execute("PRAGMA user_version").fetchone()
                if (ver_row[0] if ver_row else 0) < 2:
                    # Старая версия могла сохранить duration=0.0 после фолбэка на ffmpeg у треков без тегов.
                    stale = []
                    for key, payload in db.execute(
                        "SELECT path, payload FROM tracks WHERE payload LIKE '%\"duration\": 0%' OR payload LIKE '%\"duration\":0%'"
                    ).fetchall():
                        decoded = _decode(payload)
                        if decoded is None or decoded.duration <= 0.0:
                            stale.append((key,))
                    if stale:
                        db.executemany("DELETE FROM tracks WHERE path=?", stale)
                    db.execute("PRAGMA user_version = 2")
                yield db
                db.commit()

    def lookup(self, paths: list[Path]) -> dict[Path, AudioTags]:
        if not self.manager.tags.is_file() or not paths:
            return {}
        now = int(time.time())
        found = {}
        by_key = {_key(p): p for p in paths}
        try:
            with self._open() as db:
                placeholders = ",".join("?" for _ in by_key)
                rows = db.execute(
                    "SELECT path, bytes, mtime, payload, last_used FROM tracks "
                    f"WHERE path IN ({placeholders})", tuple(by_key)
                ).fetchall()
            # Проверка медленных сетевых дисков не держит блокировку SQLite.
            touch = []
            invalid = []
            for key, size, mtime, payload, used in rows:
                path = by_key[key]
                if signature(path) != (size, mtime):
                    continue
                tags = _decode(payload)
                if tags is None:
                    invalid.append((key, payload))
                else:
                    found[path] = tags
                    if not isinstance(used, int) or now - used >= 86400:
                        touch.append((now, key))
            if touch or invalid:
                with self._open() as db:
                    db.executemany("UPDATE tracks SET last_used=? WHERE path=?", touch)
                    db.executemany("DELETE FROM tracks WHERE path=? AND payload=?", invalid)
        except (OSError, sqlite3.Error):
            log.debug("Could not read the track cache", exc_info=True)
        return found

    def save(self, entries, generation: int, *, full=False):
        if not entries or generation != self.manager.generation("tags"):
            return
        now = int(time.time())
        rows = []
        for path, stamp, tags in entries:
            if stamp is None or signature(path) != stamp:
                continue
            try:
                rows.append((_key(path), *stamp, _encode(tags), now, int(full)))
            except (TypeError, ValueError):
                continue
        if not rows:
            return
        try:
            with self._open() as db:
                if generation != self.manager.generation("tags"):
                    return
                # Полное чтение с ffmpeg имеет приоритет над параллельной быстрой индексацией.
                sql = ("INSERT INTO tracks VALUES(?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET "
                       "bytes=excluded.bytes, mtime=excluded.mtime, payload=excluded.payload,"
                       "last_used=excluded.last_used, full=excluded.full")
                if not full:
                    sql += " WHERE tracks.full=0 OR tracks.bytes != excluded.bytes OR tracks.mtime != excluded.mtime"
                db.executemany(sql, rows)
                db.execute("DELETE FROM tracks WHERE last_used < ?", (now - MAX_AGE,))
                count = db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
                if count > MAX_TRACKS:
                    db.execute("DELETE FROM tracks WHERE path IN "
                               "(SELECT path FROM tracks ORDER BY last_used LIMIT ?)", (count - MAX_TRACKS,))
            self.manager.maintain()
        except (OSError, sqlite3.Error):
            log.debug("Could not update the track cache", exc_info=True)
