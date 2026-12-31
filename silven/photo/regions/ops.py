"""Пиксельные операции инструментов областей: маскирование, heal (Rust DLL), вырезка и привязка к краям."""
from __future__ import annotations

import ctypes as ct
import sys
from functools import lru_cache
from threading import Event

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath

from ...photo_algorithms._native import img_lib, qimage_const_ptr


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
def _heal_engines():
    from ...paths import ASSETS_DIR

    if sys.platform != "win32":
        raise OSError("silven_heal.dll is supported only on Windows x64")
    lib = ct.CDLL(str(ASSETS_DIR / "silven_heal.dll"))
    sig = [ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_void_p, ct.CFUNCTYPE(ct.c_int)]
    lib.silven_heal.argtypes = sig
    lib.silven_heal.restype = ct.c_int
    lib.silven_heal_membrane.argtypes = sig
    lib.silven_heal_membrane.restype = ct.c_int
    return lib.silven_heal, lib.silven_heal_membrane


def _heal_engine():
    """Совместимый хелпер, возвращающий основной движок silven_heal."""
    return _heal_engines()[0]


def heal_region(image: QImage, path: QPainterPath, *, cancel: Event | None = None) -> QImage:
    """PhotoCraft 0.25.0 Remove, restricted to a sampling window around the stroke."""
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
    heal_fn, membrane_fn = _heal_engines()
    # Alpha8 scanlines can contain padding. Rust expects tightly packed rows.
    rows = mask.bits()
    stride = mask.bytesPerLine()
    packed = rows if stride == w else bytearray().join(rows[y * stride : y * stride + w] for y in range(h))
    pixels = (ct.c_ubyte * (w * h * 4)).from_buffer(patch.bits())
    weights = (ct.c_ubyte * (w * h)).from_buffer(packed)
    engine = heal_fn if w * h <= 4_194_304 else membrane_fn
    if not engine(w, h, pixels, weights, ct.CFUNCTYPE(ct.c_int)(stop.is_set)):
        return QImage()
    del pixels, weights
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
    if image.isNull():
        return point
    src = (
        image
        if image.format() in (QImage.Format_RGB32, QImage.Format_ARGB32, QImage.Format_ARGB32_Premultiplied, QImage.Format_RGBA8888)
        else image.convertToFormat(QImage.Format_RGBA8888)
    )
    if src.isNull():
        return point
    src_ptr, src_stride = qimage_const_ptr(src)
    out_x = ct.c_double(point.x())
    out_y = ct.c_double(point.y())
    ok = img_lib().silven_snap_to_edge(
        src.width(), src.height(), src_ptr, src_stride,
        float(point.x()), float(point.y()), int(radius),
        ct.byref(out_x), ct.byref(out_y),
    )
    return QPointF(out_x.value, out_y.value) if ok else point
