"""Чтение и декодирование изображений без привязки к UI, app или export."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

from PySide6.QtGui import QImage, QImageReader

IMAGE_ALLOCATION_LIMIT_MB = 1024  # 1 ГБ: хватает для 16K-артов (15360×8640 ≈ 506 МБ), но защищает от битых файлов


def read_image(path: Path, cancel: threading.Event | None = None) -> tuple[QImage, str]:
    """Прочитать картинку (можно из фонового потока). Возвращает (картинка, ошибка)."""
    if cancel is not None and cancel.is_set():
        return QImage(), ""
    if QImageReader.allocationLimit() < IMAGE_ALLOCATION_LIMIT_MB:
        QImageReader.setAllocationLimit(IMAGE_ALLOCATION_LIMIT_MB)
    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)  # поворот по EXIF, как снимал телефон
    img = reader.read()
    if not img.isNull():
        img.setDevicePixelRatio(1.0)
        return img, ""
    if cancel is not None and cancel.is_set():
        return QImage(), ""
    # Формат, которого Qt не знает (AVIF, HEIC…), — пробуем через ffmpeg
    fallback = _read_with_ffmpeg(path, cancel=cancel)
    if fallback is not None:
        fallback.setDevicePixelRatio(1.0)
        return fallback, ""
    return img, reader.errorString()


_read_image = read_image


def _read_with_ffmpeg(path: Path, *, cancel: threading.Event | None = None) -> QImage | None:
    from .media import find_ffmpeg
    from .paths import LIB_DIR

    if cancel is not None and cancel.is_set():
        return None
    ffmpeg = find_ffmpeg(LIB_DIR)
    if not ffmpeg:
        return None
    cmd = [
        ffmpeg, "-v", "error", "-nostdin", "-i", str(path), "-frames:v", "1",
        "-f", "image2pipe", "-c:v", "png", "-",
    ]
    flags = 0x08000000 if sys.platform == "win32" else 0  # без окна консоли
    try:
        with subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, creationflags=flags,
        ) as proc:
            deadline = time.monotonic() + 30.0
            while True:
                if cancel is not None and cancel.is_set():
                    proc.kill()
                    proc.communicate()
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    proc.communicate()
                    return None
                try:
                    out, _ = proc.communicate(timeout=min(0.08, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
    except OSError:
        return None
    if cancel is not None and cancel.is_set():
        return None
    img = QImage.fromData(out, "PNG")
    if img.isNull():
        return None
    img.setDevicePixelRatio(1.0)
    return img
