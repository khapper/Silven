"""Контроллер кадрирования (рамка кропа, применение в редакторе и сохранение копии)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QTransform

from ...photo_algorithms import REGION_TOOLS
from ..ports import PhotoInteractionHost


class CropController:
    """Управляет рамкой кропа, восстановлением выделения при отмене и фиксацией обрезки."""

    def __init__(self, host: PhotoInteractionHost) -> None:
        self.host = host
        self.cropping = False
        self.crop_rect: QRectF | None = None
        self._crop_start: QPointF | None = None
        self._pre_crop_state: tuple[str, object] | None = None

    def is_dragging(self) -> bool:
        return self._crop_start is not None

    def has_pending(self) -> bool:
        return self.crop_rect is not None

    def clear_pre_crop_state(self) -> None:
        self._pre_crop_state = None

    def reset_gesture(self) -> None:
        self._crop_start = None
        self._pre_crop_state = None

    def in_editor(self) -> bool:
        ed = self.host.editor
        return ed.open or ed.dirty or ed.overlay is not None

    def cropping_overlay(self) -> bool:
        ed = self.host.editor
        return ed.active_layer == "overlay" and ed.overlay is not None

    def start(self) -> None:
        h = self.host
        prev_tool = h.active_tool
        region_state = h.snapshot_region()
        h.clear_regions()
        if h.image.isNull():
            self._pre_crop_state = None
            return
        self._pre_crop_state = (prev_tool, region_state) if region_state is not None else None
        self.cropping = True
        h.editor.tool = "crop"
        self.crop_rect = None
        h.setCursor(Qt.CrossCursor)
        target = "Layer 2" if self.cropping_overlay() else "canvas"
        action = "apply" if self.in_editor() else "save a copy"
        h.show_hint(f"Drag a frame ({target}) · Enter — {action} · Esc — cancel")
        h.emit_changed()

    def cancel(self) -> None:
        h = self.host
        pre_crop = self._pre_crop_state
        self._pre_crop_state = None
        self.cropping = False
        self.crop_rect = None
        self._crop_start = None
        if pre_crop is not None:
            prev_tool, region_state = pre_crop
            h.regions.restore_state(region_state)
            if prev_tool in REGION_TOOLS:
                h.editor.tool = prev_tool
                h.setCursor(Qt.CrossCursor)
            else:
                if h.active_tool == "crop":
                    h.editor.tool = "view"
                h.unsetCursor()
        else:
            if h.active_tool == "crop":
                h.editor.tool = "view"
            h.unsetCursor()
        h.show_hint()
        h.emit_changed()
        h.update()

    def finish(self) -> None:
        h = self.host
        if (
            self.cropping
            and self.crop_rect is not None
            and self.crop_rect.width() >= 2
            and self.crop_rect.height() >= 2
        ):
            r = QRectF(self.crop_rect).toAlignedRect()
            if not self.cropping_overlay():
                r = r.intersected(h.image.rect())
            if r.width() < 2 or r.height() < 2:
                self.cancel()
                return
            pre_crop = self._pre_crop_state
            self._pre_crop_state = None
            self.cancel()
            if self.in_editor():
                region_state = pre_crop[1] if pre_crop is not None else None
                ok, msg = h.editor.crop_active(r, h.image, region_state=region_state)
                if ok:
                    h.sync_base_image()
                    if h.editor.active_layer == "base":
                        h.camera.reset_to_fit()
                    h.show_hint(msg)
                    h.emit_changed()
                    h.update()
            else:
                h.emit_crop_finished(r)
        else:
            self.cancel()

    def begin_press(self, screen_pos: QPointF) -> None:
        h = self.host
        pt = h.camera.to_image(screen_pos)
        self._crop_start = pt
        self.crop_rect = QRectF(pt, pt)
        h.emit_changed()

    def move(self, screen_pos: QPointF) -> None:
        if self._crop_start is None:
            return
        h = self.host
        pt = h.camera.to_image(screen_pos)
        r = QRectF(self._crop_start, pt).normalized()
        bounds = QRectF(h.image.rect())
        if self.cropping_overlay():
            ov = h.editor.overlay
            if abs(ov.angle) > 1e-4:
                c = ov.rect.center()
                ov_bounds = (
                    QTransform().translate(c.x(), c.y()).rotate(ov.angle).translate(-c.x(), -c.y()).mapRect(ov.rect)
                )
            else:
                ov_bounds = ov.rect
            bounds = bounds.united(ov_bounds)
        self.crop_rect = r.intersected(bounds)
        h.update()

    def release(self) -> None:
        if self._crop_start is None:
            return
        self._crop_start = None
        if self.crop_rect is not None and self.crop_rect.width() >= 2 and self.crop_rect.height() >= 2:
            r = self.crop_rect.toAlignedRect()
            action = "apply" if self.in_editor() else "save a copy"
            self.host.show_hint(f"{r.width()} × {r.height()} · Enter — {action} · Esc — cancel")

    def handle_key(self, name: str) -> bool:
        if not self.cropping:
            return False
        if name == "ENTER":
            self.finish()
            return True
        if name == "ESC":
            self.cancel()
            self.host.show_hint("Crop cancelled")
            return True
        return False
