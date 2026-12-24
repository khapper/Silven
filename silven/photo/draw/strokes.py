"""Расширенные кисти, маркер, мягкая кисть, блюр и пикселизация (StrokeTiles)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen, QRadialGradient

DRAW_TOOLS = ("brush", "highlighter", "soft_brush", "blur", "pixelate")

DRAW_TOOL_LABELS = {
    "brush": "Brush",
    "highlighter": "Marker",
    "soft_brush": "Soft Brush",
    "blur": "Blur",
    "pixelate": "Pixelate",
}


def make_retouch_source(src: QImage, kind: str, brush_size: float) -> QImage:
    """Подготовить текстурный буфер размытия или пикселизации по размеру кисти."""
    if src.isNull():
        return QImage()
    w, h = src.width(), src.height()
    argb = (
        src if src.format() == QImage.Format_ARGB32_Premultiplied
        else src.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    )
    if kind == "pixelate":
        block = max(6, min(42, round(brush_size * 0.36)))
        sw, sh = max(1, round(w / block)), max(1, round(h / block))
        small = argb.scaled(sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        out = small.scaled(w, h, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    else:
        # Двухпроходное сглаженное понижение/повышение даёт мягкий box/gaussian блюр без рывков.
        step1 = max(4, min(26, round(brush_size * 0.25)))
        w1, h1 = max(1, round(w / step1)), max(1, round(h / step1))
        pass1 = argb.scaled(w1, h1, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).scaled(
            w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
        )
        step2 = max(2, round(step1 * 0.65))
        w2, h2 = max(1, round(w / step2)), max(1, round(h / step2))
        out = pass1.scaled(w2, h2, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).scaled(
            w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
        )
    out = out.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(1.0)
    return out



class StrokeTiles:
    """Sparse stroke in layer pixels. Apply opacity only when compositing."""

    def __init__(self, source: QImage, kind: str, width: float):
        self.size = source.size()
        self.kind = kind
        self.width = width
        self.source = source
        self.side = 256
        if kind == "pixelate":
            block = max(6, min(42, round(width * 0.36)))
            self.side = block * max(1, round(256 / block))
        self.tiles = {}
        self.effects = {}
        self.composed = {}
        self.before_shift = None
        self.carry = 0.0

    def straight(self):
        if self.before_shift is None:
            self.before_shift = {key: QImage(tile) for key, tile in self.tiles.items()}
        else:
            self.tiles = {key: QImage(tile) for key, tile in self.before_shift.items()}
            self.composed.clear()
        self.carry = 0.0

    def _effect(self, rect):
        # Blur needs neighbouring pixels on both sides of each tile boundary.
        padding = 0
        if self.kind == "blur":
            step = max(4, min(26, round(self.width * 0.25)))
            padding = 4 * step
        area = rect.adjusted(-padding, -padding, padding, padding).intersected(self.source.rect())
        patch = self.source.copy(area)
        effect = make_retouch_source(patch, self.kind, self.width)
        return effect.copy(rect.translated(-area.topLeft())) if padding else effect

    def segment(self, start, end, width, color, scale):
        sx, sy = scale
        rx, ry = width * sx + 2, width * sy + 2
        bounds = QRectF(start, end).normalized().adjusted(-rx, -ry, rx, ry).toAlignedRect()
        bounds = bounds.intersected(self.source.rect())
        if bounds.isEmpty():
            return
        carry = self.carry
        side = self.side
        for y in range(bounds.top() // side * side, bounds.bottom() + 1, side):
            for x in range(bounds.left() // side * side, bounds.right() + 1, side):
                key = (x, y)
                rect = QRect(x, y, side, side).intersected(self.source.rect())
                # A long Shift diagonal must not allocate its whole bounding box.
                if abs(end.x() - start.x()) > side or abs(end.y() - start.y()) > side:
                    dx, dy = end.x() - start.x(), end.y() - start.y()
                    cross = abs((rect.center().x() - start.x()) * dy - (rect.center().y() - start.y()) * dx)
                    if cross > (side / 2 + rx + 1) * abs(dy) + (side / 2 + ry + 1) * abs(dx):
                        continue
                if key not in self.tiles:
                    tile = QImage(rect.size(), QImage.Format_ARGB32_Premultiplied)
                    tile.fill(Qt.transparent)
                    self.tiles[key] = tile
                if self.kind in ("pixelate", "blur") and key not in self.effects:
                    self.effects[key] = self._effect(rect)
                origin = QPointF(x, y)
                carry = draw_styled_stroke(
                    self.tiles[key], start - origin, end - origin, width,
                    kind=self.kind, color=color, scale_xy=scale, soft_carry=self.carry,
                    retouch_brush=QBrush(self.effects[key]) if self.kind == "pixelate" else None,
                )
                self.composed.pop(key, None)
        self.carry = carry

    def paint(self, painter, target):
        painter.save()
        painter.translate(target.topLeft())
        painter.scale(target.width() / self.size.width(), target.height() / self.size.height())
        for key, tile in self.tiles.items():
            if self.kind == "blur":
                if key not in self.composed:
                    image = QImage(tile)
                    with QPainter(image) as mask:
                        mask.setCompositionMode(QPainter.CompositionMode_SourceIn)
                        mask.drawImage(0, 0, self.effects[key])
                    self.composed[key] = image
                tile = self.composed[key]
            painter.drawImage(key[0], key[1], tile)
        painter.restore()



def draw_styled_stroke(
    buf: QImage,
    p1: QPointF,
    p2: QPointF,
    width_px: float,
    *,
    kind: str = "brush",
    color: QColor | None = None,
    retouch_brush: QBrush | None = None,
    scale_xy: tuple[float, float] | None = None,
    soft_carry: float = 0.0,
) -> float:
    """Нарисовать мазок заданного вида в буфер мазка и вернуть остаток шага для мягкой кисти."""
    p = QPainter(buf)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setCompositionMode(QPainter.CompositionMode_SourceOver)
    if scale_xy is not None and scale_xy[0] > 0 and scale_xy[1] > 0:
        sx, sy = scale_xy
        p.scale(sx, sy)
        p1 = QPointF(p1.x() / sx, p1.y() / sy)
        p2 = QPointF(p2.x() / sx, p2.y() / sy)

    w = max(1.0, float(width_px))
    col = QColor(color) if color is not None else QColor("#ffffff")
    col.setAlpha(255)

    if kind == "blur":
        kind = "soft_brush"
        col = QColor("#ffffff")
    elif kind == "pixelate" and retouch_brush is not None:
        pen = QPen(retouch_brush, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        if p1 == p2:
            p.setPen(Qt.NoPen)
            p.setBrush(retouch_brush)
            p.drawEllipse(p1, w * 0.5, w * 0.5)
        else:
            p.setPen(pen)
            p.drawLine(p1, p2)
        p.end()
        return 0.0

    if kind == "highlighter":
        # Плоское/квадратное перо маркера, хорошо читаемое на строках текста
        if p1 == p2:
            p.fillRect(QRectF(p1.x() - w * 0.25, p1.y() - w * 0.5, w * 0.5, w), col)
        else:
            p.setPen(QPen(col, w, Qt.SolidLine, Qt.SquareCap, Qt.BevelJoin))
            p.drawLine(p1, p2)
        p.end()
        return 0.0

    if kind == "soft_brush":
        radius = w * 0.5
        spacing = max(1.2, radius * 0.28)
        dx, dy = p2.x() - p1.x(), p2.y() - p1.y()
        dist = math.hypot(dx, dy)

        def stamp_dab(pt: QPointF, center_alpha: int) -> None:
            grad = QRadialGradient(pt, radius)
            c0 = QColor(col.red(), col.green(), col.blue(), center_alpha)
            c1 = QColor(col.red(), col.green(), col.blue(), round(center_alpha * 0.42))
            c2 = QColor(col.red(), col.green(), col.blue(), 0)
            grad.setColorAt(0.0, c0)
            grad.setColorAt(0.55, c1)
            grad.setColorAt(1.0, c2)
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(grad))
            p.drawEllipse(pt, radius, radius)

        if dist < 1e-4:
            # Одиночный клик должен давать полную плотность в центре с мягким краем.
            stamp_dab(p1, 225)
            p.end()
            return 0.0

        travel = spacing - max(0.0, soft_carry)
        if travel <= 0:
            travel = spacing
        ux, uy = dx / dist, dy / dist
        # Skip distant dabs of a long Shift line without resetting its spacing.
        count = max(0, math.floor((dist + 1e-6 - travel) / spacing) + 1)
        sx, sy = scale_xy or (1.0, 1.0)
        half_w, half_h = buf.width() / (2 * sx), buf.height() / (2 * sy)
        mid = (half_w - p1.x()) * ux + (half_h - p1.y()) * uy
        extent = abs(ux) * half_w + abs(uy) * half_h + radius + 2
        first = max(0, math.floor((mid - extent - travel) / spacing))
        last = min(count, math.ceil((mid + extent - travel) / spacing) + 1)
        for i in range(first, last):
            pos = travel + i * spacing
            stamp_dab(QPointF(p1.x() + ux * pos, p1.y() + uy * pos), 92)
        carry = dist - (travel + (count - 1) * spacing)
        return max(0.0, carry)

    # Обычная круглая кисть
    if p1 == p2:
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawEllipse(p1, w * 0.5, w * 0.5)
    else:
        p.setPen(QPen(col, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(p1, p2)
    p.end()
    return 0.0

