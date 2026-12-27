"""Фоновый анализ R128 и применение поправки только к выбранному треку."""
from __future__ import annotations

from contextlib import closing, nullcontext
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
from statistics import median
import subprocess
import sys
import tempfile
import threading
import time

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ..cache import media_cache
from ..media import find_ffmpeg

log = logging.getLogger("silven.audio")

MIN_GAIN_DB = -24.0
MAX_GAIN_DB = 12.0
MAX_CACHE_ENTRIES = 10_000
MIN_PERSIST_DURATION_S = 6.0
LAST_USED_TOUCH_INTERVAL_S = 86_400
STALE_CLEANUP_INTERVAL_S = 7 * 86_400
STALE_CLEANUP_BATCH = 250

_FRAME_RE = re.compile(r"\bt:\s*([\d.]+).*?\bS:\s*(-?[\d.]+)")
_ACTIVE_PROCS: dict[int, subprocess.Popen] = {}
_EPHEMERAL_MARKERS = (
    "inetcache",
    "content.ie5",
    ".pytest_cache",
    "rar$",
    "7zo",
    "winrar",
)


def gain_db(lufs, peak, tagged_gain=None):
    if not math.isfinite(peak) or (tagged_gain is None and (not math.isfinite(lufs) or lufs <= -70)):
        return 0.0
    raw = tagged_gain if tagged_gain is not None else -18.0 - lufs
    return max(MIN_GAIN_DB, min(raw, MAX_GAIN_DB, -1.0 - peak))


def _preview_from_windows(windows: list[float]) -> float | None:
    recent = windows[-3:]
    if len(recent) < 3 or min(recent) < -45 or max(recent) - min(recent) > 3:
        return None
    return min(0.0, -18.0 - median(recent))


def _preview_gain(report):
    """Берём три последовательных неперекрывающихся 3-секундных окна."""
    windows = []
    for sec, level in _FRAME_RE.findall(report):
        n = round(float(sec) / 3)
        if n and abs(float(sec) - 3 * n) < 0.01:
            windows.append(float(level))
    return _preview_from_windows(windows)


def _scan_stream(path, ffmpeg, cancel, *, preview=None, proc_box=None):
    """Один проход ffmpeg ebur128: на лету отдаёт preview (~9 с) и хранит только шапку и Summary."""
    if not ffmpeg or cancel.is_set():
        return None, None
    flags = 0x08000000 if sys.platform == "win32" else 0
    command = [
        ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info", "-i", str(path),
        "-map", "0:a:0", "-map_metadata", "-1", "-af", "ebur128=peak=true:framelog=info", "-f", "null", "-",
    ]
    done = threading.Event()
    header_lines: list[str] = []
    summary_lines: list[str] = []
    in_header = True
    in_summary = False
    windows: list[float] = []
    last_window_n = 0
    preview_sent = False
    max_t: float | None = None

    with subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=flags,
    ) as process:
        _ACTIVE_PROCS[id(cancel)] = process

        def _watch_cancel():
            while not done.is_set():
                if cancel.is_set():
                    try:
                        process.kill()
                    except OSError:
                        pass
                    return
                done.wait(0.08)

        watcher = threading.Thread(target=_watch_cancel, daemon=True, name="audio-loudness-cancel")
        watcher.start()
        try:
            assert process.stderr is not None
            for raw_line in process.stderr:
                if cancel.is_set():
                    break
                line = raw_line.decode("utf-8", errors="replace")
                if in_header:
                    header_lines.append(line)
                    if "Stream mapping:" in line or len(header_lines) >= 200:
                        in_header = False
                if "Summary:" in line:
                    in_summary = True
                    summary_lines = [line]
                elif in_summary and len(summary_lines) < 40:
                    summary_lines.append(line)
                if "S:" in line and "t:" in line:
                    m = _FRAME_RE.search(line)
                    if m:
                        sec = float(m.group(1))
                        if max_t is None or sec > max_t:
                            max_t = sec
                        if preview is not None and not preview_sent:
                            n = round(sec / 3)
                            if n > last_window_n and abs(sec - 3 * n) < 0.05:
                                last_window_n = n
                                windows.append(float(m.group(2)))
                                if len(windows) >= 3:
                                    preview_sent = True
                                    estimate = _preview_from_windows(windows)
                                    if estimate is not None:
                                        preview(estimate)
            process.wait()
        finally:
            done.set()
            _ACTIVE_PROCS.pop(id(cancel), None)
            watcher.join(timeout=0.5)

    if cancel.is_set() or process.returncode:
        return None, None
    return "".join(header_lines) + "\n" + "".join(summary_lines), max_t


def _scan(path, ffmpeg, cancel, *, preview=False):
    report, _ = _scan_stream(path, ffmpeg, cancel)
    return report


def measure(path, ffmpeg, cancel):
    """Читаем Track Gain и измеряем true peak первого аудиопотока за один проход."""
    report, _ = _scan_stream(path, ffmpeg, cancel)
    return _gain_from_report(report) if report else None


def _gain_from_report(report):
    summary = report.rsplit("Summary:", 1)[-1]
    lufs = re.search(r"(?m)^\s*I:\s*(-?[\d.]+) LUFS", summary)
    peak = re.search(r"(?m)^\s*Peak:\s*(-?[\d.]+|-inf) dBFS", summary)
    if not lufs or not peak:
        return None
    input_info = report.split("Stream mapping:", 1)[0]
    track = re.search(r"^[ \t]*replaygain_track_gain[ \t]*:[ \t]*([+-]?\d+(?:\.\d+)?)"
                      r"[ \t]*(?:dB)?[ \t]*\r?$", input_info, re.IGNORECASE | re.MULTILINE)
    if not track:
        track = re.search(r"Replay Gain: track gain - ([+-]?\d+(?:\.\d+)?),", input_info)
    tagged_gain = float(track[1]) if track else None
    if tagged_gain is not None and not math.isfinite(tagged_gain):
        tagged_gain = None
    return gain_db(float(lufs[1]), float(peak[1]), tagged_gain)


def _file_key(path):
    stat = path.stat()
    return os.path.normcase(str(path.resolve())), stat.st_size, stat.st_mtime_ns


def _norm_resolved(path: Path) -> str:
    try:
        return os.path.normcase(str(path.resolve()))
    except OSError:
        return os.path.normcase(str(path))


def _is_ephemeral_path(path: Path) -> bool:
    """Временные и кэш-каталоги (Temp, INetCache, распаковка архивов) не пишем в постоянную БД."""
    norm = _norm_resolved(path)
    low = norm.lower()
    if any(marker in low for marker in _EPHEMERAL_MARKERS):
        return True
    temp_roots: list[str] = []
    for candidate in (
        tempfile.gettempdir(),
        os.environ.get("TEMP"),
        os.environ.get("TMP"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Temp") if os.environ.get("LOCALAPPDATA") else None,
    ):
        if candidate:
            try:
                root = os.path.normcase(str(Path(candidate).resolve()))
            except OSError:
                root = os.path.normcase(candidate)
            if root and root not in temp_roots:
                temp_roots.append(root)
    for root in temp_roots:
        prefix = root.rstrip("\\/") + os.sep
        if norm.startswith(prefix):
            return True
    return False


def _should_persist(path: Path, cache: Path, duration_s: float | None) -> bool:
    """Определить, стоит ли сохранять результат трека в постоянную SQLite-БД."""
    if duration_s is not None and duration_s < MIN_PERSIST_DURATION_S:
        return False
    # Если кэш явно размещён рядом с файлами (например, локальный кэш в тестах), не режем по temp.
    try:
        cache_root = os.path.normcase(str(cache.resolve().parent)).rstrip("\\/") + os.sep
        if _norm_resolved(path).startswith(cache_root):
            return True
    except OSError:
        pass
    return not _is_ephemeral_path(path)


def _open_db(cache: Path) -> sqlite3.Connection:
    cache.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(cache, timeout=2.0)
    try:
        db.execute("PRAGMA journal_mode=WAL")
    except sqlite3.Error:
        db.close()
        raise
    db.execute("PRAGMA synchronous=NORMAL")
    db.execute(
        "CREATE TABLE IF NOT EXISTS gain("
        "path TEXT PRIMARY KEY, bytes INTEGER, mtime INTEGER, db REAL, last_used INTEGER DEFAULT 0)"
    )
    cols = {row[1] for row in db.execute("PRAGMA table_info(gain)")}
    if "last_used" not in cols:
        db.execute("ALTER TABLE gain ADD COLUMN last_used INTEGER DEFAULT 0")
    db.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
    return db


def _prune_db(db: sqlite3.Connection, now: int, *, max_entries: int = MAX_CACHE_ENTRIES) -> None:
    """LRU-ограничение размера БД и ленивая чистка удалённых файлов (без потери съёмных дисков)."""
    count = db.execute("SELECT COUNT(*) FROM gain").fetchone()[0]
    if count > max_entries:
        keep = int(max_entries * 0.85)
        drop = count - keep
        db.execute(
            "DELETE FROM gain WHERE path IN ("
            "SELECT path FROM gain ORDER BY last_used ASC, path ASC LIMIT ?)",
            (drop,),
        )

    row = db.execute("SELECT value FROM meta WHERE key='last_stale_cleanup'").fetchone()
    last_clean = int(row[0]) if row and row[0].isdigit() else 0
    if now - last_clean < STALE_CLEANUP_INTERVAL_S:
        return
    cursor_row = db.execute("SELECT value FROM meta WHERE key='stale_cleanup_after'").fetchone()
    after = cursor_row[0] if cursor_row else ""
    rows = db.execute(
        "SELECT path FROM gain WHERE path > ? ORDER BY path ASC LIMIT ?",
        (after, STALE_CLEANUP_BATCH),
    ).fetchall()
    dead: list[tuple[str]] = []
    for (p_str,) in rows:
        p = Path(p_str)
        anchor = p.anchor
        # Если корень диска (например, флешка E:\) сейчас не смонтирован — не удаляем запись.
        if anchor and not os.path.exists(anchor):
            continue
        if not os.path.exists(p_str):
            dead.append((p_str,))
    if dead:
        db.executemany("DELETE FROM gain WHERE path=?", dead)
    next_cursor = rows[-1][0] if len(rows) >= STALE_CLEANUP_BATCH else ""
    db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('stale_cleanup_after', ?)", (next_cursor,))
    db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('last_stale_cleanup', ?)", (str(now),))


def cached_measure(path, ffmpeg, cache, cancel, *, key=None, preview=None):
    key = key if key is not None else _file_key(path)
    now = int(time.time())
    manager = media_cache()
    managed = cache == manager.gain
    generation = manager.generation("gain")
    try:
        with (manager.guard("gain") if managed else nullcontext()), closing(_open_db(cache)) as db:
            row = db.execute(
                "SELECT db, last_used FROM gain WHERE path=? AND bytes=? AND mtime=?",
                key,
            ).fetchone()
            if row is not None:
                value, last_used = row[0], row[1] or 0
                if now - last_used >= LAST_USED_TOUCH_INTERVAL_S:
                    db.execute("UPDATE gain SET last_used=? WHERE path=?", (now, key[0]))
                    db.commit()
                return value
    except (OSError, sqlite3.Error):
        log.debug("Loudness cache unavailable", exc_info=True)

    report, duration_s = _scan_stream(path, ffmpeg, cancel, preview=preview)
    value = _gain_from_report(report) if report else None
    if value is None or cancel.is_set():
        return None
    end = path.stat()
    if (end.st_size, end.st_mtime_ns) != key[1:]:
        return None
    if _should_persist(Path(path), Path(cache), duration_s):
        try:
            with (manager.guard("gain") if managed else nullcontext()), closing(_open_db(cache)) as db:
                if managed and generation != manager.generation("gain"):
                    return value
                db.execute(
                    "INSERT OR REPLACE INTO gain(path, bytes, mtime, db, last_used) VALUES(?,?,?,?,?)",
                    (*key, value, now),
                )
                _prune_db(db, now)
                db.commit()
            if managed:
                manager.maintain()
        except (OSError, sqlite3.Error):
            log.debug("Could not cache loudness", exc_info=True)
    return value


class ReplayGain(QObject):
    _result = Signal(object, object, object, bool)

    def __init__(self, engine, lib_dir, parent):
        super().__init__(parent)
        self.engine = engine
        self.lib_dir = lib_dir
        self.mode = "no"
        self.current = self.active = self.cancel = None
        self._active_procs: list[subprocess.Popen] = []
        self.todo = []
        self.queue = self.upcoming = ()
        self.gain = 0.0
        self.initial_gain = 0.0
        self._transition = None
        self.cache = media_cache().gain
        self._generation = 0
        self._cache_path = None
        self._known = {}
        self._resolved_keys: dict[str, str] = {}
        self._ramp = QTimer(self, interval=25)
        self._ramp.timeout.connect(self._step_gain)
        self._result.connect(self._received)

    def _load_cache(self):
        generation = media_cache().generation("gain")
        if self._cache_path == self.cache and self._generation == generation:
            return
        self._generation = generation
        self._known.clear()
        if not self.cache.is_file():
            self._cache_path = self.cache
            return
        try:
            url = self.cache.absolute().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(url, uri=True, timeout=0.5)) as db:
                self._known.update(
                    (path, (size, mtime, gain)) for path, size, mtime, gain
                    in db.execute("SELECT path, bytes, mtime, db FROM gain")
                )
            self._cache_path = self.cache
        except sqlite3.Error:
            log.debug("Could not preload loudness cache", exc_info=True)

    def _norm_key(self, path: Path) -> str:
        raw = str(path)
        hit = self._resolved_keys.get(raw)
        if hit is not None:
            return hit
        resolved = _norm_resolved(path)
        if len(self._resolved_keys) >= MAX_CACHE_ENTRIES:
            self._resolved_keys.clear()
        self._resolved_keys[raw] = resolved
        return resolved

    def _update_initial_gain(self):
        # Небольшая выборка из всей очереди: старт не ждёт массовой проверки файлов.
        candidates = [path for path in self.queue if self._norm_key(path) in self._known]
        if len(candidates) > 15:
            candidates = [candidates[i * (len(candidates) - 1) // 14] for i in range(15)]
        values = [gain for path in candidates if (gain := self._cached_gain(path)) is not None]
        self.initial_gain = min(0.0, median(values)) if len(values) >= 2 else 0.0

    def _cached_gain(self, path):
        name = self._norm_key(path)
        entry = self._known.get(name)
        if entry is None:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        return entry[2] if entry[:2] == (stat.st_size, stat.st_mtime_ns) else None

    def discard_track(self):
        self.current = None
        self._ramp.stop()
        self._transition = None

    def reset(self):
        self.discard_track()
        self._set_gain(0.0)
        self.upcoming = ()
        self.queue = ()
        self.initial_gain = 0.0
        self.todo.clear()
        if self.cancel:
            self.cancel.set()
            proc = _ACTIVE_PROCS.pop(id(self.cancel), None)
            if proc is not None:
                try:
                    proc.kill()
                except OSError:
                    pass

    def select(self, path, following, mode, load=None, *, queue=()):
        self.discard_track()
        self.current, self.mode = path, mode
        self.queue = tuple(queue)
        self.upcoming = tuple(following)
        enabled = mode == "track" and path is not None
        if enabled:
            self._load_cache()
        exact = self._cached_gain(path) if enabled else None
        if enabled and exact is None:
            self._update_initial_gain()
        start = (self.initial_gain if exact is None else exact) if enabled else 0.0
        self._set_gain(start)
        if load:
            load()
        self._schedule(enabled and exact is None)

    def update_following(self, following, *, queue):
        self.queue = tuple(queue)
        if self.mode != "track" or self.current is None:
            return
        following = tuple(following)
        if following != self.upcoming:
            self.upcoming = following
            self._schedule(self.active == self.current or self.current in self.todo)

    def _schedule(self, analyze_current):
        self.todo = [self.current] if analyze_current else []
        if self.mode == "track" and self.current is not None:
            self.todo.extend(path for path in self.upcoming
                             if path != self.current and self._cached_gain(path) is None)
        if self.cancel and not self.cancel.is_set():
            if self.active not in self.todo or (analyze_current and self.active != self.current):
                self.cancel.set()
            else:
                self.todo.remove(self.active)
        self._next()

    def _next(self):
        if self.active is not None or not self.todo:
            return
        path = self.active = self.todo.pop(0)
        cancel = self.cancel = threading.Event()
        current = path == self.current
        cache = self.cache

        def work():
            key = value = None
            try:
                key = _file_key(path)
                preview = (lambda gain: self._result.emit(cancel, key, gain, False)) if current else None
                value = cached_measure(path, find_ffmpeg(self.lib_dir), cache, cancel,
                                       key=key, preview=preview)
            except Exception:
                log.debug("Could not analyze %s", path, exc_info=True)
            finally:
                try:
                    self._result.emit(cancel, key, value, True)
                except RuntimeError:
                    pass

        threading.Thread(target=work, daemon=True, name="audio-loudness").start()

    @Slot(object, object, object, bool)
    def _received(self, cancel, key, value, final):
        if cancel is not self.cancel:
            return
        if not cancel.is_set() and value is not None:
            if final:
                self._known[key[0]] = (*key[1:], value)
            if self.current == self.active:
                target = value
                if not final:
                    # Слишком тихое относительно очереди начало может оказаться вступлением.
                    if value > self.gain + 6.0:
                        return
                    target = min(self.gain + 3.0, 0.25 * self.gain + 0.75 * target)
                    if abs(target - self.gain) < 1:
                        return
                self._ramp_to(target)
        elif final and not cancel.is_set() and self.current == self.active:
            self._ramp_to(0.0)
        if final:
            self.active = self.cancel = None
            self._next()

    def _ramp_to(self, target):
        if abs(target - self.gain) < 0.001:
            self._ramp.stop()
            self._transition = None
            self._set_gain(target)
            return
        seconds = 0.18 if target < self.gain else 0.45
        self._transition = (self.gain, target, time.monotonic(), seconds)
        self._ramp.start()

    def _step_gain(self):
        if self._transition is None:
            return
        start, target, began, seconds = self._transition
        progress = min(1.0, (time.monotonic() - began) / seconds)
        self._set_gain(start + (target - start) * progress)
        if progress == 1.0:
            self._ramp.stop()
            self._transition = None

    def _set_gain(self, value):
        # Отдельная поправка mpv меняется без пересборки аудиофильтров.
        value = round(value, 3)
        if value != self.gain and self.engine.cmd("set", "volume-gain", value):
            self.gain = value
