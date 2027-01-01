"""Тесты настраиваемого заголовка окна (autohide как в Vivaldi / compact / native)."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, Qt


from silven import theme
from silven.audio import AudioApp
from silven.settings_ui import SettingsDialog
from silven.titlebar import (
    _HTBOTTOM,
    _HTBOTTOMRIGHT,
    _HTCAPTION,
    _HTLEFT,
    _HTTOP,
    _HTTOPLEFT,
    _WM_NCACTIVATE,
    _WM_NCCALCSIZE,
    _WM_NCPAINT,
    _WM_NCUAHDRAWCAPTION,
    _WM_NCUAHDRAWFRAME,
    MODE_COMPACT,
    MODE_PIP,
    TITLEBAR_HEIGHT,
    calc_hit_test,
    calc_maximized_client_rect,
    handle_frameless_nc_message,
)
from tests.conftest import until, wait


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 input messages")
@pytest.mark.parametrize("qt_down, physical_down, swapped, sent", [
    (True, False, False, True),
    (True, False, True, True),
    (True, True, False, False),
    (False, False, False, False),
])
def test_system_release_only_restores_missing_left_button(monkeypatch, qt_down, physical_down, swapped, sent):
    import ctypes

    from silven.titlebar import drag as tb

    def set_client_position(_hwnd, point):
        point._obj.x, point._obj.y = -10, 25
        return True

    left, right = (2, 1) if swapped else (1, 2)
    held = {right, 0x11}
    if physical_down:
        held.add(left)
    calls = []
    user32 = SimpleNamespace(
        GetSystemMetrics=lambda _: swapped,
        GetAsyncKeyState=lambda key: 0x8000 if key in held else 0,
        GetCursorPos=lambda _: True,
        ScreenToClient=set_client_position,
        SendMessageW=lambda hwnd, msg, keys, pos: calls.append((hwnd.value, msg, keys, pos.value)),
    )
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32))
    monkeypatch.setattr(tb, "QApplication", SimpleNamespace(
        activePopupWidget=lambda: None,
        mouseButtons=lambda: Qt.LeftButton if qt_down else Qt.NoButton,
    ))
    window = SimpleNamespace(isVisible=lambda: True, effectiveWinId=lambda: 123)

    tb._restore_system_mouse_release(window)

    expected = [(123, tb._WM_LBUTTONUP, 0x000A, 25 << 16 | 0xFFF6)]
    assert calls == (expected if sent else [])


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 sizing loop")
@pytest.mark.parametrize("started_in_qt", [False, True])
def test_system_resize_queues_release_once(monkeypatch, started_in_qt):
    import ctypes
    from ctypes import wintypes

    from silven.titlebar import controller as tb

    queued = []
    monkeypatch.setattr(tb, "QApplication", SimpleNamespace(
        platformName=lambda: "windows", mouseButtons=lambda: Qt.LeftButton,
    ))
    monkeypatch.setattr(tb, "_queue_system_mouse_release", queued.append)
    win = SimpleNamespace(_system_drag_active=started_in_qt)
    owner = SimpleNamespace(win=win, frameless_active=False, _native_left_drag=False)
    msg = wintypes.MSG()
    for kind in (tb._WM_ENTERSIZEMOVE, tb._WM_EXITSIZEMOVE, tb._WM_EXITSIZEMOVE):
        msg.message = kind
        assert tb.WindowTitleController.handle_native_event(
            owner, b"windows_generic_MSG", ctypes.addressof(msg),
        ) == (False, 0)
    assert queued == ([] if started_in_qt else [win])


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 sizing loop")
@pytest.mark.parametrize("glass", [False, True])
def test_titlebar_resize_flushes_only_pending_frames_on_moving_edges(monkeypatch, glass):
    """Ресайз за левый/верхний край сначала отправляет кадр Qt, затем ждёт DWM."""
    import ctypes
    from ctypes import wintypes

    from PySide6.QtCore import QEvent

    from silven.titlebar import controller as tb

    calls = []
    win = object()
    owner = SimpleNamespace(
        win=win, frameless_active=True, _glass_frame=glass, _native_left_drag=False,
        _live_resize=False, _resize_frame_pending=False,
    )
    monkeypatch.setattr(tb, "QApplication", SimpleNamespace(
        platformName=lambda: "windows",
        sendPostedEvents=lambda target, kind: calls.append((target, kind)),
    ))
    monkeypatch.setattr(ctypes.windll.dwmapi, "DwmFlush", lambda: calls.append("flush") or 0)
    msg = wintypes.MSG()

    def dispatch(kind):
        msg.message = kind
        assert tb.WindowTitleController.handle_native_event(
            owner, b"windows_generic_MSG", ctypes.addressof(msg),
        ) == (False, 0)

    for edge in range(1, 9):
        calls.clear()
        msg.wParam = edge
        dispatch(tb._WM_WINDOWPOSCHANGED)
        dispatch(tb._WM_SIZING)
        assert calls == []
        dispatch(tb._WM_WINDOWPOSCHANGED)
        dispatch(tb._WM_SIZING)
        dispatch(tb._WM_SIZING)
        expected = [(win, QEvent.UpdateRequest), "flush"] if glass and edge in (1, 3, 4, 5, 7) else []
        assert calls == expected
        dispatch(tb._WM_WINDOWPOSCHANGED)
        dispatch(tb._WM_EXITSIZEMOVE)
        assert not owner._live_resize and not owner._resize_frame_pending


def test_hit_test_and_maximized_rect_math():
    """Математика границ ресайза, заголовка, кнопок и коррекции при развёртывании."""
    wr = (100, 100, 900, 700)
    # Углы и стороны
    assert calc_hit_test(102, 102, wr, border=6, maximized=False) == _HTTOPLEFT
    assert calc_hit_test(898, 698, wr, border=6, maximized=False) == _HTBOTTOMRIGHT
    assert calc_hit_test(102, 400, wr, border=6, maximized=False) == _HTLEFT
    assert calc_hit_test(500, 102, wr, border=6, maximized=False) == _HTTOP
    assert calc_hit_test(500, 698, wr, border=6, maximized=False) == _HTBOTTOM

    # При maximized ресайз границ отключён, работает только перетаскивание пустой шапки
    cap = (100, 100, 900, 132)
    close_btn = (862, 100, 900, 132)
    assert calc_hit_test(102, 102, wr, border=6, maximized=True, caption_rect=cap, interactive_rects=[close_btn]) == _HTCAPTION
    assert calc_hit_test(500, 116, wr, border=6, maximized=False, caption_rect=cap, interactive_rects=[close_btn]) == _HTCAPTION
    assert calc_hit_test(880, 116, wr, border=6, maximized=False, caption_rect=cap, interactive_rects=[close_btn]) is None

    # Обычная клиентская область (видео)
    assert calc_hit_test(500, 350, wr, border=6, maximized=False, caption_rect=cap) is None

    # Поправка rgrc[0] при Maximize и при автоскрытой панели задач
    assert calc_maximized_client_rect((-8, -8, 1928, 1088), 8, 8) == (0, 0, 1920, 1080)
    assert calc_maximized_client_rect(
        (-8, -8, 1928, 1088), 8, 8, work_rect=(0, 0, 1920, 1080), monitor_rect=(0, 0, 1920, 1080)
    ) == (0, 0, 1920, 1079)

    # Подавление нативной рамки/кнопок при переключении окон (WM_NCACTIVATE / NCPAINT / NCCALCSIZE wParam=0)
    assert handle_frameless_nc_message(SimpleNamespace(message=_WM_NCPAINT, wParam=1, lParam=0, hWnd=0)) == (True, 0)
    assert handle_frameless_nc_message(SimpleNamespace(message=_WM_NCUAHDRAWCAPTION, wParam=0, lParam=0, hWnd=0)) == (True, 0)
    assert handle_frameless_nc_message(SimpleNamespace(message=_WM_NCUAHDRAWFRAME, wParam=0, lParam=0, hWnd=0)) == (True, 0)
    assert handle_frameless_nc_message(SimpleNamespace(message=_WM_NCACTIVATE, wParam=0, lParam=0, hWnd=0)) == (True, 1)
    assert handle_frameless_nc_message(
        SimpleNamespace(message=_WM_NCCALCSIZE, wParam=0, lParam=0, hWnd=0),
        allow_maximized_adjust=False,
    ) == (True, 0)


def test_titlebar_setting_and_mainwindow_mode_switch(make_window, monkeypatch):
    """Постоянная компактная шапка видна сразу, а settings_btn открывает SettingsDialog(mode='video')."""
    w = make_window()
    w.cfg.set("animations", False)
    assert w._titlebar.mode == MODE_COMPACT
    assert w._titlebar.compact_bar.isVisible()
    assert w._titlebar.compact_height() == TITLEBAR_HEIGHT
    assert w._titlebar.frameless_active is True
    assert w._titlebar.compact_bar.settings_btn.isVisible()
    assert w._titlebar.compact_bar.mini_btn.isVisible()

    # Нажатие Pin и смена заголовка синхронизируются с шапкой
    w.setWindowTitle("Clip Test")
    assert "Clip Test" in w._titlebar.compact_bar.title_lbl.text()
    w._titlebar.compact_bar.pin_btn.click()
    assert w.on_top is True and w._titlebar.compact_bar.pin_btn.isChecked()

    seen_modes = []

    def check_settings_mode(dlg):
        seen_modes.append(dlg.mode)
        dlg._save()
        return 1

    monkeypatch.setattr(SettingsDialog, "exec", check_settings_mode)
    w._titlebar.compact_bar.settings_btn.click()
    assert seen_modes == ["video"]
    assert w._titlebar.compact_bar.isVisible()


def test_titlebar_autohide_hover_and_fullscreen(make_window, media):
    """В PiP-режиме шапка всплывает у верхнего края, прячется при уходе и не мешает в FullScreen/Crop."""
    from test_player import open_video

    w = make_window()
    w.cfg.set("animations", False)
    open_video(w, media / "1.mp4")
    assert until(lambda: w.oriented_size()[0] > 0)
    w._titlebar.set_mode(MODE_PIP)

    tl = w.mapToGlobal(QPoint(0, 0))
    inside_top = QPoint(tl.x() + 120, tl.y() + 6)
    outside_mid = QPoint(tl.x() + 120, tl.y() + 140)

    assert w._titlebar._trigger_wanted(inside_top) is True
    assert w._titlebar._trigger_wanted(outside_mid) is False

    w._titlebar.show_overlay()
    assert w._titlebar.overlay_shown()
    assert w._titlebar._overlay.height() == TITLEBAR_HEIGHT

    # Во время кропа не должна вылезать
    w.start_crop()
    assert w.crop_ctrl.cropping is True
    assert w._titlebar._trigger_wanted(inside_top) is False
    w.cancel_crop()
    assert w.crop_ctrl.cropping is False

    # В полном экране шапка прячется (там работает нижний HUD)
    w.enter_fullscreen()
    wait(150)
    assert not w._titlebar.overlay_shown()
    assert not w._titlebar.compact_bar.isVisible()
    w.exit_fullscreen()
    wait(150)


def test_titlebar_works_in_audio_and_photo_windows(qapp, quits, ffmpeg, media, tmp_path):
    """Контроллер шапки подключается к AudioWindow и PhotoWindow без падений и реагирует на theme."""
    from silven.photo import PhotoApp

    # PhotoWindow
    pa = PhotoApp()
    pa.open([str(media / "photos" / "1.jpg")])
    pw = pa.windows[0]
    assert pw._titlebar.compact_bar.isVisible()
    assert pw._titlebar.compact_bar.settings_btn.isVisible()
    pw.close()
    wait(80)

    # AudioWindow
    aa = AudioApp()
    m4a = tmp_path / "song.m4a"
    import subprocess

    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=0.4", "-c:a", "aac", str(m4a)],
        check=True,
    )
    aa.open([str(m4a)])
    aw = aa.window
    assert aw is not None
    assert until(lambda: aw.duration > 0)
    aw._titlebar.set_mode(MODE_COMPACT)
    assert aw._titlebar.compact_bar.isVisible()
    theme.customize(panel="#262630")
    aw._titlebar.restyle()
    aw.close()
    wait(100)


def test_pinned_video_minimize_restores_player(make_window, media, qapp, monkeypatch):
    from PySide6.QtGui import QCursor
    from conftest import until
    from test_player import open_video

    w = make_window()
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: w.frameGeometry().center()))
    open_video(w, media / "1.mp4")
    assert until(lambda: not w.idle)
    geometry = w.geometry()
    # Вход в мини-плеер по отдельной кнопке на верхней панели (без on_top + minimize)
    assert w._titlebar.compact_bar.mini_btn.isEnabled()
    w._titlebar.compact_bar.mini_btn.click()
    assert w.video_mini_active and not w.isMinimized()
    assert w.width() <= 420
    # В покое PiP-миниплеер показывает 100% кадра без панелей и без лишних окон
    assert not w._titlebar.compact_bar.isVisible()
    assert w.bottom.parentWidget() is w.click_overlay and not w.bottom.isVisible()
    assert w.fullscreen.hud_win is None or not w.fullscreen.hud_win.isVisible()
    assert w._titlebar._overlay is None or not w._titlebar._overlay.isVisible()
    assert w._titlebar.pip_bar is not None and w._titlebar.pip_bar.parentWidget() is w.click_overlay
    # При наведении мыши всплывают и верхняя шапка, и нижний HUD внутри единого ClickOverlay
    w.fullscreen.wake_mini_hud()
    qapp.processEvents()
    assert w.bottom.isVisible()
    assert w.bar.play.isVisible() and w.bar.volume.isVisible() and w.bar.mute.isVisible()
    assert w.bar.prev_file.isVisible() and w.bar.next_file.isVisible()
    assert w.bar.fullscreen.isVisible() and not w.bar.edit.isVisible()
    assert not w.bar.time.text().endswith(tuple(f".{i:03d}" for i in range(1000)))
    assert w._titlebar.overlay_shown()
    assert w.fullscreen.hud_win is None or not w.fullscreen.hud_win.isVisible()
    assert w._titlebar._overlay is None or not w._titlebar._overlay.isVisible()
    # Нижний HUD строго внутри границ мини-окна и синхронно едет за ним при перемещении
    assert until(lambda: w.fullscreen._mini_opacity >= 0.99)
    w.fullscreen._mini_poll.stop()
    w.fullscreen.hide_timer.stop()
    w.fullscreen._sync_click_overlay()
    w.fullscreen.sync_mini_overlays()
    from PySide6.QtCore import QRect
    hud_geo = QRect(w.bottom.mapToGlobal(QPoint(0, 0)), w.bottom.size())
    win_geo = w.geometry()
    assert hud_geo.left() >= win_geo.left() and hud_geo.right() <= win_geo.right()
    rel = hud_geo.topLeft() - win_geo.topLeft()
    w.move(win_geo.x() + 60, win_geo.y() + 40)
    qapp.processEvents()
    w.fullscreen._sync_click_overlay()
    w.fullscreen.sync_mini_overlays()
    hud_geo_after = QRect(w.bottom.mapToGlobal(QPoint(0, 0)), w.bottom.size())
    assert hud_geo_after.topLeft() - w.geometry().topLeft() == rel
    w._titlebar.pip_bar.mini_btn.click()
    assert not w.video_mini_active
    assert w.bottom.parentWidget() is w.central
    assert w.geometry() == geometry
    assert w.bar.edit.isVisible()


def test_narrow_controls_keep_track_buttons_separate(qapp):
    from silven.widgets import ControlBar

    bar = ControlBar()
    bar.resize(560, 100)
    bar.show()
    try:
        bar.set_audio_tracks(True)
        bar.set_subtitles(True, True)
        bar.layout().activate()
        assert bar.more_btn.isVisible() and bar.edit.isVisible() and bar.fullscreen.isVisible()
        assert bar.volume.isVisible()
        assert bar.frame_back.isVisible() and bar.frame_back.text() == "‹"
        assert bar.frame_fwd.isVisible() and bar.frame_fwd.text() == "›"
        for hidden_btn in (bar.audio, bar.subs, bar.ab, bar.speed, bar.shot):
            assert hidden_btn.isHidden()
        assert bar.more_btn.geometry().right() == bar.seek.geometry().right()
    finally:
        bar.close()


def test_video_queue_persists_manual_order(make_window, tmp_path):
    from silven.window.video_queue import VideoQueueDialog

    w = make_window()
    w.settings.remove("video_queues")
    w.settings.remove("video_queue")
    f1 = tmp_path / "first.mp4"
    f2 = tmp_path / "second.mp4"
    f1.write_bytes(b"0")
    f2.write_bytes(b"0")
    try:
        queue = VideoQueueDialog(w)
        b = queue.store.create_branch("Series", [str(f1), str(f2)])
        queue.store.set_items(b["id"], [str(f2), str(f1)], current_index=0)
        reopened = VideoQueueDialog(w)
        assert reopened.store.get_branch(b["id"])["items"] == [str(f2), str(f1)]
        reopened.item_list.setCurrentRow(1)
        reopened._play_selected()
        assert reopened.selection == [str(f2), str(f1)]
        assert reopened.start_index == 1
        assert reopened.branch_index == 1

        # Если первый файл A удалён из [A, B, C], запуск B сохраняет branch_index=1 (индекс B в исходном списке)
        missing_a = tmp_path / "missing_a.mp4"
        b2 = reopened.store.create_branch("SeriesMissing", [str(missing_a), str(f1), str(f2)])
        q2 = VideoQueueDialog(w)
        q2._reload_branches(select_id=b2["id"])
        q2.item_list.setCurrentRow(1)
        q2._play_selected()
        assert q2.selection == [str(f1), str(f2)]
        assert q2.start_index == 0
        assert q2.branch_index == 1
    finally:
        w.settings.remove("video_queues")
        w.settings.remove("video_queue")


def test_settings_dialog_modes_audio_and_photo(qapp):
    """Настройки всех 3 режимов сохраняются и читаются новым Settings(); 100% непрозрачность и дефолты."""
    from PySide6.QtCore import QSettings
    from silven.settings import Settings

    QSettings().clear()
    s = Settings()
    assert s.photo_loop is True
    assert s.glass is True
    assert s.audio_folder_cover is True
    assert s.audio_marquee is True
    assert s.audio_autohide_scrollbar is False
    assert s.video_fit_window is False
    assert s.video_lock_aspect is False
    assert s.photo_fit_window is False
    assert s.photo_lock_aspect is False
    assert s.photo_sort == "name"
    assert s.photo_jpeg_quality == 95

    from silven import __version__

    d_video = SettingsDialog(s, mode="video")
    try:
        assert d_video.windowTitle() == f"Settings — Video  ·  v{__version__}"
        assert hasattr(d_video, "shortcuts_page")
        d_video.seek.setValue(8.5)
        d_video.wheel.setValue(10)
        d_video.video_fit_window.setChecked(True)
        d_video.video_lock_aspect.setChecked(True)
        d_video._save()
    finally:
        d_video.close()

    d_audio = SettingsDialog(s, mode="audio")
    try:
        assert d_audio.windowTitle() == f"Settings — Audio  ·  v{__version__}"
        assert d_audio.mode == "audio" and not d_audio.clips.isVisible()
        assert d_audio.shortcuts_page.bindings["queue"] == ["l"]
        assert d_audio.tint_alpha.slider.maximum() == 100
        d_audio.tint_alpha.set_value(1.0)
        d_audio.glass.setChecked(False)
        d_audio.wheel.setValue(7)
        d_audio.audio_folder_cover.setChecked(False)
        d_audio.audio_marquee.setChecked(False)
        d_audio.audio_autohide_scrollbar.setChecked(True)
        d_audio.audio_start_paused.setChecked(True)
        d_audio._save()
        assert theme.tint_color(0.7).alpha() == 255
        assert theme.tint_color(0.55).alpha() == 255
    finally:
        d_audio.close()

    d_photo = SettingsDialog(s, mode="photo")
    try:
        assert d_photo.windowTitle() == f"Settings — Photo  ·  v{__version__}"
        assert d_photo.mode == "photo" and not d_photo.clips.isVisible()
        assert hasattr(d_photo, "shortcuts_page")
        assert "ESC" in d_photo.shortcuts_page.bindings["exit_mode"]
        assert "WHEEL_UP" not in d_photo.shortcuts_page.bindings["prev_file"]
        assert d_photo.glass.isChecked() is True
        d_photo.tint_alpha.set_value(0.45)
        d_photo.photo_loop.setChecked(False)
        d_photo.photo_sort.setCurrentIndex(d_photo.photo_sort.findData("mtime"))
        d_photo.photo_jpeg_quality.set_value(0.88)
        d_photo.photo_pure_fullscreen.setChecked(False)
        d_photo.photo_fit_window.setChecked(True)
        d_photo.photo_lock_aspect.setChecked(True)
        d_photo._save()
    finally:
        d_photo.close()

    reloaded = Settings()
    assert reloaded.seek_step == 8.5
    assert reloaded.wheel_volume_step == 7
    assert reloaded.audio_folder_cover is False
    assert reloaded.audio_marquee is False
    assert reloaded.audio_autohide_scrollbar is True
    assert reloaded.audio_start_paused is True
    assert reloaded.audio_glass is False
    assert reloaded.audio_tint_alpha == 1.0
    assert reloaded.photo_glass is True
    assert reloaded.photo_tint_alpha == 0.45
    assert reloaded.glass is True
    assert reloaded.tint_alpha == 0.62
    assert reloaded.photo_loop is False
    assert reloaded.photo_sort == "mtime"
    assert reloaded.photo_jpeg_quality == 88
    assert reloaded.photo_pure_fullscreen is False
    assert reloaded.video_fit_window is True
    assert reloaded.video_lock_aspect is True
    assert reloaded.photo_fit_window is True
    assert reloaded.photo_lock_aspect is True


def test_unified_settings_dialog_cross_section_switching_and_save(qapp):
    """Единый SettingsDialog позволяет из General переключиться на Audio/Photo/Video в 1 клик,
    не дублирует Appearance/System и сохраняет правки со всех вкладок и Shortcuts."""
    from PySide6.QtCore import QSettings

    from silven import __version__, shortcuts
    from silven.settings import Settings
    from silven.settings_ui import SettingsDialog

    QSettings().clear()
    s = Settings()
    dlg = SettingsDialog(s, mode="general")
    try:
        assert dlg.mode == "general"
        assert dlg.windowTitle() == f"Settings — General  ·  v{__version__}"
        assert dlg.subtabs_wrap.isHidden()
        assert dlg._video_encoders_started is False

        # Вкладка Audio + её Shortcuts (без запуска аудиоплеера)
        dlg._section_buttons["audio"].click()
        assert dlg.mode == "audio"
        assert dlg.windowTitle() == f"Settings — Audio  ·  v{__version__}"
        assert not dlg.subtabs_wrap.isHidden()
        assert dlg.pages.currentIndex() == 0
        dlg.audio_show_album.setChecked(False)
        dlg.audio_wheel.setValue(9)
        assert dlg.video_wheel.value() == 9  # синхронизируется с Video
        dlg.tab_group.button(1).click()
        assert dlg.pages.currentIndex() == 1
        dlg.shortcuts_page.bindings["queue"] = ["q"]

        # Вкладка Photo
        dlg._section_buttons["photo"].click()
        assert dlg.mode == "photo"
        assert dlg.windowTitle() == f"Settings — Photo  ·  v{__version__}"
        assert dlg.pages.currentIndex() == 0  # у Photo своя независимая подвкладка
        dlg.photo_loop.setChecked(False)
        dlg.photo_sort.setCurrentIndex(dlg.photo_sort.findData("size"))

        # General -> индивидуальный профиль прозрачности только для Photo
        dlg._section_buttons["general"].click()
        assert dlg.mode == "general"
        assert dlg.subtabs_wrap.isHidden()
        dlg.look_scope.setCurrentIndex(dlg.look_scope.findData("photo"))
        dlg.glass.setChecked(False)
        dlg.tint_alpha.set_value(0.5)
        dlg.animations.setChecked(False)

        # Done не заблокирован, т.к. Video-энкодеры не трогались
        assert dlg._done_btn.isEnabled()
        dlg._save()
    finally:
        dlg.close()

    reloaded = Settings()
    assert reloaded.audio_show_album is False
    assert reloaded.wheel_volume_step == 9
    assert shortcuts.load(mode="audio")["queue"] == ["q"]
    assert reloaded.photo_loop is False
    assert reloaded.photo_sort == "size"
    assert reloaded.photo_glass is False
    assert reloaded.photo_tint_alpha == 0.5
    assert reloaded.glass is True
    assert reloaded.audio_glass is True
    assert reloaded.animations is False


def test_compact_titlebar_marquee_follows_animations(qapp):
    """Длинное название в компактной шапке прокручивается только при animations=True."""
    from PySide6.QtWidgets import QVBoxLayout, QWidget
    from silven.settings import Settings
    from silven.titlebar import WindowTitleController

    s = Settings()
    prev = s.animations
    try:
        s.set("animations", True)
        w = QWidget()
        w.resize(340, 200)
        lay = QVBoxLayout(w)
        tb = WindowTitleController(w, mode="compact")
        lay.addWidget(tb.compact_bar)
        tb.compact_bar.show()
        long_title = "Very Long Track Name — Artist Name — Album Title — Silven"
        w.setWindowTitle(long_title)
        w.show()
        qapp.processEvents()

        lbl = tb.compact_bar.title_lbl
        assert lbl.text() == long_title
        assert lbl._has_overflow()
        assert lbl._timer.isActive()

        s.set("animations", False)
        tb.restyle()
        assert not lbl._timer.isActive()
    finally:
        s.set("animations", prev)
        w.close()


def _check_glass_resize(qapp, window, hwnd):
    """Реальный HWND, синтетические шаги изменения размера без перемещения курсора."""
    import ctypes
    from ctypes import wintypes

    from silven.titlebar.constants import _WM_ENTERSIZEMOVE, _WM_EXITSIZEMOVE, _WM_SIZING

    user32 = ctypes.windll.user32
    original, frame, client = wintypes.RECT(), wintypes.RECT(), wintypes.RECT()
    assert user32.GetWindowRect(hwnd, ctypes.byref(original))
    for edge in range(1, 9):
        user32.SendMessageW(hwnd, _WM_ENTERSIZEMOVE, 0, 0)
        try:
            for delta in (4, 8, 4, 0):
                rect = wintypes.RECT(
                    original.left - (delta if edge in (1, 4, 7) else 0),
                    original.top - (delta if edge in (3, 4, 5) else 0),
                    original.right + (delta if edge in (2, 5, 8) else 0),
                    original.bottom + (delta if edge in (6, 7, 8) else 0),
                )
                user32.SendMessageW(hwnd, _WM_SIZING, edge, ctypes.byref(rect))
                assert user32.SetWindowPos(
                    hwnd, 0, rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top,
                    0x0014,  # SWP_NOACTIVATE | SWP_NOZORDER
                )
                qapp.processEvents()
                assert int(window.winId()) == hwnd.value
                assert user32.GetWindowRect(hwnd, ctypes.byref(frame))
                assert user32.GetClientRect(hwnd, ctypes.byref(client))
                assert frame.right - frame.left - client.right == 2
                assert frame.bottom - frame.top - client.bottom == 1
        finally:
            user32.SendMessageW(hwnd, _WM_EXITSIZEMOVE, 0, 0)


def test_glass_windows_frame_and_maximized_bounds(qapp):
    """Инварианты 1px стеклянной рамки для AudioWindow, PhotoWindow и MainWindow:
    _q_windowsCustomMargins задан, WS_CAPTION снят (и после разворачивания),
    а при IsZoomed шапка не вылезает за правый край экрана."""
    import ctypes
    import sys
    from ctypes import wintypes

    import pytest

    if qapp.platformName() != "windows":
        pytest.skip("requires the Windows QPA plugin")
    if sys.platform != "win32":
        pytest.skip("requires Windows")

    from PySide6.QtCore import QMargins
    from silven.audio.window import AudioWindow
    from silven.photo import PhotoApp, PhotoWindow
    from silven.settings import Settings
    from silven.window.main import MainWindow

    s = Settings()
    prev_mode = s.window_frame_mode
    s.set("window_frame_mode", "native_1px")
    u32 = ctypes.windll.user32
    pa = PhotoApp(qapp)
    mw = MainWindow()
    video_hwnd = int(mw.video.winId())
    assert mw.player is not None and video_hwnd != 0
    windows = [
        (AudioWindow(), lambda w: w.layout()),
        (PhotoWindow(pa), lambda w: w.layout()),
        (mw, lambda w: w.centralWidget().layout()),
    ]
    try:
        for w, get_lay in windows:
            w.show()
            qapp.processEvents()
            hwnd = wintypes.HWND(int(w.winId()))
            assert w.windowHandle().property("_q_windowsCustomMargins") is not None
            assert (u32.GetWindowLongW(hwnd, -16) & 0x00C00000) == 0
            _check_glass_resize(qapp, w, hwnd)

            w.showMaximized()
            qapp.processEvents()
            qapp.processEvents()
            assert (u32.GetWindowLongW(hwnd, -16) & 0x00C00000) == 0
            avail = (w.screen() or qapp.primaryScreen()).availableGeometry()
            assert w._titlebar.compact_bar.geometry().right() + 1 <= avail.width()

            w.showNormal()
            qapp.processEvents()
            assert (u32.GetWindowLongW(hwnd, -16) & 0x00C00000) == 0
            assert get_lay(w).contentsMargins() == QMargins(0, 0, 0, 0)
        assert int(mw.video.winId()) == video_hwnd
    finally:
        for w, _ in windows:
            w.close()
        s.set("window_frame_mode", prev_mode)


def test_window_frame_mode_setting_and_legacy_fallback(qapp):
    """Глобальная настройка window_frame_mode по умолчанию legacy (0px);
    при выборе legacy отключает _q_windowsCustomMargins и 1px стеклянную рамку."""
    from silven.settings import Settings
    from silven.settings_ui import SettingsDialog

    s = Settings()
    prev = s.window_frame_mode
    try:
        assert prev == "legacy"
        dlg = SettingsDialog(s, mode="video")
        idx = dlg.window_frame_mode.findData("native_1px")
        assert idx >= 0
        dlg.window_frame_mode.setCurrentIndex(idx)
        dlg._save()
        assert Settings().window_frame_mode == "native_1px"

        idx_legacy = dlg.window_frame_mode.findData("legacy")
        assert idx_legacy >= 0
        dlg.window_frame_mode.setCurrentIndex(idx_legacy)
        dlg._save()
        assert Settings().window_frame_mode == "legacy"

        if qapp.platformName() == "windows":
            import ctypes
            from ctypes import wintypes

            from silven.audio.window import AudioWindow
            from silven.photo import PhotoApp, PhotoWindow
            from silven.window.main import MainWindow

            u32 = ctypes.windll.user32
            pa = PhotoApp(qapp)
            for w in (AudioWindow(), PhotoWindow(pa), MainWindow()):
                try:
                    w.show()
                    qapp.processEvents()
                    hwnd = wintypes.HWND(int(w.winId()))
                    wr, cr = wintypes.RECT(), wintypes.RECT()
                    assert u32.GetWindowRect(hwnd, ctypes.byref(wr))
                    assert u32.GetClientRect(hwnd, ctypes.byref(cr))
                    assert (wr.right - wr.left) == (cr.right - cr.left)
                    assert (wr.bottom - wr.top) == (cr.bottom - cr.top)
                    assert w.windowHandle().property("_q_windowsCustomMargins") is None
                    assert w._titlebar._glass_frame is False
                finally:
                    w.close()
    finally:
        s.set("window_frame_mode", prev)


def test_settings_ui_uniform_column_and_tooltip_osd_settings(qapp):
    """Правая колонка контролов выровнена по CONTROL_WIDTH во всех режимах,
    а show_tooltips и show_osd сохраняются и применяются глобально."""
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtWidgets import QPushButton

    from silven.settings import Settings
    from silven.settings_ui import CONTROL_WIDTH, SettingsDialog
    from silven.widgets.common import apply_tooltip_policy

    s = Settings()
    prev_tips = s.show_tooltips
    prev_osd = s.show_osd
    try:
        for mode in ("video", "audio", "photo"):
            dlg = SettingsDialog(s, mode=mode)
            assert dlg.window_frame_mode.width() == CONTROL_WIDTH
            assert dlg.background.width() == CONTROL_WIDTH
            assert dlg.tint_alpha.width() == CONTROL_WIDTH
            if mode == "video":
                assert dlg.wheel.width() == CONTROL_WIDTH
                assert dlg.seek.width() == CONTROL_WIDTH
                assert dlg.clips.width() == CONTROL_WIDTH
                assert dlg.shots.width() == CONTROL_WIDTH
                assert dlg.show_osd.isChecked() is bool(prev_osd)
            elif mode == "audio":
                assert dlg.wheel.width() == CONTROL_WIDTH
            elif mode == "photo":
                assert dlg.photo_sort.width() == CONTROL_WIDTH
                assert dlg.photo_jpeg_quality.width() == CONTROL_WIDTH

        dlg = SettingsDialog(s, mode="video")
        dlg.show_tooltips.setChecked(False)
        dlg.show_osd.setChecked(False)
        dlg._save()
        assert Settings().show_tooltips is False
        assert Settings().show_osd is False

        btn = QPushButton("Test")
        ev = QHelpEvent(QEvent.ToolTip, QPoint(5, 5), QPoint(5, 5))
        assert qapp.notify(btn, ev) is True
        assert getattr(qapp, "_silven_tooltip_filter").enabled is False

        apply_tooltip_policy(True)
        assert getattr(qapp, "_silven_tooltip_filter").enabled is True
    finally:
        s.set("show_tooltips", prev_tips)
        s.set("show_osd", prev_osd)
        apply_tooltip_policy(prev_tips)


def test_edit_hotkeys_require_open_panel_and_osd_toggle(qapp, make_window, media):
    """Одиночные хоткеи монтажа (напр. X) не срабатывают при закрытой панели,
    а player.osd_enabled управляет выводом show-text."""
    from test_player import open_video

    # Стартовый idle-active от mpv может прийти уже после открытия панели.
    w = make_window(show=False)
    open_video(w, media / "1.mp4")
    w.bar.edit.setChecked(False)

    calls = []
    w.player.cmd = lambda *args: calls.append(args)
    w.player.osd_enabled = False
    w.player.osd("Hidden")
    assert calls == []
    w.player.osd_enabled = True
    w.player.osd("Shown")
    assert calls == [("show-text", "Shown", 1200)]

    # При закрытой панели одиночный хоткей 'x' (cut) игнорируется
    w.bindings["x"]()
    assert w.edit_state.pending_cut is None
    assert w._edit_wanted() is False

    # При открытой панели 'x' (cut) работает
    w.toggle_edit()
    qapp.processEvents()
    assert w._edit_wanted() is True
    w.bindings["x"]()
    assert w.edit_state.pending_cut is not None

    # Ctrl+z остаётся доступным всегда, даже когда панель закрыта
    w.toggle_edit()
    qapp.processEvents()
    assert w._edit_wanted() is False
    w.bindings["Ctrl+z"]()
    assert w.edit_state.pending_cut is None


def test_pin_button_checked_stays_accent_when_highlighted(qapp):
    """Активный pin_btn при highlight_active=True горит акцентным цветом без серой заливки."""
    from PySide6.QtWidgets import QWidget

    from silven import theme
    from silven.titlebar import WindowTitleController

    win = QWidget()
    win.on_top = True
    try:
        tb = WindowTitleController(win, mode="compact", highlight_active=True, on_pin=lambda: None)
        bar = tb.compact_bar
        bar._highlighted = True
        bar.restyle()
        assert bar.pin_btn.property("tbHighlighted") is True
        assert bar.pin_btn.property("tbAccent") is True
        qss = theme.stylesheet()
        hi_rule = '#TitleBarContent QToolButton#TitleBarBtn[tbHighlighted="true"] { color: #ffffff; }'
        accent_rule = f'#TitleBarContent QToolButton#TitleBarBtn[tbAccent="true"]:checked {{ color: {theme.ACCENT}; }}'
        assert hi_rule in qss and accent_rule in qss
        assert qss.index(accent_rule) > qss.index(hi_rule)
    finally:
        win.close()


def test_video_context_menu_styled_and_f1_opens_shortcuts_tab(qapp, monkeypatch):
    """ПКМ-меню видеоплеера стилизовано с подменю и динамическими биндами, а F1 открывает Shortcuts."""
    from silven import settings_ui, theme
    from silven.widgets import RoundMenu
    from silven.window.main import MainWindow

    w = MainWindow()
    try:
        w.shortcut_map["fullscreen"] = ["Ctrl+Shift+F"]
        monkeypatch.setattr(w.cfg, "recent", lambda: [r"C:\tmp\A & B.mp4"])

        captured = {}

        def fake_exec(self, *_args):
            def snap(menu):
                subs = {}
                texts = []
                for act in menu.actions():
                    if act.isSeparator():
                        continue
                    texts.append(act.text())
                    if act.menu() is not None:
                        subs[act.text()] = snap(act.menu())
                return {"qss": menu.styleSheet(), "texts": texts, "subs": subs}

            captured["root"] = snap(self)
            return None

        monkeypatch.setattr(RoundMenu, "exec", fake_exec)
        w.show_context_menu()

        root = captured["root"]
        assert "border-radius: 10px" in root["qss"]
        assert theme.ACCENT in root["qss"]
        assert any(t == "Full Screen\tCtrl + Shift + F" for t in root["texts"])
        assert "Recent" in root["subs"]
        assert "A && B.mp4" in root["subs"]["Recent"]["texts"]
        for sub_name in ("Recent", "Subtitles", "Audio Track", "Edit"):
            assert "border-radius: 10px" in root["subs"][sub_name]["qss"]
        speed_sub = next(k for k in root["subs"] if k.startswith("Playback Speed"))
        assert "border-radius: 10px" in root["subs"][speed_sub]["qss"]

        opened = []

        def fake_dlg_exec(self):
            opened.append((self.mode, self.pages.currentIndex()))
            return 0

        monkeypatch.setattr(settings_ui.SettingsDialog, "exec", fake_dlg_exec)
        w.show_hotkeys()
        assert opened == [("video", 1)]
    finally:
        w.close()


def test_legacy_frame_highlights_caption_and_video_fit_window(qapp, quits, tmp_path):
    """В режиме рамки 0px шапка в фото и видео белеет при активности/закреплении, а video_fit_window подгоняет размер до 100% экрана."""
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QColor, QImage

    from silven import theme
    from silven.photo import PhotoApp
    from silven.settings import Settings
    from silven.window.main import MainWindow

    QSettings().clear()
    Settings().set("window_frame_mode", "legacy")
    Settings().set("video_fit_window", True)

    w = MainWindow()
    try:
        shown = []
        orig_on_show = w.fullscreen.on_show
        w.fullscreen.on_show = lambda: (shown.append(True), orig_on_show())[1]
        w.show()
        qapp.processEvents()
        assert shown == [True]
        assert w._fit_ready is True

        bar = w._titlebar.compact_bar
        assert bar._highlight_active is True
        w.on_top = True
        w._titlebar.sync_title()
        assert bar._highlighted is True
        floating = w._titlebar._ensure_overlay().bar
        assert floating._highlight_active and floating._highlighted
        assert bar.min_btn.property("tbHighlighted") is True
        qss = theme.stylesheet()
        assert '#TitleBarContent QToolButton#TitleBarBtn[tbHighlighted="true"] { color: #ffffff; }' in qss

        w.on_top = False
        w._titlebar.sync_title()
        assert bar._highlighted is (w.isActiveWindow())
        if not w.isActiveWindow():
            assert bar.min_btn.property("tbHighlighted") is False
            assert f"color: {theme.SECONDARY};" in qss

        # video_fit_window включается на _on_path_changed и тянет окно до 100% availableGeometry с центровкой
        w.resize(800, 500)
        w._auto_fit = False
        w._on_path_changed(str(tmp_path / "clip.mp4"))
        assert w.fit_pending is True
        screen = w.screen().availableGeometry()
        w._fit_to_video(5000, 3000)
        assert w.width() <= screen.width() and w.height() <= screen.height()
        assert w.width() >= int(screen.width() * 0.90) or w.height() >= int(screen.height() * 0.90)
        assert abs(w.frameGeometry().center().x() - screen.center().x()) <= 2
        assert abs(w.frameGeometry().center().y() - screen.center().y()) <= 2

        # Если пользователь сам передвинул окно, повторный _fit_to_video сохраняет позицию
        w.resize(600, 400)
        w._user_moved = True
        w.move(screen.left() + 30, screen.top() + 40)
        qapp.processEvents()
        w._on_path_changed(str(tmp_path / "clip2.mp4"))
        w._fit_to_video(620, 420)
        assert w.width() == 620
        assert abs(w.pos().x() - (screen.left() + 30)) <= 2
        assert abs(w.pos().y() - (screen.top() + 40)) <= 2
    finally:
        w.close()

    p = tmp_path / "a.png"
    img = QImage(32, 32, QImage.Format_RGB32)
    img.fill(QColor("navy"))
    assert img.save(str(p))

    viewer = PhotoApp(qapp)
    viewer.open([str(p)])
    pw = viewer.windows[0]
    try:
        pbar = pw._titlebar.compact_bar
        assert pbar._highlight_active is True
        pw.on_top = True
        pw._titlebar.sync_title()
        assert pbar._highlighted is True
        assert pbar.min_btn.property("tbHighlighted") is True
    finally:
        for win in list(viewer.windows):
            win.close()


def test_icon_font_prefers_mdl2_and_titlebar_close_clears_divider(qapp, monkeypatch):
    """На Win11 предпочитается Segoe MDL2 Assets (не контурный Fluent), а кнопки шапки оставляют 1px разделителю."""
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QWidget

    from silven import theme
    from silven.titlebar import TITLEBAR_HEIGHT, TitleBarContent

    saved = (theme._icon_family, theme._icons, theme._icon_checked)
    try:
        theme._icon_family = None
        theme._icon_checked = False
        monkeypatch.setattr(QFontDatabase, "hasFamily", lambda fam: fam in ("Segoe Fluent Icons", "Segoe MDL2 Assets"))
        theme._ensure_icons()
        assert theme._icon_family == "Segoe MDL2 Assets"
    finally:
        theme._icon_family, theme._icons, theme._icon_checked = saved

    host = QWidget()
    bar = TitleBarContent(host)
    try:
        assert bar.height() == TITLEBAR_HEIGHT
        assert bar.close_btn.height() == TITLEBAR_HEIGHT - 1
        assert bar.layout().contentsMargins().bottom() == 1
    finally:
        host.deleteLater()


def test_video_autohide_bar_setting_and_window_hud(qapp, monkeypatch):
    """Опция video_autohide_bar выключена по умолчанию, а при включении прячет панель оверлеем поверх видео."""
    from PySide6.QtCore import QPoint, QSettings, QVariantAnimation
    from PySide6.QtGui import QCursor
    from PySide6.QtTest import QTest

    from silven.settings import Settings
    from silven.window.main import MainWindow

    QSettings().clear()
    cfg = Settings()
    assert cfg.video_autohide_bar is False

    cursor_pt = QPoint(0, 0)
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: QPoint(cursor_pt)))

    w = MainWindow()
    try:
        w.resize(900, 560)
        w.show()
        qapp.processEvents()
        w.idle = False
        w.cfg.set("video_autohide_bar", True)
        w.fullscreen.sync_autohide_mode()
        assert w.fullscreen._window_hud is True
        assert w.bottom.hud is True
        assert w.fullscreen._hud_shown() is False

        # Наводим курсор в нижнюю зону окна — панель плавно всплывает в HudWindow
        fg = w.frameGeometry()
        cursor_pt = QPoint(fg.center().x(), fg.bottom() - 20)
        w.fullscreen._poll_window_cursor()
        assert w.fullscreen._hud_shown() is True
        for _ in range(30):
            qapp.processEvents()
            anim = w.fullscreen._hud_anim
            if anim is None or anim.state() != QVariantAnimation.Running:
                break
            QTest.qWait(15)

        # Уводим курсор — после таймаута скрытия панель убирается
        cursor_pt = QPoint(fg.center().x(), fg.top() + 40)
        w.fullscreen._autohide_bar()
        for _ in range(30):
            qapp.processEvents()
            if not w.fullscreen._hud_shown():
                break
            QTest.qWait(15)
        assert w.fullscreen._hud_shown() is False

        # При открытии панели монтажа нижняя панель закрепляется под видео (выходит из плавающего HUD)
        w._show_edit()
        for _ in range(30):
            qapp.processEvents()
            if not w.editing.panel_animating:
                break
            QTest.qWait(15)
        assert w.fullscreen._window_hud is False
        assert w.bottom.hud is False
        assert w.bottom.isVisible() is True

        # Выход из режима редактирования возвращает автоскрытие HUD
        w.toggle_edit()
        for _ in range(35):
            qapp.processEvents()
            if not w.editing.panel_animating:
                break
            QTest.qWait(12)
        qapp.processEvents()
        assert w.fullscreen._window_hud is True
        assert w.bottom.hud is True

        # При выключении настройки панель возвращается в обычный макет окна
        w.cfg.set("video_autohide_bar", False)
        w.fullscreen.sync_autohide_mode()
        assert w.fullscreen._window_hud is False
        assert w.bottom.hud is False
        assert w.bottom.isVisible() is True

        # Синхронизация кэша Settings между разными экземплярами в одном процессе
        s1 = Settings()
        s2 = Settings()
        assert s2.video_autohide_bar is False
        s1.set("video_autohide_bar", True)
        assert s2.video_autohide_bar is True
        s1.set("video_autohide_bar", False)
    finally:
        w.close()
        assert not w.fullscreen._win_poll.isActive()
        assert not w.fullscreen._fs_poll.isActive()
        assert not w.fullscreen._mini_poll.isActive()

@pytest.mark.skipif(sys.platform != "win32", reason="Win32 frame")
@pytest.mark.parametrize("glass,native", [(False, False), (True, False), (False, True)])
def test_maximized_restore_frame_during_fullscreen(monkeypatch, glass, native):
    import ctypes
    from ctypes import wintypes

    from silven.titlebar import controller as tb

    monkeypatch.setattr(tb, "QApplication", SimpleNamespace(platformName=lambda: "windows"))
    monkeypatch.setattr(tb, "handle_glass_nc_calcsize", lambda msg: (True, 42))
    owner = SimpleNamespace(frameless_active=False, _native_frame=native, _glass_frame=glass,
                            win=SimpleNamespace(isFullScreen=lambda: True))
    msg = wintypes.MSG()
    rect = wintypes.RECT()
    msg.lParam = ctypes.addressof(rect)

    def dispatch(kind, restoring):
        msg.message = kind
        return tb.WindowTitleController.handle_native_event(
            owner, b"windows_generic_MSG", ctypes.addressof(msg), restoring_maximized=restoring,
        )

    for kind in (tb._WM_NCPAINT, tb._WM_NCUAHDRAWCAPTION, tb._WM_NCUAHDRAWFRAME):
        assert dispatch(kind, False) == (False, 0)
        assert dispatch(kind, True) == (not native, 0)
    assert dispatch(tb._WM_NCCALCSIZE, True) == (not native, 42 if glass else 0)


def test_system_frame_preserves_transparency(qapp, monkeypatch):
    from silven.settings import Settings
    from silven.settings_ui import SettingsDialog, wi

    monkeypatch.setattr(wi, 'IS_WIN', True)
    for mode in ('video', 'audio', 'photo'):
        dlg = SettingsDialog(Settings(), mode=mode)
        try:
            frame = dlg.window_frame_mode
            frame.setCurrentIndex(frame.findData('legacy'))
            dlg.glass.setChecked(True)
            dlg.panel_alpha.set_value(.76)
            dlg.tint_alpha.set_value(.63)
            frame.setCurrentIndex(frame.findData('system'))
            assert not dlg.glass.isEnabled()
            assert all(not row.isEnabled() for row in dlg._alpha_rows)
            dlg._reset_look()
            frame.setCurrentIndex(frame.findData('native_1px'))
            assert dlg.glass.isChecked() and dlg.glass.isEnabled()
            assert all(row.isEnabled() for row in dlg._alpha_rows)
            assert dlg.panel_alpha.value() == .76 and dlg.tint_alpha.value() == .63
            dlg.glass.setChecked(False)
            frame.setCurrentIndex(frame.findData('system'))
            frame.setCurrentIndex(frame.findData('legacy'))
            assert not dlg.glass.isChecked() and not dlg.tint_alpha.isEnabled()
        finally:
            dlg.reject()


def test_snap_aspect_sizing_rect_handles_chrome_and_limits():
    """Пропорциональный ресайз учитывает chrome_h/рамку и не выходит за пределы экрана."""
    from silven.titlebar import snap_aspect_sizing_rect

    # 16:9 видео с рамкой 2x1 (1px glass) и нижней+верхней панелями 110px
    nl, nt, nr, nb = snap_aspect_sizing_rect(
        (100, 100, 902, 700),
        8,  # WMSZ_BOTTOMRIGHT
        16 / 9,
        min_w=482,
        min_h=341,
        max_w=1920,
        max_h=1040,
        extra_w=2,
        extra_h=111,
    )
    assert (nl, nt) == (100, 100)
    assert nr - nl == 802
    assert nb - nt == round(800 * 9 / 16) + 111

    # Вертикальное видео 9:16 упирается в потолок экрана 900px, не ломая min_w=480
    nl2, nt2, nr2, nb2 = snap_aspect_sizing_rect(
        (0, 0, 700, 600),
        2,  # WMSZ_RIGHT
        9 / 16,
        min_w=480,
        min_h=340,
        max_w=1600,
        max_h=900,
        extra_w=0,
        extra_h=110,
    )
    assert nb2 - nt2 == 900
    assert nr2 - nl2 == 480

    # С EditBar (переменный chrome_h от ширины): растяжение вправо с узкой 4-рядной раскладки
    # не застревает в вертикальном формате, а переходит к 2/1 ряду.
    def _edit_chrome(client_w: int) -> int:
        if client_w < 680:
            return 730
        if client_w < 1050:
            return 410
        return 270

    nl3, nt3, nr3, nb3 = snap_aspect_sizing_rect(
        (50, 20, 950, 1020),
        2,  # WMSZ_RIGHT
        16 / 9,
        min_w=480,
        min_h=340,
        max_w=1920,
        max_h=1040,
        extra_w=0,
        extra_h=730,
        extra_h_for_width=_edit_chrome,
    )
    assert nr3 - nl3 == 900
    assert nb3 - nt3 == round(900 * 9 / 16) + 410

    # Угол (WMSZ_BOTTOMRIGHT) с cur_size: тянем вниз -> ведущая ось высота, окно растёт, а не застревает
    nl4, nt4, nr4, nb4 = snap_aspect_sizing_rect(
        (100, 100, 902, 761),
        8,  # WMSZ_BOTTOMRIGHT
        16 / 9,
        min_w=482,
        min_h=341,
        max_w=1920,
        max_h=1040,
        extra_w=2,
        extra_h=111,
        cur_size=(802, 561),
    )
    assert (nl4, nt4) == (100, 100)
    assert nb4 - nt4 == 661
    assert nr4 - nl4 == round((661 - 111) * 16 / 9) + 2

    # Угол (WMSZ_BOTTOMRIGHT) с cur_size: тянем влево (уменьшаем) -> ведущая ось ширина, окно сжимается
    nl5, nt5, nr5, nb5 = snap_aspect_sizing_rect(
        (100, 100, 742, 661),
        8,  # WMSZ_BOTTOMRIGHT
        16 / 9,
        min_w=482,
        min_h=341,
        max_w=1920,
        max_h=1040,
        extra_w=2,
        extra_h=111,
        cur_size=(802, 561),
    )
    assert nr5 - nl5 == 642
    assert nb5 - nt5 == round(640 * 9 / 16) + 111


def test_photo_toolbar_has_no_keyboard_button(qapp):
    from silven.photo import PhotoToolbar

    bar = PhotoToolbar()
    try:
        assert not hasattr(bar, "keys")
        assert hasattr(bar, "fullscreen")
    finally:
        bar.close()


def test_restore_system_mouse_release_retries_while_pressed(qapp, monkeypatch):
    """Если ЛКМ ещё удерживается после системного перетаскивания, отпуск досылается после реального отпускания."""
    import ctypes
    from types import SimpleNamespace
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QWidget
    from silven.titlebar import drag

    w = QWidget()
    w.show()
    try:
        calls = {"down_checks": 0, "sent": []}
        key_states = [0x8000, 0x8000, 0]

        def fake_get_async(vk):
            if vk == 0x01:
                calls["down_checks"] += 1
                return key_states.pop(0) if key_states else 0
            return 0

        def fake_cursor(pt_ref):
            pt_ref._obj.x = 10
            pt_ref._obj.y = 20
            return True

        def fake_s2c(_hwnd, _pt_ref):
            return True

        def fake_send(hwnd, msg, wparam, lparam):
            calls["sent"].append((msg, wparam))
            return 0

        fake_user32 = SimpleNamespace(
            GetSystemMetrics=lambda _idx: 0,
            GetAsyncKeyState=fake_get_async,
            GetCursorPos=fake_cursor,
            ScreenToClient=fake_s2c,
            SendMessageW=fake_send,
        )
        monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=fake_user32))
        monkeypatch.setattr(drag, "QApplication", SimpleNamespace(
            activePopupWidget=lambda: None,
            mouseButtons=lambda: Qt.LeftButton,
        ))

        drag._restore_system_mouse_release(w)
        assert calls["sent"] == []
        for _ in range(10):
            QTest.qWait(35)
            if calls["sent"]:
                break
        assert calls["down_checks"] >= 3
        assert calls["sent"] == [(drag._WM_LBUTTONUP, 0)]
    finally:
        w.close()
        w.deleteLater()
