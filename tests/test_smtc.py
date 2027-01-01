"""Контракты системной медиасессии без Bluetooth-устройств и WinRT."""
from types import SimpleNamespace
import sys
from unittest.mock import Mock

from conftest import wait


def test_smtc_lifecycle_and_queued_buttons(qapp, monkeypatch):
    from silven.winintegration import smtc

    def controls():
        return SimpleNamespace(
            add_button_pressed=Mock(return_value=7),
            remove_button_pressed=Mock(),
            display_updater=Mock(music_properties=SimpleNamespace()),
        )

    first, second = controls(), controls()
    media = SimpleNamespace(
        MediaPlaybackStatus=SimpleNamespace(CLOSED=0, PLAYING=1, PAUSED=2),
        MediaPlaybackType=SimpleNamespace(MUSIC=1),
        SystemMediaTransportControlsButton=SimpleNamespace(PLAY=1, PAUSE=2, NEXT=3, PREVIOUS=4),
    )
    get_for_window = Mock(side_effect=[first, second])
    monkeypatch.setattr(smtc, "_initialize_winrt", lambda: None)
    monkeypatch.setitem(sys.modules, "winrt.windows.media", media)
    monkeypatch.setitem(sys.modules, "winrt.windows.media.interop", SimpleNamespace(get_for_window=get_for_window))

    bridge = smtc.MediaControls(None)
    commands = []
    bridge.command.connect(commands.append)
    try:
        bridge.bind(100)
        assert not first.is_enabled
        bridge.publish("a", "Title", "Artist", "Album", paused=False)
        assert first.is_enabled and first.playback_status == media.MediaPlaybackStatus.PLAYING
        assert first.display_updater.music_properties.title == "Title"
        assert not first.is_next_enabled
        old_press = first.add_button_pressed.call_args.args[0]
        old_press(first, SimpleNamespace(button=3))
        wait(10)
        assert commands == []

        old_press(first, SimpleNamespace(button=1))
        bridge.bind(200)
        bridge.publish("b", "Next track", paused=True, can_skip=True)
        new_press = second.add_button_pressed.call_args.args[0]
        new_press(second, SimpleNamespace(button=3))
        wait(10)
        assert commands == ["next"]
        first.remove_button_pressed.assert_called_once_with(7)
        assert not first.is_enabled and second.is_previous_enabled

        bridge.publish(None)
        new_press(second, SimpleNamespace(button=1))
        wait(10)
        assert commands == ["next"] and not second.is_enabled
    finally:
        bridge.close()


def test_disabled_audio_smtc_does_not_import_bridge(monkeypatch):
    from silven.audio.win_media import AudioSystemMediaController

    monkeypatch.setitem(sys.modules, "silven.winintegration.smtc", None)
    host = SimpleNamespace(
        is_closing=lambda: False,
        cfg=SimpleNamespace(audio_windows_media_controls=False),
    )
    ctrl = AudioSystemMediaController(host)
    close = Mock()
    monkeypatch.setattr(ctrl, "close_system_media", close)
    ctrl.sync_system_media()
    close.assert_called_once_with()


def test_write_app_shortcut_sets_aumid_and_start_menu_sync(tmp_path, monkeypatch):
    """Ярлык меню «Пуск» создаётся с PKEY_AppUserModel_ID, чтобы Windows SMTC показывала имя приложения."""
    import ctypes
    from ctypes import wintypes
    from uuid import UUID

    import pytest
    from silven.winintegration import smtc

    if sys.platform != "win32":
        pytest.skip("Windows-only COM shortcut test")

    monkeypatch.setattr(smtc, "_programs_dir", lambda: tmp_path)
    if hasattr(smtc._ensure_start_menu_shortcut, "_last_spec"):
        delattr(smtc._ensure_start_menu_shortcut, "_last_spec")

    icon = sys.executable
    smtc._ensure_start_menu_shortcut(icon)
    lnk = tmp_path / f"{smtc._AUDIO_APP_NAME}.lnk"
    assert lnk.is_file()

    guid, PropertyKey, _PV, PropVariant = smtc._make_com_types()
    iid_pstore = guid.from_buffer_copy(UUID("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99").bytes_le)
    fmt_aumid = guid.from_buffer_copy(UUID("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3").bytes_le)
    ole32_raw = ctypes.WinDLL("ole32")
    hr_init = ole32_raw.CoInitializeEx(None, 2)
    store = ctypes.c_void_p()
    try:
        ctypes.OleDLL("shell32").SHGetPropertyStoreFromParsingName(
            str(lnk), None, 0, ctypes.byref(iid_pstore), ctypes.byref(store)
        )
        vt = ctypes.cast(store, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_val = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(PropertyKey), ctypes.POINTER(PropVariant))(vt[5])
        rel = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vt[2])
        try:
            pv = PropVariant()
            hr = get_val(store, ctypes.byref(PropertyKey(fmt_aumid, 5)), ctypes.byref(pv))
            assert hr == 0 and pv.vt == 31
            assert ctypes.wstring_at(pv.value.string) == smtc._AUDIO_APP_ID
        finally:
            rel(store)
    finally:
        if hr_init in (0, 1):
            ole32_raw.CoUninitialize()
