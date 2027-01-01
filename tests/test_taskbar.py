"""Контракты кнопок управления под миниатюрой окна на панели задач (ITaskbarList3)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from unittest.mock import Mock

from silven import winintegration as wi
from silven.winintegration import taskbar as tb


def test_taskbar_icons_and_thumbbutton_layout(qapp):
    """Векторные иконки не пустые, THUMBBUTTON имеет ожидаемый нативный размер, экспорт через wi работает."""
    assert wi.TaskbarMediaControls is tb.TaskbarMediaControls
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(tb.THUMBBUTTON) == 552

    for kind in ("previous", "play", "pause", "next", "volume", "mute"):
        img = tb.render_taskbar_icon_image(kind)
        assert not img.isNull()
        assert img.width() == 24 and img.height() == 24
        has_ink = any(img.pixelColor(x, y).alpha() > 0 for y in range(24) for x in range(24))
        assert has_ink
        if sys.platform == "win32":
            hicon = int(img.toHICON())
            assert hicon != 0
            assert ctypes.windll.user32.DestroyIcon(wintypes.HICON(hicon))


def test_taskbar_controls_lifecycle_dedup_and_commands(qapp):
    """TaskbarButtonCreated добавляет 4 кнопки, update_state дедуплицирует, WM_COMMAND THBN_CLICKED шлёт команды."""
    added = []
    updated = []
    closed = []

    class FakeBackend:
        taskbar_created_msg = 0xC123

        def allow_window_messages(self, hwnd):
            pass

        def add_buttons(self, hwnd, specs):
            added.append((hwnd, list(specs)))
            return True

        def update_buttons(self, hwnd, specs):
            updated.append((hwnd, list(specs)))
            return True

        def close(self):
            closed.append(True)

    ctl = tb.TaskbarMediaControls(None, backend=FakeBackend())
    cmds = []
    ctl.command.connect(cmds.append)
    try:
        ctl.set_hwnd(1001)
        ctl.update_state(paused=True, has_track=True, can_skip=True, muted=False)
        assert len(added) == 1
        assert [s[0] for s in added[0][1]] == [tb.BTN_PREVIOUS, tb.BTN_PLAY_PAUSE, tb.BTN_NEXT, tb.BTN_MUTE]
        assert [s[1] for s in added[0][1]] == ["previous", "play", "next", "volume"]
        assert [s[3] for s in added[0][1]] == [True, True, True, True]

        # Повторное обновление с тем же состоянием не спамит ThumbBarUpdateButtons
        ctl.update_state(paused=True, has_track=True, can_skip=True, muted=False)
        assert updated == []

        # Изменение паузы, конца очереди и mute обновляет иконки и флаги
        ctl.update_state(paused=False, has_track=True, can_skip=False, muted=True)
        assert len(updated) == 1
        assert [s[1] for s in updated[0][1]] == ["previous", "pause", "next", "mute"]
        assert [s[3] for s in updated[0][1]] == [False, True, False, True]

        # Раздельное управление Previous/Next (крайний видеофайл в папке) и skip_noun="video"
        ctl_vid = tb.TaskbarMediaControls(None, backend=FakeBackend(), skip_noun="video")
        ctl_vid.set_hwnd(3003)
        ctl_vid.update_state(paused=True, has_track=True, can_skip=True, can_prev=False, can_next=True, muted=False)
        assert [s[2] for s in added[-1][1]] == ["Previous video", "Play", "Next video", "Mute"]
        assert [s[3] for s in added[-1][1]] == [False, True, True, True]
        ctl_vid.close()

        # WM_COMMAND с THBN_CLICKED (HIWORD = 0x1800) для всех 4 кнопок
        for btn_id in (tb.BTN_PREVIOUS, tb.BTN_PLAY_PAUSE, tb.BTN_NEXT, tb.BTN_MUTE):
            handled, res = ctl._dispatch_win_msg(1001, tb.WM_COMMAND, (tb.THBN_CLICKED << 16) | btn_id)
            assert handled is True and res == 0
        assert cmds == ["previous", "toggle_pause", "next", "toggle_mute"]

        # Обычное WM_COMMAND с другим кодом уведомления не перехватывается
        assert ctl._dispatch_win_msg(1001, tb.WM_COMMAND, tb.BTN_PLAY_PAUSE) == (False, 0)

        # Повторный TaskbarButtonCreated (например после смены HWND / рестарта Explorer) передобавляет кнопки
        ctl._dispatch_win_msg(2002, 0xC123, 0)
        assert len(added) == 3 and added[-1][0] == 2002
    finally:
        ctl.close()
    assert closed == [True, True]


def test_audio_window_taskbar_dispatch_and_state_sync():
    """AudioWindow синхронизирует состояние в TaskbarMediaControls и маршрутизирует клики всех 4 кнопок."""
    from types import SimpleNamespace
    from silven.audio.window import AudioWindow

    calls = []

    class FakeTaskbar:
        def update_state(self, **kw):
            calls.append(("state", kw))

        def close(self):
            calls.append(("close",))

        def deleteLater(self):
            calls.append(("deleteLater",))

    from silven.audio.win_media import AudioSystemMediaController

    toggle_mute = Mock()
    fake_host = SimpleNamespace(
        is_closing=lambda: False,
        is_paused=lambda: False,
        tag_writer=SimpleNamespace(is_holding_file=lambda: False),
        volume_ui=SimpleNamespace(muted=True, toggle_mute=toggle_mute),
        queue=["a.mp3", "b.mp3"],
        current_path="a.mp3",
        step=Mock(),
        toggle_pause=Mock(),
    )
    ctrl = AudioSystemMediaController(fake_host)
    ctrl._taskbar = FakeTaskbar()
    ctrl.sync_taskbar_state()
    assert calls[-1] == ("state", {"paused": False, "has_track": True, "can_skip": True, "muted": True})

    ctrl._on_taskbar_command("previous")
    ctrl._on_taskbar_command("toggle_pause")
    ctrl._on_taskbar_command("next")
    ctrl._on_taskbar_command("toggle_mute")
    fake_host.step.assert_any_call(-1)
    fake_host.step.assert_any_call(1)
    fake_host.toggle_pause.assert_called_once_with()
    toggle_mute.assert_called_once_with(show_feedback=False)

    ctrl.close_taskbar_controls()
    assert ctrl._taskbar is None
    assert ("close",) in calls and ("deleteLater",) in calls


def test_main_window_taskbar_dispatch_and_state_sync():
    """MainWindow (видеоплеер) синхронизирует состояние в TaskbarMediaControls и маршрутизирует все 4 кнопки."""
    from types import SimpleNamespace
    from silven.window.main import MainWindow

    calls = []

    class FakeTaskbar:
        def update_state(self, **kw):
            calls.append(("state", kw))

        def close(self):
            calls.append(("close",))

        def deleteLater(self):
            calls.append(("deleteLater",))

    class FakeBtn:
        def __init__(self, enabled: bool):
            self._enabled = enabled

        def isEnabled(self) -> bool:
            return self._enabled

    fake_win = SimpleNamespace(
        _closing=False,
        _taskbar=FakeTaskbar(),
        idle=False,
        current_path="clip.mp4",
        _paused=False,
        player=SimpleNamespace(get=lambda key, default=None: True if key == "mute" else default),
        bar=SimpleNamespace(prev_file=FakeBtn(False), next_file=FakeBtn(True)),
        switch_file=Mock(),
        toggle_pause=Mock(),
        toggle_mute=Mock(),
    )
    MainWindow._sync_taskbar_state(fake_win)
    assert calls[-1] == (
        "state",
        {"paused": False, "has_track": True, "can_skip": True, "can_prev": False, "can_next": True, "muted": True},
    )

    MainWindow._on_taskbar_command(fake_win, "previous")
    MainWindow._on_taskbar_command(fake_win, "toggle_pause")
    MainWindow._on_taskbar_command(fake_win, "next")
    MainWindow._on_taskbar_command(fake_win, "toggle_mute")
    fake_win.switch_file.assert_any_call(-1)
    fake_win.switch_file.assert_any_call(1)
    fake_win.toggle_pause.assert_called_once_with()
    fake_win.toggle_mute.assert_called_once_with()

    MainWindow._close_taskbar_controls(fake_win)
    assert fake_win._taskbar is None
    assert ("close",) in calls and ("deleteLater",) in calls


def test_taskbar_mute_recovers_after_native_fault(qapp, monkeypatch):
    backend = tb._ComTaskbarBackend()
    backend.taskbar_created_msg = 0xC123
    monkeypatch.setattr(backend, "allow_window_messages", Mock())
    monkeypatch.setattr(backend, "_ensure_icons", lambda: {})
    monkeypatch.setattr(backend, "_is_live_window", lambda _h: True)
    releases = Mock()
    update = Mock(side_effect=[OSError("access violation writing"), 0,
                               OSError("fault"), OSError("fault")])
    instances = []

    def connect():
        if backend._ptr is None:
            backend._ptr = object()
            instances.append(backend._ptr)
            backend._rel_fn = releases
            backend._add_fn = Mock(return_value=0)
            backend._upd_fn = update
        return True

    monkeypatch.setattr(backend, "_ensure_com", connect)
    ctl = tb.TaskbarMediaControls(backend=backend)
    ctl.set_hwnd(1001)

    def sync(muted):
        ctl.update_state(paused=False, has_track=True, can_skip=True, muted=muted)

    sync(False)
    sync(True)
    releases.assert_called_once_with(instances[0])
    sync(False)
    assert len(instances) == 2
    assert update.call_args.args[0] is instances[1]
    sync(True)
    sync(False)
    sync(True)
    assert update.call_count == 4
    ctl._dispatch_win_msg(1001, backend.taskbar_created_msg, 0)
    assert len(instances) == 4
    assert backend._add_fn.call_args.args[3][3].szTip == "Unmute"
    ctl.close()
