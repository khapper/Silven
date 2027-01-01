"""Регрессионные тесты по найденным в аудите багам."""
from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu, QWidget

from silven import join, theme
from silven.window.edit_state import EditState
from silven.crop import CropOverlay
from silven.export import Job, Segment, plan
from silven.exportdialog import ExportDialog
from silven.join import JoinPiece, with_inserts
from silven.joinwindow import JoinWindow
from silven.photo import PhotoView
from silven.player import Player
from silven.settings import Settings
from silven.settings_ui import SettingsDialog
from silven.widgets.editcards import TargetSizeWidget, Thumb
from silven.window.audio_mixer import AudioMixerController
from silven.window.cropping import CropController
from silven.window.editing import EditController
from silven.window.files import FileController
from silven.window.main import MainWindow
from silven.window.playback import PlaybackController
from silven.window.ports import PreviewPlaybackActions


def _quad_corners(im: QImage) -> tuple[str, str, str, str, int, int]:
    w, h = im.width(), im.height()

    def col(x: int, y: int) -> str:
        c = im.pixelColor(x, y)
        if c.red() > 180 and c.green() < 80 and c.blue() < 80:
            return "R"
        if c.green() > 180 and c.red() < 80 and c.blue() < 80:
            return "G"
        if c.blue() > 180 and c.red() < 80 and c.green() < 80:
            return "B"
        if c.red() > 180 and c.green() > 180 and c.blue() < 80:
            return "Y"
        return f"({c.red()},{c.green()},{c.blue()})"

    return (col(2, 2), col(w - 3, 2), col(2, h - 3), col(w - 3, h - 3), w, h)


def _render_thumb_image(src: QImage, crop_norm: QRectF | None, rotate: int, hflip: bool, size=(200, 200)) -> QImage:
    thumb = Thumb(*size)
    thumb.crop_norm = crop_norm
    thumb.rotate = rotate
    thumb.hflip = hflip
    thumb.set_image(src)
    # Используем тот же порядок преобразований в paintEvent через рендер на прозрачный буфер:
    out = QImage(size[0], size[1], QImage.Format_RGB32)
    out.fill(QColor("#0c0c0d"))
    thumb.resize(*size)
    thumb.render(out)
    return out


def test_thumb_paint_matches_ffmpeg_for_all_rotate_hflip(tmp_path, ffmpeg, qapp):
    """Thumb.paintEvent и ffmpeg export дают одинаковую ориентацию для всех rotate×hflip."""
    src_img = QImage(80, 40, QImage.Format_RGB32)
    p = QPainter(src_img)
    p.fillRect(0, 0, 40, 20, QColor(255, 0, 0))
    p.fillRect(40, 0, 40, 20, QColor(0, 255, 0))
    p.fillRect(0, 20, 40, 20, QColor(0, 0, 255))
    p.fillRect(40, 20, 40, 20, QColor(255, 255, 0))
    p.end()
    png = tmp_path / "quad.png"
    src_img.save(str(png))

    vid = tmp_path / "quad.mp4"
    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-loop", "1", "-t", "0.5", "-i", str(png),
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid)],
        check=True,
    )

    for crop_px, crop_norm in ((None, None), ((0, 0, 60, 40), QRectF(0, 0, 0.75, 1.0))):
        for rot in (0, 90, 180, 270):
            for hflip in (False, True):
                out_mp4 = tmp_path / f"out_{bool(crop_px)}_{rot}_{hflip}.mp4"
                job = Job(src=str(vid), dst=str(out_mp4), start=0, end=0.5, fps=25,
                          src_size=(80, 40), crop=crop_px, rotate=rot, hflip=hflip, mute=True)
                for cmd in plan(ffmpeg, job).commands:
                    subprocess.run(cmd, check=True)
                exp_png = tmp_path / f"out_{bool(crop_px)}_{rot}_{hflip}.png"
                subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(out_mp4), "-frames:v", "1", str(exp_png)], check=True)
                gt_im = QImage(str(exp_png))
                gt = _quad_corners(gt_im)

                rendered = _render_thumb_image(src_img, crop_norm, rot, hflip, size=(gt[4], gt[5]))
                th = _quad_corners(rendered)
                assert th == gt, f"Mismatch at crop={crop_px}, rot={rot}, hflip={hflip}: thumb={th} vs ffmpeg={gt}"


def test_player_set_transform_and_preview_crop_metadata_rotation():
    """set_transform и _preview_crop учитывают поворот контейнера и не ломаются после user-rotate."""
    fake_player = MagicMock()
    win = SimpleNamespace(
        player=fake_player,
        cropping=False,
        video_params={"w": 1920, "h": 1080, "dw": 1920, "dh": 1080, "rotate": 0},
        video_dec_params={"rotate": 270},
        edit_state=EditState(crop=(0, 0, 270, 1920), rotate=90, hflip=True),
    )
    crop_ctrl = CropController(win)
    win._meta_rotate = crop_ctrl._meta_rotate
    win._oriented_size = crop_ctrl._oriented_size

    # video_dec_params=270 (portrait 1080x1920), user rotate=90 -> oriented_size остаётся (1080, 1920)
    assert win._oriented_size()[:2] == (1080, 1920)

    # total_rot = (270 + 90) % 360 = 0 -> hflip (flip along raw X), не vflip
    crop_ctrl._preview_crop()
    fake_player.set_transform.assert_called_with(90, True, 270)
    # _unorient_crop((0,0,270,1920), 1920, 1080, 270) -> (0, 0, 1920, 270); hflip -> rx = 0
    fake_player.set_crop_preview.assert_called_with((0, 0, 1920, 270))

    # Теперь user rotate=0, meta_rot=270 -> total_rot=270 (90%180==90) -> vflip, отзеркаливает Y
    fake_player.reset_mock()
    win.edit_state.rotate = 0
    crop_ctrl._preview_crop()
    fake_player.set_transform.assert_called_with(0, True, 270)
    fake_player.set_crop_preview.assert_called_with((0, 1080 - 270, 1920, 270))

    # Во время интерактивного CropOverlay предпросмотр не перезаписывается
    fake_player.reset_mock()
    crop_ctrl.cropping = True
    crop_ctrl._preview_crop()
    fake_player.set_crop_preview.assert_not_called()
    fake_player.set_transform.assert_not_called()

    # Проверка самой Player.set_transform на комбинациях meta_rotate + rotate
    calls = []
    p = SimpleNamespace(
        set=lambda k, v: calls.append(("set", k, v)),
        _set_vf=lambda lbl, v: calls.append(("vf", lbl, v)),
    )
    Player.set_transform(p, 90, True, 0)
    assert ("vf", "silvenflip", "vflip") in calls
    calls.clear()
    Player.set_transform(p, 90, True, 90)
    assert ("vf", "silvenflip", "hflip") in calls


def test_audio_index_and_menu_when_lavfi_active(qapp):
    """При активном lavfi-complex (mpv aid=False) сохраняется и отмечается выбранная дорожка."""
    tracks = [
        {"type": "audio", "id": 1, "lang": "eng", "title": "Original"},
        {"type": "audio", "id": 2, "lang": "rus", "title": "Voiceover"},
    ]
    fake = SimpleNamespace(
        idle=False,
        player=SimpleNamespace(get=lambda k, d=None: False if k == "aid" else d, set=lambda *_: None),
        cfg=SimpleNamespace(export_audio="one", video_sound="original"),
        audio_solo=None,
        audio_mix=[],
        audio_clean=[False, True],
        _lavfi="[aid2]afftdn[ao]",
        _aid_before_mix=2,
        _audio_tracks=lambda: tracks,
        _audio_label=lambda n, t: f"Track {n}",
    )
    mixer = AudioMixerController(fake)
    mixer._lavfi = "[aid2]afftdn[ao]"
    mixer._aid_before_mix = 2
    mixer._audio_label = lambda n, t: f"Track {n}"
    fake.audio_mixer = mixer

    mixer.audio_tracks = fake._audio_tracks
    assert mixer.audio_index() == 1
    parent = QMenu()
    m = mixer.audio_menu(parent)
    checked = [a.text() for a in m.actions() if a.isCheckable() and a.isChecked()]
    assert checked == ["Track 2"]

    mixer._clear_audio_preview()
    assert mixer._aid_before_mix is None


def test_apply_speed_exits_ramp_to_exact_one():
    """При выходе из плавного участка (prev=1.01 -> factor=1.0) скорость всегда сбрасывается на 1.0."""
    applied = []
    fake = SimpleNamespace(
        bar=SimpleNamespace(dragging=False),
        edit_state=EditState(),
        base_speed=1.5,
        _in_slow=1.01,
        _speed_factor=lambda t: 1.0,
        player=SimpleNamespace(set=lambda k, v: applied.append((k, v)), osd=lambda *_: None),
    )
    playback = PlaybackController(fake)
    playback._in_slow = 1.01
    playback._apply_speed(5.0)
    assert playback._in_slow == 1.0
    assert applied == [("speed", 1.5)]


@pytest.fixture
def unused_preview_actions():
    def unexpected():
        pytest.fail("This edit must not change playback state")

    return PreviewPlaybackActions(unexpected, unexpected, unexpected)


def test_set_audio_mode_clears_solo(monkeypatch):
    """Переключение из mix в 'one'/'all' сбрасывает зависшее соло дорожки."""
    pushed = []
    previewed = []
    fake = SimpleNamespace(
        cfg=SimpleNamespace(set=lambda *_: None),
        _apply_audio_preview=lambda: previewed.append(True),
        _update_summary=lambda: None,
    )
    fake.audio_mixer = AudioMixerController(fake)
    fake.audio_mixer.audio_solo = 1
    monkeypatch.setattr(fake.audio_mixer, "_push_mix", lambda: pushed.append(True))
    fake.existing_edit = None
    monkeypatch.setattr(fake.audio_mixer, "_apply_audio_preview", fake._apply_audio_preview)
    fake.audio_mixer.set_audio_mode("one")
    assert fake.audio_mixer.audio_solo is None
    assert pushed == [True]
    assert previewed == [True]


def test_path_switch_resets_stale_duration_and_restores_pending_audio(tmp_path, qapp):
    """При смене файла очищается старая длительность и корректно восстанавливается кусок склейки."""
    f1 = tmp_path / "a.mp4"
    f2 = tmp_path / "b.mp4"
    f1.write_bytes(b"a")
    f2.write_bytes(b"b")
    piece = JoinPiece(
        kind="video", path=str(f2), start=2.0, end=8.0, audio_count=2,
        audio_index=1, audio_mode="one", audio_volumes=[0.5, 1.0], voice_clean=[False, True],
    )
    w = MainWindow()
    try:
        w.current_path = str(f1)
        w.duration = 60.0
        w.video_params = {"w": 1920, "h": 1080, "dw": 1920, "dh": 1080}
        w.video_dec_params = {"rotate": 90}
        w.joining._pending_piece = piece

        # 1. Приходит новый path — старая duration=60 сбрасывается, _pending_piece НЕ тратится раньше времени
        w._on_prop("path", str(f2))
        assert w.duration == 0.0
        assert w.video_params == {}
        assert w.video_dec_params == {}
        assert w.joining._pending_piece is piece

        # 2. Дорожки пришли ДО длительности (track-list -> duration)
        w.audio_mixer.audio_tracks = lambda: [
            {"type": "audio", "id": 10},
            {"type": "audio", "id": 20},
        ]
        w._on_prop("track-list", w._audio_tracks())
        # Пока кусок не восстановлен, audio ещё не применялось
        assert w.joining._pending_audio is None

        # 3. Приходит duration нового файла — восстанавливаются и обрезка, и аудиокусок
        w._on_prop("duration", 20.0)
        assert w.joining._pending_piece is None
        assert w.joining._pending_audio is None
        assert w.edit_state.trim_in == 2.0
        assert w.edit_state.trim_out == 8.0
        assert w.audio_mixer.audio_clean == [False, True]

        # 4. auto_fit при video-params с rotate=90 меняет dw и dh местами
        fitted = []
        w._fit_to_video = lambda dw, dh: fitted.append((dw, dh))
        w.fit_pending = True
        w._on_prop("video-params", {"w": 1920, "h": 1080, "dw": 1920, "dh": 1080, "rotate": 90})
        assert fitted == [(1080, 1920)]
    finally:
        w.close()


def test_join_window_export_settings_and_clear_and_summary(qapp, tmp_path):
    """JoinWindow: Export Settings открывается при idle, dims=None не падает, clear чистит join_editing."""
    w = MainWindow()
    try:
        w.idle = True
        opened = []
        # Прямой вызов без allow_idle при idle ничего не открывает
        w.open_custom_export()
        # С allow_idle=True (как из JoinWindow) ExportDialog создаётся и summary не падает на dims=None
        dlg = ExportDialog(w)
        try:
            assert dlg.height.count() > 1
            # Эмулируем audio-only файл (dims=None) с target_mb и заданной частотой кадров
            w.idle = False
            w.duration = 10.0
            w.current_path = str(tmp_path / "audio.mp3")
            dlg.fmt.setCurrentIndex(dlg.fmt.findData("mp4"))
            dlg.size.setCurrentIndex(dlg.size.findData(-1))
            dlg.size_mb.setValue(1)
            idx_r = next(i for i in range(dlg.rate.count()) if dlg.rate.itemData(i))
            dlg.rate.setCurrentIndex(idx_r)
            dlg._update_summary()  # раньше падало на dims[1]
        finally:
            dlg.close()

        jw = w.join_window()
        assert isinstance(jw, JoinWindow)
        w.joining.join_editing = "abc"
        called = []
        w._update_edit = lambda: called.append(True)
        jw.clear()
        assert w.joining.join_editing is None
        assert called == [True]
        jw.close()
    finally:
        w.close()


def test_target_size_widget_clears_custom_via_zero(qapp):
    """Очистка Custom через редактирование в '0'/пусто эмитит changed(None)."""
    widget = TargetSizeWidget()
    emitted = []
    widget.changed.connect(emitted.append)
    widget.set_target(None)
    widget.set_custom("Custom: HEVC")
    widget.start_edit()
    widget.finish_edit(None)
    assert widget._custom_label == ""
    assert emitted == [None]


def test_settings_dialog_reject_stops_preview_timer(qapp):
    """Cancel после быстрого выбора цвета отменяет отложенный таймер предпросмотра."""
    cfg = Settings()
    look_saved = dict(cfg.look())
    theme.customize(**look_saved)
    dlg = SettingsDialog(cfg)
    try:
        before = dict(dlg._look0)
        dlg.accent.set_color("#123456")
        dlg._schedule_preview()
        assert dlg._preview_timer.isActive()
        dlg.reject()
        assert not dlg._preview_timer.isActive()
        QTest.qWait(90)
        assert theme.ACCENT == before["accent"]

        dlg._preview()
        assert theme.ACCENT == "#123456"
        dlg.accent.set_color(before["accent"])
        dlg._schedule_preview()
        dlg.reject()
        assert theme.ACCENT == before["accent"]
    finally:
        dlg.close()
        theme.customize(**look_saved)


def test_crop_overlay_corner_at_edge_with_ratio(qapp):
    """При ratio != None и перетаскивании у правой/нижней границы рамка не схлопывается в 0x0."""
    owner = QWidget()
    ov = CropOverlay(owner)
    try:
        ov.place(owner.geometry(), QRectF(0, 0, 400, 300), (400, 300))
        ov.ratio = 16 / 9
        anchor = QPointF(400, 300)
        box = ov._corner_rect(anchor, QPointF(400, 300))
        assert box.width() > 1 and box.height() > 1
    finally:
        owner.close()


def test_photo_view_crop_requires_both_dimensions(qapp):
    """PhotoView.finish_crop отклоняет полоски шириной/высотой < 2 px и принимает 2x2+."""
    pv = PhotoView()
    pm = QPixmap(50, 50)
    pm.fill(Qt.red)
    pv.image = pm
    finished = []
    pv.crop_finished.connect(finished.append)

    pv.cropping = True
    pv.crop_rect = QRectF(0, 0, 20, 1)
    pv.finish_crop()
    assert finished == []

    pv.cropping = True
    pv.crop_rect = QRectF(0, 0, 10, 10)
    pv.finish_crop()
    assert len(finished) == 1


def test_with_inserts_uses_kept_duration_past_large_cut():
    """Вставка сразу после длинной вырезки в начале идёт перед оставшимся куском, а не в хвост."""
    main = JoinPiece(kind="video", path="a.mp4", start=0.0, end=100.0, cuts=[[0.0, 90.0]])
    ins = JoinPiece(kind="photo", path="p.png", seconds=3.0)
    res = with_inserts(main, [(90.2, ins)])
    assert [p.path for p in res] == ["p.png", "a.mp4"]


def test_open_files_sorts_folder_naturally(tmp_path):
    """Папка с видео открывается в естественном порядке (clip1, clip2, clip10)."""
    for name in ("clip10.mp4", "clip2.mp4", "clip1.mp4", "notes.txt"):
        (tmp_path / name).write_bytes(b"x")
    loaded = []
    fake = SimpleNamespace(load_videos=lambda paths, *, from_queue: loaded.extend(paths))
    FileController(fake).open_files([str(tmp_path)])
    assert [p.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for p in loaded] == [
        "clip1.mp4", "clip2.mp4", "clip10.mp4"
    ]


def test_nudge_point_and_toggle_edit_fullscreen_no_anim(unused_preview_actions):
    """nudge_point не портит trim при duration=0; toggle_edit без анимаций обновляет HUD."""
    fake_nudge = SimpleNamespace(idle=False, duration=0.0, edit_state=EditState())
    EditController(fake_nudge, unused_preview_actions).nudge_point("in", 1)
    assert fake_nudge.edit_state.trim_in is None

    hud_refreshes = []
    fake_toggle = SimpleNamespace(
        idle=False,
        bar=SimpleNamespace(edit=SimpleNamespace(setChecked=lambda *_: None)),
        _apply_custom_preview=lambda: None,
        _apply_audio_preview=lambda: None,
        isFullScreen=lambda: True,
        _hud_shown=lambda: True,
        cfg=SimpleNamespace(animations=False),
        _sync_locked_aspect=lambda: None,
        edit=SimpleNamespace(setVisible=lambda *_: None, isHidden=lambda: True),
        _fit_min_height=lambda: None,
        _show_bar_temporarily=lambda: hud_refreshes.append(True),
    )
    from silven.window.edit_panel import EditPanelLayout

    fake_toggle.edit_panel = EditPanelLayout(fake_toggle)
    editing = EditController(fake_toggle, unused_preview_actions)
    editing._edit = fake_toggle.edit
    editing.toggle_edit()
    assert hud_refreshes == [True]


def test_player_uses_low_audio_buffer_and_sets_speed_before_osd(qapp):
    """Player ставит малый audio-buffer (<= 0.05 с), а _apply_speed сначала меняет speed, затем шлёт OSD."""
    w = MainWindow()
    try:
        ab = w.player.get("audio-buffer")
        assert isinstance(ab, (int, float)) and ab == pytest.approx(0.04)
    finally:
        w.close()

    order = []
    fake = SimpleNamespace(
        bar=SimpleNamespace(dragging=False),
        edit_state=EditState(slows=[Segment(2.0, 5.0, 0.2)]),
        base_speed=1.0,
        _in_slow=1.0,
        _speed_factor=lambda t: 0.2,
        player=SimpleNamespace(
            set=lambda k, v: order.append(("set", k, v)),
            osd=lambda msg, ms=1200: order.append(("osd", msg)),
        ),
    )
    PlaybackController(fake)._apply_speed(2.1)
    assert order == [("set", "speed", 0.2), ("osd", "Slow motion  20%")]


def test_slow_entry_no_frame_skip_with_player_audio_buffer(tmp_path, ffmpeg, qapp):
    """При резком входе 1.0 -> 0.2 через Player (audio_buffer=0.04) кадры не проглатываются и avsync мал."""
    src = tmp_path / "slow_entry.mp4"
    subprocess.run(
        [ffmpeg, "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=30:duration=4",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", str(src)],
        check=True,
    )
    w = MainWindow()
    try:
        positions = []
        done = {"switched": False}

        def on_prop(name, val):
            if name != "time-pos" or val is None:
                return
            if val >= 1.5 and not done["switched"]:
                done["switched"] = True
                w.player.set("speed", 0.2)
            if 1.3 <= val <= 2.0:
                positions.append(float(val))

        w.player.prop_changed.connect(on_prop)
        w.open_files([str(src)])
        t0 = time.monotonic()
        while time.monotonic() - t0 < 3.0 and not w.duration:
            qapp.processEvents()
            time.sleep(0.01)
        w.player.seek_to(1.0)
        time.sleep(0.15)
        w.player.set("pause", False)
        t0 = time.monotonic()
        while time.monotonic() - t0 < 2.2:
            qapp.processEvents()
            if positions and positions[-1] >= 1.85:
                break
            time.sleep(0.005)
        assert len(positions) >= 8
        max_dt = max(positions[i] - positions[i - 1] for i in range(1, len(positions)))
        assert max_dt <= 0.05, f"Frame skip detected on slow entry: max_dt={max_dt:.4f}s"
    finally:
        w.close()


def test_reset_crop_resets_rotate_and_flip(make_window, media, qapp):
    """Кнопка Reset в карточке Frame сбрасывает не только кроп, но и поворот/отражение."""
    w = make_window()
    w.open_files([str(media / "1.mp4")])
    t0 = time.monotonic()
    while time.monotonic() - t0 < 3.0 and not w.duration:
        qapp.processEvents()
        time.sleep(0.01)
    w.toggle_edit()
    w.rotate_video()
    w.flip_video()
    assert w.edit_state.rotate == 90 and w.edit_state.hflip is True
    assert w.edit.crop_card.crop_reset_btn.isVisible()
    w.edit.crop_card.crop_reset_btn.click()
    assert w.edit_state.rotate == 0 and w.edit_state.hflip is False and w.edit_state.crop is None
    assert not w.edit.crop_card.crop_reset_btn.isVisible()


def test_insert_media_runs_dialog_after_menu_and_guards_stale_dir(make_window, media, qapp, monkeypatch):
    """insert_media вызывает insert_file только после закрытия RoundMenu, с проверкой каталога и _dialog_open."""
    from pathlib import Path
    from PySide6.QtWidgets import QFileDialog
    from silven.widgets import RoundMenu

    w = make_window()
    w.open_files([str(media / "1.mp4")])
    t0 = time.monotonic()
    while time.monotonic() - t0 < 3.0 and not w.duration:
        qapp.processEvents()
        time.sleep(0.01)
    w.toggle_edit()
    w.settings.setValue("insert_dir", r"Z:\__no_such_dir_silven_test__")
    events = []
    menu_active = {"in_exec": False}

    def fake_exec(self, *args, **kwargs):
        menu_active["in_exec"] = True
        events.append("menu_enter")
        act = self.actions()[0]
        menu_active["in_exec"] = False
        events.append("menu_exit")
        return act

    def fake_get_open(parent, caption, directory, flt):
        events.append(("dialog", menu_active["in_exec"], directory))
        assert menu_active["in_exec"] is False
        assert directory == str(Path.home())
        # Повторный вызов, пока диалог открыт, должен игнорироваться
        assert w._file_dialog_open is True
        w.insert_file(0.0)
        return "", ""

    monkeypatch.setattr(RoundMenu, "exec", fake_exec)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", fake_get_open)
    w.insert_media()
    assert events == ["menu_enter", "menu_exit", ("dialog", False, str(Path.home()))]
    assert w._file_dialog_open is False


def test_solo_direct_aid_no_frame_jump(make_window, ffmpeg, tmp_path, qapp):
    """Прослушивание одной дорожки без mix/clean переключает aid напрямую без lavfi-complex и скачка кадра."""
    src = tmp_path / "multi_track.mp4"
    subprocess.run(
        [ffmpeg, "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=30:duration=4",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
         "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=4",
         "-map", "0:v", "-map", "1:a", "-map", "2:a",
         "-c:v", "libx264", "-g", "30", "-preset", "ultrafast", "-c:a", "aac", str(src)],
        check=True,
    )
    w = make_window()
    w.cfg.set("export_audio", "all")
    w.open_files([str(src)])
    t0 = time.monotonic()
    while time.monotonic() - t0 < 3.0 and len(w._audio_tracks()) < 2:
        qapp.processEvents()
        time.sleep(0.01)
    tracks = w._audio_tracks()
    assert len(tracks) == 2
    first_id, second_id = tracks[0]["id"], tracks[1]["id"]
    w.set_audio_track(second_id)
    w.toggle_edit()
    w.player.set("pause", True)
    w.player.seek_to(2.8333)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 1.5:
        qapp.processEvents()
        if abs(w.now() - 2.8333) < 0.06:
            break
        time.sleep(0.01)
    time.sleep(0.05)
    qapp.processEvents()
    target_pos = w.now()

    seen = []
    w.player.prop_changed.connect(lambda k, v: seen.append(float(v)) if k == "time-pos" and v is not None else None)
    w.edit.mix_rows()[0].listen.setChecked(True)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 0.3:
        qapp.processEvents()
        time.sleep(0.01)
    assert not w.audio_mixer._lavfi and not w.player.get("lavfi-complex")
    assert w.player.get("aid") == first_id
    assert w._chosen_aid() == second_id

    w.edit.mix_rows()[0].listen.setChecked(False)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 0.3:
        qapp.processEvents()
        time.sleep(0.01)
    assert not w.audio_mixer._lavfi and not w.player.get("lavfi-complex")
    assert w.player.get("aid") == second_id
    assert w.audio_mixer._aid_before_mix is None
    assert all(abs(p - target_pos) < 0.08 for p in seen), f"Unexpected frame jump during solo toggle: {seen}"


def test_solo_preserves_selected_track_without_lavfi():
    """Unit-проверка _apply_audio_preview и _chosen_aid для прямого переключения соло."""
    calls = []
    state = {"aid": 2, "lavfi-complex": ""}

    def _get(k, d=None):
        return state.get(k, d)

    def _set(k, v):
        calls.append((k, v))
        state[k] = v

    fake = SimpleNamespace(
        idle=False,
        cfg=SimpleNamespace(export_audio="all"),
        audio_solo=None,
        audio_mix=[(True, 1.0), (True, 1.0)],
        audio_clean=[False, False],
        saving=SimpleNamespace(custom=None),
        _lavfi="",
        _aid_before_mix=None,
        now=lambda: 79.833,
        player=SimpleNamespace(get=_get, set=_set, seek_to=lambda p: calls.append(("seek_to", p))),
        _audio_tracks=lambda: [{"id": 1}, {"id": 2}, {"id": 3}],
        _preview_on=lambda: True,
    )
    mixer = AudioMixerController(fake)
    mixer.audio_tracks = fake._audio_tracks
    mixer.audio_mix = [(True, 1.0), (True, 1.0)]
    mixer.audio_clean = [False, False]

    mixer.audio_solo = 0
    mixer._apply_audio_preview()
    assert mixer._chosen_aid() == 2
    assert state["aid"] == 1
    assert ("seek_to", 79.833) not in calls
    assert not any(k == "lavfi-complex" for k, _ in calls)

    mixer.audio_solo = None
    mixer._apply_audio_preview()
    assert state["aid"] == 2
    assert mixer._aid_before_mix is None
