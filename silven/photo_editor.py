"""Редактор слоёв, кисть, палитра, пипетка, ластик, свободный поворот и обрезка для режима фото."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QBoxLayout,
    QColorDialog,
    QFontDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
)

from . import theme
from .photo_draw import (
    CURATED_FONTS,
    DRAW_TOOL_LABELS,
    DRAW_TOOLS,
    SHAPE_MODE_LABELS,
    SHAPE_MODES,
    SHAPE_TOOL_LABELS,
    SHAPE_TOOLS,
    TEXT_BG_LABELS,
    TEXT_BG_MODES,
    TextStyle,
    TextBox,
    LiveShape,
    paint_live_shape,
    paint_text_box,
    StrokeTiles,
    make_draw_icon,
)

BRUSH_PALETTE = (
    "#ffffff",
    "#1c1c1e",
    "#ff453a",
    "#ff9f0a",
    "#ffd60a",
    "#30d158",
    "#64d2ff",
    "#0a84ff",
    "#6e7bf2",
    "#bf5af2",
    "#ff375f",
)


def _rotate_point(pt: QPointF, center: QPointF, degrees: float) -> QPointF:
    if abs(degrees) < 1e-6:
        return pt
    rad = math.radians(degrees)
    c, s = math.cos(rad), math.sin(rad)
    dx, dy = pt.x() - center.x(), pt.y() - center.y()
    return QPointF(center.x() + dx * c - dy * s, center.y() + dx * s + dy * c)


def _make_tool_icon(kind: str, color: str = theme.TEXT) -> QIcon:
    """Чёткие векторные 16×16 иконки в едином стиле вместо неоднозначных глифов шрифта."""
    if kind in ("highlighter", "soft_brush", "blur", "pixelate", "text", *SHAPE_TOOLS) or kind.startswith("align_"):
        return make_draw_icon(kind, color)
    pm = QPixmap(32, 32)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    col = QColor(color)
    pen = QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if kind in ("undo", "redo"):
        if kind == "redo":
            p.translate(16, 0)
            p.scale(-1, 1)
        p.drawLine(2, 6, 6, 2)
        p.drawLine(2, 6, 6, 10)
        path = QPainterPath(QPointF(2, 6))
        path.lineTo(9, 6)
        path.quadTo(14, 6, 14, 11)
        path.lineTo(14, 13)
        p.drawPath(path)
    elif kind == "crop":
        p.drawLine(4, 1, 4, 12)
        p.drawLine(4, 12, 15, 12)
        p.drawLine(1, 4, 12, 4)
        p.drawLine(12, 4, 12, 15)
    elif kind == "close":
        p.drawLine(3, 3, 13, 13)
        p.drawLine(3, 13, 13, 3)
    elif kind == "save":
        p.drawRoundedRect(QRectF(2, 2, 12, 12), 1.5, 1.5)
        p.drawRect(QRectF(5, 2, 6, 4))
        p.drawRect(QRectF(5, 9, 6, 5))
    elif kind == "pan":
        # Стильная ладошка / рука для панорамирования холста
        path = QPainterPath()
        path.moveTo(4.0, 9.5)
        path.lineTo(4.0, 5.2)
        path.moveTo(6.5, 8.2)
        path.lineTo(6.5, 3.0)
        path.moveTo(9.0, 8.2)
        path.lineTo(9.0, 2.5)
        path.moveTo(11.5, 8.8)
        path.lineTo(11.5, 4.2)
        p.drawPath(path)
        palm = QPainterPath()
        palm.moveTo(3.8, 9.0)
        palm.lineTo(2.4, 7.6)
        palm.quadTo(1.7, 8.4, 2.7, 9.8)
        palm.lineTo(5.0, 13.0)
        palm.quadTo(6.2, 14.2, 8.5, 14.2)
        palm.quadTo(11.8, 14.2, 12.2, 10.6)
        palm.lineTo(12.2, 8.5)
        p.drawPath(palm)
    elif kind == "move":
        # 4-сторонняя стрелка перемещения слоя
        p.drawLine(QPointF(8.0, 2.2), QPointF(8.0, 13.8))
        p.drawLine(QPointF(2.2, 8.0), QPointF(13.8, 8.0))
        for pts in (
            ((6.1, 4.1), (8.0, 2.0), (9.9, 4.1)),
            ((6.1, 11.9), (8.0, 14.0), (9.9, 11.9)),
            ((4.1, 6.1), (2.0, 8.0), (4.1, 9.9)),
            ((11.9, 6.1), (14.0, 8.0), (11.9, 9.9)),
        ):
            path = QPainterPath()
            path.moveTo(*pts[0])
            path.lineTo(*pts[1])
            path.lineTo(*pts[2])
            p.drawPath(path)
    elif kind == "brush":
        # Диагональная кисточка
        p.drawLine(QPointF(5.5, 10.5), QPointF(13.0, 3.0))
        p.drawLine(QPointF(6.8, 11.8), QPointF(14.0, 4.6))
        tip = QPainterPath()
        tip.moveTo(5.4, 10.4)
        tip.quadTo(3.4, 10.8, 2.4, 13.4)
        tip.quadTo(5.2, 13.2, 6.8, 11.8)
        tip.closeSubpath()
        p.setBrush(col)
        p.drawPath(tip)
    elif kind in ("text_background", "text_outline"):
        if kind == "text_background":
            p.setBrush(col)
            p.drawRoundedRect(QRectF(1, 2, 14, 12), 3, 3)
            p.setPen(QPen(QColor(theme.BG), 1.4))
        else:
            p.setPen(QPen(col, 1.1))
        p.drawLine(QPointF(5, 11), QPointF(8, 5))
        p.drawLine(QPointF(8, 5), QPointF(11, 11))
        p.drawLine(QPointF(6, 9), QPointF(10, 9))
    elif kind == "eraser":
        # Широкий двухсекционный брусок-ластик (резко отличается от кисти и пипетки)
        p.save()
        p.translate(8.0, 8.2)
        p.rotate(-35.0)
        top_half = QRectF(-3.6, -5.2, 7.2, 5.2)
        bot_half = QRectF(-3.6, 0.0, 7.2, 4.6)
        p.setBrush(col)
        p.drawRoundedRect(top_half, 1.2, 1.2)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(bot_half, 1.2, 1.2)
        p.restore()
        p.drawLine(QPointF(2.5, 13.6), QPointF(13.5, 13.6))
    elif kind == "restore":
        # Восстанавливающий ластик: брусок + акцентный плюсик возврата
        p.save()
        p.translate(6.8, 8.6)
        p.rotate(-35.0)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(-3.0, -4.4, 6.0, 4.4), 1.0, 1.0)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(-3.0, 0.0, 6.0, 3.8), 1.0, 1.0)
        p.restore()
        p.setPen(QPen(QColor("#30d158"), 1.8, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(12.2, 2.2), QPointF(12.2, 6.2))
        p.drawLine(QPointF(10.2, 4.2), QPointF(14.2, 4.2))
    elif kind == "magic_erase":
        p.drawLine(QPointF(2.5, 13.5), QPointF(10.5, 5.5))
        p.drawLine(QPointF(5.2, 10.8), QPointF(6.7, 12.3))
        for x, y, radius in ((11.6, 3.6, 2.2), (12.8, 10.5, 1.4), (5.1, 4.5, 1.1)):
            p.drawLine(QPointF(x - radius, y), QPointF(x + radius, y))
            p.drawLine(QPointF(x, y - radius), QPointF(x, y + radius))
    elif kind == "heal":
        p.translate(8, 8)
        p.rotate(-45)
        p.drawRoundedRect(QRectF(-7, -3.2, 14, 6.4), 3.0, 3.0)
        p.drawRect(QRectF(-2.2, -2.0, 4.4, 4.0))
        p.drawPoint(QPointF(-4.7, 0))
        p.drawPoint(QPointF(4.7, 0))
    elif kind in ("lasso", "magnetic_lasso"):
        loop = QPainterPath(QPointF(5.5, 10.5))
        loop.cubicTo(-2, 9.5, 2.5, 1.0, 9.2, 2.7)
        loop.cubicTo(16.0, 4.0, 13.3, 11.6, 5.5, 10.5)
        loop.cubicTo(2.0, 10.5, 3.0, 15.0, 7.7, 13.6)
        p.drawPath(loop)
        if kind == "magnetic_lasso":
            p.fillRect(QRectF(8.0, 1.0, 3.2, 3.2), col)
            p.fillRect(QRectF(10.4, 7.3, 3.2, 3.2), col)
    elif kind == "confirm":
        p.drawLine(QPointF(2.5, 8.3), QPointF(6.2, 12.0))
        p.drawLine(QPointF(6.2, 12.0), QPointF(13.7, 3.8))
    elif kind == "erase_outside":
        p.setPen(QPen(col, 1.1))
        p.drawRect(QRectF(1.5, 1.5, 13, 13))
        p.setBrush(col)
        p.drawEllipse(QRectF(5, 5, 6, 6))
    elif kind in ("delete_selection", "deselect"):
        p.setPen(QPen(col, 1.1, Qt.DashLine))
        p.drawRoundedRect(QRectF(2, 2, 11, 10), 2, 2)
        p.setPen(QPen(col, 1.8, Qt.SolidLine, Qt.RoundCap))
        if kind == "delete_selection":
            p.drawLine(QPointF(7.5, 13), QPointF(14, 13))
        else:
            p.drawLine(QPointF(2, 14), QPointF(14, 2))
    elif kind == "eyedropper":
        # Пипетка
        p.drawLine(QPointF(3.2, 12.8), QPointF(9.4, 6.6))
        p.drawLine(QPointF(4.8, 13.2), QPointF(10.6, 7.4))
        p.drawLine(QPointF(2.6, 13.4), QPointF(3.6, 12.4))
        p.drawLine(QPointF(8.4, 5.2), QPointF(11.0, 7.8))
        bulb = QPainterPath()
        bulb.moveTo(9.4, 6.2)
        bulb.lineTo(11.6, 3.8)
        bulb.quadTo(13.2, 2.2, 14.0, 3.2)
        bulb.quadTo(14.8, 4.2, 13.2, 5.8)
        bulb.lineTo(10.8, 7.6)
        p.setBrush(col)
        p.drawPath(bulb)
    elif kind == "trash":
        # Корзина удаления слоя 2 — чёткий векторный значок ведра
        p.drawLine(QPointF(3.2, 4.4), QPointF(12.8, 4.4))
        p.drawLine(QPointF(6.2, 2.4), QPointF(9.8, 2.4))
        p.drawLine(QPointF(6.2, 2.4), QPointF(5.8, 4.4))
        p.drawLine(QPointF(9.8, 2.4), QPointF(10.2, 4.4))
        body = QPainterPath()
        body.moveTo(4.3, 4.6)
        body.lineTo(5.1, 13.4)
        body.lineTo(10.9, 13.4)
        body.lineTo(11.7, 4.6)
        p.drawPath(body)
        p.drawLine(QPointF(6.8, 6.8), QPointF(6.9, 11.2))
        p.drawLine(QPointF(9.2, 6.8), QPointF(9.1, 11.2))

    p.end()
    return QIcon(pm)


def _mapped_annotation(original, transform):
    obj = original.copy()
    scale = math.hypot(transform.m11(), transform.m12())
    degrees = math.degrees(math.atan2(transform.m12(), transform.m11()))
    if isinstance(obj, TextBox):
        center = transform.map(obj.rect.center())
        obj.rect.setSize(obj.rect.size() * scale)
        obj.rect.moveCenter(center)
        obj.style.font_size = max(6, round(obj.style.font_size * scale))
        obj.angle += degrees
    else:
        obj.stroke_width *= scale
        if obj.kind in ("arrow", "line"):
            obj.p1, obj.p2 = transform.map(obj.p1), transform.map(obj.p2)
        else:
            center = obj.rect().center()
            obj.p1 = transform.map(center) + (obj.p1 - center) * scale
            obj.p2 = transform.map(center) + (obj.p2 - center) * scale
            obj.angle += degrees
    return obj


@dataclass
class OverlayLayer:
    """Верхний слой (картинка, наложенная поверх основного фото)."""

    image: QImage
    rect: QRectF  # положение и размер в координатах базового холста
    angle: float = 0.0
    pristine: QImage | None = None
    annotations: tuple[tuple[TextBox | LiveShape, QTransform], ...] = ()

    def canvas_to_pixels(self):
        center = self.rect.center()
        transform = QTransform()
        transform.translate(self.image.width() / 2, self.image.height() / 2)
        transform.scale(self.image.width() / self.rect.width(), self.image.height() / self.rect.height())
        transform.rotate(-self.angle)
        transform.translate(-center.x(), -center.y())
        return transform

    def remap_annotations(self, transform):
        self.annotations = tuple((obj, mapping * transform) for obj, mapping in self.annotations)

    def paint_annotations(self, painter, target, skip=None):
        if not self.annotations:
            return
        painter.save()
        painter.setClipRect(target, Qt.IntersectClip)
        painter.translate(target.topLeft())
        painter.scale(target.width() / self.image.width(), target.height() / self.image.height())
        for index, (obj, mapping) in enumerate(self.annotations):
            if index == skip:
                continue
            painter.save()
            painter.setTransform(mapping, True)
            draw = paint_text_box if isinstance(obj, TextBox) else paint_live_shape
            draw(painter, obj)
            painter.restore()
        painter.restore()

    def canvas_objects(self):
        inverse = self.canvas_to_pixels().inverted()[0]
        return tuple(_mapped_annotation(obj, mapping * inverse) for obj, mapping in self.annotations)

    def copy(self) -> OverlayLayer:
        return OverlayLayer(
            annotations=self.annotations,
            image=QImage(self.image),
            rect=QRectF(self.rect),
            angle=self.angle,
            pristine=QImage(self.pristine) if self.pristine is not None else None,
        )

    def _to_local(self, img_pt: QPointF) -> QPointF:
        return _rotate_point(img_pt, self.rect.center(), -self.angle)

    def hit_handle(self, img_pt: QPointF, radius: float) -> str | None:
        """Определить, попал ли курсор в угловой маркер, тело слоя или мимо."""
        local_pt = self._to_local(img_pt)
        corners = (
            ("tl", self.rect.topLeft()),
            ("tr", self.rect.topRight()),
            ("bl", self.rect.bottomLeft()),
            ("br", self.rect.bottomRight()),
        )
        r2 = radius * radius
        for name, c in corners:
            dx = local_pt.x() - c.x()
            dy = local_pt.y() - c.y()
            if dx * dx + dy * dy <= r2:
                return name
        if self.rect.contains(local_pt):
            return "body"
        return None

    def resize_from_corner(
        self,
        corner: str,
        start_rect: QRectF,
        img_pt: QPointF,
        keep_aspect: bool = True,
        min_size: float = 16.0,
    ) -> None:
        """Изменить размер слоя перетаскиванием углового маркера с фиксацией противоположного угла."""
        anchor_map = {
            "tl": start_rect.bottomRight(),
            "tr": start_rect.bottomLeft(),
            "bl": start_rect.topRight(),
            "br": start_rect.topLeft(),
        }
        anchor_local = anchor_map[corner]
        anchor_world = _rotate_point(anchor_local, start_rect.center(), self.angle)
        rel = _rotate_point(img_pt, anchor_world, -self.angle) - anchor_world
        dx = rel.x()
        dy = rel.y()
        sx = -1.0 if corner in ("tl", "bl") else 1.0
        sy = -1.0 if corner in ("tl", "tr") else 1.0

        w = max(min_size, dx * sx)
        h = max(min_size, dy * sy)
        if keep_aspect and start_rect.width() > 0 and start_rect.height() > 0:
            aspect = start_rect.width() / start_rect.height()
            if w / max(h, 1e-6) >= aspect:
                h = max(min_size, w / aspect)
                w = h * aspect
            else:
                w = max(min_size, h * aspect)
                h = w / aspect

        center_offset = _rotate_point(QPointF(sx * w * 0.5, sy * h * 0.5), QPointF(0.0, 0.0), self.angle)
        new_center = anchor_world + center_offset
        self.rect = QRectF(new_center.x() - w * 0.5, new_center.y() - h * 0.5, w, h)

    def map_to_layer_xy(self, base_pt: QPointF) -> tuple[QPointF, float, float]:
        """Перевести точку холста в локальные пиксели слоя и вернуть масштабы по осям (sx, sy)."""
        u = self._to_local(base_pt)
        sx = self.image.width() / max(self.rect.width(), 1e-6)
        sy = self.image.height() / max(self.rect.height(), 1e-6)
        return QPointF((u.x() - self.rect.left()) * sx, (u.y() - self.rect.top()) * sy), sx, sy

    def map_to_layer(self, base_pt: QPointF) -> tuple[QPointF, float]:
        """Перевести точку холста в локальные пиксели слоя и вернуть средний коэффициент масштаба."""
        pt, sx, sy = self.map_to_layer_xy(base_pt)
        return pt, (sx + sy) * 0.5

    def erase_segment(self, p1_base: QPointF, p2_base: QPointF, brush_base_px: float) -> None:
        """Стереть отрезок на верхнем слое, переводя координаты холста в пиксели слоя."""
        if self.image.isNull() or self.rect.width() <= 0 or self.rect.height() <= 0:
            return
        lp1, sx, sy = self.map_to_layer_xy(p1_base)
        lp2, _, _ = self.map_to_layer_xy(p2_base)
        _draw_on_qimage(self.image, lp1, lp2, float(brush_base_px), erase=True, scale_xy=(sx, sy))

    def restore_segment(self, p1_base: QPointF, p2_base: QPointF, brush_base_px: float) -> None:
        """Восстановить стёртые пиксели верхнего слоя из исходного снимка pristine."""
        if self.image.isNull() or self.pristine is None or self.pristine.isNull():
            return
        if self.rect.width() <= 0 or self.rect.height() <= 0:
            return
        lp1, sx, sy = self.map_to_layer_xy(p1_base)
        lp2, _, _ = self.map_to_layer_xy(p2_base)
        _restore_on_qimage(self.image, self.pristine, lp1, lp2, float(brush_base_px), scale_xy=(sx, sy))

    def crop_to_base_rect(self, crop_rect: QRect) -> bool:
        """Подрезать слой по прямоугольнику в координатах холста. False — если слой вне области."""
        if abs(self.angle) > 1e-4:
            return self._crop_rotated(QRectF(crop_rect))
        inter = self.rect.intersected(QRectF(crop_rect))
        if inter.width() < 2 or inter.height() < 2:
            return False
        iw, ih = self.image.width(), self.image.height()
        if iw < 1 or ih < 1:
            return False
        sx = iw / max(self.rect.width(), 1e-6)
        sy = ih / max(self.rect.height(), 1e-6)
        x0 = max(0, min(iw - 1, math.floor((inter.left() - self.rect.left()) * sx)))
        y0 = max(0, min(ih - 1, math.floor((inter.top() - self.rect.top()) * sy)))
        x1 = max(x0 + 1, min(iw, math.ceil((inter.right() - self.rect.left()) * sx)))
        y1 = max(y0 + 1, min(ih, math.ceil((inter.bottom() - self.rect.top()) * sy)))
        src_x, src_y, src_w, src_h = x0, y0, x1 - x0, y1 - y0
        if src_w < 1 or src_h < 1:
            return False
        self.remap_annotations(QTransform().translate(-src_x, -src_y))
        self.image = self.image.copy(src_x, src_y, src_w, src_h).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        self.image.setDevicePixelRatio(1.0)
        if self.pristine is not None and not self.pristine.isNull():
            self.pristine = self.pristine.copy(src_x, src_y, src_w, src_h).convertToFormat(
                QImage.Format_ARGB32_Premultiplied
            )
            self.pristine.setDevicePixelRatio(1.0)
        self.rect = inter
        return True

    def _crop_rotated(self, crop_rect: QRectF) -> bool:
        center = self.rect.center()
        transform = QTransform()
        transform.translate(center.x(), center.y())
        transform.rotate(self.angle)
        transform.translate(-center.x(), -center.y())
        layer_path = QPainterPath()
        layer_path.addRect(self.rect)
        crop_path = QPainterPath()
        crop_path.addRect(crop_rect)
        visible = transform.map(layer_path).intersected(crop_path)
        if visible.isEmpty():
            return False
        bounds = visible.boundingRect()
        if bounds.width() <= 0 or bounds.height() <= 0:
            return False
        density = max(self.image.width() / max(self.rect.width(), 1e-6),
                      self.image.height() / max(self.rect.height(), 1e-6))
        width = max(1, math.ceil(bounds.width() * density))
        height = max(1, math.ceil(bounds.height() * density))
        # Защита от OOM при экстремально сжатом повёрнутом слое (<= 8192 px и <= 64 МП)
        max_side, max_pixels = 8192, 64_000_000
        scale_down = 1.0
        if max(width, height) > max_side:
            scale_down = min(scale_down, max_side / max(width, height))
        if width * height * scale_down * scale_down > max_pixels:
            scale_down = min(scale_down, math.sqrt(max_pixels / (width * height)))
        if scale_down < 1.0:
            width = max(1, int(width * scale_down))
            height = max(1, int(height * scale_down))

        image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
        if image.isNull():
            return False
        image.setDevicePixelRatio(1.0)
        image.fill(Qt.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.scale(width / bounds.width(), height / bounds.height())
        painter.translate(center.x() - bounds.left(), center.y() - bounds.top())
        painter.rotate(self.angle)
        painter.drawImage(self.rect.translated(-center.x(), -center.y()), self.image)
        painter.end()

        new_pristine: QImage | None = None
        if self.pristine is not None and not self.pristine.isNull():
            p_img = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
            if p_img.isNull():
                return False
            p_img.setDevicePixelRatio(1.0)
            p_img.fill(Qt.transparent)
            pp = QPainter(p_img)
            pp.setRenderHint(QPainter.SmoothPixmapTransform, True)
            pp.scale(width / bounds.width(), height / bounds.height())
            pp.translate(center.x() - bounds.left(), center.y() - bounds.top())
            pp.rotate(self.angle)
            pp.drawImage(self.rect.translated(-center.x(), -center.y()), self.pristine)
            pp.end()
            new_pristine = p_img

        mapping = QTransform().scale(width / bounds.width(), height / bounds.height())
        mapping.translate(-bounds.left(), -bounds.top())
        self.remap_annotations(self.canvas_to_pixels().inverted()[0] * mapping)
        self.image = image
        if new_pristine is not None:
            self.pristine = new_pristine
        self.rect = bounds
        self.angle = 0.0
        return True


@dataclass
class _EditorSnapshot:
    annotations: tuple[TextBox | LiveShape, ...]
    base_image: QImage | None
    base_pristine: QImage | None
    base_unrotated: QImage | None
    base_angle: float
    overlay: OverlayLayer | None
    active_layer: str
    dirty: bool
    base_dirty: bool = False
    dirty_before_angle: bool | None = None
    base_pristine_unrotated: QImage | None = None
    region_state: object | None = None
    base_patches: list[tuple[QRect, QImage]] | None = None

    def store_patches(self, rects):
        patches = [(rect, self.base_image.copy(rect)) for rect in rects]
        if all(not patch.isNull() for _, patch in patches):
            self.base_patches = patches
            self.base_image = None


def _restore_on_qimage(
    dst: QImage,
    src: QImage,
    p1: QPointF,
    p2: QPointF,
    width_px: float,
    *,
    scale_xy: tuple[float, float] | None = None,
) -> None:
    """Восстановить стёртые пиксели из исходника src в dst по траектории кисти."""
    if dst.isNull() or src.isNull():
        return
    p = QPainter(dst)
    p.setRenderHint(QPainter.Antialiasing, True)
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
) -> None:
    """Нарисовать или стереть сглаженный отрезок на QImage."""
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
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


class PhotoEditor:
    """Состояние неразрушающего двухслойного редактирования для PhotoView."""

    MAX_UNDO = 25
    MIN_UNDO = 3
    MAX_UNDO_BYTES = 256 * 1024 * 1024  # 256 МиБ на уникальные буферы Undo

    def __init__(self):
        self.open: bool = False
        self.tool: str = "view"  # view | move | brush/highlighter/soft_brush/blur/pixelate | shapes | text | eraser | eyedropper | crop
        self.active_layer: str = "base"  # base | overlay
        self.brush_size: int = 24
        self.brush_color: QColor = QColor("#ff453a")
        self.brush_opacity: float = 1.0  # 0.05..1.0
        self.last_draw_tool: str = "brush"
        self.last_shape_tool: str = "shape_arrow"
        self.shape_mode: str = "outline"
        self.shape_width: int = 4
        self.text_style: TextStyle = TextStyle()
        self.annotations: tuple[TextBox | LiveShape, ...] = ()
        self.base_image: QImage | None = None
        self.base_pristine: QImage | None = None
        self._base_unrotated: QImage | None = None
        self._base_pristine_unrotated: QImage | None = None
        self._base_dirty_before_angle: bool | None = None
        self.base_angle: float = 0.0
        self.overlay: OverlayLayer | None = None
        self.dirty: bool = False
        self.base_dirty: bool = False
        self._undo: list[_EditorSnapshot] = []
        self._redo: list[_EditorSnapshot] = []
        # Временный буфер одного мазка кисти (чтобы полупрозрачность не наслаивалась бусами)
        self._stroke_buf: StrokeTiles | None = None
        self._stroke_target = "base"
        self._stroke_kind = "brush"
        self.last_region_state: object | None = None

    def reset(self) -> None:
        self.open = False
        self.tool = "view"
        self.active_layer = "base"
        self.annotations = ()
        self.base_image = None
        self.base_pristine = None
        self._base_unrotated = None
        self._base_pristine_unrotated = None
        self._base_dirty_before_angle = None
        self.base_angle = 0.0
        self.overlay = None
        self.dirty = False
        self.base_dirty = False
        self._stroke_buf = None
        self.last_region_state = None
        self._undo.clear()
        self._redo.clear()

    def set_default_brush_for(self, img: QImage) -> None:
        if img.isNull():
            return
        side = min(img.width(), img.height())
        self.brush_size = max(4, min(140, round(side / 32)))
        self.shape_width = max(2, min(24, round(side / 160)))
        self.text_style = TextStyle.preferred(max(18, min(140, round(side / 18))))

    def ensure_base(self, fallback: QImage) -> QImage:
        if self.base_image is None or self.base_image.isNull():
            self.base_image = fallback.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        elif self.base_image.format() != QImage.Format_ARGB32_Premultiplied:
            self.base_image = self.base_image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self.base_image.setDevicePixelRatio(1.0)
        if self.base_pristine is None or self.base_pristine.isNull():
            self.base_pristine = QImage(self.base_image)
        self.base_pristine.setDevicePixelRatio(1.0)
        return self.base_image

    def current_base(self, fallback: QImage) -> QImage:
        if self.annotations:
            return self.render_annotations()
        return self.base_image if (self.base_image is not None and not self.base_image.isNull()) else fallback

    def active_angle(self) -> float:
        if self.active_layer == "overlay" and self.overlay is not None:
            return self.overlay.angle
        return self.base_angle

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self):
        return bool(self._redo)

    def push_undo(self, fallback: QImage, region_state: object | None = None) -> None:
        self._redo.clear()
        self._undo.append(self._snapshot(fallback, region_state=region_state))
        self._trim_undo()

    def _snapshot(self, fallback: QImage, *, region_state: object | None = None):
        base_snap = (
            QImage(self.base_image)
            if self.base_image is not None
            else fallback.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        )
        return _EditorSnapshot(
            annotations=self.annotations,
            dirty_before_angle=self._base_dirty_before_angle,
            base_image=base_snap,
            base_pristine=QImage(self.base_pristine) if self.base_pristine is not None else None,
            base_unrotated=QImage(self._base_unrotated) if self._base_unrotated is not None else None,
            base_angle=self.base_angle,
            overlay=self.overlay.copy() if self.overlay is not None else None,
            active_layer=self.active_layer,
            dirty=self.dirty,
            base_dirty=self.base_dirty,
            base_pristine_unrotated=(
                QImage(self._base_pristine_unrotated)
                if self._base_pristine_unrotated is not None
                else None
            ),
            region_state=region_state,
        )

    def _undo_bytes(self) -> int:
        seen: set[int] = set()
        total = 0
        for snap in (*self._undo, *self._redo):
            if snap.base_patches:
                total += sum(patch.sizeInBytes() for _, patch in snap.base_patches)
            imgs = (
                snap.base_image,
                snap.base_pristine,
                snap.base_unrotated,
                snap.base_pristine_unrotated,
                snap.overlay.image if snap.overlay is not None else None,
                snap.overlay.pristine if snap.overlay is not None else None,
            )
            for img in imgs:
                if img is None or img.isNull():
                    continue
                ck = int(img.cacheKey())
                if ck not in seen:
                    seen.add(ck)
                    total += int(img.sizeInBytes())
        return total

    def _trim_undo(self) -> None:
        if len(self._undo) > self.MAX_UNDO:
            del self._undo[:-self.MAX_UNDO]
        while len(self._undo) > self.MIN_UNDO and self._undo_bytes() > self.MAX_UNDO_BYTES:
            self._undo.pop(0)

    def undo(self, *, current_region_state: object | None = None) -> bool:
        return self._travel(self._undo, self._redo, current_region_state=current_region_state)

    def redo(self, *, current_region_state: object | None = None):
        return self._travel(self._redo, self._undo, current_region_state=current_region_state)

    def _travel(self, source, destination, *, current_region_state: object | None = None):
        if not source:
            return False
        snap = source.pop()
        inverse = self._snapshot(snap.base_image, region_state=current_region_state)
        if snap.base_patches is not None:
            inverse.store_patches(rect for rect, _ in snap.base_patches)
            with QPainter(self.base_image) as painter:
                painter.setCompositionMode(QPainter.CompositionMode_Source)
                for rect, patch in snap.base_patches:
                    painter.drawImage(rect.topLeft(), patch)
            snap.base_image = self.base_image
        destination.append(inverse)
        while len(destination) > self.MIN_UNDO and self._undo_bytes() > self.MAX_UNDO_BYTES:
            destination.pop(0)
        self.annotations = snap.annotations
        self.base_image = snap.base_image
        self.base_pristine = snap.base_pristine
        self._base_unrotated = snap.base_unrotated
        self._base_pristine_unrotated = snap.base_pristine_unrotated
        self._base_dirty_before_angle = snap.dirty_before_angle
        self.base_angle = snap.base_angle
        self.overlay = snap.overlay
        self.active_layer = snap.active_layer if (snap.overlay is not None or snap.active_layer == "base") else "base"
        if self.overlay is None and self.tool == "move":
            self.tool = "view"
        elif self.open and self.active_layer == "overlay" and self.tool == "view":
            self.tool = "move"
        self.dirty = snap.dirty
        self.base_dirty = snap.base_dirty
        self._stroke_buf = None
        self.last_region_state = snap.region_state
        return True

    def add_overlay(self, overlay_img: QImage, fallback_base: QImage,
                    *, region_state: object | None = None) -> bool:
        if overlay_img.isNull() or fallback_base.isNull():
            return False
        self.push_undo(fallback_base, region_state=region_state)
        base = self.ensure_base(fallback_base)
        ov = overlay_img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
        ov.setDevicePixelRatio(1.0)
        max_w = max(32.0, base.width() * 0.65)
        max_h = max(32.0, base.height() * 0.65)
        scale = min(max_w / max(ov.width(), 1), max_h / max(ov.height(), 1), 1.0)
        w = max(16.0, ov.width() * scale)
        h = max(16.0, ov.height() * scale)
        x = (base.width() - w) * 0.5
        y = (base.height() - h) * 0.5
        self.overlay = OverlayLayer(image=ov, rect=QRectF(x, y, w, h), pristine=QImage(ov))
        self.active_layer = "overlay"
        self.tool = "move"
        self.open = True
        self.dirty = True
        return True

    def remove_overlay(self, fallback_base: QImage,
                       *, region_state: object | None = None) -> bool:
        if self.overlay is None:
            return False
        self.push_undo(fallback_base, region_state=region_state)
        self.overlay = None
        self.active_layer = "base"
        if self.tool == "move":
            self.tool = "view"
        self.dirty = self.base_dirty
        return True

    def active_stroke_opacity(self) -> float:
        base = max(0.05, min(1.0, float(self.brush_opacity)))
        return base * 0.42 if self._stroke_kind == "highlighter" else base

    def begin_brush_stroke(self, fallback_base: QImage, *, kind: str = "brush") -> None:
        self.push_undo(fallback_base)
        if self.active_layer == "overlay" and self.overlay is not None:
            self._stroke_target = "overlay"
            source = self.overlay.image
        else:
            self._stroke_target = "base"
            source = self.ensure_base(fallback_base)
        self._stroke_kind = kind
        self._stroke_buf = StrokeTiles(source, kind, self.brush_size)

    def stroke_overlay_image(self) -> QImage | None:
        """Materialize a full image only for callers requesting a snapshot."""
        if self._stroke_buf is None:
            return None
        image = QImage(self._stroke_buf.size, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        with QPainter(image) as painter:
            self._stroke_buf.paint(painter, QRectF(image.rect()))
        return image

    def paint_stroke(self, painter, target):
        if self._stroke_buf is not None:
            painter.save()
            painter.setOpacity(self.active_stroke_opacity())
            self._stroke_buf.paint(painter, target)
            painter.restore()

    def brush_segment(self, p1, p2, fallback_base, *, kind=None):
        if self._stroke_buf is None:
            self.begin_brush_stroke(fallback_base, kind=kind or (self.tool if self.tool in DRAW_TOOLS else "brush"))
        scale = (1.0, 1.0)
        if self._stroke_target == "overlay" and self.overlay is not None:
            p1, sx, sy = self.overlay.map_to_layer_xy(p1)
            p2, _, _ = self.overlay.map_to_layer_xy(p2)
            scale = (sx, sy)
        else:
            self.base_dirty = True
        self._stroke_buf.segment(p1, p2, self.brush_size, self.brush_color, scale)
        self.dirty = True

    def preview_straight_stroke(self, p1: QPointF, p2: QPointF, fallback_base: QImage) -> None:
        if self._stroke_buf is None:
            self.begin_brush_stroke(fallback_base, kind=self.tool if self.tool in DRAW_TOOLS else "brush")
        self._stroke_buf.straight()
        self.brush_segment(p1, p2, fallback_base)

    def end_straight_stroke(self) -> None:
        if self._stroke_buf is not None:
            self._stroke_buf.before_shift = None

    def commit_brush_stroke(self, fallback_base: QImage) -> None:
        if self._stroke_buf is None:
            return
        if self._stroke_target == "overlay":
            if self.overlay is None:
                self._stroke_buf = None
                return
            target = self.overlay.image
        else:
            target = self.ensure_base(fallback_base)
            # Replace the shared full-size history image before QPainter detaches it.
            tiles = self._stroke_buf.tiles
            if (self._undo and tiles and self._undo[-1].base_image is not None
                    and self._undo[-1].base_image.cacheKey() == target.cacheKey()
                    and sum(tile.sizeInBytes() for tile in tiles.values()) < target.sizeInBytes() // 2):
                self._undo[-1].store_patches(tile.rect().translated(x, y) for (x, y), tile in tiles.items())
            self._base_unrotated = self._base_pristine_unrotated = None
            self.base_angle = 0.0
            self.base_dirty = True
        with QPainter(target) as painter:
            self.paint_stroke(painter, QRectF(target.rect()))
        self._stroke_buf = None
        self.dirty = True

    def render_annotations(self, skip: int | None = None) -> QImage:
        image = QImage(self.base_image)
        with QPainter(image) as painter:
            for index, obj in enumerate(self.annotations):
                if index != skip:
                    draw = paint_text_box if isinstance(obj, TextBox) else paint_live_shape
                    draw(painter, obj)
        return image

    def active_annotations(self):
        if self.active_layer == "overlay" and self.overlay is not None:
            return self.overlay.canvas_objects()
        return self.annotations

    def change_annotation(self, obj, fallback: QImage, index: int | None = None):
        overlay = self.overlay if self.active_layer == "overlay" else None
        objects = list(overlay.annotations if overlay else self.annotations)
        if obj is None:
            objects.pop(index)
        else:
            entry = (obj.copy(), overlay.canvas_to_pixels()) if overlay else obj.copy()
            if index is None:
                objects.append(entry)
            else:
                objects[index] = entry
        self.ensure_base(fallback)
        self.push_undo(fallback)
        if overlay:
            overlay.annotations = tuple(objects)
        else:
            self.annotations = tuple(objects)
            self.base_dirty = True
        self.dirty = True

    def merge_annotations(self, fallback):
        if not self.active_annotations():
            return
        self.push_undo(fallback)
        if self.active_layer == "overlay" and self.overlay is not None:
            with QPainter(self.overlay.image) as painter:
                self.overlay.paint_annotations(painter, QRectF(self.overlay.image.rect()))
            self.overlay.annotations = ()
        else:
            self.base_image = self.render_annotations()
            self.annotations = ()
            self._base_unrotated = self._base_pristine_unrotated = None
            self.base_angle = 0.0

    def _transform_annotations(self, transform):
        self.annotations = tuple(_mapped_annotation(obj, transform) for obj in self.annotations)

    def erase_segment(self, p1: QPointF, p2: QPointF, fallback_base: QImage) -> None:
        if self.active_layer == "overlay" and self.overlay is not None:
            self.overlay.erase_segment(p1, p2, float(self.brush_size))
        else:
            base = self.ensure_base(fallback_base)
            _draw_on_qimage(base, p1, p2, float(self.brush_size), erase=True)
            self._base_unrotated = None
            self._base_pristine_unrotated = None
            self.base_angle = 0.0
            self.base_dirty = True
        self.dirty = True

    def replace_active_pixels(
        self,
        result: QImage,
        fallback_base: QImage,
        *,
        region_state: object | None = None,
    ) -> None:
        self.push_undo(fallback_base, region_state=region_state)
        if self.active_layer == "overlay" and self.overlay is not None:
            self.overlay.image = result
        else:
            self.ensure_base(fallback_base)
            self.base_image = result
            self._base_unrotated = None
            self._base_pristine_unrotated = None
            self.base_angle = 0.0
            self.base_dirty = True
        self.dirty = True

    def restore_segment(self, p1: QPointF, p2: QPointF, fallback_base: QImage) -> None:
        """Восстанавливающий ластик: возвращает стёртые пиксели из исходного снимка активного слоя."""
        if self.active_layer == "overlay" and self.overlay is not None:
            self.overlay.restore_segment(p1, p2, float(self.brush_size))
        else:
            base = self.ensure_base(fallback_base)
            if self.base_pristine is not None and not self.base_pristine.isNull():
                _restore_on_qimage(base, self.base_pristine, p1, p2, float(self.brush_size))
                self._base_unrotated = None
                self.base_angle = 0.0
                self.base_dirty = True
        self.dirty = True

    def pick_color(self, base_pt: QPointF, fallback_base: QImage) -> QColor | None:
        """Пипетка: взять цвет видимого пикселя (с учётом SourceOver смешивания Layer 2 и базы)."""
        base_col: QColor | None = None
        base = self.current_base(fallback_base)
        ix, iy = int(math.floor(base_pt.x())), int(math.floor(base_pt.y()))
        if not base.isNull() and 0 <= ix < base.width() and 0 <= iy < base.height():
            c = base.pixelColor(ix, iy)
            if c.alpha() > 0:
                base_col = c

        ov_col: QColor | None = None
        if self.overlay is not None and not self.overlay.image.isNull():
            lp, _ = self.overlay.map_to_layer(base_pt)
            ox, oy = int(math.floor(lp.x())), int(math.floor(lp.y()))
            if 0 <= ox < self.overlay.image.width() and 0 <= oy < self.overlay.image.height():
                c = self.overlay.image.pixelColor(ox, oy)
                if c.alpha() > 0:
                    ov_col = c

        if ov_col is not None and ov_col.alpha() >= 255:
            return QColor(ov_col.red(), ov_col.green(), ov_col.blue())
        if ov_col is not None and base_col is not None:
            oa = ov_col.alphaF()
            ba = base_col.alphaF()
            out_a = oa + ba * (1.0 - oa)
            if out_a > 1e-6:
                r = (ov_col.red() * oa + base_col.red() * ba * (1.0 - oa)) / out_a
                g = (ov_col.green() * oa + base_col.green() * ba * (1.0 - oa)) / out_a
                b = (ov_col.blue() * oa + base_col.blue() * ba * (1.0 - oa)) / out_a
                return QColor(round(r), round(g), round(b))
        if ov_col is not None and ov_col.alpha() > 10:
            return QColor(ov_col.red(), ov_col.green(), ov_col.blue())
        if base_col is not None:
            return QColor(base_col.red(), base_col.green(), base_col.blue())
        return None

    def set_active_angle(self, angle: float, fallback_base: QImage) -> None:
        """Свободный поворот активного слоя (или холста) на произвольный угол."""
        norm = ((float(angle) + 180.0) % 360.0) - 180.0
        if self.active_layer == "overlay" and self.overlay is not None:
            self.overlay.angle = norm
            self.dirty = True
            return
        if self._base_unrotated is None:
            self._base_dirty_before_angle = self.base_dirty
            self._base_unrotated = QImage(self.ensure_base(fallback_base))
            self._base_pristine_unrotated = (
                QImage(self.base_pristine)
                if self.base_pristine is not None and not self.base_pristine.isNull()
                else None
            )
        if self.annotations:
            src = self._base_unrotated
            def mapping(angle):
                return QImage.trueMatrix(QTransform().rotate(angle), src.width(), src.height())
            self._transform_annotations(mapping(self.base_angle).inverted()[0] * mapping(norm))
        self.base_angle = norm
        if abs(norm) < 1e-4:
            self.base_image = QImage(self._base_unrotated)
            if self._base_pristine_unrotated is not None:
                self.base_pristine = QImage(self._base_pristine_unrotated)
            if self._base_dirty_before_angle is not None:
                self.base_dirty = self._base_dirty_before_angle
            self.dirty = self.base_dirty or (self.overlay is not None)
            return
        src = self._base_unrotated
        xf = QTransform().rotate(norm)
        rotated = src.transformed(xf, Qt.SmoothTransformation).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        self.base_image = rotated
        if self._base_pristine_unrotated is not None and not self._base_pristine_unrotated.isNull():
            self.base_pristine = self._base_pristine_unrotated.transformed(
                xf, Qt.SmoothTransformation
            ).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        self.base_dirty = True
        self.dirty = True

    def crop_active(self, crop_rect: QRect, fallback_base: QImage,
                    *, region_state: object | None = None) -> tuple[bool, str]:
        """Подрезать активный слой (overlay) или весь холст."""
        if crop_rect.width() < 2 or crop_rect.height() < 2:
            return False, ""
        self.push_undo(fallback_base, region_state=region_state)
        if self.active_layer == "overlay" and self.overlay is not None:
            kept = self.overlay.crop_to_base_rect(crop_rect)
            if not kept:
                self.overlay = None
                self.active_layer = "base"
                if self.tool == "move":
                    self.tool = "view"
                self.dirty = self.base_dirty
                return True, "Overlay removed (outside crop)"
            self.dirty = True
            return True, "Layer 2 cropped"

        base = self.ensure_base(fallback_base)
        r = crop_rect.intersected(base.rect())
        if r.width() < 2 or r.height() < 2:
            self._undo.pop()
            return False, ""
        self._transform_annotations(QTransform().translate(-r.x(), -r.y()))
        self.base_image = base.copy(r).convertToFormat(QImage.Format_ARGB32_Premultiplied)
        if self.base_pristine is not None and not self.base_pristine.isNull():
            self.base_pristine = self.base_pristine.copy(r).convertToFormat(
                QImage.Format_ARGB32_Premultiplied
            )
        self._base_unrotated = None
        self._base_pristine_unrotated = None
        self._base_dirty_before_angle = None
        self.base_angle = 0.0
        if self.overlay is not None:
            if self.overlay.crop_to_base_rect(r):
                self.overlay.rect.translate(-r.left(), -r.top())
            else:
                self.overlay = None
                self.active_layer = "base"
        self.base_dirty = True
        self.dirty = True
        return True, "Canvas cropped"

    def rotate(self, degrees: int, fallback_base: QImage,
               *, region_state: object | None = None) -> None:
        """Повернуть оба слоя на 90/-90 градусов."""
        self.push_undo(fallback_base, region_state=region_state)
        base = self.ensure_base(fallback_base)
        old_w, old_h = base.width(), base.height()
        xf = QTransform().rotate(degrees)
        self._transform_annotations(QImage.trueMatrix(xf, old_w, old_h))
        self.base_image = base.transformed(xf, Qt.SmoothTransformation).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        if self.base_pristine is not None and not self.base_pristine.isNull():
            self.base_pristine = self.base_pristine.transformed(xf, Qt.SmoothTransformation).convertToFormat(
                QImage.Format_ARGB32_Premultiplied
            )
        self._base_unrotated = None
        self._base_pristine_unrotated = None
        self._base_dirty_before_angle = None
        self.base_angle = 0.0
        if self.overlay is not None:
            ov = self.overlay
            ov.remap_annotations(QImage.trueMatrix(xf, ov.image.width(), ov.image.height()))
            ov.image = ov.image.transformed(xf, Qt.SmoothTransformation).convertToFormat(
                QImage.Format_ARGB32_Premultiplied
            )
            if ov.pristine is not None and not ov.pristine.isNull():
                ov.pristine = ov.pristine.transformed(xf, Qt.SmoothTransformation).convertToFormat(
                    QImage.Format_ARGB32_Premultiplied
                )
            r = ov.rect
            deg = degrees % 360
            if deg == 90:
                ov.rect = QRectF(old_h - r.bottom(), r.left(), r.height(), r.width())
            elif deg == 180:
                ov.rect = QRectF(old_w - r.right(), old_h - r.bottom(), r.width(), r.height())
            elif deg == 270:
                ov.rect = QRectF(r.top(), old_w - r.right(), r.height(), r.width())
        self.base_dirty = True
        self.dirty = True

    def flatten(self, fallback_base: QImage) -> QImage:
        """Склеить базовый и верхний слой в одно изображение, сохраняя детализацию вставки и ICC."""
        base = self.current_base(fallback_base)
        if base.isNull():
            return base
        ov = self.overlay
        if ov is None or ov.image.isNull() or ov.rect.width() <= 0 or ov.rect.height() <= 0:
            return QImage(base)
        out_scale = 1.0
        ov_density = max(ov.image.width() / ov.rect.width(), ov.image.height() / ov.rect.height())
        if ov_density > 1.05:
            max_dim = max(base.width(), base.height(), 1)
            out_scale = min(ov_density, max(1.0, 4096.0 / max_dim))

        out_w = max(1, round(base.width() * out_scale))
        out_h = max(1, round(base.height() * out_scale))
        out = QImage(out_w, out_h, QImage.Format_ARGB32_Premultiplied)
        out.setDevicePixelRatio(1.0)
        cs = base.colorSpace()
        if cs.isValid():
            out.setColorSpace(cs)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        p.drawImage(QRectF(0, 0, out_w, out_h), base)
        cx = ov.rect.center().x() * out_scale
        cy = ov.rect.center().y() * out_scale
        rw = ov.rect.width() * out_scale
        rh = ov.rect.height() * out_scale
        p.save()
        p.translate(cx, cy)
        if abs(ov.angle) > 1e-4:
            p.rotate(ov.angle)
        target = QRectF(-rw * 0.5, -rh * 0.5, rw, rh)
        p.drawImage(target, ov.image)
        ov.paint_annotations(p, target)
        p.restore()
        p.end()
        return out


class _ColorSwatchButton(QToolButton):
    """Круглая кнопка-индикатор цвета кисти с учётом прозрачности."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._color = QColor("#ff453a")
        self._opacity = 1.0
        self.setFixedSize(26, 26)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Brush color & opacity")

    def set_brush(self, color: QColor, opacity: float) -> None:
        self._color = QColor(color)
        self._opacity = float(opacity)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cx, cy = self.width() * 0.5, self.height() * 0.5
        r = 7.5
        c = QColor(self._color)
        c.setAlphaF(max(0.15, self._opacity))
        p.setPen(QPen(QColor(255, 255, 255, 190), 1.5))
        p.setBrush(c)
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.end()


class BrushPalettePopup(QFrame):
    """Компактная всплывающая палитра цветов, пипетка и настройка прозрачности кисти."""

    color_picked = Signal(QColor)
    opacity_changed = Signal(float)
    eyedropper_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.setObjectName("PhotoEditBar")
        self.setAttribute(Qt.WA_StyledBackground)
        self._color = QColor("#ff453a")

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        grid = QGridLayout()
        grid.setSpacing(5)
        self._swatches: list[tuple[QColor, QToolButton]] = []
        for idx, hex_col in enumerate(BRUSH_PALETTE):
            col = QColor(hex_col)
            b = QToolButton()
            b.setFixedSize(20, 20)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setStyleSheet(
                f"QToolButton {{ background: {hex_col}; border-radius: 10px; "
                f"border: 1px solid rgba(255,255,255,0.28); }}"
                f"QToolButton:hover {{ border: 2px solid #ffffff; }}"
            )
            b.clicked.connect(lambda _=False, c=col: self._select(c))
            grid.addWidget(b, idx // 6, idx % 6)
            self._swatches.append((col, b))

        more = QToolButton()
        more.setFixedSize(20, 20)
        more.setText("…")
        more.setToolTip("Custom color…")
        more.setCursor(Qt.PointingHandCursor)
        more.setFocusPolicy(Qt.NoFocus)
        more.clicked.connect(self._open_dialog)
        grid.addWidget(more, len(BRUSH_PALETTE) // 6, len(BRUSH_PALETTE) % 6)
        root.addLayout(grid)

        row = QHBoxLayout()
        row.setSpacing(6)
        eye = QToolButton()
        eye.setIcon(_make_tool_icon("eyedropper"))
        eye.setIconSize(QSize(15, 15))
        eye.setToolTip("Pick color from image (I)")
        eye.setCursor(Qt.PointingHandCursor)
        eye.setFocusPolicy(Qt.NoFocus)
        eye.clicked.connect(self._pick_eyedropper)
        row.addWidget(eye)

        self.op_slider = QSlider(Qt.Horizontal)
        self.op_slider.setRange(5, 100)
        self.op_slider.setValue(100)
        self.op_slider.setFixedWidth(100)
        self.op_slider.setFocusPolicy(Qt.NoFocus)
        self.op_slider.setToolTip("Brush opacity")
        self.op_lbl = QLabel("100%", objectName="PhotoCounter")
        self.op_lbl.setFixedWidth(36)
        self.op_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.op_slider.valueChanged.connect(self._on_op)
        row.addWidget(self.op_slider, 1)
        row.addWidget(self.op_lbl)
        root.addLayout(row)

    def sync(self, color: QColor, opacity: float) -> None:
        self._color = QColor(color)
        pct = max(5, min(100, round(opacity * 100)))
        self.op_slider.blockSignals(True)
        self.op_slider.setValue(pct)
        self.op_slider.blockSignals(False)
        self.op_lbl.setText(f"{pct}%")

    def _select(self, color: QColor) -> None:
        self._color = QColor(color)
        self.color_picked.emit(QColor(color))

    def _open_dialog(self) -> None:
        c = QColorDialog.getColor(self._color, self, "Brush color")
        if c.isValid():
            self._select(c)

    def _pick_eyedropper(self) -> None:
        self.hide()
        self.eyedropper_requested.emit()

    def _on_op(self, val: int) -> None:
        self.op_lbl.setText(f"{val}%")
        self.opacity_changed.emit(val / 100.0)


class PhotoEditBar(QFrame):
    """Компактная иконочная панель инструментов редактора фото (слои + кисть + ластик + обрезка)."""

    tool_selected = Signal(str)
    layer_selected = Signal(str)
    brush_changed = Signal(int)
    shape_width_changed = Signal(int)
    shape_mode_changed = Signal(str)
    text_style_changed = Signal(object)
    tolerance_changed = Signal(int)
    apply_preview_clicked = Signal()
    delete_selection_clicked = Signal()
    erase_outside_clicked = Signal()
    deselect_clicked = Signal()
    brush_color_changed = Signal(QColor)
    brush_opacity_changed = Signal(float)
    add_layer_clicked = Signal()
    remove_layer_clicked = Signal()
    undo_clicked = Signal()
    redo_clicked = Signal()
    copy_clicked = Signal()
    cut_clicked = Signal()
    contiguous_changed = Signal(bool)
    save_clicked = Signal()
    close_clicked = Signal()
    layout_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PhotoEditBar")
        self.setAttribute(Qt.WA_StyledBackground)
        self._color_mode = False
        self._compact = False
        self._size_mode = "brush"
        self._cur_tool = "view"
        self._cur_shape_mode = "outline"
        self._text_style = TextStyle()
        self._rows = QBoxLayout(QBoxLayout.LeftToRight, self)
        self._rows.setContentsMargins(8, 5, 8, 5)
        self._rows.setSpacing(7)
        self._tools = QHBoxLayout()
        self._details = QBoxLayout(QBoxLayout.LeftToRight)
        self._details.setSpacing(7)
        self._adjustments = QHBoxLayout()
        self._actions = QHBoxLayout()
        for group in (self._tools, self._adjustments, self._actions):
            group.setSpacing(3)

        def icon_btn(
            icon_name: str,
            tip: str,
            *,
            checkable: bool = False,
            vector: bool = False,
        ) -> QToolButton:
            b = QToolButton()
            b.setObjectName("PhotoEditButton")
            if vector:
                b.setIcon(_make_tool_icon(icon_name))
                b.setIconSize(QSize(15, 15))
            else:
                f = theme.icon_font(11)
                if f is not None:
                    b.setFont(f)
                b.setText(theme.icon(icon_name))
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setCheckable(checkable)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            lay.addWidget(b)
            return b

        def badge_btn(text: str, tip: str) -> QToolButton:
            b = QToolButton()
            b.setObjectName("PhotoEditButton")
            b.setText(text)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            lay.addWidget(b)
            return b

        def divider() -> QFrame:
            line = QFrame(objectName="PhotoSep")
            line.setFixedSize(1, 18)
            return line

        def sep() -> None:
            lay.addSpacing(4)
            lay.addWidget(divider())
            lay.addSpacing(4)

        self._tool_divider = divider()
        self._action_divider = divider()
        self._rows.addLayout(self._tools)
        self._rows.addWidget(self._tool_divider)
        self._rows.addLayout(self._details)
        self._details.addLayout(self._adjustments)
        self._details.addWidget(self._action_divider)
        self._details.addLayout(self._actions)
        self._rows.setAlignment(self._tools, Qt.AlignHCenter)
        self._rows.setAlignment(self._details, Qt.AlignHCenter)
        self._details.setAlignment(self._adjustments, Qt.AlignHCenter)
        self._details.setAlignment(self._actions, Qt.AlignHCenter)

        from PySide6.QtGui import QAction

        def label_btn(text, tip):
            button = badge_btn(text, tip)
            button.setObjectName("PhotoEditLabel")
            button.setAccessibleName(tip)
            return button

        lay = self._tools
        self.pan_btn = icon_btn("pan", "Pan (Esc) / drag a corner to rotate (Shift: 15 degrees)", checkable=True, vector=True)
        self.move_btn = icon_btn("move", "Move object • Drag a corner to resize • Drag just outside to rotate", checkable=True, vector=True)
        sep()
        self.brush_btn = label_btn("Brush", "Drawing tools: Brush, Marker, Soft Brush, Blur, Pixelate (D)")
        self.brush_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.brush_btn.setIcon(_make_tool_icon("brush"))
        self.brush_btn.setIconSize(QSize(14, 14))
        self.draw_actions: dict[str, QAction] = {}
        for key in DRAW_TOOLS:
            action = QAction(DRAW_TOOL_LABELS[key], self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.draw_actions[key] = action
        self.brush_btn.clicked.connect(self._draw_menu)

        self.swatch_btn = _ColorSwatchButton(self)
        self.swatch_btn.clicked.connect(self._toggle_palette)
        lay.addWidget(self.swatch_btn)
        self.eyedropper_btn = icon_btn("eyedropper", "Eyedropper: pick color (I)", checkable=True, vector=True)
        self.eyedropper_btn.clicked.connect(lambda: self.tool_selected.emit("eyedropper"))

        self.shape_btn = label_btn("Shapes", "Shapes: Arrow, Line, Rectangle, Ellipse")
        self.shape_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.shape_btn.setIcon(_make_tool_icon("shape_arrow"))
        self.shape_btn.setIconSize(QSize(14, 14))
        self.shape_actions: dict[str, QAction] = {}
        for key in SHAPE_TOOLS:
            action = QAction(SHAPE_TOOL_LABELS[key], self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.shape_actions[key] = action
        self.shape_btn.clicked.connect(self._shape_menu)

        self.text_btn = icon_btn("text", "Text tool", checkable=True, vector=True)
        self.text_btn.clicked.connect(lambda: self.tool_selected.emit("text"))
        sep()
        self.region_buttons = {}

        def region_btn(name, tip):
            button = icon_btn(name, tip, checkable=True, vector=True)
            button.clicked.connect(lambda: self.tool_selected.emit(name))
            self.region_buttons[name] = button

        self.select_btn = label_btn("Select", "Selection tools")
        self.select_btn.setCheckable(False)
        self.select_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.select_btn.setIcon(_make_tool_icon("lasso"))
        self.select_btn.setIconSize(QSize(14, 14))
        self.selection_names = {
            "rectangle": "Rectangle", "ellipse": "Ellipse", "lasso": "Lasso",
            "polygon": "Polygon", "magnetic_lasso": "Magnetic", "magic_wand": "Magic Wand",
        }
        self.select_btn.clicked.connect(self._selection_menu)
        # Сохраняем действия для вызова с клавиатуры и из меню.
        for key, title in self.selection_names.items():
            action = QAction("Magnetic Lasso (anchors)" if key == "magnetic_lasso" else title, self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.region_buttons[key] = action
        self.crop_btn = icon_btn("crop", "Crop active layer or canvas (C)", checkable=True, vector=True)

        self.palette_popup = BrushPalettePopup(self)
        self.palette_popup.color_picked.connect(self._on_palette_color)
        self.palette_popup.opacity_changed.connect(self.brush_opacity_changed)
        self.palette_popup.eyedropper_requested.connect(lambda: self.tool_selected.emit("eyedropper"))

        self.pan_btn.clicked.connect(lambda: self.tool_selected.emit("view"))
        self.move_btn.clicked.connect(lambda: self.tool_selected.emit("move"))
        self.crop_btn.clicked.connect(lambda: self.tool_selected.emit("crop"))

        self.base_layer_btn = label_btn("Base", "Edit the background")
        self.top_layer_btn = label_btn("Object", "Edit the inserted object")
        self.base_layer_btn.clicked.connect(lambda: self.layer_selected.emit("base"))
        self.top_layer_btn.clicked.connect(lambda: self.layer_selected.emit("overlay"))

        lay = self._adjustments
        self.eraser_btn = icon_btn("eraser", "Eraser (B, Alt+drag to restore)", checkable=True, vector=True)
        self.restore_btn = icon_btn("restore", "Restore erased pixels (U)", checkable=True, vector=True)
        self.eraser_btn.clicked.connect(lambda: self.tool_selected.emit("eraser"))
        self.restore_btn.clicked.connect(lambda: self.tool_selected.emit("restore"))
        region_btn("magic_erase", "Magic eraser — click a color, then apply (Enter)")
        region_btn("heal", "Healing brush — paint over a blemish to fill it")
        self.connected_btn = label_btn("Local", "Match pixels connected to the clicked area")
        self.connected_btn.setChecked(True)
        self.connected_btn.setFixedWidth(max(self.connected_btn.sizeHint().width(), 64))
        self.connected_btn.toggled.connect(self._change_scope)
        self._change_scope(True)

        self.shape_mode_btn = label_btn("Outline", "Shape style: Outline / Fill / Fill + Line")
        self.shape_mode_btn.setCheckable(False)
        self.shape_mode_btn.clicked.connect(self._cycle_shape_mode)

        self.font_btn = label_btn("Segoe UI", "Font family")
        self.font_btn.setCheckable(False)
        self.font_btn.setMaximumWidth(95)
        self.font_btn.clicked.connect(self._font_menu)
        self.font_size = QSpinBox()
        self.font_size.setRange(6, 999)
        self.font_size.setSuffix(" px")
        self.font_size.setFixedWidth(74)
        self.font_size.setToolTip("Font size · type a value or scroll")
        self.font_size.setKeyboardTracking(False)
        self.font_size.setStyleSheet("QSpinBox { background: rgba(130,132,160,40); color: white; border: 0; border-radius: 6px; padding: 4px; }")
        self.font_size.valueChanged.connect(self._on_size)
        lay.addWidget(self.font_size)
        self.bold_btn = label_btn("B", "Bold")
        bold_font = self.bold_btn.font()
        bold_font.setBold(True)
        self.bold_btn.setFont(bold_font)
        self.bold_btn.toggled.connect(self._on_text_toggle)
        self.italic_btn = label_btn("I", "Italic")
        italic_font = self.italic_btn.font()
        italic_font.setItalic(True)
        self.italic_btn.setFont(italic_font)
        self.italic_btn.toggled.connect(self._on_text_toggle)
        self.underline_btn = label_btn("U", "Underline")
        underline = self.underline_btn.font()
        underline.setUnderline(True)
        self.underline_btn.setFont(underline)
        self.underline_btn.toggled.connect(self._on_text_toggle)
        self.text_align_btn = icon_btn("align_left", "Text alignment (Left / Center / Right)", vector=True)
        self.text_align_btn.clicked.connect(self._cycle_text_align)
        self.text_bg_btn = icon_btn("text_background", "Text background", vector=True)
        self.text_bg_btn.setCheckable(True)
        self.text_bg_btn.clicked.connect(self._text_bg_menu)
        self.text_outline_btn = icon_btn("text_outline", "Contrast outline", checkable=True, vector=True)
        self.text_outline_btn.toggled.connect(self._on_text_toggle)

        self.more_text_btn = label_btn("•••", "Presets, shadow, line spacing and opacity")
        self.more_text_btn.setCheckable(False)
        self.more_text_btn.clicked.connect(self._text_options)
        self._options_divider = divider()
        lay.addWidget(self._options_divider)
        self.size_slider = QSlider(Qt.Horizontal)
        self.size_slider.setRange(1, 180)
        self.size_slider.setValue(24)
        self.size_slider.setFixedWidth(60)
        self.size_slider.setFocusPolicy(Qt.NoFocus)
        self.size_slider.setToolTip("Brush / eraser width in px ([ / ])")
        self.size_lbl = QLabel("24 px", objectName="PhotoCounter")
        self.size_lbl.setFixedWidth(40)
        self.size_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.size_slider.valueChanged.connect(self._on_size)
        lay.addWidget(self.size_slider)
        lay.addWidget(self.size_lbl)

        lay = self._actions
        self._apply_preview = icon_btn("confirm", "Apply color erase (Enter)", vector=True)
        self.copy_btn = label_btn("Copy", "Copy selection (Ctrl+C)")
        self.cut_btn = label_btn("Cut", "Cut selection (Ctrl+X)")
        self.copy_btn.setCheckable(False)
        self.cut_btn.setCheckable(False)
        self.copy_btn.clicked.connect(self.copy_clicked)
        self.cut_btn.clicked.connect(self.cut_clicked)
        self._delete_selection = icon_btn("delete_selection", "Erase selected pixels (Delete)", vector=True)
        self._erase_outside = icon_btn("erase_outside", "Erase everything outside selection (Shift+Delete)", vector=True)
        self._deselect = icon_btn("deselect", "Cancel preview or clear selection (Esc)", vector=True)
        self._apply_preview.clicked.connect(self.apply_preview_clicked)
        self._delete_selection.clicked.connect(self.delete_selection_clicked)
        self._erase_outside.clicked.connect(self.erase_outside_clicked)
        self._deselect.clicked.connect(self.deselect_clicked)
        self.add_btn = icon_btn("add", "Overlay another image on top")
        self.del_layer_btn = icon_btn("trash", "Remove Layer 2", vector=True)
        sep()
        self.undo_btn = icon_btn("undo", "Undo (Ctrl+Z)", vector=True)
        self.redo_btn = icon_btn("redo", "Redo (Ctrl+Y)", vector=True)
        self.redo_btn.setCheckable(False)
        self.redo_btn.clicked.connect(self.redo_clicked)
        self.save_btn = icon_btn("save", "Save composite copy (Ctrl+S)", vector=True)
        self.close_btn = icon_btn("close", "Hide edit bar", vector=True)

        self.add_btn.clicked.connect(self.add_layer_clicked)
        self.del_layer_btn.clicked.connect(self.remove_layer_clicked)
        self.undo_btn.clicked.connect(self.undo_clicked)
        self.save_btn.clicked.connect(self.save_clicked)
        self.close_btn.clicked.connect(self.close_clicked)

    def measure_for_width(self, available_width: int) -> QSize:
        compact = available_width < 580
        self._compact = compact
        if self._cur_tool == "text":
            self._adjustments.setSpacing(0 if compact else 3)
            self.font_btn.setMaximumWidth(78 if compact else 95)
            self.italic_btn.setVisible(available_width >= 475)
            self.underline_btn.setVisible(available_width >= 510)
        spacing = 1 if compact else 3
        if self._tools.spacing() != spacing:
            self._tools.setSpacing(spacing)
            self._actions.setSpacing(spacing)
        style = Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon
        for menu_btn in (self.brush_btn, self.shape_btn, self.select_btn):
            if menu_btn.toolButtonStyle() != style:
                menu_btn.setToolButtonStyle(style)
        self.base_layer_btn.setText("L1" if compact else "Base")
        self.top_layer_btn.setText("L2" if compact else "Object")
        color_tool = self._cur_tool in ("brush", "highlighter", "soft_brush", "eyedropper", "text", *SHAPE_TOOLS)
        self.eyedropper_btn.setVisible(self._cur_tool in ("text", "eyedropper") or (color_tool and not compact))
        # LayoutRequest сам обновляет размеры. invalidate() здесь запускает новый
        # LayoutRequest через layout_changed даже при неподвижной панели.
        margins = self._rows.contentsMargins()
        frame = self.contentsMargins()
        inner_width = available_width - margins.left() - margins.right() - frame.left() - frame.right()
        text_mode = self._cur_tool == "text"
        main, options = (self._adjustments, self._tools) if text_mode else (self._tools, self._adjustments)
        details_width = (options.sizeHint().width() + self._actions.sizeHint().width()
                         + self._action_divider.width() + 2 * self._details.spacing())
        full_width = (main.sizeHint().width() + details_width
                      + self._tool_divider.width() + 2 * self._rows.spacing())

        wrap_tools = text_mode or inner_width < full_width
        wrap_actions = inner_width < details_width
        self._rows.setDirection(QBoxLayout.TopToBottom if wrap_tools else QBoxLayout.LeftToRight)
        self._details.setDirection(QBoxLayout.TopToBottom if wrap_actions else QBoxLayout.LeftToRight)
        self._tool_divider.setVisible(not wrap_tools)
        self._action_divider.setVisible(not wrap_actions)
        self._rows.activate()
        return self.sizeHint()

    def event(self, e) -> bool:
        handled = super().event(e)
        if e.type() == QEvent.LayoutRequest and self.isVisible():
            self.layout_changed.emit()
        return handled

    def _exec_bar_menu(self, anchor: QToolButton, actions) -> None:
        menu = self.window()._photo_menu(parent=self)
        for act in actions:
            menu.addAction(act)
        pos = anchor.mapToGlobal(anchor.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()

    def _draw_menu(self):
        self._exec_bar_menu(self.brush_btn, [self.draw_actions[k] for k in DRAW_TOOLS])
        self.brush_btn.setChecked(self._cur_tool in DRAW_TOOLS)

    def _shape_menu(self):
        self._exec_bar_menu(self.shape_btn, [self.shape_actions[k] for k in SHAPE_TOOLS])
        self.shape_btn.setChecked(self._cur_tool in SHAPE_TOOLS)

    def _selection_menu(self):
        self._exec_bar_menu(self.select_btn, [self.region_buttons[k] for k in self.selection_names])

    def _cycle_shape_mode(self):
        idx = SHAPE_MODES.index(self._cur_shape_mode) if self._cur_shape_mode in SHAPE_MODES else 0
        nxt = SHAPE_MODES[(idx + 1) % len(SHAPE_MODES)]
        self._cur_shape_mode = nxt
        self.shape_mode_btn.setText(SHAPE_MODE_LABELS[nxt])
        self.shape_mode_changed.emit(nxt)

    def _emit_text_style(self):
        self.text_style_changed.emit(self._text_style.copy())

    def _font_menu(self):
        from PySide6.QtGui import QAction

        menu = self.window()._photo_menu(parent=self)
        for family in CURATED_FONTS:
            act = QAction(family, menu)
            act.setCheckable(True)
            act.setChecked(self._text_style.font_family == family)
            preview = act.font()
            preview.setFamily(family)
            act.setFont(preview)
            act.triggered.connect(lambda _=False, f=family: self._set_font_family(f))
            menu.addAction(act)
        menu.addSeparator()
        more = QAction("More fonts…", menu)
        more.triggered.connect(self._choose_custom_font)
        menu.addAction(more)
        pos = self.font_btn.mapToGlobal(self.font_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()

    def _set_font_family(self, family: str) -> None:
        self._text_style.font_family = family
        self._emit_text_style()

    def _choose_custom_font(self) -> None:
        ok, font = QFontDialog.getFont(self._text_style.make_font(), self, "Choose font")
        if ok:
            self._set_font_family(font.family())

    def _on_text_toggle(self) -> None:
        self._text_style.bold = self.bold_btn.isChecked()
        self._text_style.italic = self.italic_btn.isChecked()
        self._text_style.underline = self.underline_btn.isChecked()
        self._text_style.outline = self.text_outline_btn.isChecked()
        self._emit_text_style()

    def _cycle_text_align(self) -> None:
        order = ("left", "center", "right")
        idx = order.index(self._text_style.align) if self._text_style.align in order else 0
        self._text_style.align = order[(idx + 1) % len(order)]
        self._emit_text_style()

    def _text_options(self):
        from PySide6.QtWidgets import QWidgetAction

        menu = self.window()._photo_menu(parent=self)
        for label, style in (
            ("Caption", TextStyle(bg_mode="dark", align="center")),
            ("Meme", TextStyle(font_family="Impact", bold=True, align="center", outline=True, outline_percent=18)),
            ("Title", TextStyle(bold=True, shadow=True, align="center")),
        ):
            style.font_size = self._text_style.font_size
            menu.addAction(label).triggered.connect(lambda _, preset=style: self.text_style_changed.emit(preset))
        menu.addSeparator()
        for name, field in (("Shadow", "shadow"), ("Underline", "underline"), ("Italic", "italic")):
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(getattr(self._text_style, field))
            action.toggled.connect(lambda value, key=field: self._set_text_option(key, value))
        menu.addSeparator()
        for label, field, low, high in (
            ("Outline width", "outline_percent", 1, 40),
            ("Background opacity", "background_opacity", 0, 100),
            ("Line spacing", "spacing", 100, 250),
        ):
            action = QWidgetAction(menu)
            control = QSpinBox(menu)
            control.setPrefix(label + "   ")
            control.setSuffix("%")
            control.setRange(low, high)
            control.setValue(getattr(self._text_style, field))
            control.setKeyboardTracking(False)
            control.setStyleSheet("QSpinBox { color: white; background: #303039; border: none; padding: 7px; }")
            control.valueChanged.connect(lambda value, key=field: self._set_text_option(key, value))
            action.setDefaultWidget(control)
            menu.addAction(action)
        menu.exec(self.more_text_btn.mapToGlobal(QPointF(0, -menu.sizeHint().height()).toPoint()))
        menu.deleteLater()

    def _set_text_option(self, field, value):
        setattr(self._text_style, field, value)
        if field == "outline_percent":
            self._text_style.outline = True
        if field == "background_opacity" and self._text_style.bg_mode == "none":
            self._text_style.bg_mode = "dark"
        self._emit_text_style()

    def _text_bg_menu(self) -> None:
        from PySide6.QtGui import QAction

        menu = self.window()._photo_menu(parent=self)
        for mode in TEXT_BG_MODES:
            act = QAction(TEXT_BG_LABELS[mode], menu)
            act.setCheckable(True)
            act.setChecked(self._text_style.bg_mode == mode)
            act.triggered.connect(lambda _=False, m=mode: self._set_text_bg(m))
            menu.addAction(act)
        pos = self.text_bg_btn.mapToGlobal(self.text_bg_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()

    def _set_text_bg(self, mode: str) -> None:
        self._text_style.bg_mode = mode
        self._emit_text_style()

    def _toggle_palette(self) -> None:
        if self.palette_popup.isVisible():
            self.palette_popup.hide()
            return
        self.palette_popup.adjustSize()
        pos = self.swatch_btn.mapToGlobal(self.swatch_btn.rect().topLeft())
        self.palette_popup.move(pos.x() - self.palette_popup.width() // 2 + 12, pos.y() - self.palette_popup.height() - 8)
        self.palette_popup.show()

    def _on_palette_color(self, color: QColor) -> None:
        self.brush_color_changed.emit(color)
        if self._cur_tool == "eyedropper":
            self.tool_selected.emit("brush")

    def _change_scope(self, local: bool):
        self.connected_btn.setText("Local" if local else "All")
        tip = ("Match only the connected area. Click to match the entire layer."
               if local else "Match colors across the layer. Click to limit to one area.")
        self.connected_btn.setToolTip(tip)
        self.connected_btn.setAccessibleName(tip)
        self.contiguous_changed.emit(local)

    def _on_size(self, val: int) -> None:
        if self._size_mode == "tolerance":
            self.size_lbl.setText(f"Tol. {val}")
            self.tolerance_changed.emit(val)
            return
        self.size_lbl.setText(f"{val} px")
        if self._size_mode == "shape":
            self.shape_width_changed.emit(val)
        elif self._size_mode == "text":
            self._text_style.font_size = val
            self._emit_text_style()
        else:
            self.brush_changed.emit(val)

    def sync(self, editor: PhotoEditor, *, has_image: bool, tolerance: int = 35,
             has_preview: bool = False, has_selection: bool = False,
             has_pending_commit: bool = False) -> None:
        has_overlay = editor.overlay is not None
        if (editor.tool == "text") != (self._cur_tool == "text"):
            self._adjustments.setSpacing(3)
            # In text mode place settings above the stable tools and history row.
            if editor.tool == "text":
                outer, inner = self._tools, self._adjustments
            else:
                outer, inner = self._adjustments, self._tools
            self._rows.removeItem(outer)
            self._details.removeItem(inner)
            self._rows.insertLayout(0, inner)
            self._details.insertLayout(0, outer)
            self._rows.setAlignment(inner, Qt.AlignHCenter)
            self._details.setAlignment(outer, Qt.AlignHCenter)
        self._cur_tool = editor.tool
        self._cur_shape_mode = editor.shape_mode
        self._text_style = editor.text_style.copy()
        for tool_name, button in (
            ("view", self.pan_btn),
            ("move", self.move_btn),
            ("eraser", self.eraser_btn),
            ("restore", self.restore_btn),
            ("eyedropper", self.eyedropper_btn),
            ("text", self.text_btn),
            ("crop", self.crop_btn),
        ):
            button.setChecked(editor.tool == tool_name)

        self.brush_btn.setChecked(editor.tool in DRAW_TOOLS)
        self.shape_btn.setChecked(editor.tool in SHAPE_TOOLS)
        for key, act in self.draw_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)
        for key, act in self.shape_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)

        draw_key = editor.tool if editor.tool in DRAW_TOOLS else editor.last_draw_tool
        self.brush_btn.setText(DRAW_TOOL_LABELS.get(draw_key, "Brush"))
        if self.brush_btn.property("drawIcon") != draw_key:
            self.brush_btn.setIcon(_make_tool_icon(draw_key))
            self.brush_btn.setProperty("drawIcon", draw_key)

        shape_key = editor.tool if editor.tool in SHAPE_TOOLS else editor.last_shape_tool
        self.shape_btn.setText(SHAPE_TOOL_LABELS.get(shape_key, "Shapes") if editor.tool in SHAPE_TOOLS else "Shapes")
        if self.shape_btn.property("shapeIcon") != shape_key:
            self.shape_btn.setIcon(_make_tool_icon(shape_key))
            self.shape_btn.setProperty("shapeIcon", shape_key)

        self.move_btn.setEnabled(has_image and has_overlay)
        self.brush_btn.setEnabled(has_image)
        self.shape_btn.setEnabled(has_image)
        self.text_btn.setEnabled(has_image)
        self.eraser_btn.setEnabled(has_image)
        self.restore_btn.setEnabled(has_image)
        self.eyedropper_btn.setEnabled(has_image)
        self.crop_btn.setEnabled(has_image)
        for name, button in self.region_buttons.items():
            button.setChecked(editor.tool == name)
            button.setEnabled(has_image)
        self.select_btn.setText(self.selection_names.get(editor.tool, "Select"))
        icon = {"magic_wand": "magic_erase", "magnetic_lasso": "magnetic_lasso"}.get(editor.tool, "lasso")
        if self.select_btn.property("selectionIcon") != icon:
            self.select_btn.setIcon(_make_tool_icon(icon))
            self.select_btn.setProperty("selectionIcon", icon)
        self.select_btn.setToolTip("Select by shape, lasso or color (Magic Wand)")

        color_tool = editor.tool in ("brush", "highlighter", "soft_brush", "eyedropper", "text", *SHAPE_TOOLS)
        self.swatch_btn.setVisible(color_tool)
        self.eyedropper_btn.setVisible(editor.tool in ("text", "eyedropper") or (color_tool and not self._compact))
        self.base_layer_btn.setText("L1" if self._compact else "Base")
        self.top_layer_btn.setText("L2" if self._compact else "Object")
        self.add_btn.setVisible(not has_selection and editor.tool != "text")
        self.select_btn.setEnabled(has_image)
        self.copy_btn.setVisible(has_selection)
        self.cut_btn.setVisible(has_selection)
        self.base_layer_btn.setVisible(has_overlay)
        self.top_layer_btn.setVisible(has_overlay)
        self.move_btn.setVisible(has_overlay)
        self.del_layer_btn.setVisible(has_overlay and not has_selection)
        self.connected_btn.setVisible(editor.tool in ("magic_erase", "magic_wand"))

        is_box_shape = editor.tool in ("shape_rect", "shape_ellipse")
        self.shape_mode_btn.setVisible(is_box_shape)
        self.shape_mode_btn.setText(SHAPE_MODE_LABELS.get(editor.shape_mode, "Outline"))

        is_text = editor.tool == "text"
        for btn in (
            self.eraser_btn,
            self.restore_btn,
            self.region_buttons["magic_erase"],
            self.region_buttons["heal"],
        ):
            btn.setVisible(not is_text)
        if is_text != (self._adjustments.indexOf(self.swatch_btn) >= 0):
            group = self._adjustments if is_text else self._tools
            index = 0 if is_text else self._tools.indexOf(self.brush_btn) + 1
            group.insertWidget(index, self.swatch_btn)
            group.insertWidget(index + 1, self.eyedropper_btn)
        for w in (self.font_btn, self.font_size, self.bold_btn, self.italic_btn, self.underline_btn,
                  self.text_align_btn, self.text_bg_btn, self.text_outline_btn, self.more_text_btn):
            w.setVisible(is_text)
        if is_text:
            fm = self.font_btn.fontMetrics()
            self.font_btn.setText(fm.elidedText(editor.text_style.font_family, Qt.ElideRight, 62) + " ˅")
            self.font_size.blockSignals(True)
            self.font_size.setValue(editor.text_style.font_size)
            self.font_size.blockSignals(False)
            self.font_btn.setToolTip(f"Font: {editor.text_style.font_family}")
            for btn, val in ((self.bold_btn, editor.text_style.bold),
                             (self.italic_btn, editor.text_style.italic),
                             (self.underline_btn, editor.text_style.underline),
                             (self.text_outline_btn, editor.text_style.outline)):
                btn.blockSignals(True)
                btn.setChecked(val)
                btn.blockSignals(False)
            align_icon = f"align_{editor.text_style.align}"
            if self.text_align_btn.property("alignIcon") != align_icon:
                self.text_align_btn.setIcon(_make_tool_icon(align_icon))
                self.text_align_btn.setProperty("alignIcon", align_icon)
            self.text_bg_btn.setChecked(editor.text_style.bg_mode != "none")
            self.text_bg_btn.setToolTip("Background · " + TEXT_BG_LABELS[editor.text_style.bg_mode])

        # Резервируем место, чтобы ползунок не смещался при пересчёте превью.
        for button in (self._apply_preview, self._deselect):
            policy = button.sizePolicy()
            if policy.retainSizeWhenHidden() != (editor.tool in ("magic_erase", "magic_wand")):
                policy.setRetainSizeWhenHidden(editor.tool in ("magic_erase", "magic_wand"))
                button.setSizePolicy(policy)
        self._apply_preview.setVisible(has_preview)
        self._apply_preview.setToolTip(
            "Commit (Enter)" if has_pending_commit else "Apply color erase (Enter)"
        )
        self._delete_selection.setVisible(has_selection)
        self._erase_outside.setVisible(has_selection)
        self._deselect.setVisible(has_preview or has_selection)
        self.swatch_btn.setEnabled(has_image)
        self.swatch_btn.set_brush(editor.brush_color, editor.brush_opacity)
        self.palette_popup.sync(editor.brush_color, editor.brush_opacity)

        self.base_layer_btn.setEnabled(has_image)
        self.top_layer_btn.setEnabled(has_image and has_overlay)
        self.base_layer_btn.setChecked(editor.active_layer == "base" or not has_overlay)
        self.top_layer_btn.setChecked(has_overlay and editor.active_layer == "overlay")

        self._color_mode = editor.tool in ("magic_erase", "magic_wand")
        if self._color_mode:
            self._size_mode = "tolerance"
        elif editor.tool in SHAPE_TOOLS:
            self._size_mode = "shape"
        elif is_text:
            self._size_mode = "text"
        else:
            self._size_mode = "brush"
        sizing = (self._color_mode or editor.tool in (*DRAW_TOOLS, *SHAPE_TOOLS, "eraser", "restore", "heal"))
        self._options_divider.setVisible(sizing)
        self.size_slider.setVisible(sizing)
        self.size_lbl.setVisible(sizing)
        if self._color_mode:
            self.size_lbl.setFixedWidth(self.size_lbl.fontMetrics().horizontalAdvance("Tol. 100") + 4)
        else:
            self.size_lbl.setFixedWidth(40)
        self.size_slider.blockSignals(True)
        if self._size_mode == "tolerance":
            minimum, maximum, val, tip = 0, 100, tolerance, "Tolerance: 0 matches exactly, 100 matches every color"
        elif self._size_mode == "shape":
            minimum, maximum, val, tip = 1, 60, editor.shape_width, "Stroke width in px ([ / ])"
        elif self._size_mode == "text":
            minimum, maximum, val, tip = 10, 200, editor.text_style.font_size, "Font size in px ([ / ])"
        else:
            minimum, maximum, val, tip = 1, 180, editor.brush_size, "Brush / eraser width in px ([ / ])"
        self.size_slider.setRange(minimum, maximum)
        self.size_slider.setValue(val)
        self.size_slider.blockSignals(False)
        self.size_slider.setToolTip(tip)
        self.size_lbl.setText(f"Tol. {val}" if self._size_mode == "tolerance" else f"{val} px")

        self.add_btn.setEnabled(has_image)
        self.del_layer_btn.setEnabled(has_overlay)
        self.undo_btn.setEnabled(editor.can_undo())
        self.redo_btn.setEnabled(editor.can_redo())
        self.save_btn.setEnabled(has_image and (editor.dirty or has_overlay))
