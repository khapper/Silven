"""Pixel operation used by the photo editor's magic eraser."""
from __future__ import annotations

from threading import Event

from PySide6.QtCore import QPoint
from PySide6.QtGui import QImage


def erase_color(image: QImage, seed: QPoint, tolerance: int, *, cancel: Event | None = None) -> QImage:
    """Erase the matching four-connected region without modifying the source.

    Seed coordinates are pixels of image. Tolerance is 0..255 linear per RGB channel.
    Return a same-size image, or a null image if no region applies or the job
    was cancelled. This function can run on a worker thread.
    """
    if not image.rect().contains(seed):
        return QImage()
    limit = max(0, min(255, int(tolerance)))
    result = image.convertToFormat(QImage.Format_RGBA8888)
    if result.isNull():
        return result
    width, height = result.width(), result.height()
    pixels = result.bits()
    stride = result.bytesPerLine()
    start = seed.y() * stride + seed.x() * 4
    red, green, blue, alpha = pixels[start:start + 4]
    if not alpha:
        return QImage()

    def matches(x, y, _px=pixels):
        offset = y * stride + x * 4
        return (_px[offset + 3] != 0
                and abs(_px[offset] - red) <= limit
                and abs(_px[offset + 1] - green) <= limit
                and abs(_px[offset + 2] - blue) <= limit)

    pending = [(seed.x(), seed.y())]
    while pending:
        if cancel is not None and cancel.is_set():
            return QImage()
        x, y = pending.pop()
        if not matches(x, y):
            continue
        left = right = x
        while left > 0 and matches(left - 1, y):
            left -= 1
        while right + 1 < width and matches(right + 1, y):
            right += 1
        offset = y * stride + left * 4
        end = y * stride + (right + 1) * 4
        pixels[offset:end] = bytes(end - offset)
        for adjacent_y in (y - 1, y + 1):
            if 0 <= adjacent_y < height:
                in_run = False
                for column in range(left, right + 1):
                    eligible = matches(column, adjacent_y)
                    if eligible and not in_run:
                        pending.append((column, adjacent_y))
                    in_run = eligible
    del pixels
    return result.convertToFormat(QImage.Format_ARGB32_Premultiplied)
