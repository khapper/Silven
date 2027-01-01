"""Крайние случаи сохранения: весь клип на одной скорости, GIF со стабилизацией,
MP3 после «No audio», Custom без правок монтажа."""
import re
import subprocess
import tempfile
from pathlib import Path

import pytest
from conftest import until, _ffmpeg
from test_editing import _two_track_video
from test_player import open_video

from silven import join
from silven.export import Job, Segment, audio_outputs, available_filters, plan


def _encode(job):
    exe = _ffmpeg() or "ffmpeg"
    pl = plan(exe, job)
    wd = tempfile.mkdtemp()
    for cmd in pl.commands:
        r = subprocess.run(cmd, cwd=wd, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-800:]
    return pl


def _duration(path):
    exe = _ffmpeg() or "ffmpeg"
    out = subprocess.run([exe, "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    return int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3]), out


@pytest.fixture(scope="module")
def src(ffmpeg, tmp_path_factory):
    return _two_track_video(ffmpeg, tmp_path_factory.mktemp("edge") / "two.mp4")


@pytest.mark.parametrize("slows,ramp", [
    ([Segment(1.0, 3.0, 0.5)], False),   # весь клип отмечен на 50 %
    ([Segment(0.0, 5.0, 0.5)], True),    # обрезка целиком внутри участка
    ([Segment(1.0, 3.0, 2.0)], False),   # ускорение на весь клип
])
def test_whole_clip_at_one_speed(src, tmp_path, slows, ramp):
    job = Job(src=str(src), dst=str(tmp_path / "out.mp4"), start=1.0, end=3.0, fps=30,
              src_size=(320, 240), audio_count=2, audio_index=0, slows=slows, ramp=ramp)
    _encode(job)
    dur, _ = _duration(tmp_path / "out.mp4")
    assert abs(dur - 2.0 / slows[0].speed) < 0.15, dur


def test_join_piece_at_one_speed(ffmpeg, src, tmp_path):
    p = join.piece_from_file(ffmpeg, str(src))
    p.start, p.end, p.slows = 1.0, 3.0, [[1.0, 3.0, 0.5]]
    p.ramp = False
    out = Job(src="", dst=str(tmp_path / "join.mp4"), start=0, end=0)
    pl = join.plan(ffmpeg, [p, join.piece_from_file(ffmpeg, str(src))], join.JoinOptions(), out,
                   str(tmp_path))
    wd = tempfile.mkdtemp()
    for cmd in pl.commands:
        r = subprocess.run(cmd, cwd=wd, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-800:]
    assert abs(_duration(tmp_path / "join.mp4")[0] - (4 + 6)) < 0.2


def test_gif_with_stabilization(ffmpeg, src, tmp_path):
    if "vidstabdetect" not in available_filters(ffmpeg):
        pytest.skip("в этом ffmpeg нет vidstab")
    job = Job(src=str(src), dst=str(tmp_path / "out.gif"), start=0, end=2, fps=30,
              src_size=(320, 240), fmt="gif", stabilize=True)
    pl = _encode(job)
    assert len(pl.commands) == 2 and "vidstabdetect" in " ".join(pl.commands[0])
    assert (tmp_path / "out.gif").stat().st_size > 0


def test_mp3_ignores_no_audio_switch(src, tmp_path):
    job = Job(src=str(src), dst=str(tmp_path / "out.mp3"), start=0, end=2, fps=30,
              src_size=(320, 240), fmt="mp3", mute=True, audio_count=2, audio_index=0)
    assert audio_outputs(job) == [0]
    _encode(job)
    assert "Audio: mp3" in _duration(tmp_path / "out.mp3")[1]
    job.fmt = "mp4"
    assert audio_outputs(job) == [], "в MP4 «No audio» по-прежнему убирает звук"


def test_custom_without_edits_is_not_a_plain_copy(make_window, media, tmp_path):
    w = make_window()
    w.cfg.set("clips_dir", str(tmp_path))
    open_video(w, media / "1.mp4")
    src = Path(w.current_path)
    assert w._plain_copy(w._make_job(src, src)), "без правок и Custom — просто копия"
    w.apply_custom({"denoise": "light"}, "mp4", "one", False)
    assert not w._plain_copy(w._make_job(src, src))
    w.save_copy()
    assert until(lambda: w.saving.last_saved is not None and not w.exporter.running, 30_000)
    assert w.saving.last_saved.read_bytes() != src.read_bytes(), "файл пересобран, а не скопирован"
    # «Replace Original» больше не говорит «Nothing to change»
    osd = []
    w.player.osd = lambda text, ms=1200: osd.append(text)
    w.cfg.set("confirm_replace", False)
    w._replace_risk_ok = lambda s, j: False  # до самой замены не доходим
    w.replace_original()
    assert not any("Nothing to change" in t for t in osd)


def test_cut_to_the_end_leaves_no_frozen_frame(src, tmp_path):
    """Вырез до конца клипа: видео не тянет последний кадр на длину выреза.
    Без звука — длина файла и есть длина видео (ffprobe не нужен)."""
    job = Job(src=str(src), dst=str(tmp_path / "out.mp4"), start=0, end=6, fps=30,
              src_size=(320, 240), audio_count=2, audio_index=0, cuts=[(4.0, 6.0)], mute=True)
    _encode(job)
    assert abs(_duration(tmp_path / "out.mp4")[0] - 4.0) < 0.1


def test_two_pass_with_cut_at_start(src, tmp_path):
    """Сжатие под размер с вырезом в начале: оба прохода видят одни и те же кадры
    (раньше x264 во втором проходе падал или зависал)."""
    job = Job(src=str(src), dst=str(tmp_path / "out.mp4"), start=0.85, end=5.66, fps=30,
              src_size=(320, 240), audio_count=2, audio_index=0, cuts=[(0.5, 1.13)], target_mb=3)
    _encode(job)


@pytest.mark.parametrize("slows,start,end", [
    ([Segment(3.0, 3.1, 0.25)], 0, 6),    # участок короче минимума
    ([Segment(0.0, 2.0, 8.0)], 1.97, 6),  # In почти на краю участка — обрезок 30 мс
    ([Segment(5.98, 8.0, 2.0)], 0, 6),    # Out почти на краю участка — обрезок 20 мс
])
def test_tiny_speed_remnant_plays_at_normal_speed(src, tmp_path, slows, start, end):
    job = Job(src=str(src), dst=str(tmp_path / "out.mp4"), start=start, end=end, fps=30,
              src_size=(320, 240), audio_count=2, audio_index=0, slows=slows)
    _encode(job)
    assert abs(_duration(tmp_path / "out.mp4")[0] - (end - start)) < 0.1
