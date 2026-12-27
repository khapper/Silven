"""Координатор инструментов областей (RegionTools): композиция SelectionState, ColorAreaTool и LassoSelectionTool."""
from __future__ import annotations

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QTransform

from ...photo_algorithms.edges import clear_distance_cache, erase_background
from ..ports import RegionViewHost
from .color_tool import COLOR_REGION_TOOLS, LIVE_PREVIEW_COLOR_TOOLS, ColorAreaTool
from .lasso_tool import LassoSelectionTool
from .painter import RegionOverlayPainter
from .selection_state import SelectionState
from .worker import ColorEraseOperation, RegionJobRunner, _RegionRequest


class RegionTools(QObject):
    """Тонкий фасад-координатор инструментов областей с разделением данных выделения и логики инструментов."""

    _finished = Signal(object, object)

    def __init__(self, host: RegionViewHost, *, color_eraser: ColorEraseOperation = erase_background):
        super().__init__(host.as_widget())
        self.host = host
        self.state = SelectionState()
        self.runner = RegionJobRunner(self)
        self._painter = RegionOverlayPainter()
        self.color_tool = ColorAreaTool(
            host,
            self.state,
            owner_qobject=self,
            submit_fn=self._submit,
            has_active_job_fn=self.has_active_job,
            cancel_fn=self._cancel_job,
            select_fn=self._select,
            clear_all_fn=self.clear,
            sample_source_fn=self._sample_source,
            color_eraser=color_eraser,
        )
        self.lasso_tool = LassoSelectionTool(
            host,
            self.state,
            submit_fn=self._submit,
            cancel_fn=self._cancel_job,
            has_active_job_fn=self.has_active_job,
            source_fn=self.source,
            region_scale_fn=self.region_scale,
            layer_scale_fn=self._layer_scale,
            select_fn=self._select,
            clear_all_fn=self.clear,
            clear_cache_fn=self._painter.clear_cache,
            paint_fragment_fn=self._painter.paint_fragment,
        )
        self._finished.connect(self._receive, Qt.QueuedConnection)
        self.clear()

    # --- свойства-делегаты для совместимости с RegionOverlayPainter, PhotoView и тестами ---
    @property
    def selection(self) -> QPainterPath:
        return self.state.selection

    @selection.setter
    def selection(self, value: QPainterPath) -> None:
        self.state.selection = value

    @property
    def mask(self):
        return self.state.mask

    @mask.setter
    def mask(self, value) -> None:
        self.state.mask = value

    @property
    def frame(self):
        return self.state.frame

    @frame.setter
    def frame(self, value) -> None:
        self.state.frame = value

    @property
    def drag(self):
        return self.state.drag

    @drag.setter
    def drag(self, value) -> None:
        self.state.drag = value

    @property
    def background(self) -> QImage | None:
        return self.state.background

    @background.setter
    def background(self, value: QImage | None) -> None:
        self.state.background = value

    @property
    def original_path(self) -> QPainterPath | None:
        return self.state.original_path

    @original_path.setter
    def original_path(self, value: QPainterPath | None) -> None:
        self.state.original_path = value

    @property
    def previous_selection(self) -> QPainterPath:
        return self.state.previous_selection

    @previous_selection.setter
    def previous_selection(self, value: QPainterPath) -> None:
        self.state.previous_selection = value

    @property
    def combine(self):
        return self.state.combine

    @combine.setter
    def combine(self, value) -> None:
        self.state.combine = value

    @property
    def tolerance(self) -> int:
        return self.color_tool.tolerance

    @tolerance.setter
    def tolerance(self, value: int) -> None:
        self.color_tool.tolerance = value

    @property
    def contiguous(self) -> bool:
        return self.color_tool.contiguous

    @contiguous.setter
    def contiguous(self, value: bool) -> None:
        self.color_tool.contiguous = value

    @property
    def anti_alias(self) -> bool:
        return self.color_tool.anti_alias

    @anti_alias.setter
    def anti_alias(self, value: bool) -> None:
        self.color_tool.anti_alias = value

    @property
    def erase_opacity(self) -> int:
        return self.color_tool.erase_opacity

    @erase_opacity.setter
    def erase_opacity(self, value: int) -> None:
        self.color_tool.erase_opacity = value

    @property
    def sample_all_layers(self) -> bool:
        return self.color_tool.sample_all_layers

    @sample_all_layers.setter
    def sample_all_layers(self, value: bool) -> None:
        self.color_tool.sample_all_layers = value

    @property
    def sample_size(self) -> int:
        return self.color_tool.sample_size

    @sample_size.setter
    def sample_size(self, value: int) -> None:
        self.color_tool.sample_size = value

    @property
    def bound(self):
        return self.color_tool.bound

    @bound.setter
    def bound(self, value) -> None:
        self.color_tool.bound = value

    @property
    def preview(self) -> QImage:
        return self.color_tool.preview

    @preview.setter
    def preview(self, value: QImage) -> None:
        self.color_tool.preview = value

    @property
    def seed(self):
        return self.color_tool.seed

    @seed.setter
    def seed(self, value) -> None:
        self.color_tool.seed = value

    @property
    def _color_timer(self):
        return self.color_tool.timer

    @property
    def stroke(self):
        return self.lasso_tool.stroke

    @stroke.setter
    def stroke(self, value) -> None:
        self.lasso_tool.stroke = value

    @property
    def live_outline(self):
        return self.lasso_tool.live_outline

    @live_outline.setter
    def live_outline(self, value) -> None:
        self.lasso_tool.live_outline = value

    @property
    def polygon_tip(self):
        return self.lasso_tool.polygon_tip

    @polygon_tip.setter
    def polygon_tip(self, value) -> None:
        self.lasso_tool.polygon_tip = value

    @property
    def magnetic_points(self) -> bool:
        return self.lasso_tool.magnetic_points

    @magnetic_points.setter
    def magnetic_points(self, value: bool) -> None:
        self.lasso_tool.magnetic_points = value

    @property
    def _segments(self):
        return self.lasso_tool.segments

    @property
    def _tip_path(self):
        return self.lasso_tool.tip_path

    @property
    def hovered_anchor(self) -> int | None:
        return self.lasso_tool.hovered_anchor

    @property
    def closing_hover(self) -> bool:
        return self.lasso_tool.closing_hover

    @property
    def _request(self) -> _RegionRequest | None:
        return self.runner.request

    @property
    def _outline_cache(self):
        return self._painter.outline_cache

    @_outline_cache.setter
    def _outline_cache(self, value) -> None:
        self._painter.outline_cache = value

    @property
    def display_image(self) -> QImage:
        if self.state.drag and self.state.background is not None:
            return self.state.background
        return self.color_tool.display_image

    def has_color_preview(self) -> bool:
        return self.host.editor.tool in LIVE_PREVIEW_COLOR_TOOLS and self.color_tool.has_pending()

    # --- базовое состояние и координаты слоя -------------------------------------
    def has_active_job(self) -> bool:
        return self.runner.request is not None

    def _cancel_job(self) -> None:
        self.color_tool.timer.stop()
        self.runner.cancel()

    def clear(self) -> None:
        self._painter.clear_cache()
        self._cancel_job()
        self.color_tool.preview = QImage()
        self.color_tool.seed = None
        clear_distance_cache()
        self.state.clear()
        self.lasso_tool.clear()

    def clear_preview(self) -> None:
        self.color_tool.clear_preview()

    def mark_selection_committed(self) -> None:
        self.state.mark_committed()

    def snapshot_state(self, **kwargs) -> dict:
        return self.state.snapshot_state(**kwargs)

    def restore_state(self, state: dict) -> None:
        self.clear()
        self.state.restore_state(state)
        self.host.emit_changed()
        self.host.update()

    def _sample_source(self, fallback_base: QImage) -> QImage | None:
        """Видимый композит (Base + аннотации + Layer 2) в координатной сетке активного слоя."""
        editor = self.host.editor
        overlay = editor.overlay
        if overlay is None or overlay.image.isNull() or overlay.rect.width() <= 0 or overlay.rect.height() <= 0:
            return None
        base = editor.current_base(fallback_base)
        if base.isNull():
            return None
        # Строим композит строго в размере base, чтобы координаты совпадали 1:1.
        comp = QImage(base.size(), QImage.Format_ARGB32_Premultiplied)
        comp.setDevicePixelRatio(1.0)
        comp.fill(Qt.transparent)
        with QPainter(comp) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.drawImage(comp.rect(), base)
            painter.translate(overlay.rect.center())
            if abs(overlay.angle) > 1e-4:
                painter.rotate(overlay.angle)
            target = QRectF(
                -overlay.rect.width() * 0.5,
                -overlay.rect.height() * 0.5,
                overlay.rect.width(),
                overlay.rect.height(),
            )
            painter.drawImage(target, overlay.image)
            overlay.paint_annotations(painter, target)
        if editor.active_layer != "overlay":
            return comp
        # Для Layer 2 переносим композит в локальную пиксельную сетку overlay.image.
        ov_img = overlay.image
        mapped = QImage(ov_img.size(), QImage.Format_ARGB32_Premultiplied)
        mapped.setDevicePixelRatio(1.0)
        mapped.fill(Qt.transparent)
        to_canvas = (
            QTransform()
            .translate(overlay.rect.center().x(), overlay.rect.center().y())
            .rotate(overlay.angle)
            .translate(-overlay.rect.width() * 0.5, -overlay.rect.height() * 0.5)
            .scale(overlay.rect.width() / max(1, ov_img.width()), overlay.rect.height() / max(1, ov_img.height()))
        )
        inv, ok = to_canvas.inverted()
        if not ok:
            return None
        with QPainter(mapped) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.setTransform(inv)
            painter.drawImage(0, 0, comp)
        return mapped

    def source(self) -> QImage:
        editor = self.host.editor
        overlay = editor.overlay if editor.active_layer == "overlay" else None
        if overlay is not None:
            return overlay.image
        base = editor.base_image
        return base if base is not None else self.host.image

    def _point(self, base_point: QPointF) -> QPointF:
        editor = self.host.editor
        if editor.active_layer == "overlay" and editor.overlay is not None:
            point, _ = editor.overlay.map_to_layer(base_point)
            return point
        return base_point

    def _layer_scale(self) -> float:
        editor = self.host.editor
        if editor.active_layer == "overlay" and editor.overlay is not None:
            _, scale = editor.overlay.map_to_layer(QPointF())
            return scale
        return 1.0

    def region_scale(self) -> float:
        return max(0.001, self.host.camera.scale() / self._layer_scale())

    def fragment_transform(self) -> QTransform:
        return self.state.fragment_transform()

    # --- жизненный цикл при смене инструмента ------------------------------------
    def on_tool_changed(self, prev_tool: str, new_tool: str) -> None:
        if prev_tool == new_tool:
            return
        if new_tool == "eyedropper" and prev_tool in ("magic_recolor", "fill"):
            self._cancel_job()
            return
        if prev_tool == "eyedropper" and new_tool in ("magic_recolor", "fill"):
            self.refresh_color_preview()
            return
        if self.state.drag is not None:
            self.state.drag.restore(self.state.frame)
            self.state.drag = None
        if prev_tool in COLOR_REGION_TOOLS or prev_tool == "eyedropper":
            self.color_tool.clear_preview()
        elif self.has_active_job():
            self._cancel_job()
        self.lasso_tool.on_tool_changed(prev_tool, new_tool)
        self.host.update()

    # --- публичные операции выделения и настройки --------------------------------
    def set_manual_straight(self, on: bool) -> None:
        self.lasso_tool.set_manual_straight(on)

    def can_edit_vertices(self) -> bool:
        return self.lasso_tool.can_edit_vertices()

    def editable_anchors(self) -> list[QPointF]:
        return self.lasso_tool.editable_anchors()

    def set_tolerance(self, value: int) -> None:
        self.color_tool.set_tolerance(value)

    def set_contiguous(self, value: bool) -> None:
        self.color_tool.set_contiguous(value)

    def set_anti_alias(self, value: bool) -> None:
        self.color_tool.set_anti_alias(value)

    def set_erase_opacity(self, value: int) -> None:
        self.color_tool.set_erase_opacity(value)

    def set_sample_all_layers(self, value: bool) -> None:
        self.color_tool.set_sample_all_layers(value)

    def set_sample_size(self, value: int) -> None:
        self.color_tool.set_sample_size(value)

    def set_bound(self, value) -> None:
        self.color_tool.set_bound(value)

    def refresh_color_preview(self) -> None:
        self.color_tool.refresh_color_preview()

    def finish_polygon(self) -> None:
        self.lasso_tool.finish_polygon()

    def outline_path(self) -> QPainterPath:
        return self.lasso_tool.outline_path()

    def heal_screen_diameter(self) -> float:
        return self.lasso_tool.heal_width() * self.region_scale()

    def heal_path(self) -> QPainterPath:
        return self.lasso_tool.heal_path()

    def _select(self, path: QPainterPath, *, mask=None) -> None:
        self.state.apply_path(path, mask=mask)
        self.host.show_hint("Drag inside to move • Corners resize • Outside corners rotate")
        self.host.emit_changed()
        self.host.update()

    def select_all(self) -> None:
        self.clear()
        path = QPainterPath()
        path.addRect(QRectF(self.source().rect()))
        self._select(path)

    def copy_selection(self) -> QImage:
        return self.state.copy_image(self.source(), self._painter.paint_fragment)

    def fill_selection(self, color: QColor | None = None, opacity: float | None = None) -> bool:
        ed = self.host.editor
        res = self.state.build_fill_result(
            self.source(),
            self._painter.paint_fragment,
            color if color is not None else ed.brush_color,
            ed.brush_opacity if opacity is None else opacity,
        )
        if res is None:
            return False
        result, before_state = res
        self.clear_preview()
        self.host.apply_region_result(result, region_state=before_state)
        self.host.show_hint("Selection filled")
        return True

    def delete_selection(self, *, outside: bool = False) -> bool:
        res = self.state.build_delete_result(self.source(), outside=outside)
        if res is None:
            return False
        self.clear()
        result, before_state = res
        self.host.apply_region_result(result, region_state=before_state)
        return True

    def accept_preview(self) -> bool:
        return self.color_tool.accept_preview()

    # --- диспетчеризация ввода по активному инструменту --------------------------
    def hover(self, base_point: QPointF, modifiers=Qt.NoModifier) -> None:
        tool = self.host.editor.tool
        if tool in COLOR_REGION_TOOLS:
            if tool == "magic_wand":
                self.lasso_tool.hover(self._point(base_point))
            else:
                self.lasso_tool.closing_hover = False
                self.lasso_tool.hovered_anchor = None
                self.color_tool.hover()
            return
        self.lasso_tool.hover(self._point(base_point))

    def press(self, base_point: QPointF, modifiers=Qt.NoModifier) -> None:
        point = self._point(base_point)
        source = self.source()
        tool = self.host.editor.tool
        if tool in COLOR_REGION_TOOLS:
            if tool == "magic_wand" and not (modifiers & (Qt.ShiftModifier | Qt.AltModifier)):
                hit = self.state.hit(point, self.region_scale())
                if hit:
                    self.color_tool.clear_preview()
                    self.state.begin_fragment_drag(source, point, hit)
                    return
            self.color_tool.press(point, source, modifiers)
            return
        self.lasso_tool.press(point, source, modifiers)

    def move(self, base_point: QPointF, modifiers=Qt.NoModifier) -> None:
        self.lasso_tool.move(self._point(base_point), self.source(), modifiers)

    def release(self, base_point: QPointF, modifiers=Qt.NoModifier) -> None:
        self.lasso_tool.release(self._point(base_point), self.source(), modifiers)

    def has_pending_edit(self) -> bool:
        return (
            self.lasso_tool.has_pending()
            or self.state.drag is not None
            or self.color_tool.has_pending()
            or self.has_active_job()
            or (not self.state.selection_committed and not self.state.is_empty())
        )

    def undo_pending(self) -> bool:
        if self.lasso_tool.undo_pending():
            return True
        if self.has_color_preview():
            self.color_tool.clear_preview()
            self.host.show_hint("Cancelled")
            self.host.emit_changed()
            self.host.update()
            return True
        previous = self.state.previous_selection
        self.clear()
        if not previous.isEmpty():
            self._select(previous)
        else:
            self.host.show_hint("Cancelled")
            self.host.emit_changed()
            self.host.update()
        return True

    def handle_key(self, name: str) -> bool:
        was_stroking = self.lasso_tool.stroke is not None
        if self.lasso_tool.handle_key(name):
            return True
        if was_stroking and name == "BS" and not self.lasso_tool.stroke:
            self.lasso_tool.stroke = None
            return self.undo_pending()
        if self.color_tool.handle_key(name, has_active_job=self.has_active_job()):
            return True
        if name in ("ENTER", "Ctrl+d") and not self.state.is_empty():
            self.clear()
            self.host.emit_changed()
            self.host.update()
            return True
        if name in ("Alt+BS", "Alt+BACKSPACE") and not self.state.is_empty():
            return self.fill_selection()
        if name == "DEL":
            return self.delete_selection()
        if name == "Shift+DEL":
            return self.delete_selection(outside=True)
        if name == "ESC" and (
            self.color_tool.has_pending()
            or not self.state.is_empty()
            or self.lasso_tool.has_draft_or_stroke()
            or self.has_active_job()
        ):
            self.clear()
            self.host.show_hint("Cancelled")
            self.host.emit_changed()
            self.host.update()
            return True
        return False

    # --- фоновые задачи и отрисовка ----------------------------------------------
    def _submit(self, operation, *args, segment=None) -> None:
        self.color_tool.timer.stop()
        source = self.source()
        editor = self.host.editor
        updating_wand = editor.tool == "magic_wand" and not self.state.is_empty()
        if segment is None and not updating_wand and self.color_tool.display_image.isNull():
            self.host.show_hint("Processing region…")
        self.runner.submit(source, editor.tool, editor.active_layer, operation, *args, segment=segment)
        if segment is None:
            self.host.emit_changed()

    def _receive(self, request: _RegionRequest, result: object) -> None:
        if not self.runner.accept(request):
            return
        source = self.source()
        editor = self.host.editor
        if (
            request.image_key != source.cacheKey()
            or request.tool != editor.tool
            or request.layer != editor.active_layer
        ):
            return
        if request.segment is not None:
            self.lasso_tool.segment_ready(request.segment, result)
            return
        if self.color_tool.receive(result, source):
            return
        if isinstance(result, QPainterPath) and editor.tool == "magnetic_lasso":
            if result.isEmpty():
                self.host.show_hint("No matching region")
                self.host.emit_changed()
                return
            self._select(result)
            return
        if not isinstance(result, QImage) or result.isNull() or result.size() != source.size():
            self.host.show_hint("No matching region or usable surrounding pixels")
        else:
            self.host.apply_region_result(result)
        self.host.emit_changed()
        self.host.update()

    def paint(self, painter: QPainter, target: QRectF) -> None:
        self._painter.paint(self, painter, target)
