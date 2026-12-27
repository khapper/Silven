"""Общие константы, хелперы и резолвер пакетных атрибутов для режима Photo."""
from __future__ import annotations

import sys
from typing import Any

from PySide6.QtCore import QRect, QTimer

from .. import theme

TRANSLUCENT = theme.TRANSLUCENT  # полупрозрачный фон окна (видно размытый рабочий стол)

PHOTO_KEYS = [
    ("← / →, PgUp / PgDn, Space", "Previous / next photo in the folder"),
    ("Home / End", "First / last photo"),
    ("Wheel, + / −, ↑ / ↓", "Zoom in / out (to the cursor)"),
    ("Drag", "Move the photo"),
    ("Double-click, 0 / 1", "Fit to window / 100%"),
    ("R / Shift+R", "Rotate right / left"),
    ("C", "Crop active layer or canvas (Enter — apply/save, Esc — cancel)"),
    ("D / B / U / I", "Brush / Eraser / Restore erased / Eyedropper"),
    ("Drawing & Shapes", "Brush menu (Marker, Soft, Blur, Pixelate) · Shapes (Shift locks angle / 1:1)"),
    ("Text", "Click canvas to type · Ctrl+Enter or click outside — apply · Esc — cancel"),
    ("Magic eraser", "Click a color, adjust tolerance (0–255), AA and opacity, then press Enter"),
    ("Fill / Recolor", "Click an area to preview, adjust color, tolerance or AA, then Enter (or click next area in Fill)"),
    ("Healing brush", "Paint over the area to remove and release to fill"),
    ("Magnetic Lasso", "Click anchors. Backspace removes the last one. Enter closes the outline."),
    ("Lasso / Magnetic lasso", "Drag inside to move. Delete erases inside; Shift+Delete erases outside."),
    ("[ / ]", "Decrease / increase brush or eraser width (px)"),
    ("Ctrl+V", "Paste image from clipboard as Layer 2"),
    ("Ctrl+Z", "Cancel preview, remove last anchor or undo last edit"),
    ("Shift+Drop", "Overlay dropped image as Layer 2"),
    ("Ctrl+S", "Save a copy (PNG when transparent / edited)"),
    ("Enter", "While viewing: toggle picture-only mode. While editing: apply a crop or magic erase preview."),
    ("F", "Full screen (Esc — exit)"),
    ("T", "Always on top"),
    ("Ctrl+W, Q", "Close this photo"),
    ("Ctrl+O", "Open a file"),
    ("Right-click", "Menu"),
]


def pkg_attr(name: str, fallback: Any) -> Any:
    """Вернуть атрибут пакета ``silven.photo`` (уважает monkeypatch на пакете в тестах)."""
    pkg = sys.modules.get("silven.photo")
    return getattr(pkg, name, fallback) if pkg is not None else fallback


def has_transparent_pixels(image) -> bool:
    from .editor import has_transparent_pixels as check

    return check(image)


def show_like(win, geometry: QRect, maximized: bool = False) -> None:
    """Показать окно с нужным размером и состоянием.

    Скрытое прозрачное окно, которое сразу показывают развёрнутым (showMaximized),
    Windows иногда разворачивает, а Qt об этом не узнаёт: интерфейс остаётся старого
    размера, а остальное окно — белое. Поэтому сначала показываем окно обычным,
    а разворачиваем уже видимое — как если бы это сделал пользователь.
    """
    win.setGeometry(geometry)
    win.show()
    if maximized:
        QTimer.singleShot(0, win.showMaximized)
