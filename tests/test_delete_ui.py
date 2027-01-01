"""Регрессии удаления видео и жизненного цикла элементов окна."""
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QMessageBox

from conftest import until, wait
from silven.window import file_actions
from silven.widgets.common import confirm_move_to_trash


@pytest.mark.parametrize("cancel", [True, False])
def test_delete_failure_keeps_edit_session(make_window, media, monkeypatch, cancel):
    w = make_window()
    paths = [str(media / name) for name in ("1.mp4", "2.mp4", "12.mp4")]
    if cancel:
        w.play_queue_branch(paths, 1)
    else:
        w.open_files([paths[1]])
    assert until(lambda: w.duration > 4 and not w.idle)
    w.player.set("pause", True)
    w.player.seek_to(3)
    assert until(lambda: abs(w.now() - 3) < 0.1)
    st = w.edit_state
    st.history.append(st.snapshot())
    st.trim_in = 1.0
    st.trim_out = 6.0
    st.cuts = [(4.0, 5.0)]
    st.mute_export = True
    w._update_edit()
    before = st.snapshot()
    history = list(st.history)

    def fail(path, hwnd=0):
        if cancel:
            raise file_actions.TrashCancelled()
        raise OSError("locked")

    monkeypatch.setattr(file_actions, "confirm_move_to_trash", lambda *a: True)
    monkeypatch.setattr(file_actions, "move_to_trash", fail)
    loaded = []
    w.player.file_loaded.connect(lambda: loaded.append(True))
    assert not w.delete_current_file()
    assert until(lambda: loaded and not w.idle)
    wait(150)
    assert w.edit_state.snapshot() == before
    assert w.edit_state.history == history
    assert w.edit_state.mute_export and w._has_unsaved()
    assert w.current_path == paths[1]
    assert w.player.get("playlist-count") == (3 if cancel else 1)
    assert w.player.get("playlist-pos") == (1 if cancel else 0)
    if cancel:
        assert [item["filename"] for item in w.player.get("playlist")] == paths
    assert w.player.get("pause")
    assert until(lambda: abs(w.now() - 3) < 0.1, 1500)


def test_delete_dialog_is_released(make_window, tmp_path):
    w = make_window()
    for _ in range(5):
        QTimer.singleShot(0, lambda: w.findChildren(QMessageBox)[-1].reject())
        assert not confirm_move_to_trash(w, tmp_path / "clip.mp4", w.cfg)
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not w.findChildren(QMessageBox)


@pytest.mark.parametrize("fullscreen", [True, False])
def test_hidden_video_stops_cursor_polling(make_window, fullscreen):
    w = make_window()
    fs = w.fullscreen
    if fullscreen:
        w.enter_fullscreen()
        timer = fs._fs_poll
    else:
        w.cfg.video_autohide_bar = True
        w.idle = False
        fs.sync_autohide_mode()
        timer = fs._win_poll
    assert timer.isActive()
    w.hide()
    wait(220)
    assert not timer.isActive()
    w.show()
    assert until(timer.isActive, 500)


def test_hidden_export_spinner_stops(make_window):
    from silven.widgets.editbar import Notice

    notice = Notice(make_window())
    notice.active.connect(notice.setVisible)
    notice.busy("Exporting")
    assert notice.icon._timer.isActive()
    notice.dismiss()
    assert not notice.icon._timer.isActive()
    notice.show()
    assert notice.icon._timer.isActive()
    notice.finish("done", "Saved")
    assert not notice.icon._timer.isActive()
