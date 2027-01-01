"""Сжатие под размер: выбор кадра и частоты, кодеки H.264 / H.265 / AV1,
попадание в лимит, повтор при перелёте, настройки."""
import re
import subprocess
from pathlib import Path

import pytest
from conftest import until

from silven import export
from silven.export import (
    ENCODERS, Exporter, Job, audio_kbps_for_retry, audio_outputs, available_encoders, plan,
    retry_scale, target_plan,
)

MB = 1024 * 1024


def game_job(mb, dur=180.0, **kw):
    """Как в жизни: 3 минуты 1080p60 со звуком."""
    return Job(src="in.mp4", dst="out.mp4", start=0.0, end=dur, fps=60.0,
               src_size=(1920, 1080), target_mb=mb, **kw)


# --- выбор разрешения и частоты -----------------------------------------------------
def test_80mb_game_clip_keeps_60fps():
    """Случай из жизни: 80 МБ на 3 минуты 1080p60 — раньше выходило 720p30."""
    h, fps, video, audio = target_plan(game_job(80))
    assert (h, fps) == (720, 60)
    assert 3.3e6 < video < 3.5e6 and audio == 128_000


def test_priority_decides_what_to_give_up():
    # 50 МБ: на 720p60 уже не хватает
    assert target_plan(game_job(50, fit_priority="motion"))[:2] == (540, 60)
    assert target_plan(game_job(50, fit_priority="detail"))[:2] == (720, 30)


def test_frame_rate_cap_and_odd_rates():
    assert target_plan(game_job(80, fit_fps=30))[1] == 30
    job = game_job(20)  # совсем мало: и кадр меньше, и частота вдвое
    job.fps = 50
    assert target_plan(job)[1] == 25
    slow = game_job(400)  # исходник 24 к/с — частоту не трогаем
    slow.fps = 24
    assert target_plan(slow)[:2] == (1080, 24)


def test_better_codecs_need_fewer_bits():
    assert target_plan(game_job(110, codec="h264"))[0] == 720
    assert target_plan(game_job(110, codec="av1"))[0] == 1080


def test_audio_bitrate_and_retry_scale():
    base = target_plan(game_job(80))[2]
    assert target_plan(game_job(80, audio_kbps=64))[2] == pytest.approx(base + 64_000)
    assert target_plan(game_job(80, bitrate_scale=0.9))[2] == pytest.approx(base * 0.9)


def test_too_long_for_the_limit():
    with pytest.raises(ValueError, match="Too long"):
        target_plan(game_job(1, dur=600))


# --- несколько звуковых дорожек под лимитом -------------------------------------------
def obs_job(mb, dur=60.0, **kw):
    """Запись OBS: три дорожки (Game, Mic, Discord), все уходят в клип."""
    return Job(src="in.mkv", dst="out.mp4", start=0.0, end=dur, fps=30.0,
               src_size=(1920, 1080), target_mb=mb, audio_index=0, audio_count=3,
               audio_mode="all", audio_kbps=128, **kw)


def _estimate(job, height, fps, video, per_track):
    """Размер, если видео держит битрейт, а звук пишется на каждую дорожку."""
    tracks = len(audio_outputs(job))
    return (video + per_track * tracks) / 8 * job.end


def test_all_tracks_fit_the_size_limit():
    """Каждая выходная дорожка получает свой -b:a: звук в бюджете считается на дорожку."""
    job = obs_job(10)
    h, fps, video, per_track = target_plan(job)
    assert per_track == 128_000, "битрейт из настроек, пока влезает"
    assert _estimate(job, h, fps, video, per_track) <= 10 * MB * 0.96
    pass2 = " ".join(plan("ffmpeg", job).commands[-1])
    assert f"-b:a {int(per_track) // 1000}k" in pass2
    assert pass2.count("-map [a") == 3, "три дорожки на выходе"


def test_all_tracks_squeeze_audio_before_giving_up():
    """Лимит мал: сначала ужимается звук (а не «не влезает»), видео остаётся живым."""
    job = obs_job(6, dur=120)  # 6 МБ на две минуты и три дорожки
    h, fps, video, per_track = target_plan(job)
    assert per_track < 128_000, "звук подрезан, чтобы влезло"
    assert video >= 120_000, "видео не ушло в минус"
    pass2 = " ".join(plan("ffmpeg", job).commands[-1])
    assert f"-b:a {int(per_track) // 1000}k" in pass2


def test_retry_converges_with_many_tracks():
    """Перелёт из-за звука: повтор урезает звук и видео, а не уходит в ноль."""
    job = obs_job(10)
    limit = 10 * MB
    size = int(limit * 1.5)  # вышел в полтора раза больше
    for _ in range(2):  # MAX_TRIES
        job.audio_kbps = audio_kbps_for_retry(job, size)
        job.bitrate_scale = retry_scale(job, size)
        h, fps, video, per_track = target_plan(job)
        size = int(_estimate(job, h, fps, video, per_track))
        assert video > 0 and size <= limit, (video, size / MB)


def test_retry_shrinks_by_the_overshoot():
    """Один трек: первый повтор урезает на отношение «лимит / что вышло»."""
    job = game_job(1, dur=8)  # 1 МБ
    _, _, video0, audio0 = target_plan(job)
    job.audio_kbps = audio_kbps_for_retry(job, int(1.1 * MB))
    job.bitrate_scale = retry_scale(job, int(1.1 * MB))
    assert job.bitrate_scale == pytest.approx(1 / 1.1 * 0.97, rel=1e-3)
    # звук на одной дорожке не меняется, видео урезано ровно на перелёт (не в разы)
    _, _, video1, audio1 = target_plan(job)
    assert audio1 == audio0 and video1 == pytest.approx(video0 / 1.1 * 0.97, rel=1e-3)


# --- команды для каждого кодировщика -------------------------------------------------
def _cmds(job, encoder):
    job.encoder = encoder
    return [" ".join(c) for c in plan("ffmpeg", job).commands]


def test_encoder_arguments():
    j = game_job(80, codec="h264", fit_speed="quality", audio_kbps=96)
    p1, p2 = _cmds(j, "libx264")
    assert "-preset slow" in p1 and "-pass 1" in p1 and "-pass 2" in p2 and "-b:a 96k" in p2
    assert "fps=60" in p2 and "scale=-2:720" in p2

    j = game_job(80, codec="hevc", fit_speed="best")
    p1, p2 = _cmds(j, "libx265")
    assert "-preset slower" in p1 and "pass=1:stats=silven-x265.log" in p1 and "pass=2" in p2
    assert "hvc1" in p2

    j = game_job(80, codec="av1", fit_speed="quality")
    p1, p2 = _cmds(j, "libsvtav1")
    assert "-c:v libsvtav1 -preset 6" in p1 and "-pass 2" in p2
    p1, p2 = _cmds(j, "libaom-av1")
    assert "-cpu-used 5" in p1 and "-row-mt 1" in p1

    # без лимита — качество (CRF) в шкале своего кодека, скорость — из обычных настроек
    j = Job(src="in.mp4", dst="out.mp4", start=0, end=10, fps=30, src_size=(1280, 720),
            codec="av1", crf=18, preset="veryfast")
    (only,) = _cmds(j, "libsvtav1")
    assert "-crf 28" in only and "-preset 10" in only
    j.codec = "hevc"
    (only,) = _cmds(j, "libx265")
    assert "-crf 23" in only


# --- настоящее кодирование: лимит соблюдается ----------------------------------------
@pytest.fixture(scope="module")
def busy_clip(ffmpeg, tmp_path_factory):
    """Тяжёлый для сжатия ролик: шум меняется каждый кадр, 60 к/с, со звуком."""
    path = tmp_path_factory.mktemp("compress") / "busy.mp4"
    subprocess.run([ffmpeg, "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=60,noise=alls=12:allf=t",
                    "-f", "lavfi", "-i", "sine=frequency=440",
                    "-t", "4", "-c:v", "libx264", "-crf", "12", "-preset", "ultrafast",
                    "-c:a", "aac", str(path)], check=True)
    return path


def _probe(ffmpeg, path):
    info = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)],
                          capture_output=True, text=True).stderr
    m = re.search(r"Video: (\w+).*?, (\d+)x(\d+).*?, ([\d.]+) fps", info)
    return m.group(1), int(m.group(3)), float(m.group(4))


@pytest.mark.slow
@pytest.mark.parametrize("codec,encoder", [("h264", "libx264"), ("hevc", "libx265"),
                                           ("av1", "libsvtav1"), ("av1", "libaom-av1")])
def test_real_encode_fits_the_limit(qapp, ffmpeg, busy_clip, tmp_path, codec, encoder):
    if encoder not in available_encoders(ffmpeg):
        pytest.skip(f"в этом ffmpeg нет {encoder}")
    dst = tmp_path / f"{encoder}.mp4"
    job = Job(src=str(busy_clip), dst=str(dst), start=0, end=4, fps=60, src_size=(640, 360),
              target_mb=0.5, codec=codec, encoder=encoder, fit_speed="fast")
    pl = plan(ffmpeg, job)
    e = Exporter()
    done = []
    e.finished.connect(lambda ok, msg: done.append((ok, msg)))
    e.start(pl.commands, pl.duration, str(dst))
    assert until(lambda: bool(done), 240_000), "кодирование не закончилось"
    assert done[0][0], done[0][1]
    size = dst.stat().st_size
    # в лимит (с запасом на повтор, если чуть перелетит) и бюджет использован, а не выброшен
    assert 0.4 * MB < size <= 0.5 * MB * 1.05, size / MB  # SVT-AV1 недобирает ≈10 %
    name, height, fps = _probe(ffmpeg, dst)
    assert name == {"h264": "h264", "hevc": "hevc", "av1": "av1"}[codec]
    assert fps == 60


# --- повтор, если файл всё же вышел больше лимита -------------------------------------
@pytest.mark.parametrize("switch_file", [False, True])
def test_copy_completion_leaves_new_edits_unsaved(make_window, media, tmp_path, switch_file):
    from test_player import open_video

    w = make_window()
    src = media / "1.mp4"
    open_video(w, src)
    w.edit_state.trim_in = 0.1
    snapshot = w.edit_state.snapshot()
    w.saving.export_ctx = {
        "mode": "copy", "src": src, "dst": tmp_path / "copy.mp4", "snapshot": snapshot,
    }

    if switch_file:
        w.current_path = str(tmp_path / "different.mp4")
    w.edit_state.trim_in = 0.2
    w._export_finished(True, "")

    assert w.edit_state.has_unsaved()
    assert w.edit_state.saved_snapshot == (None if switch_file else snapshot)


def test_replace_completion_does_not_stop_another_clip(make_window, media, tmp_path, monkeypatch):
    from test_player import open_video

    w = make_window()
    src = media / "1.mp4"
    open_video(w, src)
    w.saving.export_ctx = {"mode": "replace", "src": src}
    ctx = w.saving.export_ctx
    w.current_path = str(tmp_path / "different.mp4")
    commands, replacements = [], []
    monkeypatch.setattr(w.player, "cmd", lambda *args: commands.append(args))
    monkeypatch.setattr(w.saving, "_finish_replace", replacements.append)

    w._export_finished(True, "")

    assert commands == []
    assert replacements == [ctx]
    assert not w.saving.swapping


def test_too_big_file_is_encoded_again(make_window, media, tmp_path, monkeypatch):
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    w._show_edit()
    out = tmp_path / "clip.mp4"
    out.write_bytes(b"x" * int(1.1 * MB))  # вышло 1.1 МБ при лимите 1 МБ
    job = w._make_job(media / "1.mp4", out)
    job.target_mb = 1
    started = []
    monkeypatch.setattr(w.exporter, "start", lambda cmds, dur, dst: started.append(dst))
    ctx = {"mode": "copy", "dst": out, "out": out, "job": job, "tries": 0,
           "src": media / "1.mp4", "snapshot": w.edit_state.snapshot()}
    w.saving.export_ctx = ctx
    w._export_finished(True, "")
    assert started == [str(out)] and w.saving.export_ctx is ctx and ctx["tries"] == 1
    assert job.bitrate_scale == pytest.approx(1 / 1.1 * 0.97, rel=1e-3)
    # после двух повторов — сохраняем как есть и честно пишем, что больше лимита
    ctx["tries"] = 2
    w.saving.export_ctx = ctx
    w._export_finished(True, "")
    assert len(started) == 1 and w.saving.export_ctx is None
    assert "over the 1 MB limit" in w.edit.notice.detail.text()


# --- настройки -----------------------------------------------------------------------
def test_settings_offer_only_codecs_ffmpeg_has(make_window, monkeypatch):
    from silven import media
    from silven.export import ffmpeg_graph
    from silven.settings_ui import SettingsDialog

    w = make_window()
    monkeypatch.setattr(media, "find_ffmpeg", lambda lib: "ffmpeg")
    monkeypatch.setattr(ffmpeg_graph, "available_encoders", lambda ff: frozenset({"libx264", "libaom-av1"}))
    d = SettingsDialog(w.cfg, w)
    model = d.codec.model()
    enabled = {d.codec.itemData(i): model.item(i).isEnabled() for i in range(d.codec.count())}
    assert enabled == {"h264": True, "hevc": False, "av1": True}
    d.codec.setCurrentIndex(d.codec.findData("av1"))
    hint = d.codec.parentWidget().hint.text()
    assert "CPU encoding can be slow" in hint
    d.fit_priority.setCurrentIndex(d.fit_priority.findData("detail"))
    d.fit_fps.setCurrentIndex(d.fit_fps.findData(30))
    d.fit_speed.setCurrentIndex(d.fit_speed.findData("best"))
    d.fit_audio.setCurrentIndex(d.fit_audio.findData(96))
    d._save()
    c = w.cfg
    assert (c.codec, c.fit_priority, c.fit_fps, c.fit_speed, c.fit_audio_kbps) == \
        ("av1", "detail", 30, "best", 96)
    job = w._make_job(Path("a.mp4"), Path("b.mp4"))
    assert (job.codec, job.fit_priority, job.fit_fps, job.fit_speed, job.audio_kbps) == \
        ("av1", "detail", 30.0, "best", 96)


def test_missing_codec_is_explained(make_window, media, monkeypatch, tmp_path):
    from test_player import open_video

    w = make_window()
    open_video(w, media / "1.mp4")
    w.cfg.set("codec", "av1")
    w.cfg.set("clips_dir", str(tmp_path))
    monkeypatch.setattr(w, "_encoder", lambda codec: "")
    w.mark_in()  # есть правка — нужно перекодировать
    w.save_copy()
    assert not w.exporter.running
    assert "can’t encode AV1" in w.edit.notice.detail.text()


def test_default_encoder_is_the_fast_one():
    assert ENCODERS["av1"][0] == "libsvtav1"
