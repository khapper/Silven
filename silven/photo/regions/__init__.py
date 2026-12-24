"""Пакет инструментов областей редактора фото (Magic Erase, Magic Wand, Fill, Recolor, Heal, Lasso)."""
from __future__ import annotations

from .color_tool import COLOR_REGION_TOOLS, ColorAreaTool
from .controller import RegionTools
from .lasso_tool import LassoSelectionTool
from .ops import _heal_engine, _mask, cut_selection, heal_region, snap_to_edge
from .painter import RegionOverlayPainter
from .selection_state import SelectionState
from .worker import ColorEraseOperation, RegionJobRunner, _RegionRequest, shutdown_workers

__all__ = [
    "COLOR_REGION_TOOLS",
    "ColorAreaTool",
    "ColorEraseOperation",
    "LassoSelectionTool",
    "RegionJobRunner",
    "RegionOverlayPainter",
    "RegionTools",
    "SelectionState",
    "_RegionRequest",
    "_heal_engine",
    "_mask",
    "cut_selection",
    "heal_region",
    "shutdown_workers",
    "snap_to_edge",
]
