"""Контроллер трансформации Layer 2 и произвольного поворота базового слоя."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QImage

from ..ports import PhotoInteractionHost


class LayerTransformController:
    """Управляет перетаскиванием, масштабированием и поворотом активного слоя."""

    def __init__(self, host: PhotoInteractionHost) -> None:
        self.host = host
        self.layer_drag = None
        self.base_turn = None

    def is_active(self) -> bool:
        return self.layer_drag is not None

    def reset_gesture(self) -> None:
        self.layer_drag = None
        self.base_turn = None

    def base_frame(self):
        from ..editor import OverlayLayer

        h = self.host
        original = h.editor.base_unrotated()
        size = (original if original is not None else h.image).size()
        rect = QRectF(QPointF(), size.toSizeF())
        rect.moveCenter(QRectF(h.image.rect()).center())
        return OverlayLayer(QImage(), rect, h.editor.base_angle)

    def corner_target(self, pos: QPointF, *, space_pan: bool):
        h = self.host
        if (
            not h.editing
            or h.active_tool not in ("view", "move")
            or space_pan
            or h.image.isNull()
            or h.is_pure_window()
        ):
            return None, None
        from ..transform import hit_test

        point = h.camera.to_image(pos)
        if h.editor.active_layer == "overlay" and h.editor.overlay is not None:
            layer = h.editor.overlay
            hit = hit_test(layer, point, h.camera.scale())
            return layer, hit if h.active_tool == "move" or hit == "rotate" else None
        frame = self.base_frame()
        local = frame.to_local(point)
        rect = frame.rect
        radius = min(22 / h.camera.scale(), min(rect.width(), rect.height()) * 0.35)
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
            if (local - corner).manhattanLength() <= radius * 1.25:
                return frame, "rotate"
        return None, None

    def hover(self, screen_pos: QPointF, *, space_pan: bool) -> None:
        from ..transform import hover_cursor

        h = self.host
        _, hit = self.corner_target(screen_pos, space_pan=space_pan)
        if hit:
            hover_cursor(h.as_widget(), hit)
        else:
            h.unsetCursor()

    def begin_press(self, screen_pos: QPointF, *, space_pan: bool) -> bool:
        from ..transform import TransformDrag, hover_cursor

        h = self.host
        layer, hit = self.corner_target(screen_pos, space_pan=space_pan)
        if not hit:
            return False
        if layer is not h.editor.overlay:
            self.base_turn = layer
        self.layer_drag = TransformDrag.begin(layer, h.camera.to_image(screen_pos), hit)
        hover_cursor(h.as_widget(), hit)
        h.emit_changed()
        return True

    def move(self, screen_pos: QPointF, buttons, modifiers, *, finish_stroke: Callable[[], bool]) -> None:
        if self.layer_drag is None:
            return
        h = self.host
        layer = self.base_turn or h.editor.overlay
        if buttons & Qt.LeftButton:
            self.layer_drag.apply(
                layer,
                h.camera.to_image(screen_pos),
                bool(modifiers & Qt.ShiftModifier),
            )
            if self.layer_drag.handle == "rotate":
                h.show_hint(f"{layer.angle:.1f}°")
            h.update()
        else:
            self.finish(finish_stroke=finish_stroke)

    def release(self, screen_pos: QPointF, modifiers, *, finish_stroke: Callable[[], bool]) -> None:
        if self.layer_drag is None:
            return
        h = self.host
        layer = self.base_turn or h.editor.overlay
        if layer:
            self.layer_drag.apply(
                layer,
                h.camera.to_image(screen_pos),
                bool(modifiers & Qt.ShiftModifier),
            )
        self.finish(finish_stroke=finish_stroke)

    def finish(self, *, cancel: bool = False, finish_stroke: Callable[[], bool] | None = None) -> None:
        h = self.host
        drag, self.layer_drag = self.layer_drag, None
        if self.base_turn is not None:
            frame, self.base_turn = self.base_turn, None
            if not cancel and drag is not None and abs(frame.angle - drag.angle) > 1e-4:
                if finish_stroke is not None:
                    finish_stroke()
                h.editor.push_undo(h.image)
                h.set_active_angle(frame.angle)
            h.show_hint()
        layer = h.editor.overlay
        if drag and layer and h.editor.active_layer == "overlay":
            rect, angle = layer.rect, layer.angle
            drag.restore(layer)
            if not cancel and (rect != layer.rect or angle != layer.angle):
                h.editor.push_undo(h.image)
                layer.rect, layer.angle = rect, angle
                h.editor.dirty = True
        h.unsetCursor()
        h.emit_changed()
        h.update()

    def handle_key(self, name: str, *, finish_stroke: Callable[[], bool]) -> bool:
        if self.layer_drag and name in ("ESC", "ENTER"):
            self.finish(cancel=name == "ESC", finish_stroke=finish_stroke)
            return True
        return False
