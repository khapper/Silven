"""Проверки общего таймера, движения и жизненного цикла бегущих строк."""
import time

import pytest
from PySide6.QtCore import QPoint, QSettings
from PySide6.QtGui import QColor, QFont
from PySide6.QtTest import QTest

from silven import marquee as m, theme
from silven.audiotags import AudioTags
from silven.settings import Settings
from tests.conftest import until, wait


@pytest.fixture(autouse=True)
def reset_motion(monkeypatch):
    monkeypatch.setattr(m, "_speed", 24.0)
    monkeypatch.setattr(m, "_marquee_fps", 0)


def test_motion_keeps_speed_across_wrap():
    move = m._motion
    pause = 1.4
    assert move(48, pause, pause, bounce=False) == 0
    assert move(48, pause + .1, pause, bounce=False) == pytest.approx(2.4)
    for step in range(1, 200):
        t = pause + step / 24
        assert move(48, t, pause, bounce=False) % 48 == pytest.approx(step % 48, abs=1e-8)
    # При малом переполнении пауза остаётся на обоих краях.
    assert move(6, 1.7, pause, bounce=True) == pytest.approx(6)
    assert move(6, 3.2, pause, bounce=True) == pytest.approx(2.4)
    assert move(6, 3.4, pause, bounce=True) == 0


def test_auto_fps_and_bounce_threshold(qapp, monkeypatch):
    for speed in (18, 24, 32):
        m.set_marquee_speed(speed)
        assert [m._auto_fps(k) for k in (0, 50, 59.94, 60, 120, 144)] == [60, 50, 60, 60, 60, 60]
    m.set_marquee_speed(24)
    font = QFont(theme.UI_FAMILY, 10)
    text = "Current artist"
    width = m.measure_text_width(text, font)
    monkeypatch.setattr(m, "_frame_now", 2.4)
    def frame(overflow):
        return m.marquee_position(text, font, width - overflow, 18, 1., 0, 1.4)
    assert frame(0) is None
    assert frame(8) == 8
    assert frame(10) == 10
    assert frame(11) > 11


def test_fractional_frame_deadlines(qapp, monkeypatch):
    # За секунду 60 кадров должны занять 1000 мс, а не 60 × 16 = 960 мс.
    clock = m._MarqueeClock()
    surface = m.MarqueeLabel("timer")
    handle = m.MarqueeTickHandle(clock, lambda: None, surface=surface)
    m.set_marquee_fps(60)
    now = [100.0]
    with monkeypatch.context() as timer:
        timer.setattr(m.time, "monotonic", lambda: now[0])
        timer.setattr(clock._timer, "start", lambda ms: now.__setitem__(0, now[0] + ms / 1000))
        clock.add(handle)
        for _ in range(59):
            clock._schedule()
        assert now[0] == pytest.approx(101.0, abs=.0001)
        now[0] += 3
        clock._schedule()
        assert 104.0 < now[0] <= 104.017
        clock.remove(handle)
    clock.deleteLater()
    surface.deleteLater()


def test_cache_limits_and_extreme_tags(qapp, monkeypatch):
    from collections import OrderedDict
    monkeypatch.setattr(m, "_strip_cache", OrderedDict())
    monkeypatch.setattr(m, "_buffers", OrderedDict())
    monkeypatch.setattr(m, "_STRIP_BUDGET", 180_000)
    font = QFont(theme.UI_FAMILY, 10)
    for n in range(10):
        text = f"Song {n} " * 7
        m._cached_marquee_strip(text, font, QColor("white"), 1., 20)
    assert 0 < len(m._strip_cache) < 10
    assert sum(map(m._bytes, m._strip_cache.values())) <= m._STRIP_BUDGET
    assert m._slice_buffer(150, 20, 1.) is m._slice_buffer(150, 20, 1.)
    for width in range(3000, 3020):
        m._slice_buffer(width, 90, 2.)
    assert sum(map(m._bytes, m._buffers.values())) <= m._BUFFER_BUDGET
    label = m.MarqueeLabel("W" * 100_000)
    try:
        label.resize(120, 20)
        label.show()
        assert not label._timer.isActive()
        assert not label.grab().isNull()
        assert label.text() == "W" * 100_000
    finally:
        label.close()
        label.deleteLater()


def test_queue_resumes_and_reuses_frames(qapp, tmp_path, monkeypatch):
    from silven.audio.window import AudioWindow
    monkeypatch.setattr(Settings, "animations", True, raising=False)
    monkeypatch.setattr(Settings, "audio_saved_playlists", True, raising=False)
    monkeypatch.setattr(Settings, "audio_queue_marquee", True, raising=False)
    w = AudioWindow()
    try:
        w.show()
        w.set_queue_open(True)
        w.resize(635, 520)
        pane = w.queue_panel
        delegate = pane._delegate
        p, q = tmp_path / "one.mp3", tmp_path / "two.mp3"
        song = AudioTags(title="The same long name on two different files " * 4)
        pane.set_data([p], 0, {p: song})
        QTest.mouseMove(w.player_pane, QPoint(10, 10))
        assert until(delegate._timer.isActive)
        pane.show_playlists()
        assert until(lambda: not delegate._timer.isActive())
        pane.show_queue()
        assert until(delegate._timer.isActive)
        assert delegate._hovered_row == -1
        delegate._cur_t0 = time.monotonic() - 3
        start = delegate._cur_t0
        delegate.set_hovered_row(0)
        assert delegate._cur_t0 == start
        updates = []
        with monkeypatch.context() as tick:
            tick.setattr(pane.list.viewport(), "update", updates.append)
            tick.setattr(m, "_frame_now", start + 3)
            delegate._on_tick()
            delegate._on_tick()
            assert len(updates) == 1
            tick.setattr(m, "_frame_now", start + 3.2)
            delegate._on_tick()
            assert len(updates) == 2
        pane.set_data([q], 0, {q: song})
        assert delegate._cur_t0 > start + 2
        assert delegate._row_frame(0) == (0, None)
    finally:
        w.close()
        w.deleteLater()
        wait(30)


def test_live_bitrate_stops_when_hidden(qapp, tmp_path, monkeypatch):
    from silven.audio.window import AudioWindow
    monkeypatch.setattr(Settings, "audio_live_bitrate", True, raising=False)
    w = AudioWindow()
    try:
        w.show()
        w.current_path = tmp_path / "one.wav"
        w.track_meta.set_track_caption("Shared title")
        w.title_lbl._t0 = 0
        w.current_path = tmp_path / "two.wav"
        w.track_meta.set_track_caption("Shared title")
        assert w.title_lbl._t0 > 0
        timer = w.track_meta.live_bitrate_timer
        w.playback.set_paused_ui(False)
        assert timer.isActive()
        w.enter_mini_mode()
        assert not timer.isActive()
        w.exit_mini_mode()
        assert until(timer.isActive)
        w.showMinimized()
        assert until(lambda: not timer.isActive())
        w.showNormal()
        assert until(timer.isActive)
        w.playback.set_paused_ui(True)
        assert not timer.isActive()
    finally:
        w.close()
        w.deleteLater()
        wait(30)


def test_marquee_controls_follow_animation_settings(qapp):
    from silven.settings_ui import SettingsDialog
    QSettings().clear()
    d = SettingsDialog(Settings(), mode="audio")
    try:
        assert d.audio_marquee_fps.currentData() == 0
        assert d.audio_marquee_speed.currentData() == 24
        d.audio_marquee_speed.setCurrentIndex(d.audio_marquee_speed.findData(32))
        d.audio_marquee_fps.setCurrentIndex(d.audio_marquee_fps.findData(60))
        d.animations.setChecked(False)
        assert not d.audio_marquee.isEnabled() and not d.audio_queue_marquee.isEnabled()
        assert not d.audio_marquee_speed.isEnabled() and not d.audio_marquee_fps.isEnabled()
        assert d.audio_live_bitrate.isEnabled()
        d.animations.setChecked(True)
        d.audio_marquee.setChecked(False)
        d.audio_queue_marquee.setChecked(False)
        assert not d.audio_marquee_speed.isEnabled()
        d.audio_queue_marquee.setChecked(True)
        assert d.audio_marquee_fps.isEnabled() and d.audio_marquee_speed.isEnabled()
        d.audio_marquee.setChecked(True)
        d._save()
        stored = Settings()
        assert (stored.audio_marquee_speed, stored.audio_marquee_fps) == (32, 60)
    finally:
        d.deleteLater()
        wait(50)
        QSettings().clear()


def test_marquee_loop_raster_is_identical_at_fractional_scaling(qapp):
    text = "Playing With My Heart  +  Бегущая строка"
    font = QFont(theme.UI_FAMILY, 10)
    for dpr in (1, 1.25, 1.5, 2):
        width = m._cycle_px(text, font, dpr)
        strip = m._cached_marquee_strip(text, font, QColor("white"), dpr, 22).toImage()
        assert strip.copy(0, 0, 180, strip.height()) == strip.copy(width, 0, 180, strip.height())
