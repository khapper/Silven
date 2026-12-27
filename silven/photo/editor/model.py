"""Модель двухслойного редактора фото (PhotoEditor): история, мазки, аннотации, геометрия, flatten."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QTransform

from ..draw import DRAW_TOOLS, LiveShape, StrokeTiles, TextBox, TextStyle, paint_live_shape, paint_text_box
from .history import _EditorSnapshot, undo_stack_bytes
from .overlay import OverlayLayer, _mapped_annotation
from .pixels import _draw_on_qimage, _restore_on_qimage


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
        self.last_fill_tool: str = "fill"
        self.last_shape_tool: str = "shape_arrow"
        self.last_eraser_tool: str = "eraser"
        self.last_select_tool: str = "lasso"
        self.recolor_mode: str = "color"  # color (Keep Light) | flat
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
        self._stroke_clip: QPainterPath | None = None
        self._stroke_clip_mask = None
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
        self._stroke_clip = None
        self._stroke_clip_mask = None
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
        return undo_stack_bytes(self._undo, self._redo)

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
        self._stroke_clip = None
        self._stroke_clip_mask = None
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

    def has_active_stroke(self) -> bool:
        return self._stroke_buf is not None

    def stroke_target(self) -> str:
        return self._stroke_target

    def base_unrotated(self) -> QImage | None:
        return self._base_unrotated

    def active_stroke_opacity(self) -> float:
        base = max(0.05, min(1.0, float(self.brush_opacity)))
        return base * 0.42 if self._stroke_kind == "highlighter" else base

    def begin_brush_stroke(
        self,
        fallback_base: QImage,
        *,
        kind: str = "brush",
        clip_path: QPainterPath | None = None,
        clip_mask=None,
        region_state: object | None = None,
    ) -> None:
        self.push_undo(fallback_base, region_state=region_state)
        if self.active_layer == "overlay" and self.overlay is not None:
            self._stroke_target = "overlay"
            source = self.overlay.image
        else:
            self._stroke_target = "base"
            source = self.ensure_base(fallback_base)
        self._stroke_kind = kind
        has_soft = clip_mask is not None and not clip_mask.is_empty()
        self._stroke_clip_mask = clip_mask.copy() if has_soft else None
        self._stroke_clip = (
            None
            if has_soft
            else (QPainterPath(clip_path) if (clip_path is not None and not clip_path.isEmpty()) else None)
        )
        self._stroke_buf = StrokeTiles(source, kind, self.brush_size)

    def stroke_overlay_image(self) -> QImage | None:
        """Materialize a full image only for callers requesting a snapshot."""
        if self._stroke_buf is None:
            return None
        image = QImage(self._stroke_buf.size, QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        with QPainter(image) as painter:
            self.paint_stroke(painter, QRectF(image.rect()))
        return image

    def paint_stroke(self, painter, target):
        if self._stroke_buf is not None:
            painter.save()
            if self._stroke_clip_mask is not None and not self._stroke_clip_mask.is_empty():
                # Маскируем только активную область тайлов через alpha_image (без двойного AA).
                buf_size = self._stroke_buf.size
                tiles = self._stroke_buf.tiles
                if not tiles:
                    painter.restore()
                    return
                area = QRect()
                for (tx, ty), tile in tiles.items():
                    r = tile.rect().translated(tx, ty)
                    area = r if area.isEmpty() else area.united(r)
                area = area.intersected(QRect(0, 0, buf_size.width(), buf_size.height())).intersected(
                    self._stroke_clip_mask.bounds()
                )
                if area.isEmpty():
                    painter.restore()
                    return
                patch = QImage(area.size(), QImage.Format_ARGB32_Premultiplied)
                patch.setDevicePixelRatio(1.0)
                patch.fill(Qt.transparent)
                with QPainter(patch) as pp:
                    for (tx, ty), tile in tiles.items():
                        pp.drawImage(tx - area.x(), ty - area.y(), tile)
                    pp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
                    pp.drawImage(0, 0, self._stroke_clip_mask.alpha_image(area))
                sx = target.width() / max(1, buf_size.width())
                sy = target.height() / max(1, buf_size.height())
                dst = QRectF(
                    target.left() + area.x() * sx,
                    target.top() + area.y() * sy,
                    area.width() * sx,
                    area.height() * sy,
                )
                painter.setOpacity(self.active_stroke_opacity())
                painter.drawImage(dst, patch)
                painter.restore()
                return
            if self._stroke_clip is not None and not self._stroke_clip.isEmpty():
                w = max(1, self._stroke_buf.size.width())
                h = max(1, self._stroke_buf.size.height())
                clip_xf = QTransform()
                clip_xf.translate(target.left(), target.top())
                clip_xf.scale(target.width() / w, target.height() / h)
                painter.setClipPath(clip_xf.map(self._stroke_clip), Qt.IntersectClip)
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
                    and self._undo[-1].annotations == self.annotations
                    and self._undo[-1].base_image.cacheKey() == target.cacheKey()
                    and sum(tile.sizeInBytes() for tile in tiles.values()) < target.sizeInBytes() // 2):
                self._undo[-1].store_patches(tile.rect().translated(x, y) for (x, y), tile in tiles.items())
            self._base_unrotated = self._base_pristine_unrotated = None
            self.base_angle = 0.0
            self.base_dirty = True
        with QPainter(target) as painter:
            self.paint_stroke(painter, QRectF(target.rect()))
        self._stroke_buf = None
        self._stroke_clip = None
        self._stroke_clip_mask = None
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
            # Векторные правки сохраняются и после возврата к нулевому углу.
            if self._base_unrotated is not None:
                self._base_dirty_before_angle = True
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

    @staticmethod
    def _annotation_bounds(obj) -> QRectF:
        """Ограничивающий прямоугольник аннотации в координатах холста с учётом поворота и обводки."""
        if isinstance(obj, TextBox):
            r = QRectF(obj.rect).adjusted(-8.0, -8.0, 8.0, 8.0)
            angle = obj.angle
        else:
            pad = max(8.0, float(obj.stroke_width) * 3.0)
            r = obj.rect().adjusted(-pad, -pad, pad, pad)
            angle = obj.angle
        if abs(angle) > 1e-4:
            c = r.center()
            xf = QTransform().translate(c.x(), c.y()).rotate(angle).translate(-c.x(), -c.y())
            return xf.mapRect(r)
        return r

    def rasterize_overlapping_annotations(self, area_canvas: QRectF, fallback_base: QImage) -> bool:
        """Умное точечное впекание: растеризовать только те аннотации активного слоя, которых коснулась область."""
        if area_canvas.isEmpty():
            return False
        if self.active_layer == "overlay" and self.overlay is not None:
            if not self.overlay.annotations:
                return False
            canvas_objs = self.overlay.canvas_objects()
            hit_indices = [i for i, obj in enumerate(canvas_objs) if self._annotation_bounds(obj).intersects(area_canvas)]
            if not hit_indices:
                return False
            hit_set = set(hit_indices)
            with QPainter(self.overlay.image) as painter:
                for i, (obj, mapping) in enumerate(self.overlay.annotations):
                    if i not in hit_set:
                        continue
                    painter.save()
                    painter.setTransform(mapping, True)
                    draw = paint_text_box if isinstance(obj, TextBox) else paint_live_shape
                    draw(painter, obj)
                    painter.restore()
            self.overlay.annotations = tuple(
                entry for i, entry in enumerate(self.overlay.annotations) if i not in hit_set
            )
            self.dirty = True
            return True

        if not self.annotations:
            return False
        hit_indices = [i for i, obj in enumerate(self.annotations) if self._annotation_bounds(obj).intersects(area_canvas)]
        if not hit_indices:
            return False
        hit_set = set(hit_indices)
        base = self.ensure_base(fallback_base)
        with QPainter(base) as painter:
            for i, obj in enumerate(self.annotations):
                if i not in hit_set:
                    continue
                draw = paint_text_box if isinstance(obj, TextBox) else paint_live_shape
                draw(painter, obj)
        self.annotations = tuple(obj for i, obj in enumerate(self.annotations) if i not in hit_set)
        self._base_unrotated = self._base_pristine_unrotated = None
        self.base_angle = 0.0
        self.base_dirty = True
        self.dirty = True
        return True

    def _transform_annotations(self, transform):
        self.annotations = tuple(_mapped_annotation(obj, transform) for obj in self.annotations)

    def erase_segment(
        self,
        p1: QPointF,
        p2: QPointF,
        fallback_base: QImage,
        *,
        clip_path: QPainterPath | None = None,
        clip_mask=None,
    ) -> None:
        if self.active_layer == "overlay" and self.overlay is not None:
            self.overlay.erase_segment(p1, p2, float(self.brush_size), clip_path=clip_path, clip_mask=clip_mask)
        else:
            base = self.ensure_base(fallback_base)
            _draw_on_qimage(base, p1, p2, float(self.brush_size), erase=True, clip_path=clip_path, clip_mask=clip_mask)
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

    def restore_segment(
        self,
        p1: QPointF,
        p2: QPointF,
        fallback_base: QImage,
        *,
        clip_path: QPainterPath | None = None,
        clip_mask=None,
    ) -> None:
        """Восстанавливающий ластик: возвращает стёртые пиксели из исходного снимка активного слоя."""
        if self.active_layer == "overlay" and self.overlay is not None:
            self.overlay.restore_segment(p1, p2, float(self.brush_size), clip_path=clip_path, clip_mask=clip_mask)
        else:
            base = self.ensure_base(fallback_base)
            if self.base_pristine is not None and not self.base_pristine.isNull():
                _restore_on_qimage(
                    base, self.base_pristine, p1, p2, float(self.brush_size),
                    clip_path=clip_path, clip_mask=clip_mask,
                )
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
        if self.active_layer == "overlay" and self.overlay is not None:
            self.push_undo(fallback_base, region_state=region_state)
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

        canvas = self.base_image
        if canvas is None or canvas.isNull():
            canvas = fallback_base
        r = crop_rect.intersected(canvas.rect())
        if r.width() < 2 or r.height() < 2:
            return False, ""
        self.push_undo(fallback_base, region_state=region_state)
        base = self.ensure_base(fallback_base)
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

    def flatten_with_annotation(
        self,
        fallback_base: QImage,
        obj: TextBox | LiveShape | None,
        index: int | None = None,
    ) -> QImage:
        """Склеить слои с временной (незафиксированной) аннотацией, не меняя состояние и стек Undo."""
        overlay = self.overlay if self.active_layer == "overlay" else None
        if overlay is not None:
            ov_objects = list(overlay.annotations)
            if obj is None:
                if index is not None:
                    ov_objects.pop(index)
            else:
                entry = (obj.copy(), overlay.canvas_to_pixels())
                if index is None:
                    ov_objects.append(entry)
                else:
                    ov_objects[index] = entry
            ov_copy = overlay.copy()
            ov_copy.annotations = tuple(ov_objects)
            return self._flatten_layers(self.current_base(fallback_base), ov_copy)

        base_objects = list(self.annotations)
        if obj is None:
            if index is not None:
                base_objects.pop(index)
        else:
            if index is None:
                base_objects.append(obj.copy())
            else:
                base_objects[index] = obj.copy()
        src = self.base_image if self.base_image is not None else fallback_base
        if src.isNull():
            return QImage(src)
        rendered = src.convertToFormat(QImage.Format_ARGB32_Premultiplied) if self.base_image is None else QImage(src)
        with QPainter(rendered) as painter:
            for item in base_objects:
                draw = paint_text_box if isinstance(item, TextBox) else paint_live_shape
                draw(painter, item)
        return self._flatten_layers(rendered, self.overlay)

    def flatten(self, fallback_base: QImage) -> QImage:
        """Склеить базовый и верхний слой в одно изображение, сохраняя детализацию вставки и ICC."""
        return self._flatten_layers(self.current_base(fallback_base), self.overlay)

    @staticmethod
    def _flatten_layers(base: QImage, ov: OverlayLayer | None) -> QImage:
        if base.isNull():
            return base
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

