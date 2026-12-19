"""Системная медиасессия Windows для аудиоплеера."""
from __future__ import annotations

import atexit
from functools import cache
import logging
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID
from weakref import ref

from PySide6.QtCore import QBuffer, QIODevice, QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication

log = logging.getLogger("silven.audio.smtc")
_AUDIO_APP_ID = "Silven.AudioPlayer"
_AUDIO_APP_NAME = "Silven Audio"


def _make_com_types():
    import ctypes
    from ctypes import wintypes

    guid = ctypes.c_ubyte * 16

    class PropertyKey(ctypes.Structure):
        _fields_ = [("fmtid", guid), ("pid", wintypes.DWORD)]

    class PropertyValue(ctypes.Union):
        _fields_ = [("string", ctypes.c_wchar_p), ("storage", ctypes.c_void_p * 2)]

    class PropVariant(ctypes.Structure):
        _fields_ = [("vt", wintypes.WORD), ("reserved", wintypes.WORD * 3), ("value", PropertyValue)]

    return guid, PropertyKey, PropertyValue, PropVariant


def set_process_app_id(app_id: str = _AUDIO_APP_ID) -> None:
    """Назначить явный AppUserModelID процессу до привязки/создания системной медиасессии."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.OleDLL("shell32").SetCurrentProcessExplicitAppUserModelID(app_id)
    except OSError:
        log.debug("Could not set process AppUserModelID", exc_info=True)


def _programs_dir() -> Path | None:
    import ctypes

    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0002, None, 0, buf) == 0 and buf.value:
        p = Path(buf.value)
        if p.is_dir():
            return p
    appdata = os.environ.get("APPDATA")
    if appdata:
        p = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        if p.is_dir():
            return p
    return None


def _write_app_shortcut(
    lnk_path: Path,
    target: str,
    args: str,
    workdir: str,
    icon_path: str,
    description: str,
    app_id: str,
) -> None:
    """Создать или обновить ярлык меню «Пуск» с PKEY_AppUserModel_ID для Windows SMTC."""
    import ctypes
    from ctypes import wintypes

    guid, PropertyKey, _PropertyValue, PropVariant = _make_com_types()
    clsid_link = guid.from_buffer_copy(UUID("00021401-0000-0000-C000-000000000046").bytes_le)
    iid_link = guid.from_buffer_copy(UUID("000214F9-0000-0000-C000-000000000046").bytes_le)
    iid_pstore = guid.from_buffer_copy(UUID("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99").bytes_le)
    iid_pfile = guid.from_buffer_copy(UUID("0000010b-0000-0000-C000-000000000046").bytes_le)
    fmt_aumid = guid.from_buffer_copy(UUID("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3").bytes_le)

    ole32_raw = ctypes.WinDLL("ole32")
    ole32 = ctypes.OleDLL("ole32")
    hr_init = ole32_raw.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    shell_link = ctypes.c_void_p()
    pstore = ctypes.c_void_p()
    pfile = ctypes.c_void_p()
    try:
        ole32.CoCreateInstance(ctypes.byref(clsid_link), None, 1, ctypes.byref(iid_link), ctypes.byref(shell_link))
        vt = ctypes.cast(shell_link, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        qi = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(guid), ctypes.POINTER(ctypes.c_void_p))(vt[0])
        rel = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vt[2])
        set_desc = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt[7])
        set_workdir = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt[9])
        set_args = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt[11])
        set_icon = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int)(vt[17])
        set_path = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p)(vt[20])

        set_path(shell_link, target)
        set_args(shell_link, args)
        set_workdir(shell_link, workdir)
        set_desc(shell_link, description)
        set_icon(shell_link, icon_path, 0)

        saved = False
        if qi(shell_link, ctypes.byref(iid_pstore), ctypes.byref(pstore)) >= 0 and pstore:
            ps_vt = ctypes.cast(pstore, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            ps_rel = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(ps_vt[2])
            ps_set = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PropertyKey), ctypes.POINTER(PropVariant))(ps_vt[6])
            ps_commit = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(ps_vt[7])
            pv = PropVariant()
            pv.vt = 31  # VT_LPWSTR
            pv.value.string = app_id
            hr_set = ps_set(pstore, ctypes.byref(PropertyKey(fmt_aumid, 5)), ctypes.byref(pv))
            hr_commit = ps_commit(pstore) if hr_set >= 0 else hr_set
            ps_rel(pstore)
            pstore = ctypes.c_void_p()
            if hr_commit < 0:
                return False

        if qi(shell_link, ctypes.byref(iid_pfile), ctypes.byref(pfile)) >= 0 and pfile:
            pf_vt = ctypes.cast(pfile, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            pf_rel = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(pf_vt[2])
            pf_save = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_wchar_p, wintypes.BOOL)(pf_vt[6])
            hr_save = pf_save(pfile, str(lnk_path), True)
            saved = hr_save >= 0
            pf_rel(pfile)
            pfile = ctypes.c_void_p()
        rel(shell_link)
        shell_link = ctypes.c_void_p()
        return saved
    finally:
        for iface in (pfile, pstore, shell_link):
            if iface:
                iv = ctypes.cast(iface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(iv[2])(iface)
        if hr_init in (0, 1):
            ole32_raw.CoUninitialize()


def _ensure_start_menu_shortcut(icon: str) -> None:
    programs = _programs_dir()
    if programs is None:
        return
    from ..paths import ROOT
    from .ipc import audio_player_command

    target, *args = audio_player_command([])
    args_str = subprocess.list2cmdline(args)
    workdir = str(Path(target).parent if getattr(sys, "frozen", False) else ROOT)
    lnk_path = programs / f"{_AUDIO_APP_NAME}.lnk"
    spec = (str(lnk_path), target, args_str, workdir, icon, _AUDIO_APP_ID)
    if getattr(_ensure_start_menu_shortcut, "_last_spec", None) == spec and lnk_path.is_file():
        return
    if _write_app_shortcut(lnk_path, target, args_str, workdir, icon, _AUDIO_APP_NAME, _AUDIO_APP_ID):
        _ensure_start_menu_shortcut._last_spec = spec


def _identify_media_window(hwnd):
    """Передать оболочке имя, значок и команду запуска окна аудиоплеера."""
    import ctypes
    from ctypes import wintypes
    import winreg

    from PySide6.QtWidgets import QApplication

    from ..paths import ASSETS_DIR, FROZEN
    from .ipc import AUDIO, launch_command

    app = QApplication.instance()
    if app is None or not app.property("_silven_resident"):
        set_process_app_id(_AUDIO_APP_ID)
    icon_file = ASSETS_DIR / "app.ico"
    icon = sys.executable if FROZEN else str(icon_file)
    try:
        key = rf"Software\Classes\AppUserModelId\{_AUDIO_APP_ID}"
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as entry:
            winreg.SetValueEx(entry, "DisplayName", 0, winreg.REG_SZ, _AUDIO_APP_NAME)
            if icon_file.is_file():
                winreg.SetValueEx(entry, "IconUri", 0, winreg.REG_SZ, str(icon_file))
    except OSError:
        log.debug("Could not register the media session display name", exc_info=True)

    try:
        _ensure_start_menu_shortcut(icon)
    except OSError:
        log.debug("Could not update Start Menu media shortcut", exc_info=True)

    guid, PropertyKey, _PropertyValue, PropVariant = _make_com_types()
    iid = guid.from_buffer_copy(UUID("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99").bytes_le)
    fmt = guid.from_buffer_copy(UUID("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3").bytes_le)
    store = ctypes.c_void_p()
    shell = ctypes.OleDLL("shell32")
    get_store = shell.SHGetPropertyStoreForWindow
    get_store.argtypes = [wintypes.HWND, ctypes.POINTER(guid), ctypes.POINTER(ctypes.c_void_p)]
    get_store(hwnd, ctypes.byref(iid), ctypes.byref(store))
    vtable = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    release = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vtable[2])
    set_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PropertyKey),
                                  ctypes.POINTER(PropVariant))(vtable[6])
    try:
        command = launch_command(mode=AUDIO)[0].removesuffix(' "%1"')
        # Свойства перезапуска должны быть установлены перед самим AppUserModelID.
        for pid, text in ((2, command), (3, f"{icon},0"), (4, _AUDIO_APP_NAME), (5, _AUDIO_APP_ID)):
            variant = PropVariant()
            variant.vt = 31  # VT_LPWSTR
            variant.value.string = text
            result = set_value(store, ctypes.byref(PropertyKey(fmt, pid)), ctypes.byref(variant))
            if result < 0 and pid == 5:
                raise OSError(f"Could not set the media window identity (HRESULT {result:#x})")
    finally:
        release(store)


def identify_audio_window(hwnd: int) -> bool:
    """Назначить окну аудиоплеера AppUserModelID до показа, чтобы оно всегда группировалось на ярлыке Silven Audio."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        _identify_media_window(hwnd)
        return True
    except OSError:
        log.debug("Could not identify audio window", exc_info=True)
        return False


@cache
def _initialize_winrt():
    from winrt.runtime import ApartmentType, init_apartment, uninit_apartment

    # COM-апартамент принадлежит GUI-потоку и живёт до завершения приложения.
    init_apartment(ApartmentType.SINGLE_THREADED)
    atexit.register(uninit_apartment)


class MediaControls(QObject):
    command = Signal(str)
    _button = Signal(object, str)
    _artwork = Signal(int, object)

    def __init__(self, parent):
        super().__init__(parent)
        _initialize_winrt()
        from winrt.windows.media import MediaPlaybackStatus, MediaPlaybackType, SystemMediaTransportControlsButton
        from winrt.windows.media.interop import get_for_window

        self._get_for_window = get_for_window
        self._status = MediaPlaybackStatus
        self._music = MediaPlaybackType.MUSIC
        self._commands = {
            SystemMediaTransportControlsButton.PLAY: "play",
            SystemMediaTransportControlsButton.PAUSE: "pause",
            SystemMediaTransportControlsButton.NEXT: "next",
            SystemMediaTransportControlsButton.PREVIOUS: "previous",
        }
        self._hwnd = 0
        self._controls = self._binding = self._token = None
        self._metadata = self._playback = None
        self._cover_key = self._cover_operation = None
        self._cover_revision = 0
        self._button.connect(self._dispatch, Qt.QueuedConnection)
        self._artwork.connect(self._apply_artwork, Qt.QueuedConnection)

    def bind(self, hwnd: int):
        if self._hwnd == hwnd:
            return
        try:
            self.close()
        except (OSError, RuntimeError):
            log.debug("Previous media window no longer available", exc_info=True)
        binding = object()
        if QApplication.platformName() == "windows":
            try:
                _identify_media_window(hwnd)
            except (OSError, AttributeError):
                log.debug("Could not identify the media window", exc_info=True)
        controls = self._get_for_window(hwnd)
        controls.is_enabled = False
        owner = ref(self)

        def pressed(sender, args):
            instance = owner()
            if instance is None:
                return
            try:
                if command := instance._commands.get(args.button):
                    instance._button.emit(binding, command)
            except (OSError, RuntimeError):
                pass  # Окно могло закрыться во время доставки команды.

        token = controls.add_button_pressed(pressed)
        self._hwnd, self._controls, self._binding, self._token = hwnd, controls, binding, token

    def publish(self, track, title="", artist="", album="", *, paused=True, can_skip=False, can_prev=None, cover=None):
        controls = self._controls
        if controls is None:
            return
        if track is None:
            if self._metadata is not None:
                self._cancel_artwork()
                self._metadata = self._playback = self._cover_key = None
                self._clear(controls)
            return

        metadata = (track, title, artist, album)
        cover_key = (track, cover.cacheKey() if cover is not None and not cover.isNull() else None)
        art_changed = cover_key != self._cover_key
        if art_changed:
            self._cancel_artwork()
            self._cover_key = cover_key
        if metadata != self._metadata or art_changed:
            updater = controls.display_updater
            if art_changed:
                updater.clear_all()
            updater.type = self._music
            music = updater.music_properties
            music.title, music.artist, music.album_title = title, artist, album
            updater.update()
            self._metadata = metadata
        first_update = self._playback is None
        can_prev = can_skip if can_prev is None else can_prev
        if self._playback != (paused, can_skip, can_prev):
            controls.is_play_enabled = controls.is_pause_enabled = True
            controls.is_next_enabled = can_skip
            controls.is_previous_enabled = can_prev
            controls.playback_status = self._status.PAUSED if paused else self._status.PLAYING
            self._playback = (paused, can_skip, can_prev)
        if first_update:
            controls.is_enabled = True
        if art_changed and cover_key[1] is not None:
            self._write_artwork(cover)

    def _write_artwork(self, image):
        buffer = QBuffer()
        if max(image.width(), image.height()) > 96:
            image = image.scaled(96, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        if not buffer.open(QIODevice.WriteOnly) or not image.save(buffer, "PNG"):
            return
        owner = ref(self)
        revision = self._cover_revision
        try:
            from winrt.windows.storage.streams import InMemoryRandomAccessStream

            stream = InMemoryRandomAccessStream()
            operation = stream.write_async(bytes(buffer.data()))
            self._cover_operation = operation

            def completed(result, status):
                instance = owner()
                if instance is None:
                    return
                try:
                    result.get_results()
                except OSError:
                    media = None
                else:
                    media = stream
                try:
                    instance._artwork.emit(revision, media)
                except RuntimeError:
                    pass

            operation.completed = completed
        except (ImportError, OSError, RuntimeError, TypeError) as exc:
            log.debug("Could not prepare media artwork: %s", exc)

    @Slot(int, object)
    def _apply_artwork(self, revision, stream):
        if revision != self._cover_revision or self._controls is None:
            return
        self._cover_operation = None
        if stream is None:
            return
        try:
            from winrt.windows.storage.streams import RandomAccessStreamReference

            stream.seek(0)
            updater = self._controls.display_updater
            updater.thumbnail = RandomAccessStreamReference.create_from_stream(stream)
            updater.update()
        except (ImportError, OSError, RuntimeError, TypeError) as exc:
            log.debug("Could not publish media artwork: %s", exc)

    def _cancel_artwork(self):
        self._cover_revision += 1
        operation, self._cover_operation = self._cover_operation, None
        if operation is not None:
            try:
                operation.cancel()
            except (OSError, RuntimeError):
                pass

    @Slot(object, str)
    def _dispatch(self, binding, command):
        if binding is self._binding and self._metadata is not None:
            if command == "next" and not self._playback[1]:
                return
            if command == "previous" and not self._playback[2]:
                return
            self.command.emit(command)

    def _clear(self, controls):
        controls.is_enabled = False
        controls.playback_status = self._status.CLOSED
        updater = controls.display_updater
        updater.clear_all()
        updater.update()

    def close(self):
        controls, token = self._controls, self._token
        self._hwnd = 0
        self._controls = self._binding = self._token = None
        self._metadata = self._playback = self._cover_key = None
        self._cancel_artwork()
        if controls is not None:
            try:
                controls.remove_button_pressed(token)
            finally:
                self._clear(controls)
