"""Пакет окна настроек Silven — совместимый публичный фасад."""
from __future__ import annotations

from .. import winintegration as wi
from .dialog import SettingsDialog
from .shortcuts_page import KeyChip, ShortcutsPage
from .widgets import (
    ACCENT_PRESETS,
    CONTROL_WIDTH,
    PANEL_PRESETS,
    TINT_PRESETS,
    BackgroundPicker,
    Card,
    ColorPicker,
    FolderPicker,
    PercentSlider,
    Swatch,
    _combo,
    _NoWheelCombo,
    _NoWheelDoubleSpin,
    _NoWheelSpin,
    _ScrollAlign,
    _spin,
    align_with_scrollbar,
    audio_device_combo,
)

__all__ = [
    "ACCENT_PRESETS",
    "CONTROL_WIDTH",
    "PANEL_PRESETS",
    "TINT_PRESETS",
    "BackgroundPicker",
    "Card",
    "ColorPicker",
    "FolderPicker",
    "KeyChip",
    "PercentSlider",
    "SettingsDialog",
    "ShortcutsPage",
    "Swatch",
    "_NoWheelCombo",
    "_NoWheelDoubleSpin",
    "_NoWheelSpin",
    "_ScrollAlign",
    "_combo",
    "_spin",
    "align_with_scrollbar",
    "audio_device_combo",
    "wi",
]


def _pyinstaller_bundle_hints():  # pragma: no cover
    from . import (  # noqa: F401
        dialog,
        sections_general,
        sections_media,
        sections_video,
        shortcuts_page,
        widgets,
    )
