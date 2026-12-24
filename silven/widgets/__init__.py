"""Виджеты интерфейса в духе macOS (ленивый импорт: --audio и --photo не подтягивают видеоредактор)."""
from __future__ import annotations

import importlib

_EXPORTS: dict[str, str] = {
    "SIDE_COLUMN": ".common",
    "SIDE_MARGIN": ".common",
    "SPEEDS": ".common",
    "ClickLabel": ".common",
    "RoundMenu": ".common",
    "Switch": ".common",
    "fmt_percent": ".common",
    "fmt_time": ".common",
    "set_prop": ".common",
    "ControlBar": ".controlbar",
    "ROW_H": ".editcards",
    "CardFlow": ".editbar",
    "CropCard": ".editcards",
    "EditBar": ".editbar",
    "EditCard": ".editcards",
    "ElidedLabel": ".editcards",
    "ExportCard": ".editcards",
    "MixRow": ".editcards",
    "Notice": ".editbar",
    "SpeedCard": ".editcards",
    "StatusIcon": ".editbar",
    "TargetSizeWidget": ".editcards",
    "Thumb": ".editcards",
    "TrimCard": ".editcards",
    "parse_size_input": ".editcards",
    "same_width": ".editcards",
    "short_target": ".editcards",
    "AppLogo": ".home",
    "Placeholder": ".home",
    "RecentRow": ".home",
    "AppleSlider": ".sliders",
    "SeekSlider": ".sliders",
    "SpeedSlider": ".sliders",
    "add_slider": ".sliders",
    "BottomPanel": ".video",
    "ClickOverlay": ".video",
    "HudWindow": ".video",
    "VideoFrame": ".video",
    "VideoWidget": ".video",
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    mod_rel = _EXPORTS.get(name)
    if mod_rel is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod = importlib.import_module(mod_rel, __name__)
    val = getattr(mod, name)
    globals()[name] = val
    return val


def _pyinstaller_bundle_hints():  # pragma: no cover
    """Статические ссылки для PyInstaller: ленивый __getattr__ не виден анализатору."""
    from . import common, controlbar, editbar, editcards, encoderchoices, fade, home, magic, seek_preview, sliders, video  # noqa: F401
