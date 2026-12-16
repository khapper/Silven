"""Редактор слоёв, кисть, палитра, пипетка, ластик, свободный поворот и обрезка для режима фото."""
from __future__ import annotations

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRect, QRectF, QSettings, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QTransform

from .photo_draw import (
    DRAW_TOOLS,
    TextStyle,
    TextBox,
    LiveShape,
    paint_live_shape,
    paint_text_box,
    StrokeTiles,
)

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
        self.prev_brush_color: QColor = QColor("#ffffff")
        self.recent_colors: list[QColor] = self._load_recent_colors()
        self.brush_opacity: float = 1.0  # 0.05..1.0
        self.last_draw_tool: str = "brush"
        self.last_shape_tool: str = "shape_arrow"
        self.last_eraser_tool: str = "eraser"
        self.last_select_tool: str = "lasso"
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

    @staticmethod
    def _load_recent_colors() -> list[QColor]:
        raw = QSettings().value("photo_editor/recent_colors")
        if not raw:
            return []
        items = raw if isinstance(raw, (list, tuple)) else str(raw).split(",")
        out: list[QColor] = []
        seen: set[str] = set()
        for item in items:
            c = QColor(str(item).strip())
            if c.isValid():
                key = c.name().lower()
                if key not in seen:
                    seen.add(key)
                    out.append(c)
                    if len(out) >= 7:
                        break
        return out

    def remember_color(self, color: QColor) -> None:
        c = QColor(color)
        if not c.isValid():
            return
        key = c.name().lower()
        if self.brush_color.isValid() and self.brush_color.name().lower() != key:
            self.prev_brush_color = QColor(self.brush_color)
        updated = [c] + [x for x in self.recent_colors if x.name().lower() != key]
        self.recent_colors = updated[:7]
        QSettings().setValue("photo_editor/recent_colors", [x.name() for x in self.recent_colors])

    def swap_colors(self) -> QColor:
        cur = QColor(self.brush_color)
        nxt = QColor(self.prev_brush_color) if self.prev_brush_color.isValid() else QColor("#ffffff")
        if nxt.name().lower() == cur.name().lower():
            nxt = QColor("#1c1c1e") if cur.lightness() > 140 else QColor("#ffffff")
        self.prev_brush_color = cur
        self.brush_color = nxt
        return QColor(nxt)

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


from .photo_toolbar import (  # noqa: E402, F401
    BRUSH_PALETTE,
    ERASER_TOOL_LABELS,
    ERASER_TOOLS,
    SELECT_TOOLS,
    BrushPalettePopup,
    PhotoEditBar,
    TextOptionsPopup,
    _make_tool_icon,
    brush_slider_to_px,
    px_to_brush_slider,
)
