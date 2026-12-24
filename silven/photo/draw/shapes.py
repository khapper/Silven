"""Векторные фигуры (LiveShape), стрелка и интерактивная трансформация (ShapeTransformSession)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

from ... import theme

SHAPE_TOOLS = ("shape_arrow", "shape_line", "shape_rect", "shape_ellipse")
SHAPE_MODES = ("outline", "fill", "both")

SHAPE_TOOL_LABELS = {
    "shape_arrow": "Arrow",
    "shape_line": "Line",
    "shape_rect": "Rectangle",
    "shape_ellipse": "Ellipse",
}

SHAPE_MODE_LABELS = {
    "outline": "Outline",
    "fill": "Fill",
    "both": "Fill + Line",
}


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

