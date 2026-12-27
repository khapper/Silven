"""Контроллер растровых мазков (кисти, маркер, размытие, ластик, восстановление, сглаживание Безье)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtWidgets import QApplication

from ..draw import DRAW_TOOLS
from ..ports import PhotoInteractionHost


class StrokeController:
    """Ведёт активный растровый мазок, квадратичное сглаживание Безье и прямую линию по Shift."""

    def __init__(self, host: PhotoInteractionHost) -> None:
        self.host = host
        self._last: QPointF | None = None
        self._anchor: QPointF | None = None
        self._smooth: tuple[QPointF, QPointF] | None = None

    def is_active(self) -> bool:
        return self._last is not None

    def reset_gesture(self) -> None:
        self._last = None
        self._anchor = None
        self._smooth = None

    def clear_last(self) -> None:
        self._last = None

    def clear_anchor(self) -> None:
        self._anchor = None

    def _active_clip(self):
        regions = self.host.regions_if_created()
        if regions is not None and not regions.selection.isEmpty():
            return regions.selection
        return None

    def _active_clip_mask(self):
        regions = self.host.regions_if_created()
        if regions is not None and regions.mask is not None and not regions.mask.is_empty():
            return regions.mask
        return None

    def _brush_rect(self, p1: QPointF, p2: QPointF) -> QRectF:
        pad = float(self.host.editor.brush_size) * 0.5 + 2.0
        return QRectF(p1, p2).normalized().adjusted(-pad, -pad, pad, pad)

    def begin_draw(self, screen_pos: QPointF) -> None:
        h = self.host
        pt = h.camera.to_image(screen_pos)
        self._last = pt
        self._anchor = pt
        self._smooth = (pt, pt)
        clip = self._active_clip()
        clip_mask = self._active_clip_mask()
        if clip is not None or clip_mask is not None:
            self.host.regions.mark_selection_committed()
        h.editor.begin_brush_stroke(
            h.image, kind=h.active_tool, clip_path=clip, clip_mask=clip_mask, region_state=h.snapshot_region()
        )
        h.editor.rasterize_overlapping_annotations(self._brush_rect(pt, pt), h.image)
        h.editor.brush_segment(pt, pt, h.image, kind=h.active_tool)
        h.image = h.editor.base_image if h.editor.base_image is not None else h.image
        h.update()

    def begin_erase(self, screen_pos: QPointF, modifiers) -> None:
        h = self.host
        pt = h.camera.to_image(screen_pos)
        clip = self._active_clip()
        clip_mask = self._active_clip_mask()
        if clip is not None or clip_mask is not None:
            h.regions.mark_selection_committed()
        h.editor.push_undo(h.image, region_state=h.snapshot_region())
        h.editor.rasterize_overlapping_annotations(self._brush_rect(pt, pt), h.image)
        self._last = pt
        self._smooth = (pt, pt)
        restore = (h.active_tool == "restore") or bool(modifiers & Qt.AltModifier)
        if restore:
            h.editor.restore_segment(pt, pt, h.image, clip_path=clip, clip_mask=clip_mask)
        else:
            h.editor.erase_segment(pt, pt, h.image, clip_path=clip, clip_mask=clip_mask)
        h.image = h.editor.base_image if h.editor.base_image is not None else h.image
        h.update()

    def _paint_step(self, p1: QPointF, p2: QPointF, modifiers) -> None:
        h = self.host
        if h.editor.active_annotations():
            h.editor.rasterize_overlapping_annotations(self._brush_rect(p1, p2), h.image)
        if h.active_tool in DRAW_TOOLS:
            h.editor.brush_segment(p1, p2, h.image, kind=h.active_tool)
        elif h.active_tool == "restore" or bool(modifiers & Qt.AltModifier):
            h.editor.restore_segment(p1, p2, h.image, clip_path=self._active_clip(), clip_mask=self._active_clip_mask())
        else:
            h.editor.erase_segment(p1, p2, h.image, clip_path=self._active_clip(), clip_mask=self._active_clip_mask())

    def _paint_smooth_to(self, pt: QPointF, modifiers) -> None:
        """Сгладить быстрый свободный мазок квадратичной кривой Безье через середины отрезков."""
        if self._smooth is None:
            if self._last is not None and self._last != pt:
                self._paint_step(self._last, pt, modifiers)
                self._last = pt
            return
        prev_raw, prev_mid = self._smooth
        if math.hypot(pt.x() - prev_raw.x(), pt.y() - prev_raw.y()) < 1.25:
            return
        new_mid = QPointF((prev_raw.x() + pt.x()) * 0.5, (prev_raw.y() + pt.y()) * 0.5)
        steps = 4
        cur_p = prev_mid
        for i in range(1, steps + 1):
            t = i / steps
            mt = 1.0 - t
            q = QPointF(
                mt * mt * prev_mid.x() + 2.0 * mt * t * prev_raw.x() + t * t * new_mid.x(),
                mt * mt * prev_mid.y() + 2.0 * mt * t * prev_raw.y() + t * t * new_mid.y(),
            )
            self._paint_step(cur_p, q, modifiers)
            cur_p = q
        self._smooth = (pt, new_mid)
        self._last = new_mid

    def move(self, screen_pos: QPointF, previous_screen: QPointF, buttons, modifiers) -> None:
        h = self.host
        if not (buttons & Qt.LeftButton):
            self.finish()
            self._anchor = None
            h.emit_changed()
            h.update()
            return
        pt = h.camera.to_image(screen_pos)
        dirty_start = self._last
        if h.active_tool in DRAW_TOOLS and (modifiers & Qt.ShiftModifier) and self._anchor is not None:
            dirty_start = self._anchor
            self._smooth = None
            self._last = pt
            h.editor.preview_straight_stroke(self._anchor, pt, h.image)
        else:
            if h.active_tool in DRAW_TOOLS:
                h.editor.end_straight_stroke()
            self._paint_smooth_to(pt, modifiers)
        h.image = h.editor.base_image if h.editor.base_image is not None else h.image
        self.update_brush_area(previous_screen, screen_pos, dirty_start)

    def finish(self) -> bool:
        h = self.host
        editor = h.editor_if_created()
        if editor is None or (self._last is None and not editor.has_active_stroke()):
            return False
        if self._smooth is not None and self._last is not None:
            last_raw, last_mid = self._smooth
            if math.hypot(last_raw.x() - last_mid.x(), last_raw.y() - last_mid.y()) > 0.4:
                self._paint_step(last_mid, last_raw, QApplication.keyboardModifiers())
        self._smooth = None
        if editor.has_active_stroke() and editor.stroke_target() == "base":
            h.clear_mips()
        editor.commit_brush_stroke(h.image)
        h.image = editor.current_base(h.image)
        self._last = None
        return True

    def update_brush_area(self, previous: QPointF, current: QPointF, anchor: QPointF | None = None) -> None:
        h = self.host
        radius = math.ceil(h.editor.brush_size * h.camera.scale()) + 6
        area = QRectF(previous, current).normalized()
        if anchor is not None:
            scr = h.camera.to_screen(anchor)
            area = area.united(QRectF(scr, scr + QPointF(1, 1)))
        h.update(area.toAlignedRect().adjusted(-radius, -radius, radius, radius))
