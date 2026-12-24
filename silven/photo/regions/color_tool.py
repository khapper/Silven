"""Инструменты цветовых областей: Fill (Paint Bucket), Magic Recolor, Magic Erase, Magic Wand."""
from __future__ import annotations

import math
from functools import partial
from typing import Callable

from PySide6.QtCore import QObject, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainterPath

from ...photo_algorithms.edges import erase_background, flood_fill, recolor_region, wand_selection
from ..ports import RegionViewHost
from .selection_state import SelectionState
from .worker import ColorEraseOperation

COLOR_REGION_TOOLS = frozenset(("fill", "magic_recolor", "magic_erase", "magic_wand"))


class ColorAreaTool:
    """Обрабатывает клики, допуск, Local/All и живой превью для цветовых инструментов."""

    def __init__(
        self,
        host: RegionViewHost,
        state: SelectionState,
        *,
        owner_qobject: QObject,
        submit_fn: Callable,
        cancel_fn: Callable[[], None],
        select_fn: Callable[[QPainterPath], None],
        clear_all_fn: Callable[[], None],
        color_eraser: ColorEraseOperation = erase_background,
    ) -> None:
        self.host = host
        self.state = state
        self._submit = submit_fn
        self._cancel_job = cancel_fn
        self._select = select_fn
        self._clear_all = clear_all_fn
        self._erase_color = color_eraser
        self.tolerance = 35
        self.contiguous = True
        self.preview = QImage()
        self.seed: QPoint | None = None
        self.timer = QTimer(owner_qobject, singleShot=True, interval=65)
        self.timer.timeout.connect(self.preview_color)

    def clear_preview(self) -> None:
        self.timer.stop()
        self._cancel_job()
        self.preview = QImage()
        self.seed = None

    def has_pending(self) -> bool:
        return self.seed is not None or not self.preview.isNull()

    def hover(self) -> None:
        self.host.as_widget().setCursor(Qt.CrossCursor)

    def press(self, point: QPointF, source: QImage, modifiers=Qt.NoModifier) -> None:
        tool = self.host.editor.tool
        if tool in ("fill", "magic_recolor"):
            if not self.state.is_empty() and not self.state.selection.contains(point):
                self.host.show_hint("Click inside selection or press Esc to deselect")
                return
            seed = QPoint(math.floor(point.x()), math.floor(point.y()))
            if not source.rect().contains(seed):
                return
            if tool == "fill":
                clip = QPainterPath(self.state.selection) if not self.state.is_empty() else None
                ed = self.host.editor
                self._submit(
                    partial(
                        flood_fill,
                        opacity=ed.brush_opacity,
                        contiguous=self.contiguous,
                        clip_path=clip,
                    ),
                    seed,
                    QColor(ed.brush_color),
                    self.tolerance,
                )
            else:
                self.seed = seed
                self.preview_color()
            return

        # magic_erase / magic_wand
        combine = modifiers & (Qt.ShiftModifier | Qt.AltModifier)
        old = self.state.selection
        self._clear_all()
        if combine and not old.isEmpty() and tool == "magic_wand":
            self.state.previous_selection = old
            self.state.combine = combine
        seed = QPoint(math.floor(point.x()), math.floor(point.y()))
        if not source.rect().contains(seed):
            self.host.emit_changed()
            return
        self.seed = seed
        self.preview_color()

    def preview_color(self) -> None:
        if self.seed is None:
            return
        tool = self.host.editor.tool
        if tool == "magic_wand":
            self._submit(partial(wand_selection, contiguous=self.contiguous), self.seed, self.tolerance)
            return
        if tool == "magic_recolor":
            ed = self.host.editor
            clip = QPainterPath(self.state.selection) if not self.state.is_empty() else None
            self._submit(
                partial(
                    recolor_region,
                    opacity=ed.brush_opacity,
                    contiguous=self.contiguous,
                    mode=ed.recolor_mode,
                    clip_path=clip,
                ),
                self.seed,
                QColor(ed.brush_color),
                self.tolerance,
            )
            return
        operation = self._erase_color if self.contiguous else partial(erase_background, contiguous=False)
        self._submit(operation, self.seed, self.tolerance)

    def set_tolerance(self, value: int) -> None:
        self.tolerance = value
        if self.seed is not None:
            self._cancel_job()
            self.timer.start()
            if self.host.editor.tool == "magic_wand":
                self.state.selection = QPainterPath()
                self.state.frame = None
                self.host.emit_changed()
            if not self.preview.isNull():
                self.preview = QImage()
                self.host.emit_changed()
            self.host.update()

    def set_contiguous(self, value: bool) -> None:
        self.contiguous = value
        self.set_tolerance(self.tolerance)

    def refresh_color_preview(self) -> None:
        if self.seed is not None and self.host.editor.tool == "magic_recolor":
            self._cancel_job()
            self.timer.start()

    def receive(self, result: object, source: QImage) -> bool:
        """Обработать готовый результат фоновой задачи. Возвращает True, если обработано."""
        tool = self.host.editor.tool
        if isinstance(result, str) and tool == "magic_wand":
            self.host.show_hint(result)
            self.host.emit_changed()
            return True
        if isinstance(result, QPainterPath) and tool == "magic_wand":
            if result.isEmpty():
                self.host.show_hint("No matching region")
                self.host.emit_changed()
                return True
            self._select(result)
            return True
        if tool not in ("magic_erase", "magic_recolor", "fill"):
            return False
        if not isinstance(result, QImage) or result.isNull() or result.size() != source.size():
            self.host.show_hint("No matching region or usable surrounding pixels")
        elif tool == "magic_erase":
            self.preview = result
            self.host.show_hint("Enter to erase · Undo or Esc to cancel")
        elif tool == "magic_recolor":
            self.preview = result
            self.host.show_hint("Enter to apply recolor · adjust color or tolerance · Esc to cancel")
        else:
            if not self.state.is_empty():
                self.state.selection_committed = True
            before_state = self.state.snapshot_state() if not self.state.is_empty() else None
            self.host.apply_region_result(result, region_state=before_state)
        self.host.emit_changed()
        self.host.update()
        return True

    def accept_preview(self) -> bool:
        if self.preview.isNull():
            return False
        result = self.preview
        if self.host.editor.tool == "magic_recolor":
            self.clear_preview()
            if not self.state.is_empty():
                self.state.selection_committed = True
            before_state = self.state.snapshot_state() if not self.state.is_empty() else None
            self.host.apply_region_result(result, region_state=before_state)
        else:
            self._clear_all()
            self.host.apply_region_result(result)
        return True

    def handle_key(self, name: str, *, has_active_job: bool) -> bool:
        tool = self.host.editor.tool
        if name == "ENTER" and not self.preview.isNull() and tool in ("magic_erase", "magic_recolor"):
            self.accept_preview()
            return True
        if name == "ENTER" and tool in ("magic_erase", "magic_recolor"):
            self.accept_preview()
            return True
        if (
            name == "ESC"
            and tool in ("magic_erase", "magic_recolor")
            and (self.seed is not None or not self.preview.isNull() or has_active_job)
            and not self.state.is_empty()
        ):
            self.clear_preview()
            self.host.emit_changed()
            self.host.update()
            return True
        return False
