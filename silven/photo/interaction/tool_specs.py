"""Декларативная таблица свойств инструментов редактора фото (курсор, подсказка, группа)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt

from ...photo_algorithms import REGION_TOOLS
from ..draw import DRAW_TOOLS, SHAPE_TOOLS

if TYPE_CHECKING:
    from ..ports import PhotoInteractionHost


@dataclass(frozen=True)
class ToolSpec:
    """Описание поведения инструмента в редакторе фото."""

    cursor: Qt.CursorShape | None = None
    hint: str = ""
    opens_editor: bool = True
    last_group: str = ""  # "draw" | "shape" | "eraser" | "select" | ""
    paint_cursor: bool = False
    exits_to_pan_on_esc: bool = True


_DEFAULT_SPEC = ToolSpec(cursor=None, hint="", opens_editor=False, exits_to_pan_on_esc=False)

TOOL_SPECS: dict[str, ToolSpec] = {
    "view": _DEFAULT_SPEC,
    "move": ToolSpec(cursor=None, hint="", opens_editor=True, exits_to_pan_on_esc=True),
    "crop": ToolSpec(cursor=Qt.CrossCursor, hint="", opens_editor=False, exits_to_pan_on_esc=False),
    # Инструменты рисования (DRAW_TOOLS)
    "brush": ToolSpec(
        cursor=Qt.BlankCursor,
        hint="Brush: drag to apply · Shift — straight · [ ] — px",
        last_group="draw",
        paint_cursor=True,
    ),
    "soft_brush": ToolSpec(
        cursor=Qt.BlankCursor,
        hint="Soft brush: drag to paint · Shift — straight line · [ ] — px",
        last_group="draw",
        paint_cursor=True,
    ),
    "highlighter": ToolSpec(
        cursor=Qt.BlankCursor,
        hint="Marker: drag to highlight · Shift — straight line · [ ] — px",
        last_group="draw",
        paint_cursor=True,
    ),
    "blur": ToolSpec(
        cursor=Qt.BlankCursor,
        hint="Blur: drag to paint · Shift — straight line · [ ] — px",
        last_group="draw",
        paint_cursor=True,
    ),
    "pixelate": ToolSpec(
        cursor=Qt.BlankCursor,
        hint="Pixelate: drag to paint · Shift — straight line · [ ] — px",
        last_group="draw",
        paint_cursor=True,
    ),
    # Ластик и восстановление
    "eraser": ToolSpec(
        cursor=Qt.BlankCursor,
        hint="Eraser (Alt — restore): drag to apply · Shift — straight · [ ] — px",
        last_group="eraser",
        paint_cursor=True,
    ),
    "restore": ToolSpec(
        cursor=Qt.BlankCursor,
        hint="Restore erased: drag to apply · Shift — straight · [ ] — px",
        paint_cursor=True,
    ),
    # Векторные фигуры (SHAPE_TOOLS)
    **{
        tool: ToolSpec(
            cursor=Qt.CrossCursor,
            hint="Drag to draw · Shift locks angle / 1:1 · adjust handles · Enter — apply",
            last_group="shape",
        )
        for tool in SHAPE_TOOLS
    },
    # Текст и пипетка
    "text": ToolSpec(
        cursor=Qt.IBeamCursor,
        hint="Click image to add text · Ctrl+Enter — apply · Esc — cancel",
    ),
    "eyedropper": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Eyedropper: click to pick color",
    ),
    # Инструменты областей (REGION_TOOLS)
    "magic_wand": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Click a color to select · Shift adds · Alt subtracts",
        last_group="select",
    ),
    "magic_erase": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Click a color · adjust tolerance (0–255), AA & opacity · Enter to apply",
        last_group="eraser",
    ),
    "fill": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Fill: click an area · adjust color, tolerance (0–255) & AA · Enter or click next to apply",
        last_group="fill",
    ),
    "magic_recolor": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Magic Recolor: click a color · adjust tolerance (0–255), AA & color · Enter to apply",
        last_group="fill",
    ),
    "heal": ToolSpec(
        cursor=Qt.BlankCursor,
        paint_cursor=True,
        hint="Paint over the area to remove · release to fill · [ ] — size",
        last_group="eraser",
    ),
    "rectangle": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Drag a rectangle • Shift to add • Alt to subtract",
        last_group="select",
    ),
    "ellipse": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Drag an ellipse • Shift to add • Alt to subtract",
        last_group="select",
    ),
    "polygon": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Click corners • Backspace to undo • Enter or double-click to close",
        last_group="select",
    ),
    "lasso": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="Draw a loop · drag inside to move · Delete to erase",
        last_group="select",
    ),
    "magnetic_lasso": ToolSpec(
        cursor=Qt.CrossCursor,
        hint="",  # динамическая подсказка зависит от бинда клавиши прямой линии
        last_group="select",
    ),
}

PAINT_CURSOR_TOOLS = frozenset(name for name, spec in TOOL_SPECS.items() if spec.paint_cursor)
EDITOR_ACTION_TOOLS = frozenset(
    ("eraser", "restore", "eyedropper", "move", "text", *DRAW_TOOLS, *SHAPE_TOOLS, *REGION_TOOLS)
)


def spec_for(tool: str) -> ToolSpec:
    return TOOL_SPECS.get(tool, _DEFAULT_SPEC)


def is_paint_cursor_tool(tool: str) -> bool:
    return spec_for(tool).paint_cursor


def is_editor_action_tool(tool: str) -> bool:
    return spec_for(tool).exits_to_pan_on_esc


def record_last_tool(editor, tool: str) -> None:
    """Запомнить последний выбранный инструмент в соответствующей группе панели."""
    group = spec_for(tool).last_group
    if group == "draw":
        editor.last_draw_tool = tool
    elif group == "fill":
        editor.last_fill_tool = tool
    elif group == "shape":
        editor.last_shape_tool = tool
    elif group == "eraser":
        editor.last_eraser_tool = tool
    elif group == "select":
        editor.last_select_tool = tool


def tool_hint(tool: str, *, magnetic_lasso_hint: Callable[[], str] | None = None) -> str:
    if tool == "magnetic_lasso" and magnetic_lasso_hint is not None:
        return magnetic_lasso_hint()
    return spec_for(tool).hint


def apply_tool_cursor(
    host: PhotoInteractionHost,
    tool: str,
    *,
    space_pan: bool = False,
    quick_pick: bool = False,
    cropping: bool = False,
) -> None:
    """Единая точка установки курсора для активного инструмента и временных режимов."""
    if space_pan:
        host.setCursor(Qt.OpenHandCursor)
        return
    if quick_pick or cropping:
        host.setCursor(Qt.CrossCursor)
        return
    cursor = spec_for(tool).cursor
    if cursor is not None:
        host.setCursor(cursor)
    else:
        host.unsetCursor()
