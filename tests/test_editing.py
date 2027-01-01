"""Монтаж: точки In/Out, вырезанные куски, участки скорости, отмена, панель."""
from conftest import until, wait
from test_player import open_video, seek


def test_marks_cuts_slows_and_undo(make_window, media):
    w = make_window()
    open_video(w, media / "1.mp4")
    seek(w, 1.0); w.mark_in()
    seek(w, 7.0); w.mark_out()
    assert (round(w.edit_state.trim_in, 1), round(w.edit_state.trim_out, 1)) == (1.0, 7.0)

    seek(w, 2.0); w.mark_cut()
    seek(w, 3.0); w.mark_cut()
    assert [(round(a, 1), round(b, 1)) for a, b in w.edit_state.cuts] == [(2.0, 3.0)]

    seek(w, 4.0); w.mark_slow()
    seek(w, 5.0); w.mark_slow()
    assert len(w.edit_state.slows) == 1 and w.edit_state.slows[0].speed == w.edit.current_slow_speed()

    assert w._has_unsaved()
    w.undo()
    assert w.edit_state.slows == []
    w.undo()
    assert w.edit_state.cuts == []
    w.revert_all()
    assert w.edit_state.trim_in is None and w.edit_state.trim_out is None


def test_pending_mark_does_not_eat_undo(make_window, media):
    """X без второй точки (и Z) не пишут историю: Ctrl+Z после отмены рамки отменяет
    настоящее действие, а не «пустой» шаг."""
    w = make_window()
    open_video(w, media / "1.mp4")
    seek(w, 1.0); w.mark_in()
    seek(w, 3.0); w.mark_cut()  # только начало рамки выреза — ничего не изменилось
    assert w.edit_state.pending_cut is not None and w.edit_state.cuts == []
    w.undo()  # снимает рамку
    assert w.edit_state.pending_cut is None
    w.undo()  # а это уже настоящий шаг: In
    assert w.edit_state.trim_in is None, "отмена съела шаг из-за пустого снимка рамки"


def test_zoom_change_is_undoable(make_window, media):
    """W (Zoom to clip) отменяется Ctrl+Z вместе со всем остальным."""
    w = make_window()
    open_video(w, media / "1.mp4")
    seek(w, 2.0); w.mark_in()
    seek(w, 4.0); w.mark_out()
    w.toggle_zoom()
    assert w.edit_state.zoom == (w.edit_state.trim_in, w.edit_state.trim_out)
    w.undo()
    assert w.edit_state.zoom is None and w.bar._view is None, "полоса осталась приближенной"
    assert w.edit_state.trim_out is not None, "отменился только W"


def test_restore_all_cuts_menu(make_window, media):
    w = make_window()
    open_video(w, media / "1.mp4")
    for a, b in ((2, 3), (5, 6)):
        seek(w, a); w.mark_cut()
        seek(w, b); w.mark_cut()
    assert len(w.edit_state.cuts) == 2
    act = [a for a in w.edit.trim_card.cuts_menu.actions() if a.text() == "Restore all cut parts"][0]
    act.trigger()
    wait(100)
    assert w.edit_state.cuts == []


def test_edit_panel_animation(make_window, media):
    w = make_window()
    w.cfg.set("animations", True)
    open_video(w, media / "1.mp4")
    w.toggle_edit()
    anim = w.editing._edit_anim
    anim.setCurrentTime(anim.duration() // 2)
    assert 0 < w.edit.graphicsEffect().opacity() < 1
    height = w.edit.height()
    assert until(lambda: w.edit.graphicsEffect() is None, 2000)
    assert w.edit.height() == height
    assert w._edit_visible() and w.edit.maximumHeight() > 10000
    # быстрое двойное нажатие не ломает анимацию
    w.toggle_edit(); wait(40); w.toggle_edit()
    assert until(lambda: w.edit.graphicsEffect() is None, 2000)
    assert w._edit_visible()
    w.toggle_edit()
    assert until(lambda: not w._edit_visible(), 2000)


def test_edit_panel_without_animation(make_window, media):
    w = make_window()
    w.cfg.set("animations", False)
    open_video(w, media / "1.mp4")
    w.toggle_edit()
    wait(50)
    assert w._edit_visible() and w.edit.graphicsEffect() is None


# --- несколько звуковых дорожек ---------------------------------------------------
def _two_track_video(ffmpeg, path):
    import subprocess

    subprocess.run([
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=880:duration=6",
        "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast",
        "-c:a", "aac", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=rus",
        str(path),
    ], check=True)
    return path


def _audio_streams(ffmpeg, path):
    """Языки звуковых дорожек файла. Читаем самим ffmpeg (ffmpeg -i печатает дорожки):
    ffprobe рядом с программой может не быть — setup.bat кладёт только ffmpeg.exe."""
    import re
    import subprocess

    out = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    return re.findall(r"Stream #\d+:\d+(?:\[[^\]]*\])?\((\w+)\): Audio", out)


def test_audio_track_choice(make_window, ffmpeg, tmp_path):
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")
    w = make_window()
    open_video(w, src)
    assert until(lambda: len(w._audio_tracks()) == 2)
    assert not w.bar.audio.isHidden(), "кнопка ♪ видна при двух дорожках"
    m = w.audio_menu(w)
    items = [a.text() for a in m.actions() if not a.isSeparator()]
    assert (
        len(items) == 8
        and items[0].startswith("Track 1")
        and items[1].startswith("Track 2")
        and "Load Audio Track…" in items
        and any(t.startswith("Set Delay") for t in items)
        and items[-1].startswith("All tracks mixed")
        and m.isEnabled()
    )
    # слушаем вторую дорожку — по умолчанию в клип идёт она
    second = w._audio_tracks()[1]["id"]
    w.set_audio_track(second)
    assert until(lambda: w.player.get("aid") == second)
    w.toggle_edit()
    assert not w.edit.export_card.audio_btn.isHidden()
    job = w._make_job(src, tmp_path / "x.mp4")
    assert (job.audio_count, job.audio_mode, job.audio_index) == (2, "one", 1)
    # «все дорожки» и «свести» — из меню карточки Export
    assert w.edit.select_audio_mode("all")
    assert w.cfg.export_audio == "all" and "2 audio tracks" in w.edit.summary.text()
    assert w.edit.select_audio_mode("mix")
    assert "audio mixed" in w.edit.summary.text()
    assert w.edit.select_format("mp3")  # MP3: «все» недоступно
    assert not w.edit.select_audio_mode("all")
    assert w.edit.select_format("mp4")


def test_export_all_audio_tracks(make_window, ffmpeg, tmp_path):
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")
    w = make_window()
    (tmp_path / "clips").mkdir()  # папки нет — программа спросила бы её диалогом
    w.cfg.set("clips_dir", str(tmp_path / "clips"))
    w.cfg.set("export_audio", "all")
    open_video(w, src)
    seek(w, 1.0); w.mark_in()
    seek(w, 4.0); w.mark_out()
    w.save_copy()
    assert until(lambda: w.saving.last_saved is not None and not w.exporter.running, 30000)
    assert _audio_streams(ffmpeg, w.saving.last_saved) == ["eng", "rus"]


def test_single_track_file_has_no_audio_choice(make_window, media):
    w = make_window()
    open_video(w, media / "1.mp4")
    w.toggle_edit()
    assert w.bar.audio.isHidden() and w.edit.export_card.audio_btn.isHidden()


def test_cycle_audio_track(make_window, ffmpeg, tmp_path):
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")
    w = make_window()
    open_video(w, src)
    assert until(lambda: len(w._audio_tracks()) == 2)
    ids = [t["id"] for t in w._audio_tracks()]
    before = w.player.get("aid")
    w.cycle_audio()
    assert until(lambda: w.player.get("aid") != before)
    assert w.player.get("aid") in ids


# --- ползунки скорости: всегда вверх, без цифры -----------------------------------
def _top(widget):
    from PySide6.QtCore import QPoint

    return widget.mapToGlobal(QPoint(0, 0)).y()


def test_speed_menus_open_upward(make_window, media):
    from PySide6.QtCore import QPoint

    from silven.export import Segment

    w = make_window()
    open_video(w, media / "1.mp4")
    w.toggle_edit()
    wait(300)
    # меню кнопок (скорость нового участка, скорость воспроизведения) — над кнопкой,
    # даже если Qt предложил место под ней
    for button, menu in ((w.edit.speed_card.speed_btn, w.edit.speed_card.speed_btn.menu()), (w.bar.speed, w.bar.speed_menu)):
        menu.popup(button.mapToGlobal(QPoint(0, button.height())))
        wait(100)
        assert menu.geometry().bottom() < _top(button), button.text()
        menu.hide()
    # подменю «Speed: …» у участка — нижним краем по своему пункту, растёт вверх
    w.edit.set_slows([Segment(1.0, 2.0, 0.5)])
    seg_menu = w.edit.speed_card.segments_menu
    seg_menu.popup(w.edit.speed_card.segments_btn.mapToGlobal(QPoint(0, 0)))
    sub = seg_menu.actions()[0].menu()
    sub.popup(seg_menu.mapToGlobal(QPoint(seg_menu.width(), 0)))
    speed_sub = next(a.menu() for a in sub.actions() if a.menu() is not None)
    speed_sub.popup(sub.mapToGlobal(QPoint(sub.width(), 0)))
    wait(100)
    item = sub.actionGeometry(speed_sub.menuAction())
    assert speed_sub.geometry().bottom() == sub.mapToGlobal(item.bottomLeft()).y()
    for m in (speed_sub, sub, seg_menu):
        m.hide()


def test_speed_slider_has_no_label_and_longer_track():
    from silven.widgets import SpeedSlider

    s = SpeedSlider(height=180)
    assert s._span() == 180 - 24  # вся высота, кроме полей под ручку



# --- микшер дорожек --------------------------------------------------------------
def _band_level(ffmpeg, path, hz):
    """Громкость тона hz в файле (дБ) — узким фильтром, чтобы соседний тон не мешал."""
    import re
    import subprocess

    band = f"bandpass=f={hz}:width_type=q:w=30"
    out = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path), "-af", f"{band},{band},volumedetect",
                          "-f", "null", "-"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace").stderr
    return float(re.search(r"mean_volume: (-?[\d.]+) dB", out).group(1))


def test_mixer_preview_and_export(make_window, ffmpeg, tmp_path):
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")  # 440 Гц и 880 Гц
    w = make_window()
    (tmp_path / "clips").mkdir()
    w.cfg.set("clips_dir", str(tmp_path / "clips"))
    open_video(w, src)
    assert until(lambda: len(w._audio_tracks()) == 2)
    w.toggle_edit()
    rows = w.edit.mix_rows()
    assert len(rows) == 2 and not w.audio_mixer._lavfi, "микшер не трогали — обычный звук"
    seek(w, 2.0)
    # вторую дорожку на 20 % — включается «свести», плеер играет ту же смесь, позиция на месте
    rows[1].level.setValue(20)
    rows[1]._released()
    assert w.cfg.export_audio == "mix" and w.audio_mixer.audio_mix[1] == (True, 0.2)
    assert "volume=0.200" in w.player.get("lavfi-complex") and w.edit.export_card.audio_btn.text().startswith("Audio: custom mix")
    assert until(lambda: abs(w.now() - 2.0) < 0.3, 3000)
    assert "custom mix" in w.edit.summary.text()
    # «послушать только первую» и обратно
    rows[0].listen.setChecked(True)
    assert w.player.get("lavfi-complex").startswith("[aid") and "amix" not in w.player.get("lavfi-complex")
    rows[0].listen.setChecked(False)
    assert "amix" in w.player.get("lavfi-complex")
    # в клип — смесь: первая как есть, вторая на 20 % (−14 дБ)
    seek(w, 1.0); w.mark_in()
    seek(w, 4.0); w.mark_out()
    w.save_copy()
    assert until(lambda: w.saving.last_saved is not None and not w.exporter.running, 30000)
    assert len(_audio_streams(ffmpeg, w.saving.last_saved)) == 1
    assert abs((_band_level(ffmpeg, w.saving.last_saved, 440) - _band_level(ffmpeg, w.saving.last_saved, 880)) - 14) < 2
    # выбрали дорожку в ♪ — слушаем и сохраняем её, смесь выключается
    second = w._audio_tracks()[1]["id"]
    w.set_audio_track(second)
    assert w.cfg.export_audio == "one" and not w.player.get("lavfi-complex")
    assert until(lambda: w.player.get("aid") == second)


def test_mixer_track_off_and_new_file(make_window, ffmpeg, media, tmp_path):
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")
    w = make_window()
    open_video(w, src)
    assert until(lambda: len(w._audio_tracks()) == 2)
    w.toggle_edit()
    w.edit.mix_rows()[1].on.setChecked(False)  # Discord — выключить
    assert w.audio_mixer.audio_mix[1][0] is False and "volume=0.000" in w.player.get("lavfi-complex")
    job = w._make_job(src, tmp_path / "x.mp4")
    assert job.audio_volumes == [1.0, 0.0]
    # другой файл — микшер с чистого листа, смесь от прежнего файла не остаётся
    open_video(w, media / "1.mp4")
    assert w.audio_mixer.audio_mix == [(True, 1.0)] and not w.player.get("lavfi-complex")
    w.cfg.set("export_audio", "one")


def test_plain_copy_respects_audio_choice(make_window, ffmpeg, tmp_path):
    """Без правок «Сохранить копию» копирует файл как есть — но только если звук
    в клипе тот же, что в исходнике (а не одна дорожка из двух)."""
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")
    w = make_window()
    open_video(w, src)
    assert until(lambda: len(w._audio_tracks()) == 2)
    w.cfg.set("export_audio", "one")
    assert not w._plain_copy(w._make_job(src, tmp_path / "x.mp4"))
    w.cfg.set("export_audio", "all")
    assert w._plain_copy(w._make_job(src, tmp_path / "x.mp4"))
    w.cfg.set("export_audio", "one")


def test_audio_label_without_channel_layout():
    from silven.window.audio_mixer import AudioMixerController

    label = AudioMixerController._audio_label
    assert label(1, {"title": "Game", "lang": "eng", "demux-channels": "unknown2",
                     "demux-channel-count": 2}) == "Track 1  —  Game · ENG · stereo"
    assert label(2, {"demux-channels": "unknown6", "demux-channel-count": 6}) == "Track 2  —  6 ch"
    assert label(3, {"demux-channels": "mono"}) == "Track 3  —  mono"


def test_editor_docks_before_animation_and_notices_keep_geometry(make_window, media):
    w = make_window()
    open_video(w, media / "1.mp4")
    w.resize(1080, 800)
    w.cfg.set("animations", True)
    w.cfg.set("video_autohide_bar", True)
    w.fullscreen.sync_autohide_mode()
    assert w._window_hud_active()
    w.toggle_edit()
    assert not w._window_hud_active()
    positions = []
    for _ in range(18):
        wait(18)
        positions.append(w.bar.mapTo(w, w.bar.rect().bottomLeft()).y())
    assert max(positions) - min(positions) <= 1, positions

    def geometry():
        wait(40)
        return (w.size(), w.minimumHeight(), w.video_frame.geometry(), w.bar.geometry(),
                w.edit.geometry(), w.edit.trim_card.geometry())

    baseline = geometry()
    edit = w.edit
    edit.notice_busy("Encoding · AMD AMF")
    edit.notice.progress(0.5)
    edit.notice.layout().activate()
    assert edit.notice.bar.width() > 200
    assert edit.notice.detail.x() - edit.notice.title.geometry().right() <= 20
    assert geometry() == baseline
    assert edit.notice.stop_btn.isVisible()
    edit.notice_busy("Saving " + "x" * 200)
    edit.notice.progress(0.5)
    assert geometry() == baseline
    assert edit.notice.stop_btn.isVisible()
    edit.notice_done("Saved", "y" * 300, can_reveal=True)
    assert geometry() == baseline
    assert edit.notice.reveal_btn.isVisible()
    edit.notice._hide_timer.start(1)
    assert until(lambda: edit.summary.isVisible())
    assert geometry() == baseline
    edit.notice_info("Info")
    edit.notice_error("Error", "details")
    assert not edit.notice._hide_timer.isActive()
    edit.notice.close_btn.click()
    assert geometry() == baseline
    assert edit.summary.isVisible()


def test_play_stays_anchored_during_edit_paints(make_window, media, qapp):
    from PySide6.QtCore import QEvent, QObject

    w = make_window()
    open_video(w, media / "1.mp4")
    w.cfg.set("animations", True)
    w.cfg.set("video_autohide_bar", False)
    w.fullscreen.sync_autohide_mode()
    w.showMaximized()
    play = w.bar.play
    samples = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint:
                samples.append(play.mapToGlobal(play.rect().center()).y())
            return False

    watch = Watch()
    play.installEventFilter(watch)
    try:
        for fullscreen in (False, True):
            if fullscreen:
                w.enter_fullscreen()
                w._show_bar_temporarily()
            wait(250)
            samples.clear()
            play.repaint()
            for _ in range(4):
                w.toggle_edit()
                assert until(lambda: not w.editing.panel_animating)
                play.repaint()
            assert len(samples) >= 5
            assert max(samples) - min(samples) <= 1, samples
        w.toggle_edit()
        w.exit_fullscreen()
        qapp.processEvents()
        assert w.isMaximized() and w.edit.isVisible()
        assert w.edit.graphicsEffect() is None
    finally:
        play.removeEventFilter(watch)


def test_cut_rejects_tiny_speed_segment_sliver(make_window, media):
    w = make_window()
    open_video(w, media / "1.mp4")
    seek(w, 4.0); w.mark_slow()
    seek(w, 5.0); w.mark_slow()
    assert len(w.edit_state.slows) == 1

    # Вырезка оставляет кусок [4.0, 4.1] короче 0.25 с — отклоняется без тихого сброса скорости.
    seek(w, 4.1); w.mark_cut()
    seek(w, 4.5); w.mark_cut()
    assert w.edit_state.cuts == []
    assert w.edit_state.pending_cut is None

    # Вырезка вне сегмента скорости (< 0.25 с) по-прежнему разрешена.
    seek(w, 1.0); w.mark_cut()
    seek(w, 1.1); w.mark_cut()
    assert len(w.edit_state.cuts) == 1

    # Вырезка с остатками >= 0.25 с разрешена.
    seek(w, 4.3); w.mark_cut()
    seek(w, 4.6); w.mark_cut()
    assert len(w.edit_state.cuts) == 2

    # Полное удаление сегмента скорости тоже разрешено.
    seek(w, 3.8); w.mark_cut()
    seek(w, 5.2); w.mark_cut()
    assert len(w.edit_state.cuts) == 2
