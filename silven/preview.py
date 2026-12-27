"""Быстрый предпросмотр кадров для полосы перемотки (storyboard + on-demand).

Два фоновых потока, полностью в ОЗУ (храним сжатые JPEG-байты):
1. Storyboard:
   - Для файлов < 15 мин и < 1 ГБ: один ленивый потоковый проход ffmpeg
     с -skip_frame nokey и fps=1/step (пониженный приоритет процесса,
     сторожевой таймер на застой чтения при отвале диска).
   - Для файлов >= 15 мин или >= 1 ГБ (длинные видео, HDD, USB):
     режим coarse-to-fine серией точечных -ss keyframe-запросов в порядке
     половинного деления (сначала быстрое покрытие всего ролика, потом добор).
     Уступает диск активному hover-запросу, чтобы не дёргать головки HDD.
2. On-demand: быстрый keyframe-запрос под курсором, пока лента ещё не дошла до
   нужного места или включён зум таймлайна. Новый запрос немедленно прерывает
   устаревший процесс.
"""
from __future__ import annotations

import bisect
import os
import subprocess
import sys
import threading
from collections import OrderedDict

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

THUMB_WIDTH = 240  # с запасом для HiDPI (в SeekPreview окно до 192×132)
MIN_STEP = 1.0  # не чаще 1 кадра в секунду для коротких роликов
MAX_FRAMES = 240  # ~1.5–2.5 МБ в JPEG на весь ролик
LARGE_DURATION = 15 * 60.0  # >= 15 мин — режим coarse-to-fine
LARGE_FILE_BYTES = 1024 * 1024 * 1024  # >= 1 ГБ — режим coarse-to-fine
LARGE_MAX_FRAMES = 96  # для 1–2-часовых файлов на HDD не спамим лишними seek
MAX_EXACT_CACHE = 96  # кэш точечных on-demand кадров (в JPEG)
MAX_DECODED_LRU = 16  # кэш последних декодированных QImage
JPEG_QUALITY = "6"
HOVER_TIMEOUT = 5.0  # короткий таймаут на случай отвалившегося диска / USB / сети
PROBE_TIMEOUT = 5.0
STREAM_STALL_TIMEOUT = 10.0  # прерываем потоковое чтение, если нет байтов (диск завис)
_HOVER_YIELD_COOLDOWN = 0.15  # короткая пауза после hover перед следующим seek ленты
_READ_CHUNK = 65536
_SOI = b"\xff\xd8"
_EOI = b"\xff\xd9"

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_BELOW_NORMAL = 0x00004000 if sys.platform == "win32" else 0


def storyboard_step(duration: float, *, large: bool = False) -> float:
    """Шаг между кадрами фоновой ленты (секунды)."""
    if duration <= 0:
        return MIN_STEP
    cap = LARGE_MAX_FRAMES if large else MAX_FRAMES
    return max(MIN_STEP, duration / cap)


def is_large_source(duration: float, file_size: int | None) -> bool:
    """Переключаемся ли на щадящий режим coarse-to-fine (для HDD и 1–2-часовых файлов)."""
    if duration >= LARGE_DURATION:
        return True
    if file_size is not None and file_size >= LARGE_FILE_BYTES:
        return True
    return False


def interleaved_order(count: int) -> list[int]:
    """Порядок индексов «от крупного к мелкому» (coarse-to-fine).

    Сначала края и середина, потом четверти, восьмые и т. д. — чтобы первые ~20
    запросов сразу равномерно покрывали весь ролик от 0% до 100%.
    """
    if count <= 0:
        return []
    if count == 1:
        return [0]
    order: list[int] = [0, count - 1]
    queue: list[tuple[int, int]] = [(0, count - 1)]
    while queue:
        lo, hi = queue.pop(0)
        if hi - lo <= 1:
            continue
        mid = (lo + hi) // 2
        order.append(mid)
        queue.append((lo, mid))
        queue.append((mid, hi))
    return order


def _safe_file_size(path: str) -> int | None:
    """Проверить доступность файла и его размер (вызывать только в фоновом потоке!)."""
    try:
        st = os.stat(path)
        return st.st_size
    except OSError:
        return None


def extract_mjpeg_frames(buf: bytearray) -> list[bytes]:
    """Вырезать все завершённые JPEG-кадры (FF D8 ... FF D9) из потокового буфера.

    Незавершённый хвост остаётся в buf до следующего чтения из пайпа.
    """
    frames: list[bytes] = []
    while True:
        start = buf.find(_SOI)
        if start < 0:
            # Сохраняем последний байт, если он может оказаться началом SOI (0xFF).
            if buf.endswith(b"\xff"):
                del buf[:-1]
            else:
                buf.clear()
            break
        if start > 0:
            del buf[:start]
        end = buf.find(_EOI, 2)
        if end < 0:
            break
        frame = bytes(buf[:end + 2])
        del buf[:end + 2]
        if len(frame) > 64:
            frames.append(frame)
    return frames


def _terminate_proc(proc: subprocess.Popen | None, *, wait_timeout: float = 5.0) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.kill()
        if wait_timeout > 0:
            proc.wait(timeout=wait_timeout)
    except (OSError, subprocess.TimeoutExpired):
        pass


class SeekStoryboard(QObject):
    """Фоновая лента превью в ОЗУ + отменяемые on-demand запросы для SeekPreview."""

    frame_ready = Signal(str, float, QImage)  # результат on-demand (или пустой QImage)
    storyboard_frame = Signal(str, float)  # в ленту добавлен новый кадр (path, ts)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.ffmpeg: str | None = None
        self._lock = threading.Lock()
        self._generation = 0
        self._hover_gen = 0
        self._stop = False

        self._path = ""
        self._duration = 0.0
        self._story_started_for: str | None = None
        self._story_done = False
        self._story_failed = False

        # Лента в ОЗУ: отсортированные временные метки и JPEG-байты.
        self._story_ts: list[float] = []
        self._story_jpg: list[bytes] = []
        # Точечные on-demand кадры: округлённое время -> JPEG-байты.
        self._hover_cache: OrderedDict[float, bytes] = OrderedDict()
        # Небольшой LRU уже декодированных QImage, чтобы не дергать JPEG при микродвижениях.
        self._img_lru: OrderedDict[tuple[str, float], QImage] = OrderedDict()

        self._story_pending: tuple[int, str, float] | None = None
        self._hover_pending: tuple[int, int, str, float] | None = None
        self._story_proc: subprocess.Popen | None = None
        self._hover_proc: subprocess.Popen | None = None

        self._story_event = threading.Event()
        self._hover_event = threading.Event()
        self._story_idle = threading.Event()
        self._hover_idle = threading.Event()
        self._story_idle.set()
        self._hover_idle.set()

        self._story_thread = threading.Thread(target=self._story_worker, daemon=True)
        self._hover_thread = threading.Thread(target=self._hover_worker, daemon=True)
        self._story_thread.start()
        self._hover_thread.start()

    # --- публичный API ----------------------------------------------------
    def ensure_storyboard(self, path: str, duration: float) -> None:
        """Лениво запустить построение ленты для path (без обращения к ФС в GUI-потоке)."""
        if not self.ffmpeg or not path or duration <= 0:
            return
        stale_story: subprocess.Popen | None = None
        stale_hover: subprocess.Popen | None = None
        with self._lock:
            if self._stop:
                return
            if self._path != path or abs(self._duration - duration) > 0.5:
                stale_story, stale_hover = self._reset_locked(path, duration)
            if self._story_done or self._story_failed or self._story_started_for == path:
                pass
            else:
                self._story_started_for = path
                self._story_pending = (self._generation, path, duration)
                self._story_event.set()
        _terminate_proc(stale_story, wait_timeout=0.0)
        _terminate_proc(stale_hover, wait_timeout=0.0)

    def request_hover(self, path: str, seconds: float, duration: float) -> None:
        """Запросить быстрый кадр под курсором (отменяет устаревший hover-процесс)."""
        if not path:
            return
        target = round(max(seconds, 0.0), 3)
        self.ensure_storyboard(path, duration)

        cached_img: QImage | None = None
        stale_hover: subprocess.Popen | None = None
        with self._lock:
            if self._stop:
                return
            if self._path == path:
                jpg = self._hover_cache.get(target)
                if jpg is not None:
                    self._hover_cache.move_to_end(target)
                    cached_img = self._decode_cached_locked(path, target, jpg)
            if cached_img is None:
                if not self.ffmpeg:
                    return
                self._hover_gen += 1
                self._hover_pending = (self._generation, self._hover_gen, path, target)
                stale_hover = self._hover_proc
                self._hover_event.set()
        if cached_img is not None:
            self._emit_frame(path, target, cached_img)
            return
        # Немедленно прерываем старый hover-процесс, чтобы не ждать его завершения.
        _terminate_proc(stale_hover, wait_timeout=0.0)

    def nearest(self, path: str, seconds: float) -> tuple[float, QImage] | None:
        """Вернуть ближайший уже готовый кадр (из ленты или hover-кэша) без запуска ffmpeg."""
        if not path:
            return None
        with self._lock:
            if self._path != path:
                return None
            best_ts: float | None = None
            best_dist = float("inf")
            best_jpg: bytes | None = None

            if self._story_ts:
                idx = bisect.bisect_left(self._story_ts, seconds)
                for i in (idx - 1, idx):
                    if 0 <= i < len(self._story_ts):
                        ts = self._story_ts[i]
                        d = abs(ts - seconds)
                        if d < best_dist:
                            best_ts, best_dist, best_jpg = ts, d, self._story_jpg[i]

            for ts, jpg in self._hover_cache.items():
                d = abs(ts - seconds)
                if d < best_dist:
                    best_ts, best_dist, best_jpg = ts, d, jpg

            if best_ts is None or best_jpg is None:
                return None
            img = self._decode_cached_locked(path, best_ts, best_jpg)
            if img is None:
                return None
            return best_ts, img

    def cancel_running(self) -> None:
        """Остановить все активные процессы ffmpeg и дождаться освобождения файла."""
        with self._lock:
            self._generation += 1
            self._hover_gen += 1
            self._story_pending = None
            self._hover_pending = None
            # Если лента не успела завершиться — разрешаем лениво перезапустить её позже.
            if not self._story_done:
                self._story_started_for = None
            story_proc = self._story_proc
            hover_proc = self._hover_proc
        _terminate_proc(story_proc)
        _terminate_proc(hover_proc)
        self._story_idle.wait(timeout=2.0)
        self._hover_idle.wait(timeout=2.0)

    def clear(self) -> None:
        """Очистить кэш кадров и отменить текущие запросы."""
        with self._lock:
            stale_story, stale_hover = self._reset_locked("", 0.0)
        _terminate_proc(stale_story, wait_timeout=0.0)
        _terminate_proc(stale_hover, wait_timeout=0.0)

    def shutdown(self) -> None:
        """Остановить фоновые потоки при закрытии окна."""
        self._stop = True
        self.cancel_running()
        self._story_event.set()
        self._hover_event.set()
        if self._story_thread.is_alive():
            self._story_thread.join(timeout=1.0)
        if self._hover_thread.is_alive():
            self._hover_thread.join(timeout=1.0)

    # --- внутренние помощники ---------------------------------------------
    def _reset_locked(self, path: str, duration: float) -> tuple[subprocess.Popen | None, subprocess.Popen | None]:
        self._generation += 1
        self._hover_gen += 1
        self._path = path
        self._duration = duration
        self._story_started_for = None
        self._story_done = False
        self._story_failed = False
        self._story_pending = None
        self._hover_pending = None
        self._story_ts.clear()
        self._story_jpg.clear()
        self._hover_cache.clear()
        self._img_lru.clear()
        return self._story_proc, self._hover_proc

    def _decode_cached_locked(self, path: str, ts: float, jpg: bytes) -> QImage | None:
        key = (path, ts)
        img = self._img_lru.get(key)
        if img is not None:
            self._img_lru.move_to_end(key)
            return img
        img = QImage.fromData(jpg, "JPG")
        if img.isNull():
            return None
        self._img_lru[key] = img
        while len(self._img_lru) > MAX_DECODED_LRU:
            self._img_lru.popitem(last=False)
        return img

    def _insert_story_frame(self, gen: int, path: str, ts: float, jpg: bytes) -> bool:
        with self._lock:
            if self._stop or self._generation != gen:
                return False
            idx = bisect.bisect_left(self._story_ts, ts)
            if idx < len(self._story_ts) and abs(self._story_ts[idx] - ts) < 1e-3:
                self._story_jpg[idx] = jpg
            else:
                self._story_ts.insert(idx, ts)
                self._story_jpg.insert(idx, jpg)
        self._emit_storyboard_frame(path, ts)
        return True

    def _emit_frame(self, path: str, seconds: float, img: QImage) -> None:
        try:
            self.frame_ready.emit(path, seconds, img)
        except RuntimeError:  # окно закрывается
            pass

    def _emit_storyboard_frame(self, path: str, ts: float) -> None:
        try:
            self.storyboard_frame.emit(path, ts)
        except RuntimeError:  # окно закрывается
            pass

    def _wait_hover_yield(self, gen: int) -> bool:
        """Уступить диск активному hover-запросу (актуально для HDD)."""
        while True:
            if self._stop:
                return False
            with self._lock:
                if self._generation != gen:
                    return False
                busy = self._hover_pending is not None or self._hover_proc is not None
            if not busy:
                return True
            self._hover_idle.wait(timeout=0.5)
            threading.Event().wait(_HOVER_YIELD_COOLDOWN)

    # --- поток фоновой ленты (storyboard) ---------------------------------
    def _story_worker(self) -> None:
        while not self._stop:
            self._story_event.wait()
            if self._stop:
                return
            with self._lock:
                item = self._story_pending
                self._story_pending = None
                if item is None:
                    self._story_event.clear()
                    continue
                self._story_idle.clear()
            gen, path, duration = item
            completed = False
            try:
                file_size = _safe_file_size(path)
                if file_size is not None:
                    if is_large_source(duration, file_size):
                        completed = self._run_storyboard_coarse_to_fine(gen, path, duration)
                    else:
                        completed = self._run_storyboard_stream(gen, path, duration)
            finally:
                with self._lock:
                    if gen == self._generation and self._path == path:
                        if completed:
                            self._story_done = True
                        else:
                            # Не перезапускаем ленту бесконечно, если файл не дал кадров или диск отвалился.
                            self._story_failed = True
                            self._story_started_for = None
                self._story_idle.set()

    def _run_storyboard_coarse_to_fine(self, gen: int, path: str, duration: float) -> bool:
        ffmpeg = self.ffmpeg
        if not ffmpeg:
            return False
        step = storyboard_step(duration, large=True)
        count = max(1, min(LARGE_MAX_FRAMES, int(duration / step) + 1))
        end_limit = max(0.0, duration - 0.1)
        targets = [min(end_limit, round(i * step, 3)) for i in range(count)]
        added = 0
        consecutive_failures = 0

        for idx in interleaved_order(count):
            if not self._wait_hover_yield(gen):
                return False
            ts = targets[idx]
            with self._lock:
                if self._stop or self._generation != gen:
                    return False
                # Если эта окрестность уже закрыта hover-кэшем — не тратим seek на HDD.
                if any(abs(cached_t - ts) <= step * 0.4 for cached_t in self._hover_cache):
                    continue
            jpg = self._extract_story_probe(gen, ffmpeg, path, ts)
            if jpg is None:
                with self._lock:
                    if self._stop or self._generation != gen:
                        return False
                # Проверяем, не отвалился ли диск (строго в фоновом потоке).
                if _safe_file_size(path) is None:
                    return False
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    return False
                continue
            consecutive_failures = 0
            if not self._insert_story_frame(gen, path, ts, jpg):
                return False
            added += 1
        return added > 0

    def _extract_story_probe(self, gen: int, ffmpeg: str, path: str, seconds: float) -> bytes | None:
        cmd = [
            ffmpeg, "-v", "error", "-nostdin",
            "-noaccurate_seek", "-skip_frame", "nokey",
            "-ss", f"{seconds:.3f}",
            "-i", path,
            "-an", "-sn", "-dn",
            "-frames:v", "1",
            "-vf", f"scale={THUMB_WIDTH}:-2",
            "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", JPEG_QUALITY,
            "-",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=_NO_WINDOW | _BELOW_NORMAL,
            )
        except OSError:
            return None

        canceled = False
        with self._lock:
            if self._stop or self._generation != gen:
                canceled = True
            else:
                self._story_proc = proc
        if canceled:
            _terminate_proc(proc, wait_timeout=2.0)
            return None

        try:
            out, _ = proc.communicate(timeout=PROBE_TIMEOUT)
        except subprocess.TimeoutExpired:
            _terminate_proc(proc, wait_timeout=2.0)
            return None
        finally:
            with self._lock:
                if self._story_proc is proc:
                    self._story_proc = None

        if proc.returncode != 0 or not out:
            return None
        frames = extract_mjpeg_frames(bytearray(out))
        return frames[0] if frames else None

    def _run_storyboard_stream(self, gen: int, path: str, duration: float) -> bool:
        ffmpeg = self.ffmpeg
        if not ffmpeg:
            return False
        step = storyboard_step(duration, large=False)
        cmd = [
            ffmpeg, "-v", "error", "-nostdin",
            "-skip_frame", "nokey",
            "-i", path,
            "-an", "-sn", "-dn",
            "-vf", f"fps=1/{step:.4f}:round=down,scale={THUMB_WIDTH}:-2",
            "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", JPEG_QUALITY,
            "-",
        ]
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=_NO_WINDOW | _BELOW_NORMAL,
            )
        except OSError:
            return False

        canceled = False
        with self._lock:
            if self._stop or self._generation != gen:
                canceled = True
            else:
                self._story_proc = proc
        if canceled:
            _terminate_proc(proc, wait_timeout=2.0)
            return False

        buf = bytearray()
        idx = 0
        stalled = threading.Event()

        def make_watchdog() -> threading.Timer:
            def on_stall() -> None:
                stalled.set()
                _terminate_proc(proc, wait_timeout=0.0)
            t = threading.Timer(STREAM_STALL_TIMEOUT, on_stall)
            t.daemon = True
            t.start()
            return t

        watchdog = make_watchdog()
        try:
            assert proc.stdout is not None
            while True:
                if self._stop or stalled.is_set():
                    return False
                with self._lock:
                    if self._generation != gen:
                        return False
                chunk = proc.stdout.read(_READ_CHUNK)
                watchdog.cancel()
                if not chunk:
                    break
                watchdog = make_watchdog()
                buf.extend(chunk)
                for jpg in extract_mjpeg_frames(buf):
                    ts = min(duration, round(idx * step, 3))
                    idx += 1
                    if not self._insert_story_frame(gen, path, ts, jpg):
                        return False
            proc.wait(timeout=5)
            return not stalled.is_set() and proc.returncode == 0 and idx > 0
        except (OSError, subprocess.TimeoutExpired):
            _terminate_proc(proc, wait_timeout=2.0)
            return False
        finally:
            watchdog.cancel()
            _terminate_proc(proc, wait_timeout=2.0)
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            with self._lock:
                if self._story_proc is proc:
                    self._story_proc = None

    # --- поток быстрых on-demand кадров -----------------------------------
    def _hover_worker(self) -> None:
        while not self._stop:
            self._hover_event.wait()
            if self._stop:
                return
            with self._lock:
                item = self._hover_pending
                self._hover_pending = None
                if item is None:
                    self._hover_event.clear()
                    continue
                self._hover_idle.clear()
            gen, hgen, path, seconds = item
            try:
                if _safe_file_size(path) is None:
                    jpg = None
                else:
                    jpg = self._extract_hover_jpeg(gen, hgen, path, seconds, keyframe_only=True)
                    if jpg is None and not self._is_hover_stale(gen, hgen) and _safe_file_size(path) is not None:
                        # У самого EOF или в роликах с одним keyframe достаём кадр обычным поиском.
                        jpg = self._extract_hover_jpeg(gen, hgen, path, seconds, keyframe_only=False)
            finally:
                self._hover_idle.set()

            if self._is_hover_stale(gen, hgen):
                continue

            img: QImage | None = None
            if jpg is not None:
                with self._lock:
                    if self._stop or self._generation != gen or self._hover_gen != hgen:
                        continue
                    if self._path == path:
                        self._hover_cache[seconds] = jpg
                        self._hover_cache.move_to_end(seconds)
                        while len(self._hover_cache) > MAX_EXACT_CACHE:
                            self._hover_cache.popitem(last=False)
                        img = self._decode_cached_locked(path, seconds, jpg)
                    else:
                        decoded = QImage.fromData(jpg, "JPG")
                        img = None if decoded.isNull() else decoded

            if self._is_hover_stale(gen, hgen):
                continue
            self._emit_frame(path, seconds, img if img is not None else QImage())

    def _is_hover_stale(self, gen: int, hgen: int) -> bool:
        with self._lock:
            return self._stop or self._generation != gen or self._hover_gen != hgen

    def _extract_hover_jpeg(
        self, gen: int, hgen: int, path: str, seconds: float, *, keyframe_only: bool,
    ) -> bytes | None:
        ffmpeg = self.ffmpeg
        if not ffmpeg or self._is_hover_stale(gen, hgen):
            return None
        cmd = [ffmpeg, "-v", "error", "-nostdin"]
        if keyframe_only:
            cmd.extend(["-noaccurate_seek", "-skip_frame", "nokey"])
        cmd.extend([
            "-ss", f"{seconds:.3f}",
            "-i", path,
            "-an", "-sn", "-dn",
            "-frames:v", "1",
            "-vf", f"scale={THUMB_WIDTH}:-2",
            "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", JPEG_QUALITY,
            "-",
        ])
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
        except OSError:
            return None

        canceled = False
        with self._lock:
            if self._stop or self._generation != gen or self._hover_gen != hgen:
                canceled = True
            else:
                self._hover_proc = proc
        if canceled:
            _terminate_proc(proc, wait_timeout=2.0)
            return None

        try:
            out, _ = proc.communicate(timeout=HOVER_TIMEOUT)
        except subprocess.TimeoutExpired:
            _terminate_proc(proc, wait_timeout=2.0)
            return None
        finally:
            with self._lock:
                if self._hover_proc is proc:
                    self._hover_proc = None

        if proc.returncode != 0 or not out:
            return None
        frames = extract_mjpeg_frames(bytearray(out))
        return frames[0] if frames else None
