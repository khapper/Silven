"""Pixel operation used by the photo editor's magic eraser (backed by silven_img.dll)."""
from __future__ import annotations

import ctypes
from functools import lru_cache
from pathlib import Path
from threading import Event

from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage

_STOP_CB = ctypes.CFUNCTYPE(ctypes.c_int)


@lru_cache(maxsize=1)
def _native_magic_erase():
    dll = Path(__file__).resolve().parents[1] / "assets" / "silven_img.dll"
    fn = ctypes.CDLL(str(dll)).silven_magic_erase
    fn.argtypes = [
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, _STOP_CB,
    ]
    fn.restype = ctypes.c_int
    return fn


def erase_color(image: QImage, seed: QPoint, tolerance: int, *, cancel: Event | None = None) -> QImage:
    """Erase the matching four-connected region without modifying the source.

    Seed coordinates are pixels of image. Tolerance is 0..255 linear per RGB channel.
    Return a same-size image, or a null image if no region applies or the job
    was cancelled. This function can run on a worker thread.
    """
    if not image.rect().contains(seed) or (cancel is not None and cancel.is_set()):
        return QImage()
    result = image.convertToFormat(QImage.Format_RGBA8888)
    if result.isNull():
        return result
    buf = (ctypes.c_ubyte * result.sizeInBytes()).from_buffer(result.bits())
    stop = _STOP_CB(lambda: 1 if (cancel is not None and cancel.is_set()) else 0)
    ok = _native_magic_erase()(
        result.width(),
        result.height(),
        buf,
        result.bytesPerLine(),
        seed.x(),
        seed.y(),
        max(0, min(255, int(tolerance))),
        stop,
    )
    del buf
    if not ok or (cancel is not None and cancel.is_set()):
        return QImage()
    return result.convertToFormat(QImage.Format_ARGB32_Premultiplied)
