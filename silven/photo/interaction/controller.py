"""Координатор интерактива PhotoView: мышь, клавиатура, режимы ввода и диспетчеризация сессий."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from ... import shortcuts
from ...keys import key_name, modifier_name, wheel_name
from ...photo_algorithms import REGION_TOOLS
from ..draw import DRAW_TOOLS, SHAPE_TOOLS
from ..ports import PhotoInteractionHost
from .crop import CropController
from .strokes import StrokeController
from .tool_specs import (
    apply_tool_cursor,
    is_editor_action_tool,
    is_paint_cursor_tool,
    record_last_tool,
    spec_for,
    tool_hint,
)
from .transform_session import LayerTransformController


class PhotoInteractionController:
    """Координирует ввод мыши/клавиатуры, hold-модификаторы, историю undo/redo и сессии инструментов."""

    def __init__(self, host: PhotoInteractionHost) -> None:
        self.host = host
        self.crop = CropController(host)
        self.strokes = StrokeController(host)
        self.transform = LayerTransformController(host)

        self.drag: tuple[QPointF, QPointF] | None = None
        self._win_drag_origin: QPoint | None = None
        self.hover_pos: QPointF | None = None
        self.space_pan = False
        self._held_straight_keys: set[str] = set()
        self._held_pick_keys: set[str] = set()
        self._held_compare_keys: set[str] = set()
        self._compare_button_held = False
        self._quick_pick_dragging = False
        self._quick_pick_picked = False
        self._quick_pick_prev_color: QColor | None = None
        self._size_preview_timer = QTimer(host.as_widget(), singleShot=True, interval=450)
        self._size_preview_timer.timeout.connect(host.update)
        self._eyedropper_return_tool = "brush"

    # --- публичные свойства-делегаты для PhotoView / PhotoCanvasPainter / тестов ---
    @property
    def cropping(self) -> bool:
        return self.crop.cropping

    @cropping.setter
    def cropping(self, value: bool) -> None:
        self.crop.cropping = value

    @property
    def crop_rect(self) -> QRectF | None:
        return self.crop.crop_rect

    @crop_rect.setter
    def crop_rect(self, value: QRectF | None) -> None:
        self.crop.crop_rect = value

    @property
    def layer_drag(self):
        return self.transform.layer_drag

    @layer_drag.setter
    def layer_drag(self, value) -> None:
        self.transform.layer_drag = value

    @property
    def base_turn(self):
        return self.transform.base_turn

    @base_turn.setter
    def base_turn(self, value) -> None:
        self.transform.base_turn = value

    # --- состояние для коллабораторов --------------------------------------------
    def is_stroking(self) -> bool:
        return self.strokes.is_active()

    def is_size_preview_active(self) -> bool:
        return self._size_preview_timer.isActive()

    def clear_pre_crop_state(self) -> None:
        self.crop.clear_pre_crop_state()

    def sync_pan_after_zoom(self, raw_anchor: QPointF | None, center: QPointF) -> None:
        if self.drag is not None:
            self.drag = (raw_anchor if raw_anchor is not None else self.drag[0], center)

    def reset_interaction(self) -> None:
        """Сбросить зажатое перетаскивание или рамку (напр., при переключении режима)."""
        h = self.host
        self.drag = None
        self._win_drag_origin = None
        self.space_pan = False
        self._held_compare_keys.clear()
        self._compare_button_held = False
        self.crop.reset_gesture()
        self.strokes.reset_gesture()
        self.transform.reset_gesture()
        h.annotations.discard_pending_draw()
        h.clear_regions()
        if not self.crop.cropping and not is_paint_cursor_tool(h.active_tool):
            h.unsetCursor()

    # --- выбор инструмента, размер и слои ----------------------------------------
    def set_tool(self, tool: str) -> None:
        h = self.host
        if tool == h.active_tool:
            h.emit_changed()
            return
        if self.transform.is_active():
            self.finish_transform(cancel=True)
        if h.image.isNull():
            return
        self.finish_stroke()
        picking = tool == "eyedropper" or (h.active_tool == "eyedropper" and tool == self._eyedropper_return_tool)
        if not picking:
            h.annotations.commit_pending_draw()
        self.end_space_pan()
        if tool == "crop":
            self.start_crop()
            return
        prev_tool = h.active_tool
        self.crop.clear_pre_crop_state()
        if self.crop.cropping:
            self.cancel_crop()
        if tool == "move":
            if h.editor.overlay is None:
                tool = "view"
            elif h.editor.active_layer != "overlay":
                h.clear_regions()
                h.editor.active_layer = "overlay"
        regions = h.regions_if_created()
        h.editor.tool = tool
        if regions is not None:
            regions.on_tool_changed(prev_tool, tool)
        record_last_tool(h.editor, tool)
        if tool == "eyedropper":
            self._eyedropper_return_tool = (
                prev_tool if prev_tool in (*DRAW_TOOLS, *SHAPE_TOOLS, "text", "fill", "magic_recolor")
                else h.editor.last_draw_tool
            )
        if spec_for(tool).opens_editor:
            h.editor.open = True
        apply_tool_cursor(h, tool)
        hint = tool_hint(tool, magnetic_lasso_hint=self.magnetic_lasso_hint)
        h.show_hint(hint)
        h.emit_changed()
        h.update()

    def set_active_layer(self, layer: str) -> None:
        h = self.host
        if layer == "overlay" and h.editor.overlay is None:
            layer = "base"
        if layer == h.editor.active_layer:
            h.emit_changed()
            return
        if self.crop.cropping:
            self.cancel_crop()
        if self.transform.is_active():
            self.finish_transform(cancel=True)
        self.finish_stroke()
        h.annotations.commit_pending_draw()
        h.clear_regions()
        h.editor.active_layer = layer
        if layer == "overlay" and h.active_tool == "view":
            h.editor.tool = "move"
        if layer == "base" and h.active_tool == "move":
            h.editor.tool = "view"
        self.restore_tool_cursor()
        h.emit_changed()
        h.update()

    def step_tool_size(self, delta: int) -> None:
        h = self.host
        if h.active_tool in SHAPE_TOOLS:
            h.set_shape_width(h.editor.shape_width + delta)
            self._size_preview_timer.start()
        elif h.active_tool == "text":
            st = h.editor.text_style.copy()
            st.font_size = max(6, min(999, st.font_size + delta * 2))
            h.set_text_style(st)
        else:
            h.set_brush_size(h.editor.brush_size + delta)
            self._size_preview_timer.start()

    # --- история правок (undo / redo) --------------------------------------------
    def _pending_edit(self) -> bool:
        regions = self.host.regions_if_created()
        return (
            self.transform.is_active()
            or self.crop.has_pending()
            or self.host.annotations.has_pending_draw()
            or (regions is not None and regions.has_pending_edit())
        )

    def _blocking_redo(self) -> bool:
        regions = self.host.regions_if_created()
        return (
            self.transform.is_active()
            or self.crop.has_pending()
            or self.host.annotations.has_pending_draw()
            or (
                regions is not None
                and (
                    regions.drag is not None
                    or regions.stroke is not None
                    or regions.seed is not None
                    or regions.has_active_job()
                    or not regions.preview.isNull()
                )
            )
        )

    def can_undo_edit(self) -> bool:
        ann = self.host.annotations
        if ann.text_edit is not None:
            return ann.text_edit.document().isUndoAvailable()
        editor = self.host.editor_if_created()
        return self._pending_edit() or (editor is not None and editor.can_undo())

    def can_redo_edit(self) -> bool:
        ann = self.host.annotations
        if ann.text_edit is not None:
            return ann.text_edit.document().isRedoAvailable()
        editor = self.host.editor_if_created()
        return editor is not None and not self._blocking_redo() and editor.can_redo()

    def undo_edit(self, *, redo: bool = False) -> bool:
        h = self.host
        ann = h.annotations
        if ann.text_edit is not None:
            if redo:
                ann.text_edit.redo()
            else:
                ann.text_edit.undo()
            ann.text_edit.setFocus()
            return True
        # Отменяем видимый незавершённый жест, не трогая стек пиксельной истории.
        if redo:
            if self._blocking_redo():
                return False
        elif ann.can_commit_new_shape():
            # Готовая фигура должна возвращаться по Redo, даже если не нажали Enter.
            ann.commit_live_shape()
        elif self._pending_edit():
            if self.transform.is_active():
                self.finish_transform(cancel=True)
            elif self.crop.has_pending():
                self.cancel_crop()
            elif ann.has_pending_draw():
                ann.discard_pending_draw()
                self.restore_tool_cursor()
            else:
                return h.regions.undo_pending()
            return True
        editor = h.editor_if_created()
        if editor is None:
            return False
        if self.strokes.is_active():
            if redo:
                return False
            self.finish_stroke()
        old_size = h.image.size()
        old_angle = editor.base_angle
        cur_region = h.snapshot_region()
        ok = (
            editor.redo(current_region_state=cur_region)
            if redo
            else editor.undo(current_region_state=cur_region)
        )
        if not ok:
            return False
        self.strokes.clear_last()
        region_state = getattr(editor, "last_region_state", None)
        if region_state is not None:
            h.regions.restore_state(region_state)
        else:
            h.clear_regions()
        h.sync_base_image()
        if not h.image.isNull() and h.image.size() != old_size:
            if h.camera.fit:
                h.camera.fit_view()
            else:
                if editor.base_angle != old_angle:
                    h.camera.shift_center(
                        QPointF(
                            h.image.width() - old_size.width(),
                            h.image.height() - old_size.height(),
                        ) / 2
                    )
                h.camera.clamp()
        self.restore_tool_cursor()
        h.show_hint("Redone" if redo else "Undone")
        h.emit_changed()
        h.update()
        return True

    # --- делегаты кропа, мазков и трансформации -----------------------------------
    def start_crop(self) -> None:
        if self.crop.cropping:
            return
        if self.transform.is_active():
            self.finish_transform(cancel=True)
        self.finish_stroke()
        self.host.annotations.commit_pending_draw()
        self.end_space_pan()
        self.crop.start()

    def cancel_crop(self) -> None:
        self.crop.cancel()

    def finish_crop(self) -> None:
        self.crop.finish()

    def finish_stroke(self) -> bool:
        return self.strokes.finish()

    def base_frame(self):
        return self.transform.base_frame()

    def finish_transform(self, *, cancel: bool = False) -> None:
        self.transform.finish(cancel=cancel, finish_stroke=self.finish_stroke)

    # --- модификаторы (прямая магнитного лассо, quick-eyedropper, space pan) ------
    def _binding_list(self, action: str) -> list[str]:
        bindings = self.host.photo_shortcut_bindings()
        if isinstance(bindings, dict) and action in bindings:
            return list(bindings[action])
        act = next((a for a in shortcuts.PHOTO_ACTIONS if a.id == action), None)
        return list(act.default) if act is not None else []

    def _is_binding_held(self, bindings: list[str], held_keys: set[str], modifiers=None) -> bool:
        mods = QApplication.keyboardModifiers() if modifiers is None else modifiers
        for b in bindings:
            if b == "ALT" and (mods & Qt.AltModifier):
                return True
            if b == "CTRL" and (mods & Qt.ControlModifier):
                return True
            if b == "SHIFT" and (mods & Qt.ShiftModifier):
                return True
            if b in held_keys:
                return True
        return False

    def magnetic_lasso_hint(self) -> str:
        binds = self._binding_list("magnetic_lasso_straight")
        key_txt = shortcuts.display(binds[0]) if binds else ""
        if key_txt:
            return f"Click anchors · {key_txt} — straight line · Backspace to undo · Enter to close"
        return "Click anchors · Backspace to undo · Enter to close"

    def _is_straight_held(self, modifiers=None) -> bool:
        return self._is_binding_held(
            self._binding_list("magnetic_lasso_straight"),
            self._held_straight_keys,
            modifiers,
        )

    def _can_quick_pick(self) -> bool:
        h = self.host
        if h.image.isNull() or self.space_pan or self.crop.cropping:
            return False
        if h.annotations.is_text_edit_focused():
            return False
        return h.active_tool in ("brush", "highlighter", "soft_brush", "fill", "magic_recolor", *SHAPE_TOOLS, "text")

    def is_quick_pick_held(self, modifiers=None, *, allow_picked: bool = False) -> bool:
        if not self._can_quick_pick():
            return False
        if self._quick_pick_picked and not allow_picked:
            return False
        return self._is_binding_held(
            self._binding_list("quick_eyedropper"),
            self._held_pick_keys,
            modifiers,
        )

    def _can_compare_original(self) -> bool:
        h = self.host
        if h.original.isNull() or not (h.has_edits or h.rotation):
            return False
        if h.annotations.is_text_edit_focused():
            return False
        return True

    def is_comparing_original(self, modifiers=None) -> bool:
        if not self._can_compare_original():
            return False
        if self._compare_button_held:
            return True
        return self._is_binding_held(
            self._binding_list("compare_original"),
            self._held_compare_keys,
            modifiers,
        )

    def set_compare_original(self, active: bool) -> None:
        want = bool(active) and self._can_compare_original()
        if want == self._compare_button_held:
            return
        self._compare_button_held = want
        self.host.update()

    def restore_tool_cursor(self) -> None:
        apply_tool_cursor(
            self.host,
            self.host.active_tool,
            space_pan=self.space_pan,
            quick_pick=self.is_quick_pick_held(),
            cropping=self.crop.cropping,
        )

    def end_space_pan(self) -> None:
        if not self.space_pan:
            return
        self.space_pan = False
        self.drag = None
        self.restore_tool_cursor()
        self.host.update()

    def _begin_pan(self, pos: QPointF) -> None:
        self.drag = (pos, QPointF(self.host.camera.center))
        self.host.setCursor(Qt.ClosedHandCursor)
        self.host.update()

    def _begin_quick_pick(self, screen_pos: QPointF) -> None:
        h = self.host
        picked = h.editor.pick_color(h.camera.to_image(screen_pos), h.image)
        self._quick_pick_dragging = True
        self._quick_pick_picked = False
        self._quick_pick_prev_color = QColor(h.editor.brush_color)
        if picked is not None:
            h.set_brush_color(picked, remember=False)

    def _finish_quick_pick(self) -> None:
        h = self.host
        self._quick_pick_dragging = False
        self._quick_pick_picked = True
        prev = self._quick_pick_prev_color
        self._quick_pick_prev_color = None
        cur = h.editor.brush_color
        if prev is not None and prev.isValid() and prev.name().lower() != cur.name().lower():
            h.editor.prev_brush_color = QColor(prev)
        h.editor.remember_color(cur)
        h.show_hint(f"Picked {cur.name().upper()}")
        self.restore_tool_cursor()
        h.emit_changed()
        h.update()

    # --- события мыши -------------------------------------------------------------
    def wheel_event(self, e) -> None:
        h = self.host
        if self.transform.is_active():
            e.accept()
            return
        dy = e.angleDelta().y()
        if not dy:
            return
        wname = wheel_name(e)
        if (
            (is_paint_cursor_tool(h.active_tool) or h.active_tool in ("text", *SHAPE_TOOLS))
            and (e.modifiers() & Qt.ShiftModifier)
            and not (wname and h.has_owner_shortcut(wname))
        ):
            self.step_tool_size(4 if dy > 0 else -4)
            return
        if wname and h.run_owner_shortcut(wname):
            e.accept()
            return
        factor = 1.15 ** (dy / 120)
        h.camera.zoom_at(factor, e.position())

    def mouse_press(self, e) -> bool:
        h = self.host
        if e.button() == Qt.MiddleButton:
            self._begin_pan(e.position())
            e.accept()
            return True
        if e.button() == Qt.LeftButton:
            self._mouse_press_left(e)
            e.accept()
            return True
        if e.button() == Qt.BackButton:
            h.step(-1)
        elif e.button() == Qt.ForwardButton:
            h.step(+1)
        return False

    def _mouse_press_left(self, e) -> None:
        h = self.host
        pos = e.position()
        mods = e.modifiers()
        if self.crop.cropping:
            self.crop.begin_press(pos)
            return
        if self.space_pan:
            self._begin_pan(pos)
            return
        if self.is_quick_pick_held(mods, allow_picked=True):
            self._begin_quick_pick(pos)
            return
        if h.active_tool in REGION_TOOLS:
            h.regions.set_manual_straight(self._is_straight_held(mods))
            h.regions.press(h.camera.to_image(pos), mods)
            h.emit_changed()
            h.update()
            return
        if h.active_tool == "eyedropper" and not h.image.isNull():
            picked = h.editor.pick_color(h.camera.to_image(pos), h.image)
            if picked is not None:
                h.set_brush_color(picked)
                h.show_hint(f"Picked {picked.name().upper()}")
            self.set_tool(self._eyedropper_return_tool or "brush")
            return
        if not self.space_pan and not h.image.isNull():
            if h.active_tool in DRAW_TOOLS:
                self.strokes.begin_draw(pos)
                return
            if h.active_tool in SHAPE_TOOLS:
                if h.annotations.begin_shape_press(h.camera.to_image(pos), h.active_tool):
                    return
            elif h.active_tool == "text":
                if h.annotations.begin_text_press(pos, h.camera.to_image(pos), bool(mods & Qt.ShiftModifier)):
                    return
            elif h.active_tool in ("eraser", "restore"):
                self.strokes.begin_erase(pos, mods)
                return
        if h.editing and h.active_tool in ("move", "view") and not self.space_pan:
            if not self.transform.begin_press(pos, space_pan=self.space_pan):
                self._begin_pan(pos)
            return
        if h.can_drag_window():
            self._win_drag_origin = e.globalPosition().toPoint()
        else:
            self._begin_pan(pos)

    def mouse_move(self, e) -> None:
        h = self.host
        previous = self.hover_pos or e.position()
        self.hover_pos = e.position()
        if self._quick_pick_dragging and (e.buttons() & Qt.LeftButton) and not h.image.isNull():
            picked = h.editor.pick_color(h.camera.to_image(e.position()), h.image)
            if picked is not None:
                h.set_brush_color(picked, remember=False)
            h.update()
            e.accept()
            return
        if (h.active_tool == "eyedropper" or self.is_quick_pick_held(e.modifiers())) and not h.image.isNull():
            h.update()
        if self.is_size_preview_active() and h.active_tool in SHAPE_TOOLS:
            h.update()
        if self.space_pan and self.drag is None:
            return
        if h.active_tool in REGION_TOOLS and self.drag is None:
            h.regions.set_manual_straight(self._is_straight_held(e.modifiers()))
            pt = h.camera.to_image(e.position())
            if e.buttons() & Qt.LeftButton:
                h.regions.move(pt, e.modifiers())
            else:
                h.regions.hover(pt, e.modifiers())
                if is_paint_cursor_tool(h.active_tool):
                    self.strokes.update_brush_area(previous, e.position())
            e.accept()
            return
        if h.editing and h.active_tool in ("move", "view") and not e.buttons():
            self.transform.hover(e.position(), space_pan=self.space_pan)
        self._dispatch_move(e, previous)

    def _dispatch_move(self, e, previous: QPointF) -> None:
        h = self.host
        ann = h.annotations
        pos = e.position()
        buttons = e.buttons()
        mods = e.modifiers()
        if self.crop.is_dragging():
            self.crop.move(pos)
        elif ann.is_dragging_shape_handle():
            ann.move_shape_session(h.camera.to_image(pos), bool(buttons & Qt.LeftButton), bool(mods & Qt.ShiftModifier))
        elif ann.shape_drawing is not None:
            ann.move_shape_drawing(h.camera.to_image(pos), bool(buttons & Qt.LeftButton), bool(mods & Qt.ShiftModifier))
        elif ann.text_press is not None:
            ann.move_text_press(pos, h.camera.to_image(pos), bool(buttons & Qt.LeftButton))
        elif ann.text_drag is not None and ann.text_box is not None:
            if buttons & Qt.LeftButton:
                ann.drag_text(h.camera.to_image(pos), bool(mods & Qt.ShiftModifier))
            else:
                ann.cancel_text_drag()
        elif self.strokes.is_active():
            self.strokes.move(pos, previous, buttons, mods)
        elif self.transform.is_active():
            self.transform.move(pos, buttons, mods, finish_stroke=self.finish_stroke)
        elif self._win_drag_origin is not None:
            if not (buttons & Qt.LeftButton) or not h.can_drag_window():
                self._win_drag_origin = None
            elif (e.globalPosition().toPoint() - self._win_drag_origin).manhattanLength() >= QApplication.startDragDistance():
                self._win_drag_origin = None
                h.start_window_drag()
        elif self.drag is not None:
            if not (buttons & (Qt.LeftButton | Qt.MiddleButton)):
                self.drag = None
                if not self.crop.cropping:
                    self.restore_tool_cursor()
            else:
                start, center = self.drag
                s = h.camera.scale()
                d = pos - start
                h.camera.pan_to(QPointF(center.x() - d.x() / s, center.y() - d.y() / s))
        elif not buttons and ann.shape_session is not None and h.active_tool in SHAPE_TOOLS:
            ann.hover_shape(h.camera.to_image(pos))
        elif not buttons and ann.text_box is not None and h.active_tool == "text":
            ann.hover_text(h.camera.to_image(pos))
        elif is_paint_cursor_tool(h.active_tool):
            self.strokes.update_brush_area(previous, pos)

    def mouse_release(self, e) -> None:
        h = self.host
        ann = h.annotations
        left = e.button() == Qt.LeftButton
        if left and self._quick_pick_dragging:
            self._finish_quick_pick()
            e.accept()
            return
        if left and h.active_tool in REGION_TOOLS and self.drag is None and not self.space_pan:
            h.regions.set_manual_straight(self._is_straight_held(e.modifiers()))
            h.regions.release(h.camera.to_image(e.position()), e.modifiers())
            e.accept()
            return
        self.crop.release()
        if left and self.finish_stroke():
            self.strokes.clear_anchor()
            h.emit_changed()
            h.update()
        self.strokes.clear_anchor()
        if left:
            if ann.shape_drawing is not None:
                ann.finish_shape_drawing()
            if ann.is_dragging_shape_handle():
                if ann.shape_session is not None:
                    ann.shape_session.end_drag()
                h.emit_changed()
                h.update()
            if ann.text_press is not None:
                ann.finish_text_press(e.position())
            if ann.text_drag is not None:
                ann.release_text_drag()
            if self.transform.is_active():
                self.transform.release(e.position(), e.modifiers(), finish_stroke=self.finish_stroke)
        self._win_drag_origin = None
        if self.drag is not None:
            self.drag = None
            self.restore_tool_cursor()
            h.update()
        e.accept()

    def leave_event(self) -> None:
        self.hover_pos = None
        self.host.update()

    def mouse_double_click(self, e) -> None:
        h = self.host
        ann = h.annotations
        if (
            e.button() == Qt.LeftButton
            and h.active_tool in ("text", "view", "move", *SHAPE_TOOLS)
            and not (ann.text_box and ann.text_box.text)
            and ann.shape_session is None
            and ann.reopen_at(h.camera.to_image(e.position()))
        ):
            e.accept()
            return
        if e.button() == Qt.LeftButton and ann.shape_session is not None:
            ann.commit_live_shape()
            e.accept()
            return
        if e.button() == Qt.LeftButton and (
            h.active_tool == "polygon"
            or (h.active_tool == "magnetic_lasso" and h.regions.magnetic_points)
        ):
            h.regions.finish_polygon()
            e.accept()
            return
        if (
            e.button() == Qt.LeftButton
            and not self.crop.cropping
            and not is_editor_action_tool(h.active_tool)
        ):
            self.reset_interaction()
            h.camera.toggle_fit(e.position())

    # --- события клавиатуры -------------------------------------------------------
    def handle_key(self, name: str, *, is_repeat: bool = False) -> bool:
        """Клавиши просмотра (имена — как в keys.key_name). True — обработано."""
        h = self.host
        ann = h.annotations
        if h.editing and name == "Ctrl+a":
            if h.active_tool not in REGION_TOOLS or h.active_tool in ("magic_erase", "heal"):
                self.set_tool("rectangle")
            h.regions.select_all()
            return True
        if self.transform.handle_key(name, finish_stroke=self.finish_stroke):
            return True
        if h.active_tool == "move" and h.editor.overlay and name == "DEL":
            h.remove_overlay()
            return True
        if is_repeat and name in ("ENTER", "ESC"):
            return True
        if name == "ESC" and h.active_tool == "eyedropper":
            self.set_tool(self._eyedropper_return_tool)
            return True
        if self.crop.handle_key(name):
            return True
        if name in ("DEL", "DELETE") and ann.delete_pending_annotation():
            return True
        if self._handle_annotation_key(name):
            return True
        regions = h.regions_if_created()
        if h.active_tool in REGION_TOOLS and h.regions.handle_key(name):
            return True
        if (
            regions is not None
            and (not regions.selection.isEmpty() or not regions.preview.isNull())
            and name in ("Ctrl+d", "Alt+BS", "Alt+BACKSPACE", "DEL", "Shift+DEL", "ESC")
            and regions.handle_key(name)
        ):
            return True
        if name == "ENTER" and h.editing:
            return True
        if name == "ESC" and is_editor_action_tool(h.active_tool):
            self.set_tool("view")
            h.show_hint("Pan mode")
            return True
        if name == "SPACE" and (h.editing or is_editor_action_tool(h.active_tool)):
            self.space_pan = True
            h.setCursor(Qt.OpenHandCursor)
            h.update()
            return True
        if h.has_owner_shortcut_table():
            return h.run_owner_shortcut(name, is_repeat=is_repeat)
        return self._run_fallback_key(name)

    def _handle_annotation_key(self, name: str) -> bool:
        h = self.host
        ann = h.annotations
        if ann.text_box is not None:
            if name == "ENTER" and (ann.text_edit is None or not ann.text_edit.hasFocus()):
                ann.commit_text_box()
                return True
            if name == "ESC":
                ann.discard_pending_draw()
                h.show_hint("Text cancelled")
                return True
            if name in ("Ctrl+ENTER", "Ctrl+RETURN"):
                ann.commit_text_box()
                return True
        if ann.shape_session is not None:
            if name == "ENTER":
                ann.commit_live_shape()
                return True
            if name == "ESC":
                ann.discard_pending_draw()
                self.restore_tool_cursor()
                h.show_hint("Shape cancelled")
                return True
        return False

    def _run_fallback_key(self, name: str) -> bool:
        h = self.host
        fallback = {
            "LEFT": lambda: h.step(-1),
            "RIGHT": lambda: h.step(+1),
            "PGUP": lambda: h.step(-1),
            "PGDWN": lambda: h.step(+1),
            "p": lambda: h.step(-1),
            "n": lambda: h.step(+1),
            "SPACE": lambda: h.step(+1),
            "HOME": lambda: h.go_to(0),
            "END": lambda: h.go_to(len(h.files) - 1),
            "UP": lambda: h.camera.zoom_at(1.25),
            "DOWN": lambda: h.camera.zoom_at(0.8),
            "+": lambda: h.camera.zoom_at(1.25),
            "=": lambda: h.camera.zoom_at(1.25),
            "Shift+=": lambda: h.camera.zoom_at(1.25),
            "-": lambda: h.camera.zoom_at(0.8),
            "0": h.camera.reset_zoom,
            "1": lambda: h.camera.zoom_at(1.0 / h.camera.zoom),
            "r": lambda: h.rotate(90),
            "Shift+r": lambda: h.rotate(-90),
            "c": self.start_crop,
            "d": lambda: self.set_tool("view" if h.active_tool == "brush" else "brush"),
            "b": lambda: self.set_tool("view" if h.active_tool == "eraser" else "eraser"),
            "u": lambda: self.set_tool("view" if h.active_tool == "restore" else "restore"),
            "i": lambda: self.set_tool("eyedropper"),
            "x": h.swap_brush_colors,
            "[": lambda: self.step_tool_size(-2),
            "]": lambda: self.step_tool_size(2),
            "Ctrl+z": self.undo_edit,
            "Ctrl+y": lambda: self.undo_edit(redo=True),
            "Ctrl+Shift+z": lambda: self.undo_edit(redo=True),
            "Ctrl+c": h.copy_image,
            "Ctrl+x": lambda: h.copy_image(cut=True),
        }
        fn = fallback.get(name)
        if fn is None:
            return False
        fn()
        return True

    def key_press(self, e) -> bool:
        h = self.host
        c_binds = self._binding_list("compare_original")
        if c_binds and self._can_compare_original():
            mod = modifier_name(e)
            kn = key_name(e)
            if (mod and mod in c_binds) or (kn and kn in c_binds):
                if not e.isAutoRepeat():
                    if kn and kn in c_binds:
                        self._held_compare_keys.add(kn)
                    h.update()
                e.accept()
                return True
        if h.active_tool == "magnetic_lasso" and not e.isAutoRepeat():
            binds = self._binding_list("magnetic_lasso_straight")
            mod = modifier_name(e)
            kn = key_name(e)
            if kn and kn in binds:
                self._held_straight_keys.add(kn)
            if (mod in binds) or (kn in binds):
                h.regions.set_manual_straight(self._is_straight_held(e.modifiers()))
                if mod in binds:
                    e.accept()
                    return True
        if self._can_quick_pick() and not e.isAutoRepeat():
            pbinds = self._binding_list("quick_eyedropper")
            mod = modifier_name(e)
            kn = key_name(e)
            if kn and kn in pbinds:
                self._held_pick_keys.add(kn)
            if (mod in pbinds) or (kn in pbinds):
                self._quick_pick_picked = False
                self.restore_tool_cursor()
                h.update()
                if mod in pbinds:
                    e.accept()
                    return True
        return False

    def key_release(self, e) -> bool:
        h = self.host
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self.end_space_pan()
        if not e.isAutoRepeat():
            binds = self._binding_list("magnetic_lasso_straight")
            pbinds = self._binding_list("quick_eyedropper")
            cbinds = self._binding_list("compare_original")
            mod = modifier_name(e)
            kn = key_name(e)
            was_compare = bool(self._held_compare_keys) or (mod is not None and mod in cbinds)
            dropped_compare = self._discard_held(self._held_compare_keys, mod, kn)
            dropped_pick = self._discard_held(self._held_pick_keys, mod, kn)
            dropped_straight = self._discard_held(self._held_straight_keys, mod, kn)
            if (mod and mod in cbinds) or (kn and kn in cbinds) or dropped_compare:
                if was_compare:
                    h.update()
                    e.accept()
                    return True
            if (mod in pbinds) or (kn in pbinds) or dropped_pick:
                self._quick_pick_picked = False
                self.restore_tool_cursor()
                h.update()
                if self._can_quick_pick() and mod in pbinds:
                    e.accept()
                    return True
            regions = h.regions_if_created()
            if regions is not None and (mod in binds or kn in binds or dropped_straight or not self._held_straight_keys):
                regions.set_manual_straight(self._is_straight_held(e.modifiers()))
                if h.active_tool == "magnetic_lasso" and mod in binds:
                    e.accept()
                    return True
        return False

    @staticmethod
    def _discard_held(held: set[str], mod: str | None, kn: str | None) -> bool:
        """Снять удержанные бинды, даже если модификатор отпустили раньше основной клавиши."""
        if not held:
            return False
        mod_prefix = {"ALT": "Alt+", "CTRL": "Ctrl+", "SHIFT": "Shift+"}.get(mod or "")
        base = kn.split("+")[-1] if kn else None
        to_drop = [
            k for k in held
            if (mod is not None and k == mod)
            or (mod_prefix is not None and mod_prefix in k)
            or (kn is not None and k == kn)
            or (base is not None and k.split("+")[-1] == base)
        ]
        for k in to_drop:
            held.discard(k)
        return bool(to_drop)

    def focus_out(self) -> None:
        if self.transform.is_active():
            self.finish_transform(cancel=True)
        self._held_straight_keys.clear()
        self._held_pick_keys.clear()
        had_compare = bool(self._held_compare_keys) or self._compare_button_held
        self._held_compare_keys.clear()
        self._compare_button_held = False
        self._quick_pick_dragging = False
        regions = self.host.regions_if_created()
        if regions is not None:
            regions.set_manual_straight(False)
        self.end_space_pan()
        if had_compare:
            self.host.update()
