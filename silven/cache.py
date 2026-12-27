"""Дисковые кэши Silven. Работа с файлами выполняется вне потока интерфейса."""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("silven.cache")
MB = 1024 * 1024
LIMITS = (0, 100, 250, 500, 1024)
AUTO_MB = 250
MAX_COVERS = 2000
CATEGORIES = ("covers", "gain", "tags")
_THUMB = re.compile(r"[0-9a-f]{24}\.jpg")
_DB_SUFFIXES = ("", "-wal", "-shm", "-journal")


def _safe_file(path: Path) -> bool:
    return not path.is_symlink() and path.is_file() and path.stat().st_nlink == 1


def _safe_folder(path: Path) -> bool:
    return path.is_absolute() and not path.is_symlink() and not path.is_junction()


class CacheManager:
    """Учитывает только собственные файлы. Никаких обходов подпапок и очистки профиля целиком."""

    def __init__(self, root: Path, covers: Path, limit_mb: int = 0):
        self.root = root
        self.covers = covers
        self.tags = root / "audio-tags-v1.sqlite"
        self.gain = root / "r128-v2.sqlite"
        self.limit_mb = limit_mb
        self._locks = {k: threading.RLock() for k in CATEGORIES}
        self._generation = dict.fromkeys(CATEGORIES, 0)
        self._maintenance = threading.Lock()
        self._next_check = 0.0
        self._writes = 0

    def generation(self, kind: str) -> int:
        return self._generation[kind]

    def _files(self, kind: str):
        folder = self.covers if kind == "covers" else self.root
        if not _safe_folder(folder) or not folder.exists():
            return
        if kind == "covers":
            candidates = (f for f in folder.iterdir() if _THUMB.fullmatch(f.name))
        else:
            db = {"gain": self.gain, "tags": self.tags}[kind]
            candidates = (Path(str(db) + suffix) for suffix in _DB_SUFFIXES)
        for path in candidates:
            try:
                if _safe_file(path):
                    yield path, path.stat()
            except FileNotFoundError:
                continue

    def sizes(self) -> dict[str, int]:
        return {k: sum(st.st_size for _, st in self._files(k)) for k in CATEGORIES}

    def clear(self, kind: str | None = None) -> dict[str, int]:
        for key in CATEGORIES if kind is None else (kind,):
            with self._locks[key]:
                self._generation[key] += 1
                self._remove_files(key)
        return self.sizes()

    def _remove_files(self, key: str):
        for path, _ in self._files(key):
            path.unlink(missing_ok=True)

    @contextmanager
    def guard(self, kind: str):
        """Не удаляем открытую SQLite-базу и её журнал на фоне записи."""
        with self._locks[kind]:
            if kind == "covers":
                if not _safe_folder(self.covers):
                    raise OSError("Unsafe artwork directory")
            else:
                path = self.gain if kind == "gain" else self.tags
                if not _safe_folder(self.root):
                    raise OSError("Unsafe cache directory")
                for suffix in _DB_SUFFIXES:
                    file = Path(str(path) + suffix)
                    if file.is_symlink() or (file.exists() and not _safe_file(file)):
                        raise OSError("Unsafe cache file")
            try:
                yield
            except sqlite3.DatabaseError as exc:
                # Блокировка, нехватка места и другие временные ошибки не означают повреждение.
                if (getattr(exc, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
                    self._remove_files(kind)
                raise

    def _trim_db(self, kind: str, excess: int) -> None:
        path, table = (self.gain, "gain") if kind == "gain" else (self.tags, "tracks")
        with self.guard(kind):
            if not path.exists():
                return
            with closing(sqlite3.connect(path, timeout=0.5)) as db:
                size = max(path.stat().st_size, 1)
                count = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                drop = min(count, max(1, int(count * excess / size) + 1))
                db.execute(f"DELETE FROM {table} WHERE rowid IN "
                           f"(SELECT rowid FROM {table} ORDER BY last_used LIMIT ?)", (drop,))
                db.commit()
                db.execute("VACUUM")

    def maintain(self, *, force=False):
        """Мягкий лимит на весь кэш. Сначала освобождаем старые миниатюры, затем записи БД."""
        if not self._maintenance.acquire(blocking=force):
            return
        try:
            self._writes += 1
            if not force and self._writes < 200 and time.monotonic() < self._next_check:
                return
            self._writes = 0
            self._next_check = time.monotonic() + 30
            limit = (self.limit_mb or AUTO_MB) * MB
            sizes = {k: sum(st.st_size for _, st in self._files(k)) for k in ("gain", "tags")}
            with self._locks["covers"]:
                covers = list(self._files("covers"))
                total = sum(sizes.values()) + sum(st.st_size for _, st in covers)
                if total <= limit and len(covers) <= MAX_COVERS:
                    return
                target = int(limit * 0.9) if total > limit else limit
                drop = len(covers) - int(MAX_COVERS * 0.85) if len(covers) > MAX_COVERS else 0
                for path, st in sorted(covers, key=lambda entry: entry[1].st_mtime_ns):
                    if total <= target and drop <= 0:
                        break
                    path.unlink(missing_ok=True)
                    total -= st.st_size
                    drop -= 1
            for key in ("tags", "gain"):
                if total <= limit:
                    break
                if sizes[key]:
                    self._trim_db(key, total - target)
                    total = sum(self.sizes().values())
        except (OSError, sqlite3.Error):
            log.debug("Cache maintenance failed", exc_info=True)
        finally:
            self._maintenance.release()


@lru_cache(maxsize=4)
def _manager(root: Path, covers: Path) -> CacheManager:
    from PySide6.QtCore import QSettings

    try:
        value = int(QSettings().value("settings/cache_limit_mb", 0))
    except (TypeError, ValueError):
        value = 0
    return CacheManager(root, covers, value if value in LIMITS else 0)


def media_cache() -> CacheManager:
    from PySide6.QtCore import QStandardPaths

    root = Path(QStandardPaths.writableLocation(QStandardPaths.CacheLocation))
    covers = Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation)) / "cover_cache"
    return _manager(root, covers)
