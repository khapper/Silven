import gc
import weakref
from threading import Event
from types import SimpleNamespace

import pytest
from conftest import until
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QMessageBox, QWidget


def test_update_releases_window_and_cleans_failed_request(qapp, monkeypatch):
    from silven import updater

    from shiboken6 import isValid

    monkeypatch.setattr(updater, "_START_DELAY_MS", 0)
    monkeypatch.setattr(updater, "_RETRY_AFTER", 0)
    calls = []
    monkeypatch.setattr(updater, "check_latest_release", lambda: calls.append(1))
    writes = {}
    cfg = SimpleNamespace(set=writes.__setitem__)
    monkeypatch.setattr(updater, "should_check_now", lambda candidate: candidate is cfg)
    window = QWidget()
    ref = weakref.ref(window)
    assert not hasattr(qapp, "_silven_update_bridge")
    updater.schedule_update_check(window, cfg)
    bridge = qapp._silven_update_bridge
    updater.schedule_update_check(window, cfg)
    assert qapp._silven_update_bridge is bridge
    del window
    gc.collect()
    assert ref() is None
    assert until(lambda: not isValid(bridge), 6000)
    assert not hasattr(qapp, "_silven_update_bridge")
    assert calls == [1]
    assert updater._RETRY_AFTER > 0
    assert not writes


def test_missing_video_never_transfers_position(qapp, tmp_path, monkeypatch):
    from silven.window.video_queue import VideoQueueDialog

    first = tmp_path / "1.mp4"
    first.touch()
    branch = {"items": [str(first), str(tmp_path / "2.mp4")], "current_index": 1, "position": 42}
    warnings = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: warnings.append(args))
    dialog = SimpleNamespace(_current_branch=lambda: branch)
    VideoQueueDialog._start_branch(dialog, 1, use_saved_pos=True)
    assert warnings and not hasattr(dialog, "selection")


@pytest.mark.parametrize("pending,matching,expected", [(True, True, False), (False, False, False), (False, True, True)])
def test_resume_requires_loaded_audio(qapp, quits, tmp_path, monkeypatch, pending, matching, expected):
    from silven.audio.window import AudioWindow
    from silven import resume

    writes = []
    monkeypatch.setattr(resume, "save_last_position", lambda *args: writes.append(args))
    w = AudioWindow()
    w.cfg.audio_resume_playback = True
    w.current_path = tmp_path / "next.mp3"
    if pending:
        w.playback.pending_track_load = (w.current_path, None, False)
    path = w.current_path if matching else tmp_path / "old.mp3"
    monkeypatch.setattr(w.engine, "get", lambda key, default=None: {"path": str(path), "time-pos": 7}.get(key, default))
    w.close()
    assert bool(writes) == expected


def test_hide_preserves_queued_photo(qapp, tmp_path, monkeypatch):
    from silven import photo

    paths = [tmp_path / f"{n}.png" for n in range(3)]
    for path in paths:
        path.touch()
    release = Event()
    started = Event()

    def decode(path, cancel):
        if path == paths[2]:
            started.set()
            release.wait(5)
        return QImage(paths.index(path) + 1, 1, QImage.Format_RGB32), ""

    monkeypatch.setattr(photo, "read_image", decode)
    view = photo.PhotoView()
    try:
        view.open(paths[1], paths)
        assert started.wait(2)
        view.open(paths[0], paths)
        view._prefetch.release(cancel_running=True)
        release.set()
        assert until(lambda: view.image.width() == 1, 3000)
    finally:
        release.set()
        view._prefetch.shutdown()
        view.close()


def test_photo_retry_and_replacement(qapp, tmp_path, monkeypatch):
    from silven import photo

    path = tmp_path / "a.png"
    path.touch()
    view = photo.PhotoView()
    failed = True

    def decode(file, cancel):
        if failed:
            return QImage(), "failed"
        return QImage(10 + file.stat().st_size, 1, QImage.Format_RGB32), ""

    monkeypatch.setattr(photo, "read_image", decode)
    try:
        view.open(path, [path])
        assert until(lambda: "failed" in view._error)
        failed = False
        view.open(path, [path])
        assert until(lambda: view.image.width() == 10)
        path.write_bytes(b"new")
        view.open(path, [path])
        assert until(lambda: view.image.width() == 13)
        other = tmp_path / "b.png"
        other.touch()
        load_id = view._load_id
        view.open(path, [path, other])
        assert view.files == [path, other] and view._load_id == load_id
    finally:
        view._prefetch.shutdown()
        view.close()


def test_resident_host_survives_deleted_hub_window(qapp, monkeypatch):
    """ResidentHost не падает с RuntimeError, если C++-объект HubWindow уже удалён."""
    from shiboken6 import delete as cpp_delete

    from silven.hub import HubWindow
    from silven.resident import ResidentHost
    from silven.settings import Settings

    monkeypatch.setattr("PySide6.QtWidgets.QSystemTrayIcon.isSystemTrayAvailable", staticmethod(lambda: False))
    monkeypatch.setattr(ResidentHost, "_start_servers", lambda self: None)
    monkeypatch.setattr(ResidentHost, "warmup", lambda self: None)
    host = ResidentHost(qapp, prepare_mpv=lambda **_kw: True)
    try:
        stale = HubWindow(Settings())
        host._hub_win = stale
        cpp_delete(stale)

        assert host._has_open_windows() is False
        assert host._hub_win is None

        stale2 = HubWindow(Settings())
        host._hub_win = stale2
        cpp_delete(stale2)
        host.open_hub([])
        assert host._hub_win is not None and host._hub_win is not stale2

        # exit_app с удалённым HubWindow не бросает RuntimeError
        live = host._hub_win
        cpp_delete(live)
        quit_called = []
        monkeypatch.setattr(qapp, "quit", lambda: quit_called.append(True))
        host.exit_app()
        assert quit_called == [True]
    finally:
        host._shutdown_timer.stop()
        host._server_retry.stop()
        host._memory_trim_timer.stop()
        if host._hub_win is not None:
            try:
                host._hub_win.close()
            except RuntimeError:
                pass
