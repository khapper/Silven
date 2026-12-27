"""Базовые операции рисования/стирания/восстановления пикселей на QImage и проверка альфа-канала."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QTransform


def _stroke_box(p1: QPointF, p2: QPointF, width_px: float, bounds: QRect) -> QRect:
    pad = math.ceil(max(1.0, float(width_px)) * 0.5) + 3
    rect = QRectF(p1, p2).normalized().adjusted(-pad, -pad, pad, pad).toAlignedRect()
    return rect.intersected(bounds)


def _stroke_shape_mask(box: QRect, p1: QPointF, p2: QPointF, width_px: float, clip_mask) -> QImage:
    """Сформировать белую ARGB32_Premultiplied маску мазка, умноженную на мягкий clip_mask."""
    scratch = QImage(box.size(), QImage.Format_ARGB32_Premultiplied)
    if scratch.isNull():
        return scratch
    scratch.setDevicePixelRatio(1.0)
    scratch.fill(Qt.transparent)
    with QPainter(scratch) as p:
        p.setRenderHint(QPainter.Antialiasing, True)
        p.translate(-box.x(), -box.y())
        w = max(1.0, float(width_px))
        if p1 == p2:
            p.setPen(Qt.NoPen)
            p.setBrush(Qt.white)
            p.drawEllipse(p1, w * 0.5, w * 0.5)
        else:
            p.setPen(QPen(Qt.white, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(p1, p2)
    alpha = clip_mask.alpha_image(box)
    if not alpha.isNull():
        with QPainter(scratch) as p:
            p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            p.drawImage(0, 0, alpha)
    return scratch


def _restore_on_qimage(
    dst: QImage,
    src: QImage,
    p1: QPointF,
    p2: QPointF,
    width_px: float,
    *,
    scale_xy: tuple[float, float] | None = None,
    clip_path: QPainterPath | None = None,
    clip_mask=None,
) -> None:
    """Восстановить стёртые пиксели из исходника src в dst по траектории кисти."""
    if dst.isNull() or src.isNull():
        return
    if clip_mask is not None and not clip_mask.is_empty():
        if scale_xy is not None and scale_xy[0] > 0 and scale_xy[1] > 0:
            sx, sy = scale_xy
            eff_w = max(1.0, float(width_px)) * max(sx, sy)
        else:
            eff_w = max(1.0, float(width_px))
        box = _stroke_box(p1, p2, eff_w, dst.rect()).intersected(clip_mask.bounds())
        if box.isEmpty():
            return
        # Если на верхнем слое масштаб неравномерен, рисуем эллипс/отрезок с учётом scale_xy.
        scratch = QImage(box.size(), QImage.Format_ARGB32_Premultiplied)
        scratch.setDevicePixelRatio(1.0)
        scratch.fill(Qt.transparent)
        with QPainter(scratch) as sp:
            sp.setRenderHint(QPainter.Antialiasing, True)
            sp.translate(-box.x(), -box.y())
            if scale_xy is not None and scale_xy[0] > 0 and scale_xy[1] > 0:
                sx, sy = scale_xy
                sp.scale(sx, sy)
                q1 = QPointF(p1.x() / sx, p1.y() / sy)
                q2 = QPointF(p2.x() / sx, p2.y() / sy)
            else:
                q1, q2 = p1, p2
            w = max(1.0, float(width_px))
            if q1 == q2:
                sp.setPen(Qt.NoPen)
                sp.setBrush(Qt.white)
                sp.drawEllipse(q1, w * 0.5, w * 0.5)
            else:
                sp.setPen(QPen(Qt.white, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                sp.drawLine(q1, q2)
        alpha = clip_mask.alpha_image(box)
        with QPainter(scratch) as sp:
            sp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            sp.drawImage(0, 0, alpha)
        import numpy as np

        dst_patch = dst.copy(box).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        src_patch = src.copy(box).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        h, w_b = box.height(), box.width()
        d_arr = np.frombuffer(dst_patch.bits(), np.uint8).reshape(h, dst_patch.bytesPerLine() // 4, 4)[:, :w_b]
        s_arr = np.frombuffer(src_patch.constBits(), np.uint8).reshape(h, src_patch.bytesPerLine() // 4, 4)[:, :w_b]
        k = np.frombuffer(scratch.constBits(), np.uint8).reshape(h, scratch.bytesPerLine() // 4, 4)[:, :w_b, 3:4].astype(np.uint16)
        inv_k = 255 - k
        d_arr[:] = ((d_arr.astype(np.uint16) * inv_k + s_arr.astype(np.uint16) * k + 127) // 255).astype(np.uint8)
        with QPainter(dst) as p:
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.drawImage(box.topLeft(), dst_patch)
        return
    p = QPainter(dst)
    p.setRenderHint(QPainter.Antialiasing, True)
    if clip_path is not None and not clip_path.isEmpty():
        p.setClipPath(clip_path)
    p.setCompositionMode(QPainter.CompositionMode_Source)
    brush = QBrush(src)
    if scale_xy is not None and scale_xy[0] > 0 and scale_xy[1] > 0:
        sx, sy = scale_xy
        p.scale(sx, sy)
        brush.setTransform(QTransform.fromScale(1.0 / sx, 1.0 / sy))
        p1 = QPointF(p1.x() / sx, p1.y() / sy)
        p2 = QPointF(p2.x() / sx, p2.y() / sy)
    w = max(1.0, float(width_px))
    if p1 == p2:
        p.setPen(Qt.NoPen)
        p.setBrush(brush)
        p.drawEllipse(p1, w * 0.5, w * 0.5)
    else:
        p.setPen(QPen(brush, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(p1, p2)
    p.end()



def _draw_on_qimage(
    img: QImage,
    p1: QPointF,
    p2: QPointF,
    width_px: float,
    *,
    erase: bool = False,
    color: QColor | None = None,
    scale_xy: tuple[float, float] | None = None,
    clip_path: QPainterPath | None = None,
    clip_mask=None,
) -> None:
    """Нарисовать или стереть сглаженный отрезок на QImage."""
    if clip_mask is not None and not clip_mask.is_empty():
        if scale_xy is not None and scale_xy[0] > 0 and scale_xy[1] > 0:
            sx, sy = scale_xy
            eff_w = max(1.0, float(width_px)) * max(sx, sy)
        else:
            eff_w = max(1.0, float(width_px))
        box = _stroke_box(p1, p2, eff_w, img.rect()).intersected(clip_mask.bounds())
        if box.isEmpty():
            return
        if scale_xy is not None and scale_xy[0] > 0 and scale_xy[1] > 0:
            sx, sy = scale_xy
            scratch = QImage(box.size(), QImage.Format_ARGB32_Premultiplied)
            scratch.setDevicePixelRatio(1.0)
            scratch.fill(Qt.transparent)
            with QPainter(scratch) as sp:
                sp.setRenderHint(QPainter.Antialiasing, True)
                sp.translate(-box.x(), -box.y())
                sp.scale(sx, sy)
                q1 = QPointF(p1.x() / sx, p1.y() / sy)
                q2 = QPointF(p2.x() / sx, p2.y() / sy)
                w = max(1.0, float(width_px))
                if q1 == q2:
                    sp.setPen(Qt.NoPen)
                    sp.setBrush(Qt.white)
                    sp.drawEllipse(q1, w * 0.5, w * 0.5)
                else:
                    sp.setPen(QPen(Qt.white, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                    sp.drawLine(q1, q2)
            alpha = clip_mask.alpha_image(box)
            with QPainter(scratch) as sp:
                sp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                sp.drawImage(0, 0, alpha)
        else:
            scratch = _stroke_shape_mask(box, p1, p2, width_px, clip_mask)
        if not erase:
            col = color if color is not None else QColor("#ffffff")
            with QPainter(scratch) as sp:
                sp.setCompositionMode(QPainter.CompositionMode_SourceIn)
                sp.fillRect(scratch.rect(), col)
        with QPainter(img) as p:
            p.setCompositionMode(QPainter.CompositionMode_DestinationOut if erase else QPainter.CompositionMode_SourceOver)
            p.drawImage(box.topLeft(), scratch)
        return
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    if clip_path is not None and not clip_path.isEmpty():
        p.setClipPath(clip_path)
    if scale_xy is not None and scale_xy[0] > 0 and scale_xy[1] > 0:
        sx, sy = scale_xy
        p.scale(sx, sy)
        p1 = QPointF(p1.x() / sx, p1.y() / sy)
        p2 = QPointF(p2.x() / sx, p2.y() / sy)
    if erase:
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        col = Qt.transparent
    else:
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        col = color if color is not None else QColor("#ffffff")
    w = max(1.0, float(width_px))
    if p1 == p2:
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawEllipse(p1, w * 0.5, w * 0.5)
    else:
        pen = QPen(col, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.drawLine(p1, p2)
    p.end()



def has_transparent_pixels(img: QImage) -> bool:
    """Быстрая проверка, есть ли в изображении хотя бы один полупрозрачный/прозрачный пиксель."""
    if img.isNull() or not img.hasAlphaChannel():
        return False
    # Qt extracts the alpha channel in native code. Exclude row padding.
    alpha = img.convertToFormat(QImage.Format_Alpha8)
    if alpha.isNull():
        return True
    pixels = alpha.constBits()
    width = alpha.width()
    stride = alpha.bytesPerLine()
    if width == stride:
        return pixels.tobytes().count(255) != width * alpha.height()
    return any(pixels[y:y + width].tobytes().count(255) != width
               for y in range(0, alpha.sizeInBytes(), stride))



def checkerboard_brush() -> QBrush:
    """Шахматный фон для индикации прозрачных областей после ластика."""
    tile = QPixmap(16, 16)
    p = QPainter(tile)
    p.fillRect(0, 0, 16, 16, QColor(44, 44, 50))
    c2 = QColor(58, 58, 66)
    p.fillRect(0, 0, 8, 8, c2)
    p.fillRect(8, 8, 8, 8, c2)
    p.end()
    return QBrush(tile)

