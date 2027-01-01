"""Тесты исправлений багов по ТЗ ai_silven.md:
1. _unorient_crop для 0°, 90°, 180°, 270°.
2. timeline() и _add_ramps() при соседстве с cuts.
3. join.plan() с target_mb (tmpdir в pass log) и faststart в can_copy.
4. join.same_tracks() с audio_mode="one" и фото-вставками.
5. CropOverlay.pixels() на крошечных размерах (1x1, 2x1) без отрицательных координат.
"""
from pathlib import Path
from PySide6.QtCore import QRectF

from silven import join
from silven.crop import CropOverlay
from silven.export import Job, Piece, Segment, timeline
from silven.window.cropping import _unorient_crop


def test_unorient_crop_rotations():
    """_unorient_crop переводит координаты кадрирования обратно в буфер mpv."""
    raw_w, raw_h = 1920, 1080
    crop = (10, 20, 100, 200)

    # 0°
    assert _unorient_crop(crop, raw_w, raw_h, 0) == (10, 20, 100, 200)
    assert _unorient_crop(crop, raw_w, raw_h, 360) == (10, 20, 100, 200)

    # 90°
    # ориентированный кадр (1080, 1920): rx = y, ry = raw_h - x - w, rw = h, rh = w
    c90 = _unorient_crop(crop, raw_w, raw_h, 90)
    assert c90 == (20, 1080 - 10 - 100, 200, 100)
    assert c90 == (20, 970, 200, 100)

    # 180°
    # rx = raw_w - x - w, ry = raw_h - y - h, rw = w, rh = h
    c180 = _unorient_crop(crop, raw_w, raw_h, 180)
    assert c180 == (1920 - 10 - 100, 1080 - 20 - 200, 100, 200)
    assert c180 == (1810, 860, 100, 200)

    # 270°
    # rx = raw_w - y - h, ry = x, rw = h, rh = w
    c270 = _unorient_crop(crop, raw_w, raw_h, 270)
    assert c270 == (1920 - 20 - 200, 10, 200, 100)
    assert c270 == (1700, 10, 200, 100)

    # граничные случаи
    assert _unorient_crop(None, raw_w, raw_h, 0) is None
    assert _unorient_crop(crop, 0, 1080, 0) is None
    assert _unorient_crop(crop, 1920, 0, 0) is None


def test_timeline_ramps_bordering_cuts():
    """Плавный разгон не должен пропадать, если соседний фрагмент был вырезан (keep=False)."""
    # Видео 0..20с: [0..5] 1.0x, [5..7] cut (keep=False), [7..12] 2.0x, [12..20] 1.0x
    job = Job(
        src="", dst="", start=0.0, end=20.0,
        cuts=[(5.0, 7.0)],
        slows=[Segment(7.0, 12.0, 2.0)],
        ramp=True,
        audio_index=0, fps=30.0,
    )
    tl = timeline(job)

    # Находим кусочки скорости 2.0x
    speed_pieces = [p for p in tl if p.keep and (p.s0 == 2.0 or p.s1 == 2.0)]
    assert len(speed_pieces) >= 2, f"Должны быть рампы вокруг 2.0x: {tl}"

    # Первый кусочек скорости должен разгоняться от 1.0 до 2.0 (ramp_in сработал через cut)
    first_speed = speed_pieces[0]
    assert first_speed.s0 == 1.0 and first_speed.s1 == 2.0, f"ramp_in не сработал: {first_speed}"

    # Последний кусочек скорости должен тормозить от 2.0 до 1.0 (ramp_out)
    last_speed = speed_pieces[-1]
    assert last_speed.s0 == 2.0 and last_speed.s1 == 1.0, f"ramp_out не сработал: {last_speed}"


def test_join_plan_target_mb_tmpdir_and_faststart(media, ffmpeg, tmp_path):
    """join.plan передаёт tmpdir в 2-pass лог-файлы и +faststart для can_copy в MP4."""
    p1 = join.piece_from_file(ffmpeg, str(media / "1.mp4"))
    p2 = join.piece_from_file(ffmpeg, str(media / "2.mp4"))
    sigs = [join.probe(ffmpeg, p.path)["signature"] for p in [p1, p2]]

    # 1. Сжатие под размер (2-pass): проверяем передачу tmpdir в вызовы _video_codec
    custom_tmp = tmp_path / "custom_tmp"
    custom_tmp.mkdir()
    out_target = Job(src="", dst=str(tmp_path / "out_target.mp4"), start=0, end=0, target_mb=1.0)
    pl_2pass = join.plan(ffmpeg, [p1, p2], join.JoinOptions(), out_target, str(custom_tmp))
    assert len(pl_2pass.commands) == 2, "Для target_mb должно быть 2 прохода"

    cmd1 = " ".join(pl_2pass.commands[0])
    cmd2 = " ".join(pl_2pass.commands[1])
    assert str(custom_tmp) in cmd1, f"cmd1 должен содержать путь к tmpdir: {cmd1}"
    assert str(custom_tmp) in cmd2, f"cmd2 должен содержать путь к tmpdir: {cmd2}"

    # 2. can_copy (склейка без перекодирования) для .mp4 должна содержать +faststart
    out_copy = Job(src="", dst=str(tmp_path / "out_copy.mp4"), start=0, end=0)
    pl_copy = join.plan(ffmpeg, [p1, p2], join.JoinOptions(), out_copy, str(custom_tmp), signatures=sigs)
    assert len(pl_copy.commands) == 1
    cmd_copy = " ".join(pl_copy.commands[0])
    assert "-movflags" in cmd_copy and "+faststart" in cmd_copy, f"can_copy mp4 должен иметь +faststart: {cmd_copy}"


def test_join_same_tracks_audio_mode_one(media, ffmpeg):
    """same_tracks считает эффективные дорожки (1 при audio_mode='one' -> 0 multi-tracks) и терпит фото-вставки."""
    p1 = join.piece_from_file(ffmpeg, str(media / "1.mp4"))
    p2 = join.piece_from_file(ffmpeg, str(media / "2.mp4"))
    p1.audio_count = 2
    p2.audio_count = 2
    p1.audio_mode = "all"
    p2.audio_mode = "all"

    # При audio_mode="all" и 2 дорожках у обоих видео same_tracks возвращает 2
    assert join.same_tracks([p1, p2]) == 2

    # Добавляем фото-вставку — фото не мешает определению многодорожечности
    ph = join.JoinPiece(kind="photo", path=str(media / "photos" / "2.png"), size=[800, 500], seconds=2)
    assert join.same_tracks([p1, p2, ph]) == 2

    # С audio_mode="one" эффективное число дорожек куска = 1, поэтому разделять на несколько нельзя (возвращает 0)
    p1.audio_mode = "one"
    p2.audio_mode = "one"
    assert join.same_tracks([p1, p2]) == 0
    assert join.same_tracks([p1, p2, ph]) == 0


def test_crop_overlay_pixels_small_size(qapp):
    """CropOverlay.pixels() не должен возвращать отрицательные координаты на 1x1 или повреждённых файлах."""
    from PySide6.QtWidgets import QWidget
    parent = QWidget()
    overlay = CropOverlay(parent)

    # 1x1
    overlay.src_size = (1, 1)
    overlay.norm = QRectF(0.0, 0.0, 1.0, 1.0)
    x, y, w, h = overlay.pixels()
    assert x >= 0, f"x должен быть >= 0, получили {x}"
    assert y >= 0, f"y должен быть >= 0, получили {y}"
    assert w >= 2 and h >= 2

    # 2x1
    overlay.src_size = (2, 1)
    overlay.norm = QRectF(0.5, 0.0, 0.5, 1.0)
    x, y, w, h = overlay.pixels()
    assert x >= 0, f"x должен быть >= 0, получили {x}"
    assert y >= 0, f"y должен быть >= 0, получили {y}"

    # 0x0
    overlay.src_size = (0, 0)
    overlay.norm = QRectF(0.0, 0.0, 1.0, 1.0)
    x, y, w, h = overlay.pixels()
    assert x >= 0 and y >= 0
