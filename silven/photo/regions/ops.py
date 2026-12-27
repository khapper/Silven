"""Пиксельные операции инструментов областей: маскирование, heal (DLL/OpenCV), вырезка и привязка к краям."""
from __future__ import annotations

import math
import sys
from functools import lru_cache
from threading import Event

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath


def _mask(path: QPainterPath, bounds) -> QImage:
    mask = QImage(bounds.size(), QImage.Format_ARGB32_Premultiplied)
    if mask.isNull():
        return mask
    mask.fill(Qt.transparent)
    painter = QPainter(mask)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.translate(-bounds.x(), -bounds.y())
    painter.fillPath(path, Qt.white)
    painter.end()
    return mask


@lru_cache(maxsize=1)
def _heal_engine():
    import ctypes as ct

    from ...paths import ASSETS_DIR

    if sys.platform != "win32":
        return None
    try:
        fn = ct.CDLL(str(ASSETS_DIR / "silven_heal.dll")).silven_heal
    except (OSError, AttributeError):
        import logging

        logging.getLogger(__name__).warning("Native Heal unavailable, using OpenCV", exc_info=True)
        return None
    fn.argtypes = [ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_void_p, ct.CFUNCTYPE(ct.c_int)]
    fn.restype = ct.c_int
    return fn


def heal_region(image: QImage, path: QPainterPath, *, cancel: Event | None = None) -> QImage:
    """PhotoCraft Remove, restricted to a sampling window around the stroke."""
    import ctypes as ct

    stop = cancel or Event()
    area = path.boundingRect().toAlignedRect().intersected(image.rect())
    if stop.is_set() or area.isEmpty():
        return QImage()
    margin = max(32, min(512, max(area.width(), area.height()) * 3 // 4))
    bounds = area.adjusted(-margin, -margin, margin, margin).intersected(image.rect())
    mask = _mask(path, bounds).convertToFormat(QImage.Format_Alpha8)
    patch = image.copy(bounds).convertToFormat(QImage.Format_RGBA8888)
    if mask.isNull() or patch.isNull() or stop.is_set():
        return QImage()
    w, h = patch.width(), patch.height()
    engine = _heal_engine()
    if engine is not None and w * h <= 4194304:
        # Alpha8 scanlines can contain padding. Rust expects tightly packed rows.
        rows = mask.bits()
        stride = mask.bytesPerLine()
        packed = rows if stride == w else bytearray().join(rows[y * stride : y * stride + w] for y in range(h))
        pixels = (ct.c_ubyte * (w * h * 4)).from_buffer(patch.bits())
        weights = (ct.c_ubyte * (w * h)).from_buffer(packed)
        if not engine(w, h, pixels, weights, ct.CFUNCTYPE(ct.c_int)(stop.is_set)):
            return QImage()
    else:
        # Bound peak memory for oversized strokes or platforms without the DLL.
        from ...photo_algorithms.edges import _libraries, _pixels

        np, cv2 = _libraries()
        rgba = _pixels(patch, np)
        hole = np.frombuffer(mask.constBits(), np.uint8).reshape(h, -1)[:, :w] >= 128
        if stop.is_set() or not np.any((~hole) & (rgba[:, :, 3] != 0)):
            return QImage()
        missing = hole.astype(np.uint8)
        rgba[:, :, :3] = cv2.inpaint(rgba[:, :, :3], missing, 3, cv2.INPAINT_NS)
        if stop.is_set():
            return QImage()
        if not np.all(rgba[:, :, 3] == 255):
            rgba[:, :, 3] = cv2.inpaint(rgba[:, :, 3], missing, 3, cv2.INPAINT_NS)
    if stop.is_set():
        return QImage()
    result = image.convertToFormat(QImage.Format_ARGB32_Premultiplied).copy()
    painter = QPainter(result)
    painter.setCompositionMode(QPainter.CompositionMode_Source)
    painter.drawImage(bounds.topLeft(), patch)
    painter.end()
    return result


def cut_selection(image: QImage, path: QPainterPath, *, mask=None) -> tuple[QImage, QImage, QPoint]:
    """Return the cleared layer, selected fragment and original fragment origin."""
    if mask is not None and not mask.is_empty():
        bounds = mask.bounds().intersected(image.rect())
        if bounds.isEmpty():
            return QImage(), QImage(), QPoint()
        alpha_mask = mask.alpha_image(bounds)
    else:
        bounds = path.boundingRect().toAlignedRect().intersected(image.rect())
        if bounds.isEmpty():
            return QImage(), QImage(), QPoint()
        alpha_mask = _mask(path, bounds)
    if alpha_mask.isNull():
        return QImage(), QImage(), QPoint()
    result = image.convertToFormat(QImage.Format_ARGB32_Premultiplied).copy()
    fragment = result.copy(bounds)
    if fragment.isNull():
        return QImage(), QImage(), QPoint()
    painter = QPainter(fragment)
    painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    painter.drawImage(0, 0, alpha_mask)
    painter.end()
    painter = QPainter(result)
    painter.setCompositionMode(QPainter.CompositionMode_DestinationOut)
    painter.drawImage(bounds.topLeft(), alpha_mask)
    painter.end()
    return result, fragment, bounds.topLeft()


def snap_to_edge(image: QImage, point: QPointF, radius: int) -> QPointF:
    """Attract a lasso sample to a nearby contrast edge."""
    x, y = math.floor(point.x()), math.floor(point.y())
    step = max(1, radius // 7)

    def search(cx, cy, span, hop):
        best, threshold = None, 22.0
        for ny in range(max(hop, cy - span), min(image.height() - hop, cy + span + 1), hop):
            for nx in range(max(hop, cx - span), min(image.width() - hop, cx + span + 1), hop):
                distance = math.hypot(nx - x, ny - y)
                if distance > radius:
                    continue
                left, right = image.pixel(nx - hop, ny), image.pixel(nx + hop, ny)
                top, bottom = image.pixel(nx, ny - hop), image.pixel(nx, ny + hop)
                contrast = max(
                    abs((first >> shift & 255) - (second >> shift & 255))
                    for first, second in ((left, right), (top, bottom))
                    for shift in (0, 8, 16, 24)
                )
                score = contrast / (1 + 2.0 * distance / radius)
                if score > threshold:
                    best, threshold = (nx, ny), score
        return best

    coarse = search(x, y, radius, step)
    if coarse is None:
        return point
    edge = search(*coarse, step * 2, 1) if step > 1 else coarse
    return QPointF(edge[0] + 0.5, edge[1] + 0.5) if edge is not None else point
