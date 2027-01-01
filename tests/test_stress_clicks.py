"""Короткие стресс-тесты быстрых кликов по всем кнопкам GUI без падений и зависаний."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from conftest import until, wait

pytestmark = pytest.mark.slow
from PySide6.QtWidgets import (
    QAbstractButton,
    QDialog,
    QFileDialog,
    QInputDialog,
    QMenu,
    QMessageBox,
)
from test_player import open_video

from silven import winintegration as wi
from silven.audio import AudioApp
from silven.photo import PhotoApp
from silven.widgets import RoundMenu


def _stub_ui_dialogs(monkeypatch, tmp_path: Path) -> None:
    """Отключить модальные окна, системные вызовы и меню, чтобы клики не блокировали тест."""
    monkeypatch.setattr(QDialog, "exec", lambda *a, **k: 0)
    monkeypatch.setattr(QMessageBox, "exec", lambda *a, **k: QMessageBox.Ok)
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: QMessageBox.Ok))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.No))
    monkeypatch.setattr(RoundMenu, "exec", lambda *a, **k: None)
    monkeypatch.setattr(QMenu, "exec", lambda *a, **k: None)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(lambda *a, **k: ([], "")))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: ("", "")))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(tmp_path)))
    monkeypatch.setattr(QInputDialog, "getDouble", staticmethod(lambda *a, **k: (1.0, False)))
    monkeypatch.setattr(QInputDialog, "getInt", staticmethod(lambda *a, **k: (1, False)))
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("", False)))
    monkeypatch.setattr(wi, "open_ffmpeg_terminal", lambda *a, **k: None)
    monkeypatch.setattr(wi, "reveal_in_explorer", lambda *a, **k: None)
    monkeypatch.setattr(wi, "move_to_trash", lambda *a, **k: None)


def _click_all_buttons(root, *, skip: set[int] | None = None, rounds: int = 2) -> int:
    """Прокликать все доступные QAbstractButton в корневом виджете заданное число кругов."""
    skip = skip or set()
    clicked = 0
    for _ in range(rounds):
        for btn in root.findChildren(QAbstractButton):
            if id(btn) in skip or not btn.isEnabled():
                continue
            btn.click()
            clicked += 1
    return clicked


def test_stress_clicks_mainwindow_idle_and_video(make_window, media, tmp_path, monkeypatch):
    """Быстрая серия кликов по всем кнопкам стартового экрана, панели управления, монтажа и шапки."""
    _stub_ui_dialogs(monkeypatch, tmp_path)
    w = make_window()
    w.cfg.set("animations", False)
    monkeypatch.setattr(w.exporter, "start", lambda *a, **k: w.exporter.finished.emit(False, "Export stopped"))
    monkeypatch.setattr(w.exporter, "start_copy", lambda *a, **k: w.exporter.finished.emit(False, "Export stopped"))
    monkeypatch.setattr(w.player, "screenshot", lambda *a, **k: None)

    skip_chrome = {
        id(w._titlebar.compact_bar.close_btn),
        id(w._titlebar.compact_bar.min_btn),
        id(w._titlebar.compact_bar.max_btn),
    }

    # 1. Стартовый экран (idle=True): кнопки Placeholder + ControlBar
    idle_clicks = 0
    idle_clicks += _click_all_buttons(w.placeholder, rounds=2)
    idle_clicks += _click_all_buttons(w.bar, rounds=2)
    idle_clicks += _click_all_buttons(w._titlebar.compact_bar, skip=skip_chrome, rounds=2)
    if w.isFullScreen():
        w.exit_fullscreen()
    assert idle_clicks >= 10
    assert w.idle is True

    # 2. Открытое видео + панель монтажа: кликаем все кнопки ControlBar, EditBar и шапки
    open_video(w, media / "1.mp4")
    assert until(lambda: w.oriented_size()[0] > 0)
    w.toggle_edit()
    assert until(lambda: w.edit.isVisible())

    skip_video = skip_chrome | {
        id(w.bar.close_btn),
        id(w.bar.fullscreen),
    }
    video_clicks = 0
    video_clicks += _click_all_buttons(w.bar, skip=skip_video, rounds=2)
    video_clicks += _click_all_buttons(w.edit, rounds=2)
    video_clicks += _click_all_buttons(w._titlebar.compact_bar, skip=skip_chrome, rounds=2)

    # Полноэкранный туда-обратно (два быстрых клика)
    w.bar.fullscreen.click()
    w.bar.fullscreen.click()
    if w.isFullScreen():
        w.exit_fullscreen()
    if w.crop_ctrl.cropping:
        w.cancel_crop()
    jw = w.joining._join_win
    if jw is not None:
        jw.close()
    wait(30)

    assert video_clicks >= 30
    assert not w.isFullScreen()
    assert not w.crop_ctrl.cropping

    # Reset All снимает несохранённые правки, после чего кнопка закрытия видео возвращает в idle
    w.edit.revert_btn.click()
    w.bar.close_btn.click()
    assert until(lambda: w.idle)


def test_stress_clicks_join_window(make_window, media, tmp_path, monkeypatch):
    """Быстрая серия кликов по всем кнопкам окна склейки."""
    _stub_ui_dialogs(monkeypatch, tmp_path)
    w = make_window()
    w.cfg.set("animations", False)
    monkeypatch.setattr(w.exporter, "start_prepared", lambda *_: w.exporter.finished.emit(False, "Export stopped"))

    jw = w.join_window()
    jw.show()
    jw.add_paths([str(media / "photos" / "1.jpg"), str(media / "photos" / "2.png")])
    assert until(lambda: not jw.importing)
    wait(30)
    assert len(jw.pieces) == 2

    skip = {id(jw.clear_btn)}
    clicks = _click_all_buttons(jw, skip=skip, rounds=2)
    jw.clear_btn.click()
    jw.clear_btn.click()
    wait(30)
    assert clicks >= 6
    assert jw.pieces == []
    jw.close()


def test_stress_clicks_audio_and_mini_windows(qapp, quits, ffmpeg, tmp_path, monkeypatch):
    """Быстрая серия кликов по кнопкам AudioWindow, очереди и компактного мини-плеера."""
    _stub_ui_dialogs(monkeypatch, tmp_path)

    flags = 0x08000000 if sys.platform == "win32" else 0
    tracks = []
    for name in ("01.m4a", "02.m4a"):
        dst = tmp_path / name
        subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=3.0", "-c:a", "aac", str(dst)],
            check=True,
            creationflags=flags,
        )
        tracks.append(dst)

    app_ctrl = AudioApp()
    try:
        app_ctrl.open([str(t) for t in tracks])
        w = app_ctrl.window
        assert w is not None
        assert until(lambda: w.duration > 0)

        mini_btn = w.mini_btn if hasattr(w, "mini_btn") else w._titlebar.compact_bar.mini_btn
        skip = {
            id(w._titlebar.compact_bar.close_btn),
            id(w._titlebar.compact_bar.min_btn),
            id(w._titlebar.compact_bar.max_btn),
            id(w._titlebar.compact_bar.mini_btn),
            id(w._titlebar.compact_bar.settings_btn),
            id(mini_btn),
            id(w.mini_pane.min_btn),
            id(w.mini_pane.close_btn),
            id(w.mini_pane.restore_btn),
        }
        main_clicks = _click_all_buttons(w.player_pane, skip=skip, rounds=3)
        if not w.is_queue_open():
            w.set_queue_open(True)
        main_clicks += _click_all_buttons(w.queue_panel, rounds=2)
        main_clicks += _click_all_buttons(w._titlebar.compact_bar, skip=skip, rounds=2)
        assert main_clicks >= 18

        # Мини-плеер (отдельная кнопка на верхней панели)
        mini_btn.click()
        wait(40)
        assert w.is_mini_mode()

        mini_skip = {id(w.mini_pane.min_btn), id(w.mini_pane.close_btn), id(w.mini_pane.restore_btn)}
        mini_clicks = _click_all_buttons(w.mini_pane, skip=mini_skip, rounds=2)
        assert mini_clicks >= 8
        w.mini_pane.restore_btn.click()
        assert until(lambda: not w.is_mini_mode())
    finally:
        if app_ctrl.window is not None:
            app_ctrl.window.close()
        wait(80)


def test_stress_clicks_photo_window(qapp, quits, media, tmp_path, monkeypatch):
    """Быстрая серия кликов по всем кнопкам панели просмотра фото и шапки."""
    _stub_ui_dialogs(monkeypatch, tmp_path)
    pa = PhotoApp()
    try:
        pa.open([str(media / "photos" / "2.png")])
        assert pa.windows
        pw = pa.windows[0]
        wait(40)

        skip = {
            id(pw._titlebar.compact_bar.close_btn),
            id(pw._titlebar.compact_bar.min_btn),
            id(pw._titlebar.compact_bar.max_btn),
        }
        clicks = _click_all_buttons(pw.bar, rounds=2)
        if pw.bar.prev.isEnabled():
            pw.bar.prev.click()
            clicks += 1
        clicks += _click_all_buttons(pw._titlebar.compact_bar, skip=skip, rounds=2)
        pw.view.cancel_crop()
        wait(30)
        assert clicks >= 14
    finally:
        for win in list(pa.windows):
            win.close()
        wait(60)
