"""Инструменты цветовых областей: Fill (Paint Bucket), Magic Recolor, Magic Erase, Magic Wand."""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import partial
from typing import Callable

from PySide6.QtCore import QObject, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainterPath

from ...photo_algorithms.edges import (
    DEFAULT_TOLERANCE,
    SAMPLE_SIZES,
    WandBound,
    WandSelection,
    clear_distance_cache,
    erase_background,
    flood_fill,
    recolor_region,
    wand_selection,
)
from ..editor import SelectionMask
from ..ports import RegionViewHost
from .selection_state import SelectionState
from .worker import ColorEraseOperation

COLOR_REGION_TOOLS = frozenset(("fill", "magic_recolor", "magic_erase", "magic_wand"))
LIVE_PREVIEW_COLOR_TOOLS = frozenset(("fill", "magic_recolor", "magic_erase"))


@dataclass
class ColorToolOptions:
    """Параметры цветового инструмента, запоминаемые раздельно на время сессии."""

    tolerance: int = DEFAULT_TOLERANCE
    contiguous: bool = True
    anti_alias: bool = True
    erase_opacity: int = 100
    sample_all_layers: bool = False
    sample_size: int = 1
    bound: WandBound = WandBound.AT_MOST


class ColorAreaTool:
    """Обрабатывает клики, раздельные настройки инструментов и живой предпросмотр."""

    def __init__(
        self,
        host: RegionViewHost,
        state: SelectionState,
        *,
        owner_qobject: QObject,
        submit_fn: Callable,
        has_active_job_fn: Callable[[], bool],
        cancel_fn: Callable[[], None],
        select_fn: Callable[[QPainterPath], None],
        clear_all_fn: Callable[[], None],
        sample_source_fn: Callable[[QImage], QImage | None] | None = None,
        color_eraser: ColorEraseOperation = erase_background,
    ) -> None:
        self.host = host
        self.state = state
        self._has_active_job = has_active_job_fn
        self._submit = submit_fn
        self._cancel_job = cancel_fn
        self._select = select_fn
        self._clear_all = clear_all_fn
        self._sample_source = sample_source_fn
        self._erase_color = color_eraser
        self._default_eraser = color_eraser is erase_background
        self._options: dict[str, ColorToolOptions] = {
            name: ColorToolOptions() for name in COLOR_REGION_TOOLS
        }
        self._last_tool: str = "magic_erase"
        self.display_image = QImage()
        self.seed: QPoint | None = None
        self.timer = QTimer(owner_qobject, singleShot=True, interval=65)
        self.timer.timeout.connect(self.preview_color)

    def _opts(self, tool: str | None = None) -> ColorToolOptions:
        name = self.host.editor.tool if tool is None else tool
        if name in COLOR_REGION_TOOLS:
            self._last_tool = name
            return self._options[name]
        return self._options[self._last_tool]

    def options_for(self, tool: str) -> ColorToolOptions:
        return self._opts(tool)

    @property
    def tolerance(self) -> int:
        return self._opts().tolerance

    @tolerance.setter
    def tolerance(self, value: int) -> None:
        self._opts().tolerance = max(0, min(255, int(value)))

    @property
    def contiguous(self) -> bool:
        return self._opts().contiguous

    @contiguous.setter
    def contiguous(self, value: bool) -> None:
        self._opts().contiguous = bool(value)

    @property
    def anti_alias(self) -> bool:
        return self._opts().anti_alias

    @anti_alias.setter
    def anti_alias(self, value: bool) -> None:
        self._opts().anti_alias = bool(value)

    @property
    def erase_opacity(self) -> int:
        return self._opts().erase_opacity

    @erase_opacity.setter
    def erase_opacity(self, value: int) -> None:
        self._opts().erase_opacity = max(1, min(100, int(value)))

    @property
    def sample_all_layers(self) -> bool:
        return self._opts().sample_all_layers

    @sample_all_layers.setter
    def sample_all_layers(self, value: bool) -> None:
        self._opts().sample_all_layers = bool(value)

    @property
    def sample_size(self) -> int:
        return self._opts().sample_size

    @sample_size.setter
    def sample_size(self, value: int) -> None:
        val = int(value)
        self._opts().sample_size = val if val in SAMPLE_SIZES else 1

    @property
    def bound(self) -> WandBound:
        return self._opts().bound

    @bound.setter
    def bound(self, value: WandBound) -> None:
        self._opts().bound = value if isinstance(value, WandBound) else WandBound.AT_MOST

    @property
    def preview(self) -> QImage:
        # Пока идёт пересчёт, прошлый кадр можно показывать, но нельзя применять.
        if self.timer.isActive() or self._has_active_job():
            return QImage()
        return self.display_image

    @preview.setter
    def preview(self, image: QImage) -> None:
        self.display_image = image

    def clear_preview(self) -> None:
        self.timer.stop()
        self._cancel_job()
        self.preview = QImage()
        self.seed = None
        clear_distance_cache()

    def has_pending(self) -> bool:
        return self.seed is not None or not self.preview.isNull()

    def hover(self) -> None:
        self.host.as_widget().setCursor(Qt.CrossCursor)

    def _schedule_refresh(self) -> None:
        if self.seed is not None:
            self._cancel_job()
            self.timer.start()
            # Сохраняем видимый кадр или контур палочки до завершения пересчёта.
            if not self.display_image.isNull():
                self.host.emit_changed()
            self.host.update()
        else:
            self.host.emit_changed()

    def _resolve_sample(self, opts: ColorToolOptions) -> QImage | None:
        if not opts.sample_all_layers or self._sample_source is None:
            return None
        return self._sample_source(self.host.image)

    def press(self, point: QPointF, source: QImage, modifiers=Qt.NoModifier) -> None:
        tool = self.host.editor.tool
        if tool in ("fill", "magic_recolor"):
            if not self.state.is_empty() and not self.state.selection.contains(point):
                self.host.show_hint("Click inside selection or press Esc to deselect")
                return
            seed = QPoint(math.floor(point.x()), math.floor(point.y()))
            if not source.rect().contains(seed):
                return
            # Для Fill клик в новую область автоматически фиксирует готовый предпросмотр.
            if tool == "fill" and not self.preview.isNull():
                self.accept_preview()
            self.seed = seed
            self.preview_color()
            return

        # magic_erase / magic_wand
        combine = modifiers & (Qt.ShiftModifier | Qt.AltModifier)
        old = self.state.selection
        old_mask = self.state.mask.copy() if self.state.mask is not None else None
        self._clear_all()
        if combine and not old.isEmpty() and tool == "magic_wand":
            self.state.previous_selection = old
            self.state.previous_mask = old_mask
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
        opts = self._opts(tool)
        sample_img = self._resolve_sample(opts)
        if tool == "magic_wand":
            self._submit(
                partial(
                    wand_selection,
                    contiguous=opts.contiguous,
                    anti_alias=opts.anti_alias,
                    sample_size=opts.sample_size,
                    bound=opts.bound,
                    sample_image=sample_img,
                    return_mask=True,
                ),
                self.seed,
                opts.tolerance,
            )
            return
        if tool == "fill":
            ed = self.host.editor
            clip = QPainterPath(self.state.selection) if not self.state.is_empty() else None
            self._submit(
                partial(
                    flood_fill,
                    opacity=ed.brush_opacity,
                    contiguous=opts.contiguous,
                    anti_alias=opts.anti_alias,
                    sample_image=sample_img,
                    clip_path=clip,
                ),
                self.seed,
                QColor(ed.brush_color),
                opts.tolerance,
            )
            return
        if tool == "magic_recolor":
            ed = self.host.editor
            clip = QPainterPath(self.state.selection) if not self.state.is_empty() else None
            self._submit(
                partial(
                    recolor_region,
                    opacity=ed.brush_opacity,
                    contiguous=opts.contiguous,
                    anti_alias=opts.anti_alias,
                    mode=ed.recolor_mode,
                    sample_image=sample_img,
                    clip_path=clip,
                ),
                self.seed,
                QColor(ed.brush_color),
                opts.tolerance,
            )
            return
        if tool != "magic_erase":
            return
        if self._default_eraser:
            operation = partial(
                erase_background,
                contiguous=opts.contiguous,
                anti_alias=opts.anti_alias,
                opacity=opts.erase_opacity / 100.0,
                sample_image=sample_img,
            )
        elif opts.contiguous:
            # Совместимость с внедряемой тестовой реализацией color_eraser(image, seed, tol, *, cancel).
            operation = self._erase_color
        else:
            operation = partial(
                erase_background,
                contiguous=False,
                anti_alias=opts.anti_alias,
                opacity=opts.erase_opacity / 100.0,
                sample_image=sample_img,
            )
        self._submit(operation, self.seed, opts.tolerance)

    def set_tolerance(self, value: int) -> None:
        self.tolerance = value
        self._schedule_refresh()

    def set_contiguous(self, value: bool) -> None:
        self.contiguous = value
        self._schedule_refresh()

    def set_anti_alias(self, value: bool) -> None:
        self.anti_alias = value
        self._schedule_refresh()

    def set_erase_opacity(self, value: int) -> None:
        self.erase_opacity = value
        if self.host.editor.tool == "magic_erase":
            self._schedule_refresh()

    def set_sample_all_layers(self, value: bool) -> None:
        self.sample_all_layers = value
        self._schedule_refresh()

    def set_sample_size(self, value: int) -> None:
        self.sample_size = value
        if self.host.editor.tool == "magic_wand":
            self._schedule_refresh()

    def set_bound(self, value: WandBound) -> None:
        self.bound = value
        self._schedule_refresh()

    def refresh_color_preview(self) -> None:
        if self.seed is not None and self.host.editor.tool in ("fill", "magic_recolor"):
            self._cancel_job()
            self.timer.start()

    def receive(self, result: object, source: QImage) -> bool:
        """Обработать готовый результат фоновой задачи. Возвращает True, если обработано."""
        tool = self.host.editor.tool
        if tool == "magic_wand":
            if isinstance(result, WandSelection) and not result.isEmpty():
                sel_mask = SelectionMask(result.mask, result.origin) if not result.mask.isNull() else None
                self._select(result.path, mask=sel_mask)
            elif isinstance(result, QPainterPath) and not result.isEmpty():
                self._select(result, mask=None)
            else:
                self.state.selection = QPainterPath()
                self.state.mask = None
                self.state.frame = None
                self.host.show_hint(result if isinstance(result, str) else "No matching region")
                self.host.emit_changed()
                self.host.update()
            return True
        if tool not in LIVE_PREVIEW_COLOR_TOOLS:
            return False
        if not isinstance(result, QImage) or result.isNull() or result.size() != source.size():
            self.preview = QImage()
            self.host.show_hint("No matching region or usable surrounding pixels")
        elif tool == "magic_erase":
            self.preview = result
            self.host.show_hint("Enter to erase · Undo or Esc to cancel")
        elif tool == "magic_recolor":
            self.preview = result
            self.host.show_hint("Enter to apply recolor · adjust color or tolerance · Esc to cancel")
        else:
            self.preview = result
            self.host.show_hint("Enter or click next area to apply fill · Esc to cancel")
        self.host.emit_changed()
        self.host.update()
        return True

    def accept_preview(self) -> bool:
        tool = self.host.editor.tool
        if tool not in LIVE_PREVIEW_COLOR_TOOLS or self.preview.isNull():
            return False
        result = self.preview
        if tool in ("magic_recolor", "fill"):
            self.clear_preview()
            self.state.mark_committed()
            before_state = self.state.snapshot_state() if not self.state.is_empty() else None
            self.host.apply_region_result(result, region_state=before_state)
        else:
            self._clear_all()
            self.host.apply_region_result(result)
        self.host.show_hint("Filled" if tool == "fill" else "Applied")
        return True

    def handle_key(self, name: str, *, has_active_job: bool) -> bool:
        tool = self.host.editor.tool
        if name == "ENTER" and tool in LIVE_PREVIEW_COLOR_TOOLS:
            self.accept_preview()
            return True
        if (
            name == "ESC"
            and tool in LIVE_PREVIEW_COLOR_TOOLS
            and (self.seed is not None or not self.preview.isNull() or has_active_job)
            and not self.state.is_empty()
        ):
            self.clear_preview()
            self.host.show_hint("Cancelled")
            self.host.emit_changed()
            self.host.update()
            return True
        return False
