"""Регистрация Silven в реестре Windows («Приложения по умолчанию», «Открыть с помощью»)."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from .. import APP_NAME
from ..media import (
    AUDIO_EXTS as _MEDIA_AUDIO_EXTS,
    PHOTO_EXTS as _MEDIA_PHOTO_EXTS,
    PLAYLIST_EXTS,
    VIDEO_ONLY_EXTS,
)
from .dwm import IS_WIN
from .ipc import AUDIO, PHOTO, launch_command

PROGID = f"{APP_NAME}.Video"
PHOTO_PROGID = f"{APP_NAME}.Image"
AUDIO_PROGID = f"{APP_NAME}.Audio"
CAPABILITIES_KEY = rf"Software\{APP_NAME}\Capabilities"
AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
log = logging.getLogger(__name__)


def _mode_icon(mode: str, fallback: str) -> str:
    """Путь к отдельной иконке формата (video/photo/audio.ico), с откатом на общую."""
    ico = Path(__file__).resolve().parent.parent / "assets" / f"{mode}.ico"
    return f'"{ico}"' if ico.is_file() else fallback

VIDEO_EXTS = [f".{e}" for e in sorted(VIDEO_ONLY_EXTS - {"gif"})]
# Фото (открываются в просмотре фото). GIF не регистрируем — он бывает анимацией; ICO не трогаем.
PHOTO_EXTS = [f".{e}" for e in sorted(_MEDIA_PHOTO_EXTS - {"ico"})]
AUDIO_EXTS = [f".{e}" for e in sorted(_MEDIA_AUDIO_EXTS | PLAYLIST_EXTS)]


def _pkg_attr(name: str, default):
    pkg = sys.modules.get(__package__)
    return getattr(pkg, name, default) if pkg is not None else default


def register() -> None:
    """Регистрирует плеер для текущего пользователя (без прав администратора)."""
    if not IS_WIN:
        raise OSError("Registration is only available on Windows")
    import winreg

    get_cmd = _pkg_attr("launch_command", launch_command)
    cmd, icon = get_cmd()
    photo_cmd = get_cmd(mode=PHOTO)[0]  # фото — в просмотре фото (--photo)
    audio_cmd = get_cmd(mode=AUDIO)[0]  # звук и плейлисты — в аудиоплеере (--audio)
    HK = winreg.HKEY_CURRENT_USER

    def put(path, name, value):
        try:
            with winreg.CreateKeyEx(HK, path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        except OSError as exc:
            raise OSError(exc.errno, exc.strerror or str(exc), f"HKCU\\{path}",
                          getattr(exc, "winerror", None)) from exc

    for progid, kind, command, mode_key in (
        (PROGID, "Video", cmd, "video"),
        (PHOTO_PROGID, "Photo", photo_cmd, "photo"),
        (AUDIO_PROGID, "Audio", audio_cmd, "audio"),
    ):
        base = rf"Software\Classes\{progid}"
        put(base, "", f"{kind} ({APP_NAME})")
        put(base, "FriendlyTypeName", f"{kind} ({APP_NAME})")
        put(base + r"\DefaultIcon", "", _mode_icon(mode_key, icon))
        put(base + r"\shell", "", "open")
        put(base + r"\shell\open", "FriendlyAppName", APP_NAME)
        put(base + r"\shell\open\command", "", command)

    if getattr(sys, "frozen", False):
        app = rf"Software\Classes\Applications\{Path(sys.executable).name}"
        put(app, "FriendlyAppName", APP_NAME)
        put(app + r"\DefaultIcon", "", icon)
        put(app + r"\shell\open\command", "", cmd)
        for ext in VIDEO_EXTS + PHOTO_EXTS + AUDIO_EXTS:
            put(app + r"\SupportedTypes", ext, "")

    put(CAPABILITIES_KEY, "ApplicationName", APP_NAME)
    put(CAPABILITIES_KEY, "ApplicationDescription",
        "Video player with trimming and crop, audio & playlist player with tag editor, photo viewer")
    put(CAPABILITIES_KEY, "ApplicationIcon", icon)
    for exts, progid in ((VIDEO_EXTS, PROGID), (PHOTO_EXTS, PHOTO_PROGID), (AUDIO_EXTS, AUDIO_PROGID)):
        for ext in exts:
            put(CAPABILITIES_KEY + r"\FileAssociations", ext, progid)
            put(rf"Software\Classes\{ext}\OpenWithProgids", progid, "")
    put(r"Software\RegisteredApplications", APP_NAME, CAPABILITIES_KEY)
    _pkg_attr("_notify_shell", _notify_shell)()


def unregister() -> None:
    if not IS_WIN:
        return
    unreg = _pkg_attr("_unregister_names", _unregister_names)
    unreg(APP_NAME)
    set_autostart(False)
    _pkg_attr("_notify_shell", _notify_shell)()


def _unregister_names(name: str) -> None:
    """Убирает регистрацию под именем name (текущим или прежним)."""
    if not IS_WIN:
        return
    import winreg

    HK = winreg.HKEY_CURRENT_USER

    def delete_tree(path):
        try:
            with winreg.OpenKey(HK, path, 0, winreg.KEY_ALL_ACCESS) as k:
                while True:
                    try:
                        child = winreg.EnumKey(k, 0)
                    except OSError:
                        break
                    delete_tree(path + "\\" + child)
            winreg.DeleteKey(HK, path)
        except FileNotFoundError:
            pass

    def delete_value(path, name):
        try:
            with winreg.OpenKey(HK, path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, name)
        except FileNotFoundError:
            pass

    for progid, exts in ((f"{name}.Video", VIDEO_EXTS), (f"{name}.Image", PHOTO_EXTS), (f"{name}.Audio", AUDIO_EXTS)):
        delete_tree(rf"Software\Classes\{progid}")
        for ext in exts:
            delete_value(rf"Software\Classes\{ext}\OpenWithProgids", progid)
    delete_tree(rf"Software\Classes\Applications\{name}.exe")
    if name == APP_NAME and getattr(sys, "frozen", False):
        exe_name = Path(sys.executable).name
        if exe_name.lower() != f"{name}.exe".lower():
            app_key = rf"Software\Classes\Applications\{exe_name}"
            try:
                with winreg.OpenKey(HK, app_key) as k:
                    friendly, _ = winreg.QueryValueEx(k, "FriendlyAppName")
            except OSError:
                friendly = None
            if friendly == APP_NAME:
                delete_tree(app_key)
    delete_tree(rf"Software\{name}\Capabilities")
    delete_value(r"Software\RegisteredApplications", name)


def is_registered() -> bool:
    if not IS_WIN:
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\RegisteredApplications") as k:
            winreg.QueryValueEx(k, APP_NAME)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{PROGID}\shell\open\command") as k:
            value, _ = winreg.QueryValueEx(k, "")
        # фото добавились позже, а потом получили свой режим (--photo): регистрация
        # без них или со старой командой для фото считается устаревшей
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{PHOTO_PROGID}\shell\open\command") as k:
            photo_value, _ = winreg.QueryValueEx(k, "")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{AUDIO_PROGID}\shell\open\command") as k:
            audio_value, _ = winreg.QueryValueEx(k, "")
        get_cmd = _pkg_attr("launch_command", launch_command)
        expected_cmd, expected_icon = get_cmd()
        # путь к программе не поменялся
        if not (value == expected_cmd
                and photo_value == get_cmd(mode=PHOTO)[0]
                and audio_value == get_cmd(mode=AUDIO)[0]):
            return False
        for progid, mode_key in ((PROGID, "video"), (PHOTO_PROGID, "photo"), (AUDIO_PROGID, "audio")):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{progid}\DefaultIcon") as k:
                icon_val, _ = winreg.QueryValueEx(k, "")
            if icon_val != _mode_icon(mode_key, expected_icon):
                return False
        for ext, progid in ((".mp4", PROGID), (".jpg", PHOTO_PROGID), (".mp3", AUDIO_PROGID)):
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\{ext}\OpenWithProgids") as k:
                winreg.QueryValueEx(k, progid)
        return True
    except OSError:
        return False


def open_default_apps_settings(*, registered: bool = True) -> None:
    """Открывает «Параметры → Приложения по умолчанию» (сразу на странице плеера, если Windows умеет)."""
    if not IS_WIN:
        return
    if registered:
        try:
            os.startfile(f"ms-settings:defaultapps?registeredAppUser={APP_NAME}")
            return
        except OSError:
            pass
    os.startfile("ms-settings:defaultapps")


def _notify_shell():
    import ctypes

    try:
        ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # SHCNE_ASSOCCHANGED
    except Exception:
        pass


def autostart_command() -> str:
    """Команда автозапуска при входе в Windows (фоновый подогрев без консоли)."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return f'"{exe}" --warmup --autostart'
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    if IS_WIN and pythonw.exists():
        exe = pythonw
    run_py = Path(__file__).resolve().parent.parent.parent / "run.py"
    return f'"{exe}" "{run_py}" --warmup --autostart'


def is_autostart_enabled() -> bool:
    """True, если в автозапуске текущего пользователя прописан актуальный --warmup."""
    if not IS_WIN:
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as k:
            val, _ = winreg.QueryValueEx(k, APP_NAME)
        return str(val) == autostart_command()
    except OSError:
        return False


def set_autostart(enabled: bool) -> None:
    """Включает или выключает автозапуск Silven --warmup в HKCU\\...\\Run."""
    if not IS_WIN:
        return
    import winreg

    if enabled:
        cmd = autostart_command()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0, winreg.KEY_WRITE) as k:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, cmd)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, APP_NAME)
        except FileNotFoundError:
            pass
