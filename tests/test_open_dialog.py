"""Окно «Открыть» с домашнего экрана и журнал зависаний."""
import os
import subprocess
import sys
from pathlib import Path

from conftest import ROOT
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget


def test_play_on_home_opens_one_dialog(make_window, monkeypatch, tmp_path):
    w = make_window()
    assert w.idle
    calls = []

    def fake_dialog(parent, title, start, filters):
        calls.append(start)
        # пока окно открыто, приходят ещё нажатия (Play, Ctrl+O, второй запуск) —
        # второго окна быть не должно
        w.toggle_pause()
        w.open_dialog()
        return [], ""

    monkeypatch.setattr("PySide6.QtWidgets.QFileDialog.getOpenFileNames", fake_dialog)
    w.settings.setValue("last_dir", str(tmp_path / "removed"))  # папки уже нет
    QTest.mouseClick(w.bar.play, Qt.LeftButton)
    assert len(calls) == 1
    assert calls[0] == str(Path.home()), "несуществующая папка — домашняя"
    # окно закрыли — следующее открывается как обычно
    w.toggle_pause()
    assert len(calls) == 2 and not w._file_dialog_open


def test_dialog_exception_does_not_block_next_open(make_window, monkeypatch):
    w = make_window()

    def broken(*a):
        raise RuntimeError("boom")

    monkeypatch.setattr("PySide6.QtWidgets.QFileDialog.getOpenFileNames", broken)
    try:
        w.open_dialog()
    except RuntimeError:
        pass
    assert not w._file_dialog_open


def test_styler_skips_hidden_dialog_shells(qapp, monkeypatch):
    from silven import winintegration as wi

    styled = []
    monkeypatch.setattr(wi, "style_native_window", styled.append)
    styler = wi.WindowStyler()
    qapp.installEventFilter(styler)
    try:
        shell = QWidget()
        shell.setAttribute(Qt.WA_DontShowOnScreen)  # так Qt держит QFileDialog с системным окном
        shell.show()
        normal = QWidget()
        normal.show()
        assert shell not in styled and normal in styled
    finally:
        qapp.removeEventFilter(styler)
        shell.close()
        normal.close()


def test_hang_is_written_to_log(tmp_path):
    """Главный поток встал — через HANG_SECONDS в hang.log стеки потоков."""
    code = (
        "import sys, time; sys.path.insert(0, sys.argv[1])\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from silven import app as fa\n"
        "fa.HANG_SECONDS = 1\n"
        "qa = QApplication([])\n"
        "fa._watch_hangs(qa)\n"
        "def stuck_in_open_dialog():\n"
        "    time.sleep(2.5)\n"
        "stuck_in_open_dialog()\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(tmp_path))
    r = subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env, timeout=60)
    assert r.returncode == 0
    log = (tmp_path / "Silven" / "hang.log").read_text(encoding="utf-8")
    assert "start, pid" in log and "stuck_in_open_dialog" in log


def test_create_qapp_disables_native_dialogs():
    """_create_qapp отключает системные диалоги Windows (AA_DontUseNativeDialogs)."""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from PySide6.QtCore import Qt\n"
        "from silven import app as fa\n"
        "qa = fa._create_qapp()\n"
        "assert qa.testAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs) is True\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    r = subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env, timeout=30)
    assert r.returncode == 0


def test_audio_open_dialog_reentrancy_guard(qapp, monkeypatch):
    """AudioApp не открывает второй файловый диалог поверх уже открытого."""
    from PySide6.QtWidgets import QFileDialog
    from silven.audio.controller import AudioApp

    ctrl = AudioApp()
    calls = []

    def fake_open(*a, **kw):
        calls.append("open")
        ctrl.open_dialog()  # повторный вызов во время открытого диалога должен игнорироваться
        ctrl.open_folder_dialog()
        raise RuntimeError("abort")

    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(fake_open))
    try:
        ctrl.open_dialog()
    except RuntimeError:
        pass
    assert calls == ["open"]
    assert not ctrl._dialog_open
