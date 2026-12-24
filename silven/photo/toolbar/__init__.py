"""Пакет панели инструментов фоторедактора (PhotoEditBar, поповеры, виджеты, иконки)."""
from __future__ import annotations

from .bar import PhotoEditBar
from .context_row import PhotoEditContextRow
from .icons import _make_tool_icon, make_draw_icon
from .popups import BrushPalettePopup, TextOptionsPopup, _TextPresetTile
from .widgets import (
    BRUSH_PALETTE,
    ERASER_TOOL_LABELS,
    ERASER_TOOLS,
    SELECT_TOOLS,
    _ClickableValueLabel,
    _ColorSwatchButton,
    _make_pill,
    _MenuAction,
    _PaletteSwatchButton,
    _ResetSlider,
    _RoundedPopup,
    _SplitToolButton,
    brush_slider_to_px,
    px_to_brush_slider,
)

__all__ = [
    "BRUSH_PALETTE",
    "ERASER_TOOL_LABELS",
    "ERASER_TOOLS",
    "SELECT_TOOLS",
    "BrushPalettePopup",
    "PhotoEditBar",
    "PhotoEditContextRow",
    "TextOptionsPopup",
    "_ClickableValueLabel",
    "_ColorSwatchButton",
    "_MenuAction",
    "_PaletteSwatchButton",
    "_ResetSlider",
    "_RoundedPopup",
    "_SplitToolButton",
    "_TextPresetTile",
    "_make_pill",
    "_make_tool_icon",
    "brush_slider_to_px",
    "make_draw_icon",
    "px_to_brush_slider",
]
