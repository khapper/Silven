"""Главное окно Silven и контроллеры композиции (ленивый импорт: без загрузки Qt при импорте edit_state/ports)."""
from __future__ import annotations

import importlib

_EXPORTS: dict[str, str] = {
    # common
    "HUD_HIDE_MS": ".common",
    "HUD_ZONE": ".common",
    "folder_media": ".common",
    # чистая модель и диалог
    "EditState": ".edit_state",
    "VideoQueueStore": ".queue_store",
    "AudioMixerController": ".audio_mixer",
    "InsertLookDialog": ".insert_dialog",
    "open_insert_look_dialog": ".insert_dialog",
    "PictureDialog": ".picture_dialog",
    # контроллеры и главное окно
    "MainWindow": ".main",
    "PlaybackController": ".playback",
    "EditController": ".editing",
    "CropController": ".cropping",
    "FullscreenController": ".fullscreen",
    "FileController": ".files",
    "SaveController": ".saving",
    "JoinController": ".joining",
    "VideoMiniController": ".video_mini",
    "VideoQueueController": ".queue_controller",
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
    from . import (  # noqa: F401
        audio_mixer,
        common,
        cropping,
        edit_panel,
        edit_state,
        editing,
        export_builder,
        export_context,
        export_options,
        file_actions,
        files,
        fullscreen,
        insert_dialog,
        joining,
        main,
        picture_dialog,
        playback,
        ports,
        queue_controller,
        queue_store,
        saving,
        video_mini,
        video_queue,
    )
