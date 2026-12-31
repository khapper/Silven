"""Компактный аудиоплеер — отдельный режим в том же exe (Silven.exe --audio).

Работает на headless libmpv (vo='null', vid='no') без чёрного окна видео и панели
видеомонтажа: показывает обложку, теги, пристыкованную очередь плейлиста/папки,
и позволяет редактировать теги и обложку прямо на файле без перекодирования звука.
"""
from __future__ import annotations

import importlib

_EXPORTS: dict[str, str] = {
    "AUDIO_KEYS": ".common",
    "AUDIO_OBSERVED": ".common",
    "IMAGE_OPEN_EXTS": ".common",
    "ROLE_ARTIST": ".common",
    "ROLE_CURRENT": ".common",
    "ROLE_INDEX": ".common",
    "ROLE_NUM": ".common",
    "ROLE_PATH": ".common",
    "ROLE_TITLE": ".common",
    "TRANSLUCENT": ".common",
    "AudioApp": ".controller",
    "AudioEngine": ".engine",
    "AudioPlaylist": ".playlist",
    "AudioTagDialog": ".tag_dialog",
    "AudioWindow": ".window",
    "CoverArtCard": ".tag_dialog",
    "MarqueeItemDelegate": ".queue_panel",
    "MiniPlayerBar": ".mini",
    "QueueListWidget": ".queue_panel",
    "QueueSidebar": ".queue_panel",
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
        aurora,
        chrome,
        common,
        controller,
        engine,
        favorites,
        loudness,
        mini,
        mini_controller,
        playback,
        playlist,
        ports,
        queue_delegate,
        queue_panel,
        queue_widgets,
        saved_playlists,
        saved_playlists_bridge,
        saved_playlists_store,
        saved_playlists_widgets,
        settings_io,
        tag_cache,
        tag_dialog,
        tag_writer,
        track_meta,
        volume_overlay,
        win_media,
        window,
    )
