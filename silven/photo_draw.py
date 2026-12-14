"""Расширенное рисование (маркер, мягкая кисть, блюр/пикселизация), фигуры с подгонкой и текст."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QRadialGradient,
    QTextLayout,
    QTextOption,
    QTransform,
)
from PySide6.QtWidgets import QTextEdit

from . import theme

DRAW_TOOLS = ("brush", "highlighter", "soft_brush", "blur", "pixelate")
SHAPE_TOOLS = ("shape_arrow", "shape_line", "shape_rect", "shape_ellipse")
SHAPE_MODES = ("outline", "fill", "both")
TEXT_BG_MODES = ("none", "dark", "light", "tint")
CURATED_FONTS = (
    "Segoe UI",
    "Arial",
    "Impact",
    "Consolas",
    "Georgia",
    "Times New Roman",
    "Comic Sans MS",
)

DRAW_TOOL_LABELS = {
    "brush": "Brush",
    "highlighter": "Marker",
    "soft_brush": "Soft Brush",
    "blur": "Blur",
    "pixelate": "Pixelate",
}

SHAPE_TOOL_LABELS = {
    "shape_arrow": "Arrow",
    "shape_line": "Line",
    "shape_rect": "Rectangle",
    "shape_ellipse": "Ellipse",
}

TEXT_BG_LABELS = {
    "none": "No background",
    "dark": "Dark pill",
    "light": "Light pill",
    "tint": "Color tint",
}

SHAPE_MODE_LABELS = {
    "outline": "Outline",
    "fill": "Fill",
    "both": "Fill + Line",
}


@dataclass
class TextStyle:
    """Параметры оформления текстовой подписи."""

    font_family: str = "Segoe UI"
    font_size: int = 36
    bold: bool = False
    italic: bool = False
    align: str = "left"       # left | center | right
    bg_mode: str = "none"     # none | dark | light | tint
    outline: bool = False

    underline: bool = False
    shadow: bool = False
    outline_percent: int = 14
    background_opacity: int = 85
    spacing: int = 122

    def remember(self):
        from dataclasses import asdict
        from PySide6.QtCore import QSettings
        QSettings().setValue("photo/textStyle", asdict(self))

    @classmethod
    def preferred(cls, size):
        from PySide6.QtCore import QSettings
        saved = QSettings().value("photo/textStyle")
        style = cls(font_size=size)
        if isinstance(saved, dict):
            for key, default in vars(style).items():
                value = saved.get(key)
                if type(value) is type(default):
                    setattr(style, key, value)
        if style.bg_mode not in TEXT_BG_MODES:
            style.bg_mode = "none"
        style.font_size = max(6, min(999, style.font_size))
        return style

    def copy(self) -> TextStyle:
        return replace(self)

    def make_font(self, pixel_size: float | None = None) -> QFont:
        f = QFont(self.font_family)
        f.setPixelSize(max(6, round(self.font_size if pixel_size is None else pixel_size)))
        f.setBold(self.bold)
        f.setItalic(self.italic)
        f.setUnderline(self.underline)
        return f

    def qt_alignment(self) -> Qt.AlignmentFlag:
        if self.align == "center":
            return Qt.AlignHCenter
        if self.align == "right":
            return Qt.AlignRight
        return Qt.AlignLeft


@dataclass
class LiveShape:
    """Векторная фигура в координатах базового холста до фиксации на слой."""

    kind: str                 # arrow | line | rect | ellipse
    p1: QPointF
    p2: QPointF
    mode: str = "outline"     # outline | fill | both
    stroke_width: float = 4.0
    color: QColor = field(default_factory=lambda: QColor("#ff453a"))
    opacity: float = 1.0
    angle: float = 0.0

    def copy(self) -> LiveShape:
        return LiveShape(
            kind=self.kind,
            p1=QPointF(self.p1),
            p2=QPointF(self.p2),
            mode=self.mode,
            stroke_width=self.stroke_width,
            color=QColor(self.color),
            opacity=self.opacity,
            angle=self.angle,
        )

    def rect(self) -> QRectF:
        return QRectF(self.p1, self.p2).normalized()


def _rotate_pt(pt: QPointF, center: QPointF, degrees: float) -> QPointF:
    if abs(degrees) < 1e-6:
        return QPointF(pt)
    rad = math.radians(degrees)
    c, s = math.cos(rad), math.sin(rad)
    dx, dy = pt.x() - center.x(), pt.y() - center.y()
    return QPointF(center.x() + dx * c - dy * s, center.y() + dx * s + dy * c)


def make_draw_icon(kind: str, color: str = theme.TEXT) -> QIcon:
    """Чёткие векторные 16×16 иконки для видов рисования, фигур и текста."""
    pm = QPixmap(32, 32)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    col = QColor(color)
    pen = QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if kind == "highlighter":
        # Скошенный маркер со штрихом подсветки
        p.drawLine(QPointF(2.5, 13.5), QPointF(9.5, 13.5))
        body = QPainterPath()
        body.moveTo(4.2, 11.4)
        body.lineTo(11.4, 4.2)
        body.lineTo(13.6, 6.4)
        body.lineTo(6.4, 13.6)
        body.closeSubpath()
        p.drawPath(body)
        p.setBrush(col)
        p.drawPolygon([QPointF(3.2, 12.6), QPointF(4.2, 11.4), QPointF(6.4, 13.6), QPointF(2.6, 13.6)])
    elif kind == "soft_brush":
        # Мягкое размытое пятно с ореолом
        grad = QRadialGradient(QPointF(8.0, 8.0), 6.2)
        c_mid = QColor(col)
        c_mid.setAlpha(180)
        c_edge = QColor(col)
        c_edge.setAlpha(0)
        grad.setColorAt(0.0, col)
        grad.setColorAt(0.55, c_mid)
        grad.setColorAt(1.0, c_edge)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(8.0, 8.0), 6.2, 6.2)
    elif kind == "blur":
        # Концентрическая капля / фокусировка размытия
        p.drawEllipse(QPointF(8.0, 8.0), 5.6, 5.6)
        p.setPen(QPen(col, 1.1, Qt.DashLine))
        p.drawEllipse(QPointF(8.0, 8.0), 3.1, 3.1)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawEllipse(QPointF(8.0, 8.0), 1.3, 1.3)
    elif kind == "pixelate":
        # Сетка 3×3 для мозаики / пикселизации
        for r in range(3):
            for c in range(3):
                if (r + c) % 2 == 0:
                    p.fillRect(QRectF(2.5 + c * 3.8, 2.5 + r * 3.8, 3.4, 3.4), col)
                else:
                    c_soft = QColor(col)
                    c_soft.setAlpha(95)
                    p.fillRect(QRectF(2.5 + c * 3.8, 2.5 + r * 3.8, 3.4, 3.4), c_soft)
    elif kind in ("arrow", "shape_arrow"):
        p.drawLine(QPointF(3.0, 13.0), QPointF(13.0, 3.0))
        p.drawLine(QPointF(7.2, 3.0), QPointF(13.0, 3.0))
        p.drawLine(QPointF(13.0, 3.0), QPointF(13.0, 8.8))
    elif kind in ("line", "shape_line"):
        p.drawLine(QPointF(2.6, 13.2), QPointF(13.4, 2.8))
    elif kind in ("rect", "shape_rect"):
        p.drawRoundedRect(QRectF(2.5, 3.2, 11.0, 9.6), 1.5, 1.5)
    elif kind in ("ellipse", "shape_ellipse"):
        p.drawEllipse(QRectF(2.5, 3.2, 11.0, 9.6))
    elif kind == "text":
        f = QFont("Segoe UI", 10)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, 16, 16), Qt.AlignCenter, "T")
    elif kind.startswith("align_"):
        mode = kind[6:]
        for y, w in ((4.0, 11.0), (8.0, 7.5), (12.0, 9.5)):
            if mode == "center":
                x = 8.0 - w * 0.5
            elif mode == "right":
                x = 13.5 - w
            else:
                x = 2.5
            p.drawLine(QPointF(x, y), QPointF(x + w, y))

    p.end()
    return QIcon(pm)


# --------------------------------------------------------------------------
# Расширенные кисти и блюр / пикселизация
# --------------------------------------------------------------------------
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


# --------------------------------------------------------------------------
# Фигуры (стрелка, линия, прямоугольник, эллипс) и рамка подгонки
# --------------------------------------------------------------------------
def _shape_kind(kind: str) -> str:
    return kind[6:] if kind.startswith("shape_") else kind


def constrain_shape_point(kind: str, p1: QPointF, p2: QPointF, shift: bool) -> QPointF:
    """Ограничение по Shift: 15° для линий/стрелок, 1:1 для прямоугольника и эллипса."""
    if not shift:
        return QPointF(p2)
    dx, dy = p2.x() - p1.x(), p2.y() - p1.y()
    if _shape_kind(kind) in ("line", "arrow"):
        dist = math.hypot(dx, dy)
        if dist < 1e-6:
            return QPointF(p2)
        step = math.radians(15.0)
        ang = round(math.atan2(dy, dx) / step) * step
        return QPointF(p1.x() + math.cos(ang) * dist, p1.y() + math.sin(ang) * dist)
    side = max(abs(dx), abs(dy))
    sx = -1.0 if dx < 0 else 1.0
    sy = -1.0 if dy < 0 else 1.0
    return QPointF(p1.x() + sx * side, p1.y() + sy * side)


def build_arrow_path(
    a: QPointF,
    b: QPointF,
    weight: float,
    *,
    concavity: float = 22.0,
) -> QPainterPath:
    """Единый контур стрелки (древко + наконечник с выемкой) без двойного наложения альфы."""
    dx, dy = b.x() - a.x(), b.y() - a.y()
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return QPainterPath()
    w = max(1.0, float(weight))
    hw = w * 0.5
    head_w = max(14.0, w * 3.4)
    head_l = max(16.0, w * 3.8)
    size = min(head_l, dist * 0.85)
    half = head_w * 0.5
    notch = max(-50.0, min(50.0, concavity)) / 100.0
    inner = min(dist, size * (1.0 - notch * (1.0 - min(1.0, hw / max(half, 1e-6)))))

    ux, uy = dx / dist, dy / dist
    vx, vy = -uy, ux

    neck = QPointF(b.x() - ux * inner, b.y() - uy * inner)
    base = QPointF(b.x() - ux * size, b.y() - uy * size)

    def side(pt: QPointF, offset: float) -> QPointF:
        return QPointF(pt.x() + vx * offset, pt.y() + vy * offset)

    poly = [
        side(a, hw),
        side(neck, hw),
        side(base, half),
        QPointF(b),
        side(base, -half),
        side(neck, -hw),
        side(a, -hw),
    ]
    path = QPainterPath()
    path.setFillRule(Qt.WindingFill)
    path.moveTo(poly[0])
    for pt in poly[1:]:
        path.lineTo(pt)
    path.closeSubpath()
    return path


def paint_live_shape(p: QPainter, shape: LiveShape) -> None:
    """Отрисовать фигуру (превью или финальный рендер в координатах изображения)."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setOpacity(max(0.05, min(1.0, float(shape.opacity))))
    col = QColor(shape.color.red(), shape.color.green(), shape.color.blue(), 255)
    w = max(1.0, float(shape.stroke_width))

    skind = _shape_kind(shape.kind)
    if skind == "line":
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(col, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(shape.p1, shape.p2)
    elif skind == "arrow":
        arrow = build_arrow_path(shape.p1, shape.p2, w)
        if not arrow.isEmpty():
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawPath(arrow)
        else:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(col, w, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(shape.p1, shape.p2)
    else:
        rect = shape.rect()
        if abs(shape.angle) > 1e-4:
            c = rect.center()
            p.translate(c)
            p.rotate(shape.angle)
            rect = rect.translated(-c)
        if shape.mode == "fill":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
        elif shape.mode == "both":
            p.setPen(QPen(col, w, Qt.SolidLine, Qt.RoundCap, Qt.MiterJoin))
            soft_fill = QColor(col.red(), col.green(), col.blue(), 72)
            p.setBrush(soft_fill)
        else:
            p.setPen(QPen(col, w, Qt.SolidLine, Qt.RoundCap, Qt.MiterJoin))
            p.setBrush(Qt.NoBrush)
        if skind == "ellipse":
            p.drawEllipse(rect)
        else:
            p.drawRect(rect)
    p.restore()


def _dist_to_segment(pt: QPointF, a: QPointF, b: QPointF) -> float:
    dx, dy = b.x() - a.x(), b.y() - a.y()
    len2 = dx * dx + dy * dy
    if len2 < 1e-6:
        return math.hypot(pt.x() - a.x(), pt.y() - a.y())
    t = max(0.0, min(1.0, ((pt.x() - a.x()) * dx + (pt.y() - a.y()) * dy) / len2))
    px, py = a.x() + t * dx, a.y() + t * dy
    return math.hypot(pt.x() - px, pt.y() - py)


class ShapeTransformSession:
    """Хит-тестинг и перетаскивание маркеров для подгонки фигуры после отпускания мыши."""

    def __init__(self, shape: LiveShape):
        self.shape = shape
        self.active_handle: str | None = None
        self._start_shape: LiveShape | None = None
        self._start_pt: QPointF | None = None
        self._start_angle: float = 0.0

    def hit_test(self, img_pt: QPointF, scale: float) -> str | None:
        s = self.shape
        r_hit = 11.0 / max(scale, 0.05)
        if _shape_kind(s.kind) in ("line", "arrow"):
            if math.hypot(img_pt.x() - s.p1.x(), img_pt.y() - s.p1.y()) <= r_hit:
                return "p1"
            if math.hypot(img_pt.x() - s.p2.x(), img_pt.y() - s.p2.y()) <= r_hit:
                return "p2"
            margin = max(r_hit, s.stroke_width * 0.65 + 4.0 / max(scale, 0.05))
            if _dist_to_segment(img_pt, s.p1, s.p2) <= margin:
                return "body"
            return None

        rect = s.rect()
        local = _rotate_pt(img_pt, rect.center(), -s.angle)
        handles = {
            "tl": rect.topLeft(),
            "t": QPointF(rect.center().x(), rect.top()),
            "tr": rect.topRight(),
            "r": QPointF(rect.right(), rect.center().y()),
            "br": rect.bottomRight(),
            "b": QPointF(rect.center().x(), rect.bottom()),
            "bl": rect.bottomLeft(),
            "l": QPointF(rect.left(), rect.center().y()),
        }
        for name, hpt in handles.items():
            if math.hypot(local.x() - hpt.x(), local.y() - hpt.y()) <= r_hit:
                return name
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
            dist = math.hypot(local.x() - corner.x(), local.y() - corner.y())
            if r_hit < dist <= r_hit * 2.1 and not rect.contains(local):
                return "rotate"
        pad = max(6.0 / max(scale, 0.05), s.stroke_width * 0.5)
        if rect.adjusted(-pad, -pad, pad, pad).contains(local):
            return "body"
        return None

    def begin_drag(self, handle: str, img_pt: QPointF) -> None:
        self.active_handle = handle
        self._start_shape = self.shape.copy()
        self._start_pt = QPointF(img_pt)
        if handle == "rotate":
            c = self._start_shape.rect().center()
            self._start_angle = math.degrees(math.atan2(img_pt.y() - c.y(), img_pt.x() - c.x()))

    def update_drag(self, img_pt: QPointF, *, shift: bool = False) -> None:
        if self.active_handle is None or self._start_shape is None or self._start_pt is None:
            return
        st = self._start_shape
        h = self.active_handle
        if h == "body":
            delta = img_pt - self._start_pt
            self.shape.p1 = st.p1 + delta
            self.shape.p2 = st.p2 + delta
            return
        if _shape_kind(st.kind) in ("line", "arrow"):
            if h == "p1":
                self.shape.p1 = constrain_shape_point(st.kind, st.p2, img_pt, shift)
            elif h == "p2":
                self.shape.p2 = constrain_shape_point(st.kind, st.p1, img_pt, shift)
            return

        rect = st.rect()
        center = rect.center()
        if h == "rotate":
            cur = math.degrees(math.atan2(img_pt.y() - center.y(), img_pt.x() - center.x()))
            angle = st.angle + (cur - self._start_angle)
            if shift:
                angle = round(angle / 15.0) * 15.0
            self.shape.angle = ((angle + 180.0) % 360.0) - 180.0
            return

        local = _rotate_pt(img_pt, center, -st.angle)
        l, t, r, b = rect.left(), rect.top(), rect.right(), rect.bottom()
        if "l" in h:
            l = local.x()
        if "r" in h:
            r = local.x()
        if "t" in h:
            t = local.y()
        if "b" in h:
            b = local.y()
        if shift and h in ("tl", "tr", "bl", "br"):
            ax = rect.right() if "l" in h else rect.left()
            ay = rect.bottom() if "t" in h else rect.top()
            dx, dy = local.x() - ax, local.y() - ay
            side = max(abs(dx), abs(dy))
            nx = ax + (-side if dx < 0 else side)
            ny = ay + (-side if dy < 0 else side)
            l, r = min(ax, nx), max(ax, nx)
            t, b = min(ay, ny), max(ay, ny)
        if l > r:
            l, r = r, l
        if t > b:
            t, b = b, t
        new_local = QRectF(l, t, max(2.0, r - l), max(2.0, b - t))
        # Компенсируем сдвиг центра при повороте, чтобы противоположный угол оставался на месте.
        new_center_world = _rotate_pt(new_local.center(), center, st.angle)
        self.shape.p1 = QPointF(new_center_world.x() - new_local.width() * 0.5,
                                new_center_world.y() - new_local.height() * 0.5)
        self.shape.p2 = QPointF(new_center_world.x() + new_local.width() * 0.5,
                                new_center_world.y() + new_local.height() * 0.5)

    def end_drag(self) -> None:
        self.active_handle = None
        self._start_shape = None
        self._start_pt = None

    def paint_overlay(self, p: QPainter, to_screen) -> None:
        """Нарисовать рамку и маркеры текущей фигуры поверх холста."""
        s = self.shape
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        if _shape_kind(s.kind) in ("line", "arrow"):
            sp1, sp2 = to_screen(s.p1), to_screen(s.p2)
            p.setPen(QPen(QColor(theme.ACCENT), 1.3, Qt.DashLine))
            p.drawLine(sp1, sp2)
            p.setPen(QPen(QColor("#ffffff"), 1.2))
            p.setBrush(QColor(theme.ACCENT))
            for pt in (sp1, sp2):
                p.drawEllipse(pt, 5.0, 5.0)
            p.restore()
            return

        rect = s.rect()
        sc = to_screen(rect.center())
        tl = to_screen(rect.topLeft())
        br = to_screen(rect.bottomRight())
        local_rect = QRectF(tl.x() - sc.x(), tl.y() - sc.y(), br.x() - tl.x(), br.y() - tl.y())
        p.translate(sc)
        if abs(s.angle) > 1e-4:
            p.rotate(s.angle)
        p.setPen(QPen(QColor(theme.ACCENT), 1.4, Qt.DashLine))
        p.setBrush(Qt.NoBrush)
        p.drawRect(local_rect)
        p.setPen(QPen(QColor("#ffffff"), 1.0))
        p.setBrush(QColor(theme.ACCENT))
        for hpt in (
            local_rect.topLeft(),
            QPointF(local_rect.center().x(), local_rect.top()),
            local_rect.topRight(),
            QPointF(local_rect.right(), local_rect.center().y()),
            local_rect.bottomRight(),
            QPointF(local_rect.center().x(), local_rect.bottom()),
            local_rect.bottomLeft(),
            QPointF(local_rect.left(), local_rect.center().y()),
        ):
            p.drawRect(QRectF(hpt.x() - 4.0, hpt.y() - 4.0, 8.0, 8.0))
        p.restore()


# --------------------------------------------------------------------------
# Инструмент текста: плашка, контур, встраиваемый редактор поверх холста
# --------------------------------------------------------------------------
@dataclass
class TextBox:
    """Модель редактируемого текстового блока в координатах базового холста."""

    rect: QRectF
    style: TextStyle
    color: QColor = field(default_factory=lambda: QColor("#ffffff"))
    opacity: float = 1.0
    text: str = ""
    auto_width: bool = False

    angle: float = 0.0

    def copy(self) -> TextBox:
        return replace(self, rect=QRectF(self.rect), style=self.style.copy(), color=QColor(self.color))

    def transform(self) -> QTransform:
        c = self.rect.center()
        return QTransform().translate(c.x(), c.y()).rotate(self.angle).translate(-c.x(), -c.y())

    def padding(self) -> tuple[float, float]:
        if self.style.bg_mode == "none":
            return (0.0, 0.0)
        fs = max(8.0, float(self.style.font_size))
        return (max(8.0, fs * 0.42), max(4.0, fs * 0.24))


def _layout_lines(text, font, max_width):
    """Yield the wrapped text, its QTextCursor offset and the shaping data."""
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
    offset = 0
    for paragraph in text.split("\n"):
        layout = QTextLayout(paragraph, font)
        layout.setTextOption(option)
        encoded = paragraph.encode("utf-16-le")
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max(1.0, max_width))
        layout.endLayout()
        for index in range(layout.lineCount()):
            line = layout.lineAt(index)
            start = line.textStart()
            fragment = encoded[2 * start:2 * (start + line.textLength())].decode("utf-16-le")
            yield fragment, offset, line, layout
        offset += len(encoded) // 2 + 1


def _wrap_lines_for_width(text: str, font: QFont, max_w: float) -> list[str]:
    return [entry[0] for entry in _layout_lines(text, font, max_w)]


def _text_rows(box):
    font = box.style.make_font()
    fm = QFontMetricsF(font)
    px, py = box.padding()
    inner = box.rect.adjusted(px, py, -px, -py)
    height = max(fm.lineSpacing(), box.style.font_size * box.style.spacing / 100)
    shift = {"center": 0.5, "right": 1.0}.get(box.style.align, 0.0)
    for index, (text, offset, line, layout) in enumerate(_layout_lines(box.text, font, max(24, inner.width()))):
        x = inner.left() + max(0.0, inner.width() - fm.horizontalAdvance(text)) * shift
        y = inner.top() + index * height
        # The layout owns the QTextLine and must stay alive while a row is used.
        yield text, QPointF(x, y), height, offset, line, layout


def text_position(box, point):
    local = box.transform().inverted()[0].map(point)
    position = 0
    for _, origin, height, offset, line, layout in _text_rows(box):
        position = offset + line.xToCursor(local.x() - origin.x())
        if local.y() < origin.y() + height:
            break
    return position


def measure_text_box_size(
    text: str,
    style: TextStyle,
    min_width: float = 120.0,
    *,
    auto_width: bool = False,
    max_width: float = 0.0,
) -> QSize:
    """Рассчитать фактический размер блока (с отступами плашки) по ширине."""
    font = style.make_font()
    fm = QFontMetricsF(font)
    pad_x, pad_y = (0.0, 0.0) if style.bg_mode == "none" else (
        max(8.0, style.font_size * 0.42), max(4.0, style.font_size * 0.24),
    )
    target_w = min_width
    if auto_width:
        raw_w = max((fm.horizontalAdvance(line) for line in (text or " ").split("\n")), default=24.0)
        unwrapped_total = max(min_width, raw_w + pad_x * 2 + 8.0)
        target_w = min(max_width, unwrapped_total) if max_width > 0.0 else unwrapped_total
    inner_w = max(24.0, target_w - pad_x * 2)
    lines = _wrap_lines_for_width(text or " ", font, inner_w)
    line_h = max(fm.lineSpacing(), style.font_size * style.spacing / 100)
    total_w = target_w
    total_h = max(line_h, len(lines) * line_h) + pad_y * 2
    return QSize(math.ceil(total_w), math.ceil(total_h))


def paint_text_box(
    p: QPainter,
    box: TextBox,
    *,
    draw_text: bool = True,
    draw_bg: bool = True,
    draw_outline: bool = True,
    cursor=None,
) -> None:
    """Отрисовать фон-плашку, обводку текста и/или сам текст в координатах изображения."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    alpha_mul = max(0.05, min(1.0, float(box.opacity)))
    pad_x, pad_y = box.padding()
    rect = QRectF(box.rect)
    p.setTransform(box.transform(), True)
    bg_alpha = round(255 * alpha_mul * box.style.background_opacity / 100)

    if draw_bg and box.style.bg_mode != "none":
        radius = max(6.0, box.style.font_size * 0.28)
        bg_mode = box.style.bg_mode
        if bg_mode == "dark":
            bg_col = QColor(18, 18, 22, bg_alpha)
            border_pen = Qt.NoPen
        elif bg_mode == "light":
            bg_col = QColor(250, 250, 252, bg_alpha)
            border_pen = Qt.NoPen
        else:
            c = box.color
            bg_col = QColor(c.red(), c.green(), c.blue(), bg_alpha)
            border_col = QColor(c.red(), c.green(), c.blue(), bg_alpha)
            border_pen = QPen(border_col, max(1.5, box.style.font_size * 0.06))
        p.setPen(border_pen)
        p.setBrush(bg_col)
        p.drawRoundedRect(rect, radius, radius)

    if box.text or cursor is not None:
        font = box.style.make_font()
        fm = QFontMetricsF(font)
        p.setFont(font)
        rows = list(_text_rows(box))
        text_col = QColor(box.color.red(), box.color.green(), box.color.blue(), round(255 * alpha_mul))
        stroke_col = (
            QColor(14, 14, 18, round(235 * alpha_mul))
            if box.color.lightnessF() >= 0.45
            else QColor(255, 255, 255, round(235 * alpha_mul))
        )
        stroke_w = max(1.0, box.style.font_size * box.style.outline_percent / 100)

        outline_path = QPainterPath() if (draw_outline and box.style.outline) else None

        def _draw_lines(collect_path: QPainterPath | None, render: bool) -> None:
            if render:
                p.setPen(text_col)
            for text, origin, _, _, _, _ in rows:
                if text:
                    point = origin + QPointF(0, fm.ascent())
                    if collect_path is not None:
                        collect_path.addText(point, font, text)
                    if render:
                        p.drawText(point, text)

        if cursor is not None:
            caret = None
            for _, origin, height, offset, line, _layout in rows:
                start = line.textStart()
                end = start + line.textLength()
                if cursor.hasSelection():
                    lo = max(start, cursor.selectionStart() - offset)
                    hi = min(end, cursor.selectionEnd() - offset)
                    if hi > lo:
                        left = line.cursorToX(lo)[0]
                        right = line.cursorToX(hi)[0]
                        selection = QRectF(origin.x() + left, origin.y(), right - left, height)
                        p.fillRect(selection.normalized(), QColor(90, 110, 250, 140))
                elif start <= cursor.position() - offset <= end:
                    x = line.cursorToX(cursor.position() - offset)[0]
                    caret = origin + QPointF(x, 0)
            if caret is not None:
                p.setPen(QPen(text_col, 0))
                p.drawLine(caret, caret + QPointF(0, fm.height()))

        if box.style.shadow and draw_text:
            p.save()
            shift = max(1.0, box.style.font_size * 0.055)
            p.translate(shift, shift)
            original = text_col
            text_col = QColor(0, 0, 0, round(165 * alpha_mul))
            _draw_lines(None, True)
            text_col = original
            p.restore()
        if outline_path is not None:
            _draw_lines(outline_path, False)
            if not outline_path.isEmpty():
                p.setPen(QPen(stroke_col, stroke_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.setBrush(Qt.NoBrush)
                p.drawPath(outline_path)
            if draw_text:
                _draw_lines(None, True)
        elif draw_text:
            _draw_lines(None, True)
    p.restore()


class CanvasTextEdit(QTextEdit):
    """Инлайн-редактор текста поверх холста (Enter — перенос, Ctrl+Enter — применить, Esc — отмена)."""

    committed = Signal()
    cancelled = Signal()
    content_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._visual_key: tuple | None = None
        self.setFrameShape(QTextEdit.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAcceptRichText(False)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(0.0)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.viewport().setAutoFillBackground(False)
        self.setStyleSheet("QTextEdit { background: transparent; border: none; }")
        self.textChanged.connect(self.content_changed)
        if parent is not None:
            self.cursorPositionChanged.connect(parent.update)
            self.selectionChanged.connect(parent.update)

    def paintEvent(self, event):
        # The canvas draws glyphs, selection and caret in the export coordinate system.
        pass

    def apply_visuals(self, box: TextBox, scale: float) -> None:
        s = max(0.05, float(scale))
        px = max(6, round(box.style.font_size * s))
        alpha = round(255 * max(0.05, min(1.0, float(box.opacity))))
        col = box.color
        key = (
            px,
            box.style.font_family,
            box.style.bold,
            box.style.italic,
            box.style.align,
            col.red(),
            col.green(),
            col.blue(),
            alpha,
        )
        if key == self._visual_key:
            return
        self._visual_key = key
        was_blocked = self.blockSignals(True)
        try:
            font = box.style.make_font(px)
            self.setFont(font)
            doc = self.document()
            doc.setDefaultFont(font)
            opt = doc.defaultTextOption()
            opt.setAlignment(box.style.qt_alignment())
            doc.setDefaultTextOption(opt)
            text_col = QColor(col.red(), col.green(), col.blue(), alpha)
            pal = self.palette()
            pal.setColor(QPalette.Text, text_col)
            pal.setColor(QPalette.Highlight, QColor(theme.ACCENT))
            pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
            self.setPalette(pal)
            self.viewport().setPalette(pal)
        finally:
            self.blockSignals(was_blocked)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            e.accept()
            self.cancelled.emit()
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and (e.modifiers() & Qt.ControlModifier):
            e.accept()
            self.committed.emit()
            return
        super().keyPressEvent(e)
