"""Базовые операции рисования/стирания/восстановления пикселей на QImage и проверка альфа-канала."""
from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QTransform


def _restore_on_qimage(
    dst: QImage,
    src: QImage,
    p1: QPointF,
    p2: QPointF,
    width_px: float,
    *,
    scale_xy: tuple[float, float] | None = None,
    clip_path: QPainterPath | None = None,
) -> None:
    """Восстановить стёртые пиксели из исходника src в dst по траектории кисти."""
    if dst.isNull() or src.isNull():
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
) -> None:
    """Нарисовать или стереть сглаженный отрезок на QImage."""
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

