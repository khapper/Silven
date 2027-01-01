"""Автопроверка геометрических и визуальных инвариантов UI-окон Silven.

Ловит регрессии вёрстки без ручного осмотра:
- сплющенные плитки и кнопки;
- наезд элементов друг на друга при сжатии окна;
- скроллбар настроек, прижатый к границе ресайза безрамочного окна;
- плавающий HUD, не скрывшийся при появлении модального окна.
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QRect, QSettings
from PySide6.QtWidgets import QDialog

from silven.hub import HubWindow
from silven.photo import _PhotoHome
from silven.settings import Settings
from silven.settings_ui import SettingsDialog
from silven.widgets.home import Placeholder


def _rect_in(widget, ancestor) -> QRect:
    tl = widget.mapTo(ancestor, QPoint(0, 0))
    return QRect(tl, widget.size())


@pytest.mark.parametrize("size", [(520, 380), (640, 440), (860, 560), (1280, 720)])
def test_hub_window_tiles_and_dock_invariants(qapp, tmp_path, size):
    """Плитки хаба не сплющены, а строка RECENT/OPEN FILE не наезжает на док."""
    QSettings().clear()
    cfg = Settings()
    samples = []
    for name in ("a.mp4", "b.mp3", "c.png", "d.mkv"):
        p = tmp_path / name
        p.write_bytes(b"0")
        samples.append(str(p))
    cfg.add_recent(samples[0])
    cfg.set("audio_last_file", samples[1])
    cfg.add_recent_photo(samples[2])

    win = HubWindow(cfg)
    try:
        win.resize(*size)
        win.show()
        qapp.processEvents()

        # Плитки режимов должны сохранять полную высоту и ширину (не сплющены QSS)
        for tile in (win.video_tile, win.audio_tile, win.photo_tile):
            assert tile.isVisible()
            assert tile.width() >= 120, f"{tile.mode} tile too narrow: {tile.width()}"
            assert tile.height() >= 80, f"{tile.mode} tile squished: {tile.height()}"
        assert win.dock.height() >= 100

        # Строка RECENT / OPEN FILE всегда строго ниже дока и не пересекается с ним
        r_dock = _rect_in(win.dock, win)
        r_hdr = _rect_in(win.recent_header_row, win)
        assert not r_dock.intersects(r_hdr), f"recent_header_row overlaps dock at {size}: {r_dock} vs {r_hdr}"
        assert r_hdr.top() >= r_dock.bottom(), f"recent_header_row above dock bottom at {size}"

        # Док не вылезает за пределы окна по горизонтали
        assert r_dock.left() >= 0 and r_dock.right() <= win.width()
    finally:
        win.close()
        win.deleteLater()
        qapp.processEvents()


def test_hub_window_live_glass_toggle_recreates_with_geometry(qapp):
    """Смена стекла или рамки в настройках HubWindow запрашивает пересоздание и сохраняет геометрию."""
    QSettings().clear()
    cfg = Settings()
    cfg.set_glass("video", False)
    cfg.set("window_frame_mode", "native_1px")

    win = HubWindow(cfg)
    recreated = []
    try:
        win.setGeometry(120, 90, 760, 500)
        assert not win.needs_chrome_recreate()
        win.set_recreate_handler(lambda: recreated.append(True))
        win.recreate_requested.connect(lambda: recreated.append("signal"))

        cfg.set_glass("video", True)
        assert win.needs_chrome_recreate()
        win._apply_settings_change()
        assert recreated == ["signal", True]

        new_win = HubWindow(cfg)
        try:
            new_win.restore_window_state_from(win)
            assert new_win.geometry() == win.geometry()
            assert not new_win.needs_chrome_recreate()
        finally:
            new_win._recreating = True
            new_win.close()
            new_win.deleteLater()
    finally:
        win._recreating = True
        win.close()
        win.deleteLater()
        qapp.processEvents()


def test_resident_hub_destroy_and_recreate_clears_ref(qapp):
    """Закрытие HubWindow (WA_DeleteOnClose) и пересоздание в ResidentHost не оставляют мёртвый C++-объект."""
    from silven.resident import ResidentHost

    host = ResidentHost(qapp, lambda: None)
    host._enabled = True
    try:
        host.open_hub([])
        first = host._hub_win
        assert first is not None
        host._recreate_hub()
        second = host._hub_win
        assert second is not None and second is not first
        qapp.processEvents()
        qapp.processEvents()
        # Уничтожение старого окна не должно сбросить ссылку на новое
        assert host._hub_win is second

        # Закрытие актуального хаба обязано очистить self._hub_win
        second.close()
        qapp.processEvents()
        qapp.processEvents()
        assert host._hub_win is None

        # Повторное открытие и exit_app() не должны падать с libshiboken RuntimeError
        host.open_hub([])
        assert host._hub_win is not None
        host.exit_app()
        qapp.processEvents()
        qapp.processEvents()
        assert host._hub_win is None
    finally:
        host._shutdown_timer.stop()
        host._server_retry.stop()
        host._memory_trim_timer.stop()
        qapp.setProperty("_silven_resident", False)
        if getattr(qapp, "_silven_resident_host", None) is host:
            qapp._silven_resident_host = None
        if host.tray is not None:
            host.tray.hide()


@pytest.mark.parametrize("size", [(560, 340), (700, 460), (900, 620)])
def test_video_placeholder_recent_rows_never_squished(qapp, tmp_path, size):
    """В видео-заставке строки RECENT прячутся раньше, чем сжимаются или наезжают на кнопки."""
    w = Placeholder()
    try:
        paths = [str(tmp_path / f"clip_{i}.mp4") for i in range(5)]
        w.resize(*size)
        w.show()
        w.set_recent(paths)
        qapp.processEvents()

        if w.recent_list.isVisible():
            visible_rows = [r for r in w._rows if r.isVisible()]
            assert visible_rows
            for row in visible_rows:
                assert row.height() >= 38, f"RecentRow squished to {row.height()}px at {size}"
            r_btn = _rect_in(w.open_btn, w)
            r_list = _rect_in(w.recent_list, w)
            assert not r_btn.intersects(r_list), f"recent_list overlaps open_btn at {size}"
            if w.keys_hint.isVisible():
                r_keys = _rect_in(w.keys_hint, w)
                assert not r_list.intersects(r_keys), f"recent_list overlaps keys_hint at {size}"
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("size", [(520, 360), (860, 560)])
def test_photo_home_instantiates_and_lays_out_cleanly(qapp, tmp_path, size):
    """Пустой экран --photo создаётся без ошибок и не сжимает строки RECENT."""
    w = _PhotoHome()
    try:
        w.resize(*size)
        w.show()
        w.set_recent([str(tmp_path / f"img_{i}.png") for i in range(4)])
        qapp.processEvents()

        assert w.logo.isVisible()
        if w.recent_box.isVisible():
            for row in w._rows:
                if row.isVisible():
                    assert row.height() >= 26, f"Photo recent row squished: {row.height()}px"
            assert not _rect_in(w.logo, w).intersects(_rect_in(w.recent_box, w))
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


@pytest.mark.parametrize("mode", ["general", "video", "audio", "photo"])
def test_settings_dialog_scrollbar_inset_from_resize_edge(qapp, mode):
    """Скроллбар в настройках отстоит от правого края безрамочного окна не меньше чем на 6 px."""
    QSettings().clear()
    dlg = SettingsDialog(Settings(), mode=mode)
    try:
        dlg.resize(700, 620)
        dlg.show()
        qapp.processEvents()

        assert dlg.pages.contentsMargins().right() >= 6
        sb = dlg.general_scroll.verticalScrollBar()
        if sb.isVisible():
            r_sb = _rect_in(sb, dlg)
            right_gap = dlg.width() - r_sb.right() - 1
            assert right_gap >= 6, f"Settings scrollbar too close to resize edge ({right_gap}px) in mode={mode}"
    finally:
        dlg.close()
        dlg.deleteLater()
        qapp.processEvents()


def test_window_hud_hides_cleanly_when_modal_opens(qapp, monkeypatch):
    """Плавающий HUD скрывается без AttributeError, когда поверх открыт модальный диалог."""
    from silven.window.main import MainWindow

    QSettings().clear()
    w = MainWindow()
    modal = QDialog(w)
    try:
        w.resize(900, 560)
        w.show()
        qapp.processEvents()
        w.idle = False
        w.cfg.set("video_autohide_bar", True)
        w.fullscreen.sync_autohide_mode()
        w.fullscreen._show_window_hud()
        qapp.processEvents()
        assert w.fullscreen._hud_shown() is True

        monkeypatch.setattr("PySide6.QtWidgets.QApplication.activeModalWidget", staticmethod(lambda: modal))
        w.fullscreen._poll_window_cursor()
        assert w.fullscreen._hud_shown() is False
    finally:
        modal.deleteLater()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_photo_home_fills_glass_tint_like_other_hubs(qapp):
    """Пустой экран --photo заливает фон тем же тоном стекла (1.0×), что и HubWindow."""
    from types import SimpleNamespace
    from PySide6.QtWidgets import QVBoxLayout, QWidget
    from silven import theme

    host = QWidget()
    host.backdrop = True
    host._system_frame = False
    host.cfg = SimpleNamespace(photo_glass=True, photo_tint_alpha=theme.TINT_ALPHA)
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    home = _PhotoHome(host, animations=lambda: False)
    lay.addWidget(home)
    try:
        host.resize(520, 380)
        host.show()
        qapp.processEvents()
        img = home.grab().toImage()
        # В верхнем углу круги не рисуются — проверяем чистую альфу заливки фона.
        expected = round(theme.tint_color(1.0, tint_alpha=theme.TINT_ALPHA).alpha())
        actual = img.pixelColor(4, 4).alpha()
        assert abs(actual - expected) <= 2, f"Expected tint alpha ~{expected}, got {actual}"
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_hubs_support_body_drag_on_empty_space(qapp, tmp_path, monkeypatch):
    """Все хабы (HubWindow, видео-заставка Placeholder, _PhotoHome) таскаются за пустое место."""
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    dragged: list[object] = []
    monkeypatch.setattr(
        "silven.titlebar.drag.start_system_drag",
        lambda win, *, source=None: dragged.append(win),
    )

    def _drag(widget, local_pos: QPoint, dx: int = 30):
        g0 = widget.mapToGlobal(local_pos)
        press = QMouseEvent(
            QEvent.MouseButtonPress, QPointF(local_pos), QPointF(g0),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        )
        move = QMouseEvent(
            QEvent.MouseMove, QPointF(local_pos.x() + dx, local_pos.y()),
            QPointF(g0.x() + dx, g0.y()),
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
        )
        release = QMouseEvent(
            QEvent.MouseButtonRelease, QPointF(local_pos.x() + dx, local_pos.y()),
            QPointF(g0.x() + dx, g0.y()),
            Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
        )
        QApplication.sendEvent(widget, press)
        QApplication.sendEvent(widget, move)
        QApplication.sendEvent(widget, release)

    hub = HubWindow(Settings())
    vid = Placeholder(animations=lambda: False)
    pho = _PhotoHome(animations=lambda: False)
    try:
        vid.set_recent([str(tmp_path / "a.mp4")])
        for w in (hub, vid, pho):
            w.resize(700, 500)
            w.show()
        qapp.processEvents()

        # Пустое пространство внутри каждого хаба должно запускать системное перетаскивание.
        _drag(hub, QPoint(30, 80))
        _drag(vid, QPoint(30, 80))
        _drag(pho, QPoint(30, 80))
        assert dragged == [hub, vid, pho]

        # Кнопка Open Video и строка RecentRow на видео-заставке не должны начинать перетаскивание.
        dragged.clear()
        btn_center = vid.open_btn.mapTo(vid, vid.open_btn.rect().center())
        _drag(vid, btn_center)
        if vid._rows and vid._rows[0].isVisible():
            row_center = vid._rows[0].mapTo(vid, vid._rows[0].rect().center())
            _drag(vid, row_center)
        assert dragged == []
    finally:
        for w in (hub, vid, pho):
            w.close()
            w.deleteLater()
        qapp.processEvents()
