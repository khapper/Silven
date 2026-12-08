"""Всё, что связано с Windows: тёмный заголовок окон, регистрация Silven как
видеоплеера и просмотра фото («Приложения по умолчанию», «Открыть с помощью»),
один экземпляр, «поверх всех окон», Проводник и Корзина.

У программы три режима — видеоплеер, просмотр фото (--photo) и аудиоплеер (--audio).
Это разные процессы со своим «одним экземпляром»: фото открываются в уже запущенном
просмотре фото, аудио — в аудиоплеере, видео — в основном плеере."""
from __future__ import annotations

import importlib

from .. import APP_NAME

_EXPORTS: dict[str, str] = {
    "IS_WIN": ".dwm",
    "WindowStyler": ".dwm",
    "enable_backdrop": ".dwm",
    "set_on_top": ".dwm",
    "style_native_window": ".dwm",
    "AUDIO": ".ipc",
    "FFMPEG_BANNER": ".ipc",
    "HUB": ".ipc",
    "PHOTO": ".ipc",
    "VIDEO": ".ipc",
    "InstanceServer": ".ipc",
    "StartupRouter": ".ipc",
    "_mode_command": ".ipc",
    "_open_in_mode": ".ipc",
    "_primary_mutex": ".ipc",
    "_server_name": ".ipc",
    "acquire_or_hand_off": ".ipc",
    "acquire_primary": ".ipc",
    "audio_player_command": ".ipc",
    "ffmpeg_terminal_command": ".ipc",
    "hand_off": ".ipc",
    "launch_command": ".ipc",
    "open_ffmpeg_terminal": ".ipc",
    "open_in_audio_player": ".ipc",
    "open_in_photo_viewer": ".ipc",
    "open_in_video_player": ".ipc",
    "photo_viewer_command": ".ipc",
    "release_primary": ".ipc",
    "send_to_running": ".ipc",
    "spawn_warmup": ".ipc",
    "video_player_command": ".ipc",
    "warmup_command": ".ipc",
    "AUDIO_EXTS": ".registry",
    "AUDIO_PROGID": ".registry",
    "AUTOSTART_KEY": ".registry",
    "CAPABILITIES_KEY": ".registry",
    "PHOTO_EXTS": ".registry",
    "PHOTO_PROGID": ".registry",
    "PROGID": ".registry",
    "VIDEO_EXTS": ".registry",
    "_notify_shell": ".registry",
    "_unregister_names": ".registry",
    "autostart_command": ".registry",
    "is_autostart_enabled": ".registry",
    "is_registered": ".registry",
    "open_default_apps_settings": ".registry",
    "register": ".registry",
    "set_autostart": ".registry",
    "unregister": ".registry",
    "TrashCancelled": ".shell",
    "create_audio_desktop_shortcut": ".shell",
    "create_desktop_shortcut": ".shell",
    "move_to_trash": ".shell",
    "reveal_in_explorer": ".shell",
    "TaskbarMediaControls": ".taskbar",
}

__all__ = ["APP_NAME", *sorted(_EXPORTS)]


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
    from . import dwm, ipc, registry, shell, smtc, taskbar  # noqa: F401
