"""Тесты фонового резидентного режима (--warmup), трея и автозапуска."""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

from PySide6.QtCore import QSettings

from conftest import ROOT, until
from silven import winintegration as wi
from silven.resident import ResidentHost
from silven.settings import Settings
from silven.settings_ui import SettingsDialog
from silven.winintegration import registry


def test_warmup_setting_shared_across_modes(qapp, monkeypatch):
    monkeypatch.setenv("SILVEN_SETTINGS", "Silven-tests")
    # Не наследуем выбор GPU-кодировщика от предыдущего теста в этом процессе.
    QSettings().clear()
    s = Settings()
    s.set("background_warmup", False)
    assert s.background_warmup is False

    dlg_video = SettingsDialog(s, mode="video")
    assert hasattr(dlg_video, "warmup")
    assert dlg_video.warmup.isChecked() is False
    dlg_video.warmup.setChecked(True)
    choices = dlg_video.encoder_choices
    assert until(lambda: choices.valid or choices.scan_failed)
    dlg_video._save()
    assert Settings().background_warmup is True

    dlg_audio = SettingsDialog(Settings(), mode="audio")
    assert dlg_audio.warmup.isChecked() is True

    dlg_photo = SettingsDialog(Settings(), mode="photo")
    assert dlg_photo.warmup.isChecked() is True
    dlg_photo.warmup.setChecked(False)
    dlg_photo._save()
    assert Settings().background_warmup is False


def test_autostart_registry_roundtrip(monkeypatch):
    store: dict[str, dict[str, str]] = {}

    class _FakeKey:
        def __init__(self, subkey: str):
            self.subkey = subkey

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeWinreg:
        HKEY_CURRENT_USER = object()
        KEY_WRITE = 1
        KEY_SET_VALUE = 2
        REG_SZ = 1

        def CreateKeyEx(self, root, subkey, reserved=0, access=0):
            store.setdefault(subkey, {})
            return _FakeKey(subkey)

        def OpenKey(self, root, subkey, reserved=0, access=0):
            if subkey not in store:
                raise FileNotFoundError(subkey)
            return _FakeKey(subkey)

        def SetValueEx(self, key, name, reserved, typ, value):
            store[key.subkey][name] = value

        def QueryValueEx(self, key, name):
            vals = store[key.subkey]
            if name not in vals:
                raise FileNotFoundError(name)
            return vals[name], self.REG_SZ

        def DeleteValue(self, key, name):
            vals = store[key.subkey]
            if name not in vals:
                raise FileNotFoundError(name)
            del vals[name]

    monkeypatch.setitem(sys.modules, "winreg", _FakeWinreg())
    assert registry.is_autostart_enabled() is False
    registry.set_autostart(True)
    assert registry.is_autostart_enabled() is True
    cmd = registry.autostart_command()
    assert "--warmup --autostart" in cmd
    registry.set_autostart(False)
    assert registry.is_autostart_enabled() is False


def test_resident_host_warmup_and_window_lifecycle(qapp, monkeypatch, media, tmp_path):
    uid = uuid.uuid4().hex[:8]
    monkeypatch.setenv("USERNAME", f"silven-res-{uid}")
    monkeypatch.setenv("USER", f"silven-res-{uid}")

    quit_calls = []
    monkeypatch.setattr(qapp, "quit", lambda: quit_calls.append(True))

    host = ResidentHost(qapp, lambda show_error=False: True)
    try:
        assert qapp.property("_silven_resident") is True
        assert set(host._servers.keys()) == {wi.HUB, wi.VIDEO, wi.PHOTO, wi.AUDIO}

        host.warmup()
        assert until(lambda: all(
            name in sys.modules for name in ("silven.window.main", "silven.photo", "silven.audio.controller")
        ))

        # Открываем и закрываем фото — приложение НЕ должно завершаться
        img = tmp_path / "pic.png"
        from PySide6.QtGui import QColor, QImage
        qi = QImage(32, 32, QImage.Format_RGB32)
        qi.fill(QColor(10, 20, 30))
        assert qi.save(str(img))
        host.open_photo([str(img)])
        assert host._photo_app is not None and len(host._photo_app.windows) == 1
        host._photo_app.windows[0].close()
        qapp.processEvents()
        assert not quit_calls

        # Выключение резидентного режима при отсутствии окон вызывает quit()
        host.set_enabled(False)
        assert qapp.property("_silven_resident") is False
        assert len(quit_calls) == 1
    finally:
        for srv in host._servers.values():
            srv.server.close()
        if host.tray is not None:
            host.tray.hide()
        qapp.setProperty("_silven_resident", False)
        if hasattr(qapp, "_silven_resident_host"):
            delattr(qapp, "_silven_resident_host")


def test_instance_server_delivers_first_file_immediately(qapp, monkeypatch, tmp_path):
    import time

    name = f"Silven-fast-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(wi, "_server_name", lambda *a: name)
    srv = wi.InstanceServer()
    got = []
    srv.files_received.connect(got.append)
    script = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "app = QCoreApplication([])\n"
        "from silven import winintegration as wi\n"
        "wi._server_name = lambda *a: sys.argv[2]\n"
        "sys.exit(0 if wi.send_to_running([sys.argv[3]]) else 1)\n"
    )
    try:
        proc = subprocess.Popen([sys.executable, "-c", script, str(ROOT), name, str(tmp_path / "fast.mp4")])
        assert until(lambda: proc.poll() is not None, 5000) and proc.returncode == 0
        t_sent = time.perf_counter()
        assert until(lambda: len(got) == 1, 1000)
        delivery_ms = (time.perf_counter() - t_sent) * 1000.0
        assert delivery_ms < 200.0, f"Expected immediate delivery without 350ms wait, got {delivery_ms:.1f} ms"
        assert got[0][0].endswith("fast.mp4")
    finally:
        srv.server.close()


def test_warmup_process_startup_and_ipc(qapp, tmp_path):
    local_dir = tmp_path / "local-warmup"
    local_dir.mkdir(parents=True, exist_ok=True)
    uid = uuid.uuid4().hex[:8]
    env = dict(
        os.environ,
        QT_QPA_PLATFORM="offscreen",
        SILVEN_SETTINGS="Silven-tests",
        LOCALAPPDATA=str(local_dir),
        USERNAME=f"silven-warm-{uid}",
        USER=f"silven-warm-{uid}",
    )
    img = tmp_path / "pic.png"
    from PySide6.QtGui import QColor, QImage
    qi = QImage(32, 32, QImage.Format_RGB32)
    qi.fill(QColor(10, 20, 30))
    assert qi.save(str(img))

    startup_log = local_dir / "Silven" / "startup.log"
    proc = subprocess.Popen(
        [sys.executable, "-m", "silven", "--startup-log", "--warmup"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ok = until(
            lambda: startup_log.is_file() and "warmup_ready" in startup_log.read_text(encoding="utf-8"),
            timeout_ms=20_000,
        )
        assert ok, "warmup process did not reach warmup_ready"

        # 1. Передаём фото в прогретый --warmup
        res_photo = subprocess.run(
            [sys.executable, "-m", "silven", "--startup-log", str(img)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        assert res_photo.returncode == 0
        ok_photo = until(
            lambda: "mode=resident-photo" in startup_log.read_text(encoding="utf-8")
            and "event_loop" in startup_log.read_text(encoding="utf-8").split("mode=resident-photo")[-1],
            timeout_ms=10_000,
        )
        assert ok_photo, f"resident-photo did not reach event_loop:\n{startup_log.read_text(encoding='utf-8')}"

        # 2. Открываем видеоокно в том же прогретом --warmup (без декодирования в offscreen)
        res_video = subprocess.run(
            [sys.executable, "-m", "silven", "--startup-log", "--video"],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        assert res_video.returncode == 0
        ok_video = until(
            lambda: "mode=resident-video" in startup_log.read_text(encoding="utf-8")
            and "event_loop" in startup_log.read_text(encoding="utf-8").split("mode=resident-video")[-1],
            timeout_ms=10_000,
        )
        assert ok_video, f"resident-video did not reach event_loop:\n{startup_log.read_text(encoding='utf-8')}"
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def test_resident_exit_cancel_keeps_tray_and_mode(qapp, monkeypatch):
    """Отмена закрытия окна при Exit из трея сохраняет значок трея и фоновый режим."""
    from types import SimpleNamespace
    from silven.resident import ResidentHost

    quit_calls = []
    monkeypatch.setattr(qapp, "quit", lambda: quit_calls.append(True))

    host = ResidentHost(qapp, lambda show_error=False: True)
    try:
        shown = {"visible": True}

        class _FakeTray:
            def show(self):
                shown["visible"] = True

            def hide(self):
                shown["visible"] = False

        host.tray = _FakeTray()

        allow_close = {"ok": False}

        class _FakeWin:
            def close(self):
                if allow_close["ok"]:
                    host._video_win = None
                return allow_close["ok"]

        host._video_win = _FakeWin()
        host.exit_app()
        assert qapp.property("_silven_resident") is True
        assert shown["visible"] is True
        assert quit_calls == []

        allow_close["ok"] = True
        host.exit_app()
        assert qapp.property("_silven_resident") is False
        assert shown["visible"] is False
        assert quit_calls == [True]
    finally:
        for srv in host._servers.values():
            srv.server.close()


def test_resident_exit_waits_for_video_window_destruction(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget

    uid = uuid.uuid4().hex[:8]
    monkeypatch.setenv("USERNAME", f"silven-res-exit-{uid}")
    monkeypatch.setenv("USER", f"silven-res-exit-{uid}")
    quit_calls = []
    monkeypatch.setattr(qapp, "quit", lambda: quit_calls.append(True))
    host = ResidentHost(qapp, lambda show_error=False: True)
    window = QWidget()
    window.setAttribute(Qt.WA_DeleteOnClose)
    window.destroyed.connect(host._on_video_destroyed)
    host._video_win = window
    window.show()
    try:
        host.exit_app()
        assert until(lambda: quit_calls == [True])
        assert qapp.property("_silven_resident") is False
    finally:
        for srv in host._servers.values():
            srv.server.close()


def test_resident_open_video_burst_routes_mixed_files(qapp, media, tmp_path, monkeypatch):
    """В первые 1.5 с пачка смешанных файлов идёт через request_open, не отправляя фото/аудио в mpv."""
    import time
    from silven.resident import ResidentHost
    from silven.window.edit_state import EditState
    from silven.window.file_actions import QtFileHost
    from silven.window.files import FileController

    previous_resident = qapp.property("_silven_resident")
    uid = uuid.uuid4().hex[:8]
    monkeypatch.setenv("USERNAME", f"silven-burst-{uid}")
    monkeypatch.setenv("USER", f"silven-burst-{uid}")
    monkeypatch.setattr(qapp, "_silven_resident_host", None, raising=False)
    monkeypatch.setattr(ResidentHost, "warmup", lambda self: None)

    photo = tmp_path / "pic.png"
    photo.write_bytes(b"PNG")
    audio = tmp_path / "song.mp3"
    audio.write_bytes(b"MP3")
    vid1 = media / "1.mp4"
    vid2 = media / "2.mp4"

    routed_photos = []
    routed_audios = []
    monkeypatch.setattr(wi, "open_in_photo_viewer", routed_photos.extend)
    monkeypatch.setattr(wi, "open_in_audio_player", routed_audios.extend)

    cmds = []

    class _FakePlayer:
        def cmd(self, *args):
            cmds.append(args)

    class _FakeWin:
        def __init__(self):
            self.current_path = str(vid1)
            self.player = _FakePlayer()
            self.edit_state = EditState()
            self.files = FileController(QtFileHost(self))

        def as_widget(self):
            return self

        def _has_unsaved(self):
            return False

        def isVisible(self):
            return True

        def isMinimized(self):
            return False

        def raise_(self):
            pass

        def activateWindow(self):
            pass

    host = ResidentHost(qapp, lambda show_error=False: True)
    try:
        host._mpv_ready = True
        host._video_win = _FakeWin()
        host._video_opened_at = time.monotonic()
        host._video_batch = [str(vid1)]

        host.open_video([str(photo), str(audio), str(vid2)])
        assert routed_photos == [str(photo)]
        assert routed_audios == [str(audio)]
        assert cmds == [("loadfile", str(vid2), "append-play")]
    finally:
        for srv in host._servers.values():
            srv.server.close()
        if host.tray is not None:
            host.tray.hide()
        host.deleteLater()
        qapp.setProperty("_silven_resident", previous_resident)


def test_resident_releases_mutex_on_listen_fail_and_waits_for_settings(qapp, monkeypatch):
    """Если сервер не слушает — мьютекс освобождается; set_enabled(False) и exit_app()
    корректно учитывают открытый диалог настроек из трея."""
    from types import SimpleNamespace

    released: list[str] = []
    quit_calls: list[bool] = []
    monkeypatch.setattr(qapp, "quit", lambda: quit_calls.append(True))
    monkeypatch.setattr(wi, "acquire_primary", lambda mode: True)
    monkeypatch.setattr(wi, "release_primary", lambda mode: released.append(mode))

    class _DeadServer:
        def __init__(self, parent=None, mode=wi.VIDEO):
            self.server = SimpleNamespace(isListening=lambda: False, errorString=lambda: "busy")
            self.files_received = SimpleNamespace(connect=lambda *_: None)

        def deleteLater(self):
            pass

    monkeypatch.setattr(wi, "InstanceServer", _DeadServer)
    prev_res = qapp.property("_silven_resident")
    host = ResidentHost(qapp, lambda show_error=False: True)
    try:
        assert set(released) >= {wi.HUB, wi.VIDEO, wi.PHOTO, wi.AUDIO}
        assert host._servers == {}

        rejected = []
        fake_dlg = SimpleNamespace(reject=lambda: rejected.append(True))
        host._settings_dlg = fake_dlg
        host.set_enabled(False)
        assert not quit_calls  # ждём закрытия диалога настроек

        host.exit_app()
        assert rejected == [True]
        host._settings_closed()
        assert len(quit_calls) == 1
    finally:
        host._server_retry.stop()
        host._shutdown_timer.stop()
        if host.tray is not None:
            host.tray.hide()
        host.deleteLater()
        qapp.setProperty("_silven_resident", prev_res)
