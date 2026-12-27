"""Контроллер интерактивных аннотаций PhotoView: векторные фигуры (LiveShape) и текст (TextBox)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QTextCursor, QTransform
from PySide6.QtWidgets import QFrame, QHBoxLayout, QToolButton

from .draw import (
    CanvasTextEdit,
    LiveShape,
    ShapeTransformSession,
    TextBox,
    constrain_shape_point,
    measure_text_box_size,
    text_position,
)
from .ports import PhotoAnnotationHost


class PhotoAnnotationController:
    """Управляет созданием, редактированием, перетаскиванием и фиксацией фигур и текста на холсте."""

    def __init__(self, host: PhotoAnnotationHost) -> None:
        self.host = host
        self.shape_session: ShapeTransformSession | None = None
        self.shape_drawing: LiveShape | None = None
        self.shape_start: QPointF | None = None
        self.text_box: TextBox | None = None
        self.text_edit: CanvasTextEdit | None = None
        self._syncing_text = False
        self.text_drag: tuple[str, QPointF, TextBox] | None = None
        self.annotation_index: int | None = None
        self.annotation_preview: QImage | None = None
        self.text_press: tuple[QPointF, QPointF] | None = None
        self.text_box_draft: QRectF | None = None
        self.actions_widget: QFrame | None = None
        self._apply_btn: QToolButton | None = None

    # --- состояние ----------------------------------------------------------------
    def has_pending_draw(self) -> bool:
        return self.shape_session is not None or self.text_box is not None

    def has_nonempty_text(self) -> bool:
        return bool(self.text_box and self.text_box.text.strip())

    def is_text_edit_focused(self) -> bool:
        return self.text_edit is not None and self.text_edit.isVisible() and self.text_edit.hasFocus()

    def is_dragging_shape_handle(self) -> bool:
        return self.shape_session is not None and self.shape_session.active_handle is not None

    def live_shape(self) -> LiveShape | None:
        return self.shape_drawing or (self.shape_session.shape if self.shape_session is not None else None)

    def sync_overlay_widgets(self) -> None:
        if self.text_edit is not None and self.text_box is not None:
            self.sync_text_edit()
        if self.shape_session is not None:
            self.place_actions()

    # --- применение стилей к активной незафиксированной аннотации ----------------
    def apply_color(self, color: QColor) -> None:
        if self.shape_session is not None:
            self.shape_session.shape.color = QColor(color)
        if self.text_box is not None:
            self.text_box.color = QColor(color)
            self.sync_text_edit()

    def apply_opacity(self, opacity: float) -> None:
        if self.shape_session is not None:
            self.shape_session.shape.opacity = opacity
        if self.text_box is not None:
            self.text_box.opacity = opacity
            self.sync_text_edit()

    def apply_shape_width(self, width: int) -> None:
        if self.shape_session is not None:
            self.shape_session.shape.stroke_width = float(width)

    def apply_shape_mode(self, mode: str) -> None:
        if self.shape_session is not None:
            self.shape_session.shape.mode = mode

    def apply_text_style(self, style) -> None:
        if self.text_box is None:
            return
        box = self.text_box
        box.style = style.copy()
        max_w = max(140.0, float(self.host.image.width()) - box.rect.left() - 8.0) if box.auto_width else 0.0
        min_w = 110.0 if box.auto_width else max(80.0, box.rect.width())
        sz = measure_text_box_size(
            box.text,
            box.style,
            min_width=min_w,
            auto_width=box.auto_width,
            max_width=max_w,
        )
        box.rect.setWidth(float(sz.width()) if box.auto_width else max(box.rect.width(), float(sz.width())))
        box.rect.setHeight(float(sz.height()))
        self._fit_text_box(box)
        self.sync_text_edit()

    # --- коммит, отмена, повторное открытие и композиция --------------------------
    def merge_annotations(self) -> None:
        h = self.host
        self.commit_pending_draw()
        h.editor.merge_annotations(h.image)
        h.sync_base_image()
        h.emit_changed()
        h.update()

    def finish_annotation(self, obj) -> None:
        h = self.host
        h.editor.change_annotation(obj, h.image, self.annotation_index)
        self.annotation_index = self.annotation_preview = None
        h.sync_base_image()

    def reopen_at(self, point: QPointF) -> bool:
        h = self.host
        if not h.editing or h.cropping:
            return False
        objects = h.editor.active_annotations()
        for index in reversed(range(len(objects))):
            obj = objects[index].copy()
            if isinstance(obj, TextBox):
                if not obj.rect.contains(obj.transform().inverted()[0].map(point)):
                    continue
            elif not ShapeTransformSession(obj).hit_test(point, h.camera.scale()):
                continue
            self.discard_pending_draw()
            self.annotation_index = index
            if h.editor.active_layer == "base":
                self.annotation_preview = h.editor.render_annotations(skip=index)
            h.editor.brush_color = QColor(obj.color)
            h.editor.brush_opacity = obj.opacity
            if isinstance(obj, TextBox):
                h.set_tool("text")
                h.editor.text_style = obj.style.copy()
                self.start_text_box(obj.rect.topLeft(), existing=obj)
            else:
                h.set_tool(obj.kind)
                h.editor.shape_width = round(obj.stroke_width)
                h.editor.shape_mode = obj.mode
                self.shape_session = ShapeTransformSession(obj)
                self.place_actions()
            h.emit_changed()
            h.update()
            return True
        return False

    def can_commit_new_shape(self) -> bool:
        if self.shape_session is None or self.annotation_index is not None:
            return False
        return self._valid_shape(self.shape_session.shape)

    @staticmethod
    def _valid_shape(shape: LiveShape) -> bool:
        return math.hypot(shape.p2.x() - shape.p1.x(), shape.p2.y() - shape.p1.y()) >= 2.0

    def commit_live_shape(self) -> bool:
        if self.shape_session is None:
            return False
        shape = self.shape_session.shape
        if self.actions_widget is not None:
            self.actions_widget.hide()
        self.shape_session = None
        self.shape_drawing = None
        self.shape_start = None
        if self._valid_shape(shape):
            self.finish_annotation(shape)
        self.host.emit_changed()
        self.host.update()
        return True

    def commit_text_box(self) -> bool:
        if self.text_box is None:
            return False
        box = self.text_box
        edit = self.text_edit
        if edit is not None:
            box.text = edit.toPlainText()
            edit.hide()
            edit.deleteLater()
        if self.actions_widget is not None:
            self.actions_widget.hide()
        self.text_box = None
        self.text_edit = None
        self.text_drag = None
        if box.text.strip():
            self.finish_annotation(box)
            box.style.remember()
        elif self.annotation_index is not None:
            self.finish_annotation(None)
        self.host.setFocus()
        self.host.emit_changed()
        self.host.update()
        return True

    def commit_pending_draw(self) -> bool:
        a = self.commit_live_shape()
        b = self.commit_text_box()
        return a or b

    def discard_pending_draw(self) -> bool:
        self.annotation_index = self.annotation_preview = None
        had = self.has_pending_draw() or self.shape_drawing is not None
        self.shape_session = None
        self.shape_drawing = None
        self.shape_start = None
        if self.text_edit is not None:
            self.text_edit.hide()
            self.text_edit.deleteLater()
        if self.actions_widget is not None:
            self.actions_widget.hide()
        self.text_edit = None
        self.text_box = None
        self.text_drag = None
        self.text_press = None
        self.text_box_draft = None
        if had:
            self.host.setFocus()
            self.host.emit_changed()
            self.host.update()
        return had

    def delete_pending_annotation(self) -> bool:
        if not self.has_pending_draw():
            return False
        if self.annotation_index is not None:
            self.finish_annotation(None)
        self.discard_pending_draw()
        return True

    def composite_with_pending(self) -> QImage:
        h = self.host
        editor = h.editor_if_created()
        if editor is None:
            return QImage(h.image)
        if not self.has_pending_draw():
            return editor.flatten(h.image)
        obj = self.text_box if self.text_box is not None else self.shape_session.shape
        if isinstance(obj, TextBox) and not obj.text.strip():
            if self.annotation_index is None:
                return editor.flatten(h.image)
            obj = None
        return editor.flatten_with_annotation(h.image, obj, self.annotation_index)

    # --- плавающая панель Apply / Cancel и CanvasTextEdit -------------------------
    def _accept_annotation(self) -> None:
        if self.text_box is not None:
            self.commit_text_box()
        else:
            self.commit_live_shape()

    def place_actions(self) -> None:
        from .toolbar.icons import _make_tool_icon

        h = self.host
        if self.actions_widget is None:
            actions = self.actions_widget = QFrame(h.as_widget())
            actions.setObjectName("TextActions")
            layout = QHBoxLayout(actions)
            layout.setContentsMargins(3, 2, 3, 2)
            layout.setSpacing(2)
            for name, icon, tip, callback in (
                ("apply", "confirm", "Apply", self._accept_annotation),
                ("cancel", "close", "Cancel (Esc)", self.discard_pending_draw),
            ):
                button = QToolButton(actions)
                button.setObjectName(name)
                button.setFocusPolicy(Qt.NoFocus)
                button.setToolTip(tip)
                button.setAccessibleName(tip)
                button.setIcon(_make_tool_icon(icon))
                button.setIconSize(QSize(12, 12))
                button.setFixedSize(21, 20)
                button.clicked.connect(callback)
                layout.addWidget(button)
                if name == "apply":
                    self._apply_btn = button
            actions.adjustSize()
        actions = self.actions_widget
        box = self.text_box
        if box is None:
            if self.shape_session is None:
                return
            shape = self.shape_session.shape
            bounds = shape.rect()
            center = bounds.center()
            transform = QTransform().translate(center.x(), center.y()).rotate(shape.angle)
            bounds = transform.mapRect(bounds.translated(-center))
        else:
            bounds = box.transform().mapRect(box.rect)
        if self._apply_btn is not None:
            self._apply_btn.setToolTip("Apply (Ctrl+Enter)" if box else "Apply (Enter)")
        top = h.camera.to_screen(bounds.topRight())
        bottom = h.camera.to_screen(bounds.bottomRight())
        x = min(h.width() - actions.width() - 6, max(6, round(top.x()) - actions.width()))
        y = round(top.y()) - actions.height() - 10
        if y < 4:
            y = round(bottom.y()) + 10
        actions.move(x, max(4, min(y, h.height() - actions.height() - 4)))
        actions.show()
        actions.raise_()

    def _fit_text_box(self, box: TextBox) -> None:
        rect = box.rect
        rect.setWidth(min(rect.width(), float(self.host.image.width())))
        rect.moveLeft(max(0.0, min(rect.left(), self.host.image.width() - rect.width())))
        rect.moveTop(max(0.0, min(rect.top(), self.host.image.height() - rect.height())))

    def sync_text_edit(self, *, apply_style: bool = True) -> None:
        if self.text_box is None or self.text_edit is None:
            return
        self.place_actions()
        h = self.host
        s = h.camera.scale()
        box = self.text_box
        pad_x, pad_y = box.padding()
        tl = h.camera.to_screen(QPointF(box.rect.left() + pad_x, box.rect.top() + pad_y))
        br = h.camera.to_screen(QPointF(box.rect.right() - pad_x, box.rect.bottom() - pad_y))
        geom = QRectF(tl, br).toAlignedRect()
        geom.setWidth(max(24, geom.width()))
        geom.setHeight(max(18, geom.height()))
        self.text_edit.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        if self.text_edit.geometry() != geom:
            self.text_edit.setGeometry(geom)
        if apply_style:
            self.text_edit.apply_visuals(box, s)

    def _on_text_content_changed(self) -> None:
        if self._syncing_text or self.text_box is None or self.text_edit is None:
            return
        self._syncing_text = True
        try:
            text = self.text_edit.toPlainText()
            box = self.text_box
            was_empty = not box.text.strip()
            box.text = text
            max_w = max(140.0, float(self.host.image.width()) - box.rect.left() - 8.0) if box.auto_width else 0.0
            min_w = 120.0 if box.auto_width else max(80.0, box.rect.width())
            sz = measure_text_box_size(text, box.style, min_width=min_w, auto_width=box.auto_width, max_width=max_w)
            if box.auto_width:
                box.rect.setWidth(float(sz.width()))
            box.rect.setHeight(float(sz.height()))
            self._fit_text_box(box)
            self.sync_text_edit(apply_style=False)
            if was_empty != (not text.strip()):
                self.host.emit_changed()
            self.host.update()
        finally:
            self._syncing_text = False

    def start_text_box(self, img_pt: QPointF, *, box_rect: QRectF | None = None, existing=None) -> None:
        h = self.host
        self.commit_text_box()
        style = h.editor.text_style.copy()
        if box_rect is not None:
            auto_w = False
            sz = measure_text_box_size("", style, min_width=max(80.0, box_rect.width()))
            rect = QRectF(
                box_rect.left(),
                box_rect.top(),
                max(80.0, box_rect.width()),
                max(float(sz.height()), box_rect.height()),
            )
        else:
            auto_w = True
            min_w = max(110.0, min(float(max(110, h.image.width() - int(img_pt.x()) - 8)), style.font_size * 4.0))
            sz = measure_text_box_size("", style, min_width=min_w, auto_width=True)
            rect = QRectF(img_pt.x(), img_pt.y(), float(sz.width()), float(sz.height()))
        box = TextBox(
            rect=rect,
            style=style,
            color=QColor(h.editor.brush_color),
            opacity=float(h.editor.brush_opacity),
            text="",
            auto_width=auto_w,
        )
        if existing is not None:
            box = existing
        self._fit_text_box(box)
        h.show_hint("")
        edit = CanvasTextEdit(h.as_widget())
        edit.setPlainText(box.text)
        edit.document().undoAvailable.connect(lambda *_: h.emit_changed())
        edit.document().redoAvailable.connect(lambda *_: h.emit_changed())
        edit.committed.connect(self.commit_text_box)
        edit.cancelled.connect(self.discard_pending_draw)
        edit.content_changed.connect(self._on_text_content_changed)
        self.text_box = box
        self.text_edit = edit
        self.sync_text_edit()
        edit.show()
        edit.setFocus()
        if existing is not None:
            edit.selectAll()
        h.emit_changed()
        h.update()

    # --- интерактив фигур и текста (мышь / курсоры) -------------------------------
    def begin_shape_press(self, pt: QPointF, tool: str) -> bool:
        h = self.host
        if self.shape_session is not None:
            hit = self.shape_session.hit_test(pt, h.camera.scale())
            if hit:
                self.shape_session.begin_drag(hit, pt)
                self.update_shape_cursor(hit)
                return True
            self.commit_live_shape()
        self.shape_start = pt
        self.shape_drawing = LiveShape(
            kind=tool,
            p1=pt,
            p2=pt,
            mode=h.editor.shape_mode,
            stroke_width=float(h.editor.shape_width),
            color=QColor(h.editor.brush_color),
            opacity=float(h.editor.brush_opacity),
        )
        h.update()
        return False

    def move_shape_session(self, pt: QPointF, left_down: bool, shift: bool) -> None:
        if self.shape_session is None:
            return
        if left_down:
            self.shape_session.update_drag(pt, shift=shift)
            self.place_actions()
            self.host.update()
        else:
            self.shape_session.end_drag()
            self.host.emit_changed()
            self.host.update()

    def move_shape_drawing(self, pt: QPointF, left_down: bool, shift: bool) -> None:
        if self.shape_drawing is None:
            return
        if left_down and self.shape_start is not None:
            self.shape_drawing.p2 = constrain_shape_point(
                self.shape_drawing.kind,
                self.shape_start,
                pt,
                shift,
            )
            self.host.update()
        else:
            self.finish_shape_drawing()

    def finish_shape_drawing(self) -> None:
        shape = self.shape_drawing
        self.shape_drawing = None
        self.shape_start = None
        if shape is not None and math.hypot(shape.p2.x() - shape.p1.x(), shape.p2.y() - shape.p1.y()) >= 2.0:
            self.shape_session = ShapeTransformSession(shape)
            self.place_actions()
            self.host.show_hint("Drag handles to adjust · Enter — apply · Esc — cancel")
        self.host.emit_changed()
        self.host.update()

    def update_shape_cursor(self, hit: str | None) -> None:
        h = self.host
        if hit == "body":
            h.setCursor(Qt.SizeAllCursor)
        elif hit in ("tl", "br"):
            h.setCursor(Qt.SizeFDiagCursor)
        elif hit in ("tr", "bl"):
            h.setCursor(Qt.SizeBDiagCursor)
        elif hit in ("t", "b"):
            h.setCursor(Qt.SizeVerCursor)
        elif hit in ("l", "r"):
            h.setCursor(Qt.SizeHorCursor)
        else:
            h.setCursor(Qt.CrossCursor)

    def hover_shape(self, pt: QPointF) -> None:
        if self.shape_session is not None:
            self.update_shape_cursor(self.shape_session.hit_test(pt, self.host.camera.scale()))

    def begin_text_press(self, scr_pos: QPointF, img_pt: QPointF, shift: bool) -> bool:
        if self.text_box is not None:
            hit = self.hit_text_box(img_pt)
            if hit == "input":
                self._position_text_cursor(img_pt, shift)
                self.text_drag = (hit, img_pt, self.text_box.copy())
                return True
            if hit:
                self.text_drag = (hit, img_pt, self.text_box.copy())
                self.host.setCursor(Qt.SizeFDiagCursor if hit == "resize" else Qt.SizeAllCursor)
                return True
            self.commit_text_box()
            return True
        self.text_press = (scr_pos, img_pt)
        self.text_box_draft = None
        return False

    def move_text_press(self, scr_pos: QPointF, img_pt: QPointF, left_down: bool) -> None:
        if self.text_press is None:
            return
        start_scr, start_img = self.text_press
        if left_down:
            if (scr_pos - start_scr).manhattanLength() >= 6.0:
                self.text_box_draft = QRectF(start_img, img_pt).normalized()
                self.host.update()
        else:
            self.finish_text_press(scr_pos)

    def finish_text_press(self, pos: QPointF) -> None:
        press = self.text_press
        draft = self.text_box_draft
        self.text_press = None
        self.text_box_draft = None
        if press is None:
            return
        start_scr, start_img = press
        if draft is not None and (pos - start_scr).manhattanLength() >= 6.0 and draft.width() >= 12.0:
            self.start_text_box(draft.topLeft(), box_rect=draft)
        else:
            self.start_text_box(start_img)

    def hit_text_box(self, img_pt: QPointF) -> str | None:
        box = self.text_box
        if box is None:
            return None
        pt = box.transform().inverted()[0].map(img_pt)
        rect = box.rect
        scale = max(self.host.camera.scale(), 0.01)
        dx = abs(pt.x() - rect.center().x()) - rect.width() / 2
        dy = abs(pt.y() - rect.center().y()) - rect.height() / 2
        distance = math.hypot(dx, dy) * scale
        if distance <= 8:
            return "scale"
        if distance <= 23 and max(dx, dy) > 0:
            return "rotate"
        if abs(dx) * scale <= 9 and abs(pt.y() - rect.center().y()) * scale <= 8:
            return "left" if pt.x() < rect.center().x() else "right"
        if max(dx, dy) * scale < -3:
            return "input"
        return "move" if max(dx, dy) * scale <= 10 else None

    def hover_text(self, img_pt: QPointF) -> None:
        hit = self.hit_text_box(img_pt)
        cursors = {
            "scale": Qt.SizeFDiagCursor,
            "rotate": Qt.CrossCursor,
            "left": Qt.SizeHorCursor,
            "right": Qt.SizeHorCursor,
            "move": Qt.SizeAllCursor,
        }
        self.host.setCursor(cursors.get(hit, Qt.IBeamCursor))

    def _position_text_cursor(self, point: QPointF, selecting: bool) -> None:
        edit = self.text_edit
        if edit is None or self.text_box is None:
            return
        target = edit.textCursor()
        mode = QTextCursor.KeepAnchor if selecting else QTextCursor.MoveAnchor
        target.setPosition(text_position(self.text_box, point), mode)
        edit.setTextCursor(target)
        edit.setFocus()

    def drag_text(self, point: QPointF, snap: bool) -> None:
        if self.text_drag is None or self.text_box is None:
            return
        h = self.host
        kind, start, original = self.text_drag
        box = self.text_box
        center = original.rect.center()
        a, b = start - center, point - center
        if kind == "input":
            self._position_text_cursor(point, True)
            return
        if kind == "rotate":
            angle = original.angle + math.degrees(math.atan2(b.y(), b.x()) - math.atan2(a.y(), a.x()))
            box.angle = round(angle / 15) * 15 if snap else angle
        elif kind == "move":
            box.rect = original.rect.translated(point - start)
            for axis, length in (("x", h.image.width()), ("y", h.image.height())):
                delta = length / 2 - getattr(box.rect.center(), axis)()
                if abs(delta * h.camera.scale()) < 6:
                    box.rect.translate(delta if axis == "x" else 0, delta if axis == "y" else 0)
        else:
            box.auto_width = False
            if kind == "scale":
                factor = math.hypot(b.x(), b.y()) / max(1, math.hypot(a.x(), a.y()))
                size = max(6, min(999, round(original.style.font_size * factor)))
                width = original.rect.width() * size / original.style.font_size
                box.style.font_size = size
                h.editor.text_style = box.style.copy()
            else:
                inv = original.transform().inverted()[0]
                delta = (inv.map(point) - inv.map(start)).x()
                width = original.rect.width() + (delta if kind == "right" else -delta)
            width = max(32, min(h.image.width(), width))
            height = measure_text_box_size(box.text, box.style, min_width=width).height()
            box.rect = QRectF(0, 0, width, height)
            if kind != "scale":
                shift = (width - original.rect.width()) * (0.5 if kind == "right" else -0.5)
                center = original.transform().map(center + QPointF(shift, 0))
            box.rect.moveCenter(center)
        self._fit_text_box(box)
        self.sync_text_edit()
        h.update()

    def cancel_text_drag(self) -> None:
        self.text_drag = None

    def release_text_drag(self) -> None:
        if self.text_drag is None:
            return
        selecting = self.text_drag[0] == "input"
        self.text_drag = None
        self.host.emit_changed()
        if selecting and self.text_edit is not None:
            self.text_edit.setFocus()
        else:
            self.host.setFocus()
        self.host.update()
