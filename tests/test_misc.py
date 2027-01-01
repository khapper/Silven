"""Настройки внешнего вида, экспорт, полоса перемотки."""
import time

import pytest
from conftest import until, wait

from silven import theme
from silven.export import Exporter


def test_appearance_preview_and_cancel(make_window):
    w = make_window()
    from PySide6.QtWidgets import QApplication
    from silven.settings_ui import SettingsDialog

    before = theme.ACCENT
    d = SettingsDialog(w.cfg, w)
    d.accent._pick("#f0709c")
    d.panel_alpha.slider.setValue(60)
    d._preview()
    assert theme.ACCENT == "#f0709c" and abs(theme.PANEL_ALPHA - 0.6) < 1e-6
    d.reject()
    assert theme.ACCENT == before
    d.deleteLater()
    QApplication.processEvents()
    d = SettingsDialog(w.cfg, w)
    d.accent._pick("#3fc3a0")
    d._save()
    assert w.cfg.accent == "#3fc3a0" and theme.ACCENT == "#3fc3a0"
    d.deleteLater()
    QApplication.processEvents()
    d = SettingsDialog(w.cfg, w)
    d._reset_look()
    d._save()
    assert w.cfg.accent == theme.DEFAULT_LOOK["accent"]
    d.deleteLater()
    QApplication.processEvents()


def test_settings_ignore_wheel_and_outlined_tooltips(make_window):
    """Колесо над полями настроек не меняет значения (а скроллит страницу),
    а всплывающие подсказки рисуются прозрачным текстом с обводкой без квадратной подложки."""
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QHelpEvent, QWheelEvent
    from PySide6.QtWidgets import QApplication, QComboBox, QDoubleSpinBox, QSlider, QSpinBox, QWidget

    from silven.settings_ui import SettingsDialog

    w = make_window()
    d = SettingsDialog(w.cfg, w)
    d.show()
    d.resize(620, 420)
    wait(40)
    try:
        # 1. Ни один Combo/Spin/DoubleSpin/Slider в настройках не реагирует на колесо мыши
        controls = [
            c for c in d.general_scroll.widget().findChildren(QWidget)
            if isinstance(c, (QComboBox, QSpinBox, QDoubleSpinBox, QSlider))
        ]
        assert len(controls) >= 10
        for c in controls:
            before = c.currentIndex() if isinstance(c, QComboBox) else c.value()
            ev = QWheelEvent(
                QPointF(c.width() / 2, c.height() / 2),
                QPointF(c.mapToGlobal(QPoint(c.width() // 2, c.height() // 2))),
                QPoint(0, 0),
                QPoint(0, 120),
                Qt.NoButton,
                Qt.NoModifier,
                Qt.NoScrollPhase,
                False,
            )
            QApplication.sendEvent(c, ev)
            after = c.currentIndex() if isinstance(c, QComboBox) else c.value()
            assert after == before, f"Wheel changed value on {c}"

        # 2. Всплывающая подсказка перехватывается прозрачным текстом с обводкой без рамки/фона
        flt = getattr(QApplication.instance(), "_outlined_tooltip_filter", None)
        assert flt is not None
        tip_w = flt._tip
        assert tip_w.testAttribute(Qt.WA_TranslucentBackground)
        assert bool(tip_w.windowFlags() & Qt.FramelessWindowHint)
        assert bool(tip_w.windowFlags() & Qt.NoDropShadowWindowHint)
        he = QHelpEvent(QEvent.ToolTip, QPoint(5, 5), d.accent.buttons[0].mapToGlobal(QPoint(5, 5)))
        assert QApplication.sendEvent(d.accent.buttons[0], he) is True
        assert tip_w.isVisible() and not tip_w._path.isEmpty()
        QApplication.sendEvent(d.accent.buttons[0], QEvent(QEvent.Leave))
        assert not tip_w.isVisible()
    finally:
        d.close()


@pytest.mark.slow
def test_export_cancel_removes_partial_file(qapp, tmp_path, ffmpeg):
    dst = tmp_path / "partial.mp4"
    cmd = [ffmpeg, "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "120",
           "-progress", "pipe:1", "-c:v", "libx264", "-preset", "slow", str(dst)]
    e = Exporter()
    done = []
    e.finished.connect(lambda ok, msg: done.append((ok, msg)))
    e.start([cmd, cmd], 120, str(dst))
    assert until(dst.exists, 10000)
    e.cancel()
    t = time.monotonic()
    e.wait()
    assert time.monotonic() - t < 5
    assert not dst.exists() and not e.running
    assert until(lambda: bool(done), 2000) and done[0][0] is False


def test_seek_slider_paints_marks(make_window, media):
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    s = w.bar.seek
    d = w.duration
    s.trim = (d * 0.1, d * 0.8)
    s.cuts = [(d * 0.3, d * 0.4)]
    s.slows = [(d * 0.5, d * 0.6, 0.5)]
    s.ab = (d * 0.2, d * 0.25)
    img = s.grab().toImage()
    wait(50)
    assert not img.isNull() and img.width() > 100


# --- фон стартового экрана -------------------------------------------------------
def _picture(path, color="#3a6ea5"):
    from PySide6.QtGui import QColor, QImage

    img = QImage(320, 180, QImage.Format_RGB32)
    img.fill(QColor(color))
    assert img.save(str(path))
    return path


def test_custom_background_is_copied_and_survives_original(make_window, tmp_path):
    from silven.settings import builtin_background

    w = make_window()
    src = _picture(tmp_path / "my bg.png")
    w.cfg.set_background(str(src))
    copy = w.cfg.background_path()
    assert copy != src and copy.name == "start-background.png" and copy.is_file()
    src.unlink()  # исходник удалили — фон остался (это копия)
    assert w.cfg.background_path() == copy
    copy.unlink()  # пропала и копия — встроенная картинка вместо пустоты
    assert w.cfg.background_path() == builtin_background()
    w.cfg.set_background("none")
    assert w.cfg.background_path() is None
    w.cfg.set_background("default")
    assert w.cfg.background_path() == builtin_background()


def test_switching_away_from_custom_removes_the_copy(make_window, tmp_path):
    w = make_window()
    w.cfg.set_background(str(_picture(tmp_path / "a.jpg")))
    copy = w.cfg.background_path()
    w.cfg.set_background(str(_picture(tmp_path / "b.png", "#a53a6e")))
    assert not copy.exists(), "старая своя картинка удаляется"
    newer = w.cfg.background_path()
    w.cfg.set_background("default")
    assert not newer.exists()


def test_background_from_settings_dialog(make_window, tmp_path):
    from silven.settings import builtin_background
    from silven.settings_ui import SettingsDialog

    w = make_window()
    assert w.placeholder._bg_path == builtin_background()
    # Cancel — ничего не меняется
    d = SettingsDialog(w.cfg, w)
    d.background._set("none")
    d.reject()
    assert w.cfg.start_background == "default"
    # «None» + Save — фона нет, стартовый экран рисуется без картинки
    d = SettingsDialog(w.cfg, w)
    d.background._set("none")
    d._save()
    w.placeholder.set_background(w.cfg.background_path())
    assert w.placeholder._bg_path is None
    assert not w.placeholder.grab().isNull()
    # своя картинка + Save — копия в папке программы, экран её показывает
    d = SettingsDialog(w.cfg, w)
    d.background._set(str(_picture(tmp_path / "mine.png")))
    assert d.background.thumb.pixmap() is not None and not d.background.thumb.pixmap().isNull()
    d._save()
    w.placeholder.set_background(w.cfg.background_path())
    assert w.placeholder._bg_path.name == "start-background.png"
    w.stack.setCurrentWidget(w.placeholder)
    img = w.placeholder.grab().toImage()
    assert not img.isNull()
    w.cfg.set_background("default")


def test_settings_dialog_applies_background_to_start_screen(make_window, tmp_path, monkeypatch):
    """Через настоящий путь: open_settings → Save → стартовый экран сменил фон."""
    from silven.settings_ui import SettingsDialog

    w = make_window()

    def fake_exec(dlg):
        dlg.background._set("none")
        dlg._save()
        return True

    monkeypatch.setattr(SettingsDialog, "exec", fake_exec)
    w.open_settings()
    assert w.placeholder._bg_path is None
    w.cfg.set_background("default")


# --- терминал ffmpeg ---------------------------------------------------------------
def test_ffmpeg_terminal_command_windows(tmp_path):
    import os
    from pathlib import Path

    from silven import winintegration as wi

    video = str(tmp_path / "A & B 100%.mp4")  # пробелы, & и % — через окружение, не в команде
    cmd, env, cwd = wi.ffmpeg_terminal_command(Path("C:/silven/lib"), tmp_path, video, platform="win32")
    assert cmd[:2] == ["cmd.exe", "/K"]
    assert video not in " ".join(cmd)
    assert env["IN"] == video and env["PATH"].startswith(str(Path("C:/silven/lib")) + os.pathsep)
    assert cwd == str(tmp_path)
    banner = Path(cmd[2]).read_bytes()
    assert b"\r\n" in banner and b"\r\r\n" not in banner
    assert b"%%IN%%" in banner  # в .cmd так печатается сам текст %IN%
    _, env, _ = wi.ffmpeg_terminal_command(Path("C:/silven/lib"), tmp_path, None, platform="win32")
    assert "IN" not in env


def test_ffmpeg_terminal_from_player(make_window, media, monkeypatch):
    from silven import shortcuts
    from silven import winintegration as wi
    from test_player import open_video

    calls = []
    monkeypatch.setattr(wi, "open_ffmpeg_terminal", lambda d, folder, video: calls.append((folder, video)))
    w = make_window()
    w.open_ffmpeg_terminal()  # видео не открыто — консоль без %IN%
    assert calls[-1][1] is None
    open_video(w, media / "1.mp4")
    w.toggle_edit()
    w.edit.terminal_btn.click()
    folder, video = calls[-1]
    assert video.endswith("1.mp4") and folder == media
    assert "Ctrl+t" in shortcuts.load()["ffmpeg_terminal"]
