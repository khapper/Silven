from types import SimpleNamespace
from unittest.mock import Mock

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest

from silven import theme
from silven.widgets.controlbar import ControlBar
from silven.window.main import MainWindow
from silven.window.playback import PlaybackController


def test_seek_preview_real_frame_and_zoom(make_window, media):
    from conftest import until
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    bar = w.bar
    pos = w.now()
    # Пока не наводили мышь — второй libmpv вообще не создан.
    assert w.editing.preview_player is None
    bar.set_view((3.0, 5.0))
    rail = bar.seek._rail()
    QTest.mouseMove(bar.seek, QPoint(round(rail.center().x()), bar.seek.height() // 2))
    assert until(bar.preview.isVisible, 3000)
    assert abs(bar.preview._seconds - 4.0) < .01
    assert bar.preview.size().toTuple() == (192, 108)
    engine = w.editing.preview_player
    assert engine is not None and engine.started
    # После паузы в режиме зума (>150 мс) дотягивается точный кадр ровно к 4.0 с.
    assert until(lambda: engine.position() is not None and abs(engine.position() - 4.0) < 0.15, 2500)
    assert bar.preview.geometry().bottom() < bar.seek.mapToGlobal(QPoint()).y()
    assert w.editing.existing_panel is None
    assert abs(w.now() - pos) < .01
    bar.set_view(None)
    assert not bar.preview.isVisible()
    bar.seek.hovered.emit(rail.right(), w.duration)
    assert until(bar.preview.isVisible, 3000)
    bar.seek.hovered.emit(-1, 0)
    assert not bar.preview.isVisible() and not bar.hover_time.isVisible()
    # При cancel_thumbnails файл синхронно освобождается (idle-active=True).
    w.cancel_thumbnails()
    assert engine.is_idle()


def test_seek_preview_throttling_zoom_exact_idle_unload_and_drag(qapp):
    from conftest import until, wait
    from PySide6.QtCore import QObject, Signal

    class FakeEngine(QObject):
        frame_ready = Signal(str, float)
        video_size_ready = Signal(str, int, int)

        def __init__(self):
            super().__init__()
            self.seeks: list[tuple[str, float, bool]] = []
            self.idle_scheduled = 0
            self.idle_canceled = 0
            self.unloaded = 0

        def seek_preview(self, path: str, seconds: float, *, exact: bool = False):
            self.seeks.append((path, seconds, exact))

        def schedule_idle_unload(self, delay_ms: int | None = None):
            self.idle_scheduled += 1

        def cancel_idle_unload(self):
            self.idle_canceled += 1

        def unload(self, *, wait_idle: bool = False):
            self.unloaded += 1

    engine = FakeEngine()
    bar = ControlBar()
    bar.resize(800, 90)
    bar.show()
    bar.set_duration(60)
    bar.preview.requested.connect(
        lambda t, exact: bar.preview.load(engine, "a.mp4", t, duration=60, exact=exact, dims=(90, 160))
    )
    try:
        # Троттлинг склеивает частые движения на одном тике до одного keyframe-запроса.
        bar.seek.hovered.emit(10, 1.0)
        bar.seek.hovered.emit(20, 2.0)
        assert until(lambda: len(engine.seeks) == 1, 1000)
        assert engine.seeks[0] == ("a.mp4", 2.0, False)
        assert bar.preview.height() == 132

        # После ухода мыши поздний кадр игнорируется и планируется авто-выгрузка файла.
        bar.seek.hovered.emit(-1, 0)
        assert engine.idle_scheduled >= 1
        engine.frame_ready.emit("a.mp4", 2.0)
        assert not bar.preview.isVisible()

        # При наведении и готовности кадра превью показывается и двигается без скрытия.
        bar.seek.hovered.emit(40, 10.0)
        assert until(lambda: len(engine.seeks) == 2, 1000)
        assert engine.seeks[-1] == ("a.mp4", 10.0, False)
        engine.frame_ready.emit("a.mp4", 10.0)
        assert bar.preview.isVisible()
        assert bar.preview._shown_ts == 10.0

        # В обычном режиме без зума точный seek не запускается при паузе мыши.
        wait(220)
        assert len(engine.seeks) == 2

        # В режиме зума сначала идёт быстрый keyframe, а через 150 мс паузы — exact=True.
        bar.set_view((10.0, 20.0))
        bar.seek.hovered.emit(200, 15.0)
        assert until(lambda: any(s == ("a.mp4", 15.0, False) for s in engine.seeks), 1000)
        assert until(lambda: any(s == ("a.mp4", 15.0, True) for s in engine.seeks), 1000)

        # Во время перетаскивания ползунка превью скрыто и запросы не уходят.
        calls_before_drag = len(engine.seeks)
        bar.seek.setSliderDown(True)
        bar.seek.hovered.emit(50, 12.0)
        wait(200)
        assert len(engine.seeks) == calls_before_drag and not bar.preview.isVisible()

        # clear_source сразу выгружает файл.
        bar.preview.clear_source()
        assert engine.unloaded >= 1
    finally:
        bar.close()


def test_seek_preview_player_idle_unload_and_no_ffmpeg_spawn(qapp, media, monkeypatch):
    import subprocess
    from conftest import until
    from PySide6.QtWidgets import QWidget
    from silven.preview import SeekPreviewPlayer

    # Превью вообще не спавнит внешние процессы ffmpeg.exe.
    spawned = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: spawned.append(a))

    host = QWidget()
    host.resize(192, 108)
    player = SeekPreviewPlayer(int(host.winId()), hwdec="no")
    frames: list[tuple[str, float]] = []
    player.frame_ready.connect(lambda p, pos: frames.append((p, pos)))
    try:
        assert not player.started
        vid = str(media / "1.mp4")
        player.seek_preview(vid, 2.0, exact=False)
        assert player.started
        assert until(lambda: len(frames) >= 1, 3000)
        assert not player.is_idle()

        # Авто-выгрузка по таймеру простоя полностью освобождает файл (idle-active=True).
        player.schedule_idle_unload(40)
        assert until(player.is_idle, 2000)
        assert player.current_path == ""

        # Повторное наведение бесшовно открывает файл снова.
        frames.clear()
        player.seek_preview(vid, 3.0, exact=True)
        assert until(lambda: len(frames) >= 1, 3000)
        assert player.position() is not None and abs(player.position() - 3.0) < 0.2

        # release_media синхронно освобождает дескриптор.
        player.release_media()
        assert player.is_idle()
        assert spawned == []
    finally:
        player.shutdown()
        host.close()


def test_chapters_hover_and_edit_clearance(qapp):
    bar = ControlBar()
    bar.resize(600, 90)
    bar.show()
    bar.set_duration(100.0)
    bar.set_chapters([(0.0, "Intro"), (30.0, "Main Part"), (70.0, "Ending")])
    bar.seek.trim = (30.0, 80.0)
    bar.seek.cuts = [(65.0, 75.0)]
    try:
        # Отрисовка с пересечением глав и правок не падает и не ломает метки монтажа.
        bar.seek.repaint()
        assert bar.seek._in_edit_segment(70.0)
        assert not bar.seek._in_edit_segment(30.0)
        assert 30.0 in bar.seek._edit_marker_times()
        # В hover_time показывается название текущей главы.
        bar.seek.hovered.emit(200, 35.0)
        assert "Main Part" in bar.hover_time.text()
        bar.seek.hovered.emit(10, 5.0)
        assert "Intro" in bar.hover_time.text()
    finally:
        bar.close()


def test_copy_frame_raw_hwdec_and_picture_dialog(qapp):
    from silven import shortcuts
    from silven.player import Player, _norm_hwdec, _qimage_from_mpv_raw
    from silven.settings import DEFAULTS, HWDEC_CHOICES
    from silven.window.picture_dialog import PictureDialog, norm_aspect_value

    # Дефолтные бинды добавлены и доступны в настройках горячих клавиш.
    assert shortcuts.BY_ID["copy_frame"].default == ("Ctrl+c",)
    assert shortcuts.BY_ID["chapter_prev"].default == ("Shift+PGUP",)
    assert shortcuts.BY_ID["chapter_next"].default == ("Shift+PGDWN",)

    # Настройка hwdec с безопасным авто-дефолтом.
    assert DEFAULTS["video_hwdec"] == "auto-safe"
    assert [v for _l, v in HWDEC_CHOICES] == ["auto-safe", "auto-copy-safe", "no"]
    assert _norm_hwdec("weird") == "auto-safe"

    # Проверка set_hwdec_pref с активным vf-фильтром (через лёгкую заглушку).
    fake = SimpleNamespace(
        _alive=True, _vf_on={"silvenflip"}, _hwdec_pref="auto-safe",
        _hwdec_saved="auto-safe", calls=[],
    )
    fake.set = lambda k, v: fake.calls.append((k, v))
    Player.set_hwdec_pref(fake, "no")
    assert fake._hwdec_saved == "no" and fake.calls[-1] == ("hwdec", "no")
    Player.set_hwdec_pref(fake, "auto-safe")
    assert fake._hwdec_saved == "auto-safe" and fake.calls[-1] == ("hwdec", "auto-copy-safe")
    fake._vf_on.clear()
    Player.set_hwdec_pref(fake, "auto-safe")
    assert fake._hwdec_saved == "" and fake.calls[-1] == ("hwdec", "auto-safe")

    # Преобразование bgr0 из screenshot-raw в QImage без Pillow.
    pixel = bytes([0x10, 0x20, 0xF0, 0xFF])  # B, G, R, X
    img = _qimage_from_mpv_raw({"format": "bgr0", "w": 1, "h": 1, "stride": 4, "data": pixel})
    assert img is not None and not img.isNull()
    assert img.pixelColor(0, 0).red() == 0xF0
    assert img.pixelColor(0, 0).green() == 0x20
    assert img.pixelColor(0, 0).blue() == 0x10

    # PictureDialog синхронизирует состояние без эхо-сигналов.
    assert norm_aspect_value("-1.0") == -1
    assert norm_aspect_value("16:9") == "16:9"
    dlg = PictureDialog()
    emitted = []
    dlg.aspect_changed.connect(lambda v: emitted.append(("aspect", v)))
    dlg.deinterlace_changed.connect(lambda v: emitted.append(("deint", v)))
    dlg.color_changed.connect(lambda p, v: emitted.append((p, v)))
    dlg.sync_state(aspect="4:3", deinterlace=True, colors={"brightness": 15, "contrast": -10})
    assert emitted == []
    assert hasattr(dlg, "_titlebar")
    assert dlg.aspect_combo.currentData() == "4:3"
    assert dlg._aspect_buttons[2].isChecked()
    assert dlg.deinterlace_switch.isChecked()
    assert dlg._deint_state_lbl.text() == "On"
    assert dlg._sliders["brightness"].value() == 15
    assert dlg._labels["contrast"].text() == "-10"
    assert dlg._labels["contrast"].property("modified") is True
    assert dlg.reset_btn.isEnabled() and dlg.reset_btn.text() == "Reset (4)"
    assert dlg._status_badge.text() == "4 active"

    # Клик по изменённому значению сбрасывает конкретный ползунок в 0
    dlg._labels["contrast"].click()
    assert dlg._sliders["contrast"].value() == 0
    assert ("contrast", 0) in emitted
    assert dlg._labels["contrast"].property("modified") is False

    # Клик по чипу Aspect Ratio меняет соотношение сторон без комбобокса
    dlg._aspect_buttons[1].click()
    assert dlg.aspect_combo.currentData() == "16:9"
    assert ("aspect", "16:9") in emitted

    # Сброс всех параметров переводит диалог в спокойный статус Default
    dlg.sync_state(aspect=-1, deinterlace=False, colors={})
    assert not dlg.reset_btn.isEnabled()
    assert dlg._status_badge.text() == "Default"
    dlg.close()


def test_pip_controls_roundtrip(qapp):
    bar = ControlBar()
    bar.setStyleSheet(theme.stylesheet())
    bar.set_file_nav("a", "b", True)
    bar.resize(900, 110)
    bar.show()
    try:
        for _ in range(2):
            bar.edit.setChecked(True)
            assert bar.frame_back.isVisible() and bar.skip_back.isHidden()
            bar.set_mini(True)
            for width in (404, 360, 304, 230, 404):
                bar.resize(width, 90)
                qapp.processEvents()
                assert bar.skip_back.isVisible() == (width >= 300)
                assert bar.prev_file.isVisible() == (width >= 390)
                assert abs(bar.play.geometry().center().x() - width // 2) <= 3
                assert bar.rect().contains(bar.fullscreen.geometry())
                if bar.volume.isVisible():
                    assert bar.volume.x() + bar.volume.pad == bar.seek.x() + bar.seek.pad
            bar.set_mini(False)
            bar.resize(900, 110)
            bar.edit.setChecked(False)
            qapp.processEvents()
            assert bar.frame_back.isVisible() and bar.skip_back.isHidden()
            assert bar.play.width() == 34
            for audio, subs in [(True, True), (False, True), (True, False), (False, False)]:
                bar.set_audio_tracks(audio)
                bar.set_subtitles(subs, subs)
                qapp.processEvents()
                buttons = (bar.audio, bar.subs, bar.ab, bar.speed, bar.edit, bar.shot)
                xs = [b.geometry().center().x() for b in buttons if b.isVisible()]
                assert len({b - a for a, b in zip(xs, xs[1:])}) == 1
                assert bar.shot.geometry().right() == bar.seek.geometry().right()
                assert bar.fullscreen.geometry().left() > bar.seek.geometry().right()
                assert bar.fullscreen.geometry().right() == bar.time_right.geometry().right()
    finally:
        bar.close()


def test_precision_release_keeps_target(qapp):
    bar = ControlBar()
    slider = bar.seek
    slider.resize(514, 26)
    slider.set_time_range(10, 110)
    QTest.mousePress(slider, Qt.LeftButton, pos=QPoint(107, 12))
    for dy, factor in [(50, .5), (100, .2), (150, .05)]:
        QTest.mouseMove(slider, QPoint(107, 12 - dy))
        assert slider.factor == factor
    QTest.mouseRelease(slider, Qt.LeftButton, pos=QPoint(207, -138))
    assert slider.value() == 31000
    assert slider.factor == 1 and not slider.isSliderDown()


def test_seek_feedback(monkeypatch):
    host = SimpleNamespace(player=Mock(), idle=False, current_path="a")
    controller = PlaybackController(host)
    clock = iter([1, 1.2, 2])
    monkeypatch.setattr("silven.window.playback.time", SimpleNamespace(monotonic=lambda: next(clock)))
    controller.seek_relative(10)
    controller.seek_relative(10)
    host.player.osd.assert_called_with("Seek  +20 s", 900)
    controller.seek_relative(-10)
    host.player.osd.assert_called_with("Seek  -10 s", 900)


def test_pip_negative_monitor_origin():
    area = QRect(-1920, -200, 1920, 1040)
    assert MainWindow._inside_area(QRect(200, 900, 400, 225), area) == QRect(-400, 615, 400, 225)


def test_pip_geometry_per_screen(make_window, media, qapp, monkeypatch):
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    key = "test/left"
    monkeypatch.setattr(w, "_mini_screen_key", lambda: key)
    w.enter_video_mini()
    w.fullscreen.wake_mini_hud()
    qapp.processEvents()
    title = w._titlebar.pip_bar
    assert title is not None and title.parentWidget() is w.click_overlay
    assert w._titlebar._overlay is None
    assert title.max_btn.isVisible() and title.close_btn.isVisible()
    assert title.mini_btn.isVisible() and title.min_btn.isHidden()
    assert title.settings_btn.isHidden() and title.queue_btn.isHidden()
    w.move(30, 40)
    first = w.geometry()
    title.mini_btn.click()
    assert not w.video_mini_active
    key = "test/right"
    w.enter_video_mini()
    w.move(80, 90)
    w.exit_video_mini()
    key = "test/left"
    w.enter_video_mini()
    assert w.geometry() == first
    w.exit_video_mini()


def test_pip_from_maximized_updates_normal_rect_before_restore(make_window, media, qapp, monkeypatch):
    from silven.window import video_mini as win_mini
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    w.setGeometry(40, 50, 760, 480)
    w.showMaximized()
    qapp.processEvents()
    assert w.isMaximized()
    key = "test/maximized_pip"
    monkeypatch.setattr(w, "_mini_screen_key", lambda: key)
    area = w.screen().availableGeometry()
    w.settings.setValue(key, [420, 0.4, 0.85])
    expected_rect, *_ = w._calc_video_mini_layout(w.normalGeometry(), restore=True)
    trace = []
    orig_show_normal = w.showNormal
    monkeypatch.setattr(win_mini, "set_dwm_transitions_disabled", lambda _win, on: trace.append(("dwm", on)))
    monkeypatch.setattr(win_mini, "set_win32_normal_rect", lambda _win, rect: trace.append(("norm_rect", QRect(rect))))
    monkeypatch.setattr(w, "showNormal", lambda: (trace.append(("showNormal", w.video_mini_active)), orig_show_normal())[1])

    w.enter_video_mini()
    qapp.processEvents()
    assert trace == [
        ("dwm", True),
        ("norm_rect", expected_rect),
        ("showNormal", True),
        ("dwm", False),
    ]
    assert w.video_mini_active and not w.isMaximized()
    assert w.geometry() == expected_rect
    assert area.contains(w.geometry())
    w.exit_video_mini()
    qapp.processEvents()
    assert not w.video_mini_active and w.isMaximized()


def test_skip_buttons_follow_arrow_setting(make_window, monkeypatch):
    w = make_window()
    seek = Mock()
    monkeypatch.setattr(w.playback, "seek_relative", seek)
    for step in (3.5, 15):
        w.cfg.set("seek_step", step)
        w._reload_bindings()
        w.bar.skip_back.click()
        seek.assert_called_with(-step)
        w.bar.skip_fwd.click()
        seek.assert_called_with(step)
        assert f"{step:g} s" in w.bar.skip_fwd.toolTip()


def test_pip_live_layout_and_pointer_reset(make_window, media, qapp, monkeypatch):
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    w.cfg.set("animations", False)
    w.enter_video_mini()
    fs = w.fullscreen
    monkeypatch.setattr(w._titlebar, "_trigger_wanted", lambda *_: False)
    for width, height in [(420, 238), (280, 164), (355, 220), (356, 220),
                          (460, 190), (400, 230), (280, 160)]:
        w.resize(width, height)
        fs.wake_mini_hud()
        fs._mini_poll.stop()
        fs.hide_timer.stop()
        qapp.processEvents()
        hud = w.bottom
        assert hud.parentWidget() is w.click_overlay
        assert hud.isVisible()
        assert fs.hud_win is None or not fs.hud_win.isVisible()
        hud_global = QRect(hud.mapToGlobal(QPoint(0, 0)), hud.size())
        assert w.geometry().contains(hud_global)
        bar = w.bar
        small = width < 356 or height < 220
        assert bar.mini_inline == small
        assert hud.height() <= (44 if small else 62), (width, height, hud.geometry())
        buttons = [bar.play, bar.mute, bar.fullscreen, bar.seek, bar.volume,
                   bar.prev_file, bar.next_file, bar.skip_back, bar.skip_fwd]
        rects = [b.geometry() for b in buttons if b.isVisible()]
        assert len(rects) >= 4
        for i, rect in enumerate(rects):
            assert bar.rect().contains(rect)
            assert all(not rect.intersects(other) for other in rects[i + 1:])
    monkeypatch.setattr(w._titlebar, "_trigger_wanted", lambda *_: True)
    fs.wake_mini_hud()
    assert w._titlebar.overlay_shown() and not w.bottom.isVisible()
    ov = w.click_overlay
    QTest.mousePress(ov, Qt.LeftButton, pos=QPoint(30, 30))
    assert not ov._click_timer.isActive()
    QTest.mouseRelease(ov, Qt.LeftButton, pos=QPoint(30, 30))
    assert ov._click_timer.isActive()
    w.exit_video_mini()
    assert not ov._click_timer.isActive()
    assert not w.bar.mini_inline and w.bar.seek.height() == 20


def test_pip_returns_editor_to_docked_layout(make_window, media, qapp):
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    w.cfg.set("animations", False)
    w.cfg.set("video_autohide_bar", True)
    w.fullscreen.sync_autohide_mode()
    w.toggle_edit()
    for _ in range(2):
        w.enter_video_mini()
        assert w.video_mini_active
        w.exit_video_mini()
        qapp.processEvents()
        assert w.edit.isVisible() and w.bottom.parentWidget() is w.central
        assert not w._window_hud_active()


def test_pip_pin_and_volume_over_controls(make_window, media, qapp, monkeypatch):
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    w.cfg.set("animations", False)
    w.cfg.set("wheel_volume_step", 7)
    w.enter_video_mini()
    w.resize(280, 160)
    fs = w.fullscreen
    monkeypatch.setattr(w._titlebar, "_trigger_wanted", lambda *_: False)
    fs.wake_mini_hud()
    fs._mini_poll.stop()
    qapp.processEvents()
    volume = Mock()
    monkeypatch.setattr(w, "change_volume", volume)

    def wheel(widget, direction):
        volume.reset_mock()
        window = widget.window()
        pos = widget.mapTo(window, widget.rect().center())
        QTest.wheelEvent(window.windowHandle(), pos, QPoint(0, direction * 120))
        volume.assert_called_once_with(direction * 7)

    assert w.bar.mini_inline
    wheel(w.click_overlay, 1)
    wheel(w.bar.play, -1)
    wheel(w.bar.seek, 1)
    monkeypatch.setattr(w._titlebar, "_trigger_wanted", lambda *_: True)
    fs.wake_mini_hud()
    qapp.processEvents()
    title = w._titlebar.pip_bar
    assert title is not None and title.parentWidget() is w.click_overlay
    assert title.close_btn.width() == title.close_btn.height()
    wheel(title.pin_btn, -1)
    rect = w.geometry()
    for _ in range(4):
        before = w.on_top
        title.pin_btn.click()
        qapp.processEvents()
        assert w.on_top != before and title.pin_btn.isChecked() == w.on_top
        assert w.video_mini_active and w.geometry() == rect
    w.exit_video_mini()


def test_frame_buttons_stay_put_and_repeat_at_fixed_rate(qapp):
    bar = ControlBar()
    bar.setStyleSheet(theme.stylesheet())
    bar.resize(1100, 92)
    bar.show()
    try:
        taps = []
        bar.frame_fwd_clicked.connect(lambda: taps.append(1))
        bar.frame_back_clicked.connect(lambda: taps.append(-1))
        bar.set_seek_step(2)
        interval_2 = bar.frame_fwd.autoRepeatInterval()
        qapp.processEvents()
        pos = bar.play.pos()
        for editing in (False, True, False):
            bar.edit.setChecked(editing)
            qapp.processEvents()
            assert bar.play.pos() == pos
            assert bar.frame_fwd.isVisible() and bar.frame_back.isVisible()
            assert bar.skip_fwd.isHidden() and bar.skip_back.isHidden()
            bar.frame_fwd.click()
            bar.frame_back.click()
        assert taps == [1, -1] * 3
        bar.set_seek_step(10)
        assert bar.frame_fwd.autoRepeatInterval() == bar.frame_back.autoRepeatInterval() == interval_2
        assert bar.frame_fwd.autoRepeat() and bar.frame_back.autoRepeat()
        assert "12 fps" in bar.frame_fwd.toolTip()
    finally:
        bar.close()


def test_frame_step_suppresses_pause_flicker_and_pip_overlay_shares_hide_timer(make_window, media, qapp):
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    try:
        # 1. Во время frame_step кратковременный pause=False от mpv не переводит кнопку в состояние Pause
        w.frame_step(back=False)
        assert w.bar._paused is True
        w._on_pause_changed(False)
        assert w.bar._paused is True
        # Прямой вызов toggle_pause сбрасывает подавление
        w.playback._frame_step_until = 0.0
        w._on_pause_changed(False)
        assert w.bar._paused is False

        # 2. В широком PiP капсула шапки не ставит свой отдельный таймер 650 мс — скрывается вместе с HUD
        w.cfg.set("animations", False)
        w.enter_video_mini()
        w.resize(460, 260)
        w.fullscreen.wake_mini_hud()
        qapp.processEvents()
        assert not w.bar.mini_inline
        assert w._titlebar.overlay_shown()
        assert w._titlebar._overlay is None
        assert not w._titlebar._poll_timer.isActive()
        assert not w._titlebar._hide_timer.isActive()
    finally:
        w.close()


def test_windows_title_bar_all_modes(make_window, photo_app, qapp, monkeypatch):
    from silven.audio.window import AudioWindow
    from silven.photo import PhotoWindow
    from silven.settings import Settings
    from silven.settings_ui import SettingsDialog
    from silven.widgets.common import PlaybackButton

    monkeypatch.setattr(Settings, "window_frame_mode", "system", raising=False)
    video = make_window()
    audio = AudioWindow()
    photo = PhotoWindow(photo_app)
    dialog = SettingsDialog(video.cfg, video)
    try:
        assert isinstance(audio.play_btn, PlaybackButton)
        assert isinstance(video.bar.play, PlaybackButton)
        assert dialog.window_frame_mode.currentData() == "system"
        for w in (video, audio, photo, dialog):
            w.show()
            qapp.processEvents()
            assert not w.testAttribute(Qt.WA_TranslucentBackground)
            assert not w.windowFlags() & Qt.FramelessWindowHint
            assert not w._titlebar.frameless_active
            title = w._titlebar.compact_bar
            assert not title.close_btn.isVisible()
            assert not title.title_lbl.isVisible()
            if w is audio:
                assert title.settings_btn.isHidden() and audio.open_btn.isVisible()
            elif w is not dialog:
                assert title.settings_btn.isVisible()
        assert photo._titlebar.compact_bar.parentWidget() is photo.bar
        assert audio._titlebar.compact_bar.parentWidget() is audio.player_pane
        assert video._titlebar.compact_height() == 0
        photo.setStyleSheet(theme.stylesheet())
        photo.resize(420, 400)
        photo.bar.counter.setText("123 / 456")
        photo.bar_autohide.place_bar()
        qapp.processEvents()
        assert photo.bar.width() <= photo.width(), photo.bar.width()
        photo.show_empty_home()
        qapp.processEvents()
        assert photo._titlebar.compact_bar.settings_btn.isVisible()
        assert photo._titlebar.compact_bar.parentWidget() is photo
        video.showMaximized()
        video.enter_fullscreen()
        video.exit_fullscreen()
        assert video.isMaximized()
    finally:
        dialog.close()
        audio.close()
        photo.close()


def test_system_video_actions(make_window, media, qapp, monkeypatch):
    from silven.settings import Settings
    from test_player import open_video

    monkeypatch.setattr(Settings, "window_frame_mode", "system", raising=False)
    w = make_window()
    open_video(w, media / "1.mp4")
    w.fullscreen._sync_click_overlay()
    actions = w._titlebar.compact_bar
    assert actions.parentWidget() is w.click_overlay
    assert actions.isVisible()
    assert w.click_overlay.rect().contains(actions.geometry())
    assert actions.mini_btn.isEnabled()
    actions.mini_btn.click()
    w.fullscreen.wake_mini_hud()
    qapp.processEvents()
    mini = w._titlebar.pip_bar
    assert mini is not None and mini.parentWidget() is w.click_overlay
    assert actions.isHidden()
    assert mini.mini_btn.isVisible() and mini.pin_btn.isVisible()
    assert not mini.max_btn.isVisible() and not mini.close_btn.isVisible()
    mini.mini_btn.click()
    assert not w.video_mini_active
    w.click_overlay._wake_cursor()
    assert actions.isVisible()


def test_pip_unified_overlay_fade_autohide_roundtrip_and_no_click_leak(make_window, media, qapp):
    """Единый оверлей PiP: анимация без залипшего эффекта, переход из autohide HUD и блокировка кликов сквозь HUD."""
    from conftest import until
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    w.cfg.set("video_autohide_bar", True)
    w.cfg.set("animations", True)
    w.fullscreen.sync_autohide_mode()
    assert w.fullscreen._window_hud and w.bottom.parentWidget() is w.fullscreen.hud_win

    # Вход в PiP из оконного autohide: bottom переезжает в ClickOverlay, HudWindow скрыт
    w.enter_video_mini()
    w.resize(440, 248)
    assert w.bottom.parentWidget() is w.click_overlay
    assert w.fullscreen.hud_win is not None and not w.fullscreen.hud_win.isVisible()
    assert w._titlebar._overlay is None

    # Появление с анимацией и снятие graphicsEffect после завершения
    from PySide6.QtCore import QVariantAnimation

    w.fullscreen.wake_mini_hud()
    w.fullscreen._mini_poll.stop()
    w.fullscreen.hide_timer.stop()
    assert until(lambda: w.bottom.isVisible() and w._titlebar.overlay_shown(), 1500)
    assert until(
        lambda: w.fullscreen._mini_anim is None or w.fullscreen._mini_anim.state() == QVariantAnimation.Stopped,
        1500,
    )
    assert w.bottom.graphicsEffect() is None
    assert w._titlebar.pip_bar.graphicsEffect() is None

    # Клик по пустому месту BottomPanel не должен проваливаться в ClickOverlay
    QTest.mousePress(w.bottom, Qt.LeftButton, pos=QPoint(4, 4))
    QTest.mouseRelease(w.bottom, Qt.LeftButton, pos=QPoint(4, 4))
    assert not w.click_overlay._click_timer.isActive()

    # Плавное скрытие убирает обе панели и сбрасывает эффекты
    w.fullscreen._hide_mini_hud(animate=True)
    assert until(lambda: not w.bottom.isVisible() and not w._titlebar.overlay_shown(), 1500)
    assert w.bottom.graphicsEffect() is None
    assert w._titlebar.pip_bar.graphicsEffect() is None

    # Выход из PiP возвращает оконный autohide HUD
    w.exit_video_mini()
    qapp.processEvents()
    assert w.fullscreen._window_hud
    assert w.bottom.parentWidget() is w.fullscreen.hud_win
    assert w._titlebar.pip_bar is None
