"""Общие жесты рамки для фрагмента и наложенной картинки."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QCursor, QPainter, QPen, QPixmap


def hit_test(layer, point, scale):
    local = layer.to_local(point)
    rect = layer.rect
    # Маленький объект сохраняет доступный центр для перемещения.
    radius = min(7 / scale, min(rect.width(), rect.height()) * 0.27)
    hit = layer.hit_handle(point, radius)
    if hit:
        return hit
    for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
        d = local - corner
        if math.hypot(d.x(), d.y()) * scale <= 23:
            return "rotate"
    return None


_ROTATE_CURSOR: QCursor | None = None


def rotation_cursor() -> QCursor:
    global _ROTATE_CURSOR
    if _ROTATE_CURSOR is not None:
        return _ROTATE_CURSOR
    pix = QPixmap(28, 28)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    for color, width in ((Qt.black, 4), (Qt.white, 2)):
        p.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawArc(5, 5, 18, 18, 0, 245 * 16)
        p.drawLine(23, 14, 18, 10)
        p.drawLine(23, 14, 26, 8)
    p.end()
    _ROTATE_CURSOR = QCursor(pix, 14, 14)
    return _ROTATE_CURSOR


def hover_cursor(view, hit):
    if hit == "rotate":
        view.setCursor(rotation_cursor())
    elif hit == "body":
        view.setCursor(Qt.SizeAllCursor)
    elif hit:
        view.setCursor(Qt.SizeFDiagCursor if hit in ("tl", "br") else Qt.SizeBDiagCursor)
    else:
        view.setCursor(Qt.CrossCursor if view.editor.tool != "move" else Qt.OpenHandCursor)


@dataclass
class TransformDrag:
    handle: str
    origin: QPointF
    rect: QRectF
    angle: float

    @classmethod
    def begin(cls, layer, point, handle):
        return cls(handle, QPointF(point), QRectF(layer.rect), layer.angle)

    def apply(self, layer, point, shift=False):
        if point == self.origin:
            self.restore(layer)
            return
        if self.handle == "body":
            layer.rect = self.rect.translated(point - self.origin)
        elif self.handle == "rotate":
            start = self.origin - self.rect.center()
            end = point - self.rect.center()
            delta = math.atan2(end.y(), end.x()) - math.atan2(start.y(), start.x())
            degrees = self.angle + math.degrees(delta)
            if shift:
                degrees = round(degrees / 15) * 15
            layer.angle = (degrees + 180) % 360 - 180
        else:
            layer.resize_from_corner(self.handle, self.rect, point, keep_aspect=not shift, min_size=1)

    def restore(self, layer):
        layer.rect = QRectF(self.rect)
        layer.angle = self.angle
