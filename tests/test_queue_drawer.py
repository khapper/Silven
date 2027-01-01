"""Встроенная очередь и мгновенное переключение страниц с плавным индикатором вкладок."""
import pytest
from PySide6.QtCore import QAbstractAnimation, QSettings, Qt
from PySide6.QtTest import QTest

from silven.audio.window import AudioWindow
from silven.settings import Settings
from tests.conftest import until


@pytest.fixture
def drawer(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(Settings, "animations", True, raising=False)
    ini = QSettings(str(tmp_path / "drawer.ini"), QSettings.IniFormat)
    ini.setValue("audio_queue_open", False)
    ini.setValue("audio_queue_width", 270)
    w = AudioWindow(settings=ini)
    try:
        w.setGeometry(25, 25, 400, 560)
        w.show()
        qapp.processEvents()
        w.set_queue_open(True)
        qapp.processEvents()
        yield w
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_close_before_splitter_save(drawer, qapp):
    w = drawer
    w.splitter.setSizes([350, 320])
    w.chrome.on_splitter_moved(350, 1)
    w.set_queue_open(False)
    assert w.queue_width() == 320
    assert not w.queue_panel.isVisible()
    assert w.width() == 350
    w.set_queue_open(True)
    qapp.processEvents()
    assert w.queue_panel.width() == 320
    assert w.player_pane.width() == 350
    assert w.queue_panel.graphicsEffect() is None


@pytest.mark.parametrize("library", [True, False])
def test_sidebar_pages_switch_instantly_with_sliding_indicator(drawer, monkeypatch, library):
    w = drawer
    monkeypatch.setattr(Settings, "audio_saved_playlists", library, raising=False)
    w._apply_audio_settings()
    panel = w.queue_panel
    tabs = panel._tabs
    pages = panel._sidebar_pages
    pane = w.saved_playlists.pane
    assert tabs._buttons[1].text() == ("Playlists" if library else "Favorites")
    assert not pane.isVisible()
    panel.search.setFocus()

    QTest.mouseClick(tabs._buttons[1], Qt.LeftButton)
    slide = tabs._slide
    assert panel.is_playlists_tab()
    assert not panel.search.hasFocus()
    assert panel.visible_track_list() is (None if library else pane._tracks)
    assert pane.isVisible() and pages.queue.isHidden()
    assert pane.x() == 0 and pane.width() == pages.width()
    assert pane.graphicsEffect() is None and pages.queue.graphicsEffect() is None

    # Индикатор продолжает плавно скользить, пока страницы уже переключены.
    slide.setCurrentTime(80)
    assert 0 < slide.currentValue() < 1
    assert pane.isVisible() and pages.queue.isHidden()

    w.splitter.setSizes([355, 315])
    assert pane.x() == 0 and pane.width() == pages.width()

    QTest.mouseClick(tabs._buttons[0], Qt.LeftButton)
    assert not panel.is_playlists_tab()
    assert panel.visible_track_list() is panel.list
    assert pages.queue.isVisible() and pane.isHidden()
    assert pages.queue.x() == 0 and pages.queue.width() == pages.width()
    assert until(lambda: slide.state() == QAbstractAnimation.Stopped, timeout_ms=1000)


def test_sidebar_tab_reclick_single_refresh(drawer, monkeypatch):
    """Повторный клик по активной вкладке не перезапускает индикатор и refresh_overview вызывается 1 раз."""
    w = drawer
    panel = w.queue_panel
    tabs = panel._tabs
    pane = w.saved_playlists.pane
    slide = tabs._slide

    refreshes = []
    orig_refresh = pane.refresh_overview
    monkeypatch.setattr(pane, "refresh_overview", lambda: (refreshes.append(slide.currentTime()), orig_refresh()))

    QTest.mouseClick(tabs._buttons[1], Qt.LeftButton)
    assert until(lambda: slide.state() == QAbstractAnimation.Stopped, timeout_ms=1000)
    assert refreshes == [0]

    QTest.mouseClick(tabs._buttons[1], Qt.LeftButton)
    assert slide.state() == QAbstractAnimation.Stopped and slide.currentValue() == 1.0
    assert pane.x() == 0 and len(refreshes) == 1

    QTest.mouseClick(tabs._buttons[0], Qt.LeftButton)
    assert until(lambda: slide.state() == QAbstractAnimation.Stopped, timeout_ms=1000)
    QTest.mouseClick(tabs._buttons[0], Qt.LeftButton)
    assert slide.state() == QAbstractAnimation.Stopped and slide.currentValue() == 0.0
    assert panel._sidebar_pages.queue.x() == 0


def test_sidebar_indicator_snaps_on_mini_and_disabled_animations(drawer, monkeypatch):
    w = drawer
    panel = w.queue_panel
    slide = panel._tabs._slide
    panel.show_playlists()
    slide.setCurrentTime(80)
    assert 0 < slide.currentValue() < 1
    w.enter_mini_mode()
    w.exit_mini_mode()
    assert slide.currentValue() == 1
    assert w.saved_playlists.pane.x() == 0 and not panel.list.isVisible()

    panel.show_queue()
    slide.setCurrentTime(90)
    monkeypatch.setattr(Settings, "animations", False, raising=False)
    w._apply_audio_settings()
    assert slide.currentValue() == 0
    assert panel.list.isVisible() and not w.saved_playlists.pane.isVisible()
    panel.show_playlists()
    assert slide.currentValue() == 1 and not panel.list.isVisible()
    w.set_queue_open(False)
    assert not panel.isVisible()


def test_volume_overlay_detaches_opacity_effects_at_rest(drawer):
    w = drawer
    vo = w.volume_ui
    tl = vo._timeline
    assert tl is not None
    assert tl.graphicsEffect() is None
    assert vo.wrap.graphicsEffect() is None
    vo.fade_feedback(True, immediate=True)
    assert vo.wrap.isVisible() and vo.wrap.graphicsEffect() is None
    vo.fade_feedback(False, immediate=True)
    assert vo.wrap.isHidden() and vo.wrap.graphicsEffect() is None
    assert tl.graphicsEffect() is None
