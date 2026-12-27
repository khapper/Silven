"""Верхний слой редактора фото (OverlayLayer): геометрия, аннотации, поворот и обрезка."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QTransform

from ..draw import LiveShape, TextBox, paint_live_shape, paint_text_box
from .pixels import _draw_on_qimage, _restore_on_qimage


def _rotate_point(pt: QPointF, center: QPointF, degrees: float) -> QPointF:
    if abs(degrees) < 1e-6:
        return pt
    rad = math.radians(degrees)
    c, s = math.cos(rad), math.sin(rad)
    dx, dy = pt.x() - center.x(), pt.y() - center.y()
    return QPointF(center.x() + dx * c - dy * s, center.y() + dx * s + dy * c)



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

    def to_local(self, img_pt: QPointF) -> QPointF:
        return _rotate_point(img_pt, self.rect.center(), -self.angle)

    def hit_handle(self, img_pt: QPointF, radius: float) -> str | None:
        """Определить, попал ли курсор в угловой маркер, тело слоя или мимо."""
        local_pt = self.to_local(img_pt)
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
        u = self.to_local(base_pt)
        sx = self.image.width() / max(self.rect.width(), 1e-6)
        sy = self.image.height() / max(self.rect.height(), 1e-6)
        return QPointF((u.x() - self.rect.left()) * sx, (u.y() - self.rect.top()) * sy), sx, sy

    def map_to_layer(self, base_pt: QPointF) -> tuple[QPointF, float]:
        """Перевести точку холста в локальные пиксели слоя и вернуть средний коэффициент масштаба."""
        pt, sx, sy = self.map_to_layer_xy(base_pt)
        return pt, (sx + sy) * 0.5

    def erase_segment(
        self,
        p1_base: QPointF,
        p2_base: QPointF,
        brush_base_px: float,
        *,
        clip_path: QPainterPath | None = None,
        clip_mask=None,
    ) -> None:
        """Стереть отрезок на верхнем слое, переводя координаты холста в пиксели слоя."""
        if self.image.isNull() or self.rect.width() <= 0 or self.rect.height() <= 0:
            return
        lp1, sx, sy = self.map_to_layer_xy(p1_base)
        lp2, _, _ = self.map_to_layer_xy(p2_base)
        _draw_on_qimage(
            self.image, lp1, lp2, float(brush_base_px), erase=True, scale_xy=(sx, sy),
            clip_path=clip_path, clip_mask=clip_mask,
        )

    def restore_segment(
        self,
        p1_base: QPointF,
        p2_base: QPointF,
        brush_base_px: float,
        *,
        clip_path: QPainterPath | None = None,
        clip_mask=None,
    ) -> None:
        """Восстановить стёртые пиксели верхнего слоя из исходного снимка pristine."""
        if self.image.isNull() or self.pristine is None or self.pristine.isNull():
            return
        if self.rect.width() <= 0 or self.rect.height() <= 0:
            return
        lp1, sx, sy = self.map_to_layer_xy(p1_base)
        lp2, _, _ = self.map_to_layer_xy(p2_base)
        _restore_on_qimage(
            self.image, self.pristine, lp1, lp2, float(brush_base_px), scale_xy=(sx, sy),
            clip_path=clip_path, clip_mask=clip_mask,
        )

    def crop_to_base_rect(self, crop_rect: QRect) -> bool:
        """Подрезать слой по прямоугольнику в координатах холста. False — если слой вне области."""
        if abs(self.angle) > 1e-4:
            return self._crop_transformed(QRectF(crop_rect))
        inter = self.rect.intersected(QRectF(crop_rect))
        if inter.isEmpty():
            return False
        iw, ih = self.image.width(), self.image.height()
        if iw < 1 or ih < 1:
            return False
        sx = iw / max(self.rect.width(), 1e-6)
        sy = ih / max(self.rect.height(), 1e-6)
        if inter == self.rect:
            return True
        # При увеличении нужны и соседние пиксели для интерполяции на границе.
        source = QRectF((inter.x() - self.rect.x()) * sx, (inter.y() - self.rect.y()) * sy,
                        inter.width() * sx, inter.height() * sy)
        if sx < 1 or sy < 1 or source != QRectF(source.toRect()):
            return self._crop_transformed(QRectF(crop_rect))
        pixels = source.toRect()
        self.remap_annotations(QTransform().translate(-pixels.x(), -pixels.y()))
        self.image = self.image.copy(pixels).convertToFormat(
            QImage.Format_ARGB32_Premultiplied
        )
        self.image.setDevicePixelRatio(1.0)
        if self.pristine is not None and not self.pristine.isNull():
            self.pristine = self.pristine.copy(pixels).convertToFormat(
                QImage.Format_ARGB32_Premultiplied
            )
            self.pristine.setDevicePixelRatio(1.0)
        self.rect = inter
        return True

    def _crop_transformed(self, crop_rect: QRectF) -> bool:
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
        if abs(self.angle) <= 1e-4:
            density = max(1.0, density)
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

