"""Пакет просмотра и редактирования фотографий (Silven.exe --photo).

Работает в своём процессе и о видеоплеере ничего не знает: ни плеера, ни libmpv здесь нет.
Ленивый импорт позволяет импортировать ``silven.photo.ports`` без загрузки PySide6.
"""
from __future__ import annotations

import importlib

_EXPORTS: dict[str, tuple[str, str]] = {
    "PHOTO_KEYS": (".common", "PHOTO_KEYS"),
    "TRANSLUCENT": (".common", "TRANSLUCENT"),
    "has_transparent_pixels": (".common", "has_transparent_pixels"),
    "show_like": (".common", "show_like"),
    "read_image": ("..images", "read_image"),
    "_Prefetcher": (".loader", "_Prefetcher"),
    "_content_bounds": (".loader", "_content_bounds"),
    "folder_photos": (".loader", "folder_photos"),
    "_viewer_icon": (".home", "_viewer_icon"),
    "PhotoToolbar": (".home", "PhotoToolbar"),
    "_PhotoHome": (".home", "_PhotoHome"),
    "_PurePhotoWindow": (".display_modes", "_PurePhotoWindow"),
    "PhotoView": (".view", "PhotoView"),
    "PhotoWindow": (".window", "PhotoWindow"),
    "PhotoApp": (".app", "PhotoApp"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_rel, attr_name = target
    mod = importlib.import_module(mod_rel, __name__)
    val = getattr(mod, attr_name)
    globals()[name] = val
    return val


def _pyinstaller_bundle_hints():  # pragma: no cover
    """Статические ссылки для PyInstaller: ленивый __getattr__ не виден анализатору."""
    from . import (  # noqa: F401
        annotations,
        app,
        bar_autohide,
        camera,
        canvas_painter,
        common,
        display_modes,
        draw,
        editor,
        export_dialog,
        export_engine,
        file_ops,
        home,
        info_dialog,
        interaction,
        loader,
        menu_shortcuts,
        ports,
        regions,
        toolbar,
        transform,
        view,
        window,
    )
