"""Фоновая предзагрузка фото, сортировка папки и расчёт непрозрачных границ."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QImage

from ..images import read_image
from ..media import is_photo, natural_key
from .common import pkg_attr


class _Prefetcher:
    """Заранее читает соседние фото в фоне — листание стрелками без ожидания.
    Держит не больше пары картинок: следующую и предыдущую."""

    def __init__(self):
        import threading

        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="photo")
        self._current_cancel: threading.Event | None = None
        self._jobs: dict[tuple, object] = {}  # key -> Future
        self._cancels: dict[tuple, threading.Event] = {}  # key -> cancel Event

    @staticmethod
    def file_key(path: Path):
        try:
            st = path.stat()
            return (str(path), st.st_mtime_ns, st.st_size)
        except OSError:
            return (str(path), 0, 0)

    def _submit(self, path: Path):
        import threading

        cancel = threading.Event()
        reader = pkg_attr("read_image", read_image)
        fut = self._pool.submit(reader, path, cancel)
        return fut, cancel

    def _cancel_current(self):
        if self._current_cancel is not None:
            self._current_cancel.set()
            self._current_cancel = None

    def take(self, path: Path, on_ready) -> tuple[QImage, str]:
        """Transfer ownership from the speculative cache to the active request."""
        self._cancel_current()
        key = self.file_key(path)
        job = self._jobs.pop(key, None)
        cancel = self._cancels.pop(key, None)
        if job is None or job.cancelled() or cancel is None or cancel.is_set():
            job, cancel = self._submit(path)
        self._current_cancel = cancel

        def result(future):
            try:
                return future.result()
            except Exception as exc:
                return QImage(), str(exc)

        if job.done():
            return result(job)

        def completed(future):
            if not future.cancelled() and not cancel.is_set():
                on_ready(path, *result(future), key)

        job.add_done_callback(completed)
        return QImage(), "__loading__"

    def want(self, paths: list[Path]):
        keys = {self.file_key(p): p for p in paths}
        for key in list(self._jobs):
            if key not in keys:  # ушли далеко — старый запас больше не нужен
                job = self._jobs.pop(key)
                cancel = self._cancels.pop(key, None)
                if cancel is not None:
                    cancel.set()
                job.cancel()
        for key, p in keys.items():
            if key not in self._jobs:
                fut, cancel = self._submit(p)
                self._jobs[key] = fut
                self._cancels[key] = cancel

    def shutdown(self):
        """Окно фото закрыто насовсем — останавливаем фоновый поток и активный ffmpeg."""
        self._cancel_current()
        self.release(cancel_running=True)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def release(self, *, cancel_running: bool = False):
        """Забыть запас (окно фото скрыто — память под соседние снимки не держим)."""
        for key, job in list(self._jobs.items()):
            cancel = self._cancels.pop(key, None)
            if cancel_running and cancel is not None:
                cancel.set()
            job.cancel()
        self._jobs.clear()
        self._cancels.clear()


def folder_photos(path: Path, sort_mode: str = "name") -> list[Path]:
    """Вернуть отсортированный список фотографий в папке файла ``path``."""
    try:
        files = [f for f in path.parent.iterdir() if is_photo(f) and f.is_file()]
    except OSError:
        files = [path]
    if sort_mode == "mtime":
        key_fn = lambda f: (f.stat().st_mtime, natural_key(f.name))
    elif sort_mode == "size":
        key_fn = lambda f: (f.stat().st_size, natural_key(f.name))
    else:
        key_fn = lambda f: natural_key(f.name)
    try:
        return sorted(files, key=key_fn) or [path]
    except OSError:
        return sorted(files, key=lambda f: natural_key(f.name)) or [path]


def _content_bounds(img: QImage) -> QRectF:
    """Найти непрозрачный прямоугольник картинки (для PNG без упирания в пустые поля)."""
    if img.isNull():
        return QRectF()
    full = QRectF(0, 0, img.width(), img.height())
    if not img.hasAlphaChannel():
        return full
    w, h = img.width(), img.height()
    sw, sh = min(w, 256), min(h, 256)
    alpha = (img if (sw == w and sh == h) else img.scaled(
        sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
    )).convertToFormat(QImage.Format_Alpha8)
    raw = bytes(alpha.constBits())
    bpl = alpha.bytesPerLine()
    empty = b"\x00" * sw
    rows = [y for y in range(sh) if raw[y * bpl: y * bpl + sw] != empty]
    if not rows:
        return full
    y0, y1 = rows[0], rows[-1] + 1
    x0, x1 = sw, 0
    for y in rows:
        row = raw[y * bpl: y * bpl + sw]
        left = len(row) - len(row.lstrip(b"\x00"))
        right = len(row.rstrip(b"\x00"))
        if left < x0:
            x0 = left
        if right > x1:
            x1 = right
    if x0 >= x1:
        return full
    sx, sy = w / sw, h / sh
    pad_x, pad_y = (sx if sw < w else 0.0), (sy if sh < h else 0.0)
    left_edge = max(0.0, x0 * sx - pad_x)
    top_edge = max(0.0, y0 * sy - pad_y)
    right_edge = min(float(w), x1 * sx + pad_x)
    bottom_edge = min(float(h), y1 * sy + pad_y)
    return QRectF(left_edge, top_edge, right_edge - left_edge, bottom_edge - top_edge)
