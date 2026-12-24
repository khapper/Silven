"""Снимки состояния редактора фото (_EditorSnapshot) и оценка объёма памяти стека Undo/Redo."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QRect
from PySide6.QtGui import QImage

from ..draw import LiveShape, TextBox
from .overlay import OverlayLayer


@dataclass
class _EditorSnapshot:
    annotations: tuple[TextBox | LiveShape, ...]
    base_image: QImage | None
    base_pristine: QImage | None
    base_unrotated: QImage | None
    base_angle: float
    overlay: OverlayLayer | None
    active_layer: str
    dirty: bool
    base_dirty: bool = False
    dirty_before_angle: bool | None = None
    base_pristine_unrotated: QImage | None = None
    region_state: object | None = None
    base_patches: list[tuple[QRect, QImage]] | None = None

    def store_patches(self, rects):
        patches = [(rect, self.base_image.copy(rect)) for rect in rects]
        if all(not patch.isNull() for _, patch in patches):
            self.base_patches = patches
            self.base_image = None



def undo_stack_bytes(undo_stack: list[_EditorSnapshot], redo_stack: list[_EditorSnapshot]) -> int:
    """Посчитать суммарный объём уникальных буферов QImage в стеках Undo и Redo."""
    seen: set[int] = set()
    total = 0
    for snap in (*undo_stack, *redo_stack):
        if snap.base_patches:
            total += sum(patch.sizeInBytes() for _, patch in snap.base_patches)
        imgs = (
            snap.base_image,
            snap.base_pristine,
            snap.base_unrotated,
            snap.base_pristine_unrotated,
            snap.overlay.image if snap.overlay is not None else None,
            snap.overlay.pristine if snap.overlay is not None else None,
        )
        for img in imgs:
            if img is None or img.isNull():
                continue
            ck = int(img.cacheKey())
            if ck not in seen:
                seen.add(ck)
                total += int(img.sizeInBytes())
    return total
