"""Модель редактора фото: двухслойный PhotoEditor, OverlayLayer, история и пиксельные операции."""
from __future__ import annotations

from .history import _EditorSnapshot, undo_stack_bytes
from .model import PhotoEditor
from .overlay import OverlayLayer, _mapped_annotation, _rotate_point
from .pixels import _draw_on_qimage, _restore_on_qimage, checkerboard_brush, has_transparent_pixels
from .selection_mask import SelectionMask

__all__ = [
    "OverlayLayer",
    "PhotoEditor",
    "SelectionMask",
    "_EditorSnapshot",
    "_draw_on_qimage",
    "_mapped_annotation",
    "_restore_on_qimage",
    "_rotate_point",
    "checkerboard_brush",
    "has_transparent_pixels",
    "undo_stack_bytes",
]
