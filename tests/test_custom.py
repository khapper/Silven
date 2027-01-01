"""Окно Custom, улучшения картинки и звука, очистка голоса на дорожках."""
import subprocess
from pathlib import Path

import pytest
from conftest import until, wait
from test_editing import _two_track_video
from test_player import open_video

from silven.export import (
    Exporter, Job, available_encoders, available_filters, copy_blocker, estimate_seconds, needs_reencode,
    plan, target_plan,
)


def job(**kw):
    base = dict(src="in.mp4", dst="out.mp4", start=0.0, end=60.0, fps=60.0, src_size=(1920, 1080))
    base.update(kw)
    return Job(**base)


def cmds(j, encoder="libx264"):
    j.encoder = encoder
    return [" ".join(c) for c in plan("ffmpeg", j).commands]


# --- команды ffmpeg -----------------------------------------------------------------
def test_video_filters_in_the_right_order():
    j = job(height=720, out_fps=30, denoise="light", sharpen=True, stabilize=True)
    detect, encode = cmds(j)
    assert "vidstabdetect" in detect and "result=silven-stab.trf" in detect and "scale" not in detect
    order = [encode.index(x) for x in ("vidstabtransform=input=silven-stab.trf", "scale=-2:720",
                                       "hqdn3d", "cas=0.4", "fps=30")]
    assert order == sorted(order), "стабилизация → размер → шумодав → резкость → частота"
    assert "format=yuv420p[" in encode, "H.264 — 8 бит"
    (only,) = cmds(job(codec="av1", denoise="strong", ten_bit=True), "libsvtav1")
    assert "nlmeans" in only and "yuv420p10le" in only
    (only,) = cmds(job(codec="av1", ten_bit=False), "libsvtav1")
    assert "yuv420p10le" not in only
    (only,) = cmds(job(ten_bit=True))
    assert "yuv420p10le" not in only, "10-битный H.264 мало что проигрывает — не делаем"


def test_fixed_size_and_rate_are_kept_even_when_tight():
    j = job(target_mb=10, height=1080, out_fps=60)
    h, fps, _, _ = target_plan(j)
    assert (h, fps) == (1080, 60), "задано руками — держим, окно предупредит"
    assert target_plan(job(target_mb=10, height=480))[0] == 480
    assert target_plan(job(target_mb=200, out_fps=30))[1] == 30
    # без лимита — тоже: меньше кадр и частота
    (only,) = cmds(job(height=720, out_fps=30))
    assert "scale=-2:720" in only and "fps=30" in only
    (only,) = cmds(job(height=2160))  # больше исходника не делаем
    assert "scale=" not in only


def test_voice_cleanup_and_loudness_in_audio_graph():
    two = dict(audio_count=2, audio_index=0, audio_meta=[("", "Game"), ("", "Mic")])
    (only,) = cmds(job(audio_mode="mix", voice_clean=[False, True], audio_volumes=[1.0, 0.5], **two))
    assert "[0:a:1]aresample=async=1:first_pts=0,highpass=f=80,afftdn=nf=-25,volume=0.500[mx1]" in only
    assert "[0:a:0]aresample=async=1:first_pts=0[mx0]" in only and "amix=inputs=2" in only
    (only,) = cmds(job(audio_mode="all", voice_clean=[False, True], loudnorm=True, **two))
    assert "[0:a:1]aresample=async=1:first_pts=0,highpass" in only and only.count("loudnorm=") == 2, "громкость — каждой дорожке"
    assert "[a0raw]loudnorm" in only and "-map [a0]" in only
    (only,) = cmds(job(voice_clean=[True], loudnorm=True))
    assert "[0:a:0]aresample=async=1:first_pts=0,highpass=f=80,afftdn=nf=-25" in only and "aresample=48000" in only


def test_mkv_audio_delay_preserved_on_reencode(ffmpeg, tmp_path):
    """MKV с положительным стартовым PTS звука (+400 мс) сохраняет задержку при перекодировании."""
    src = tmp_path / "delayed.mkv"
    dst = tmp_path / "out.mp4"
    flags = 0x08000000 if __import__("sys").platform == "win32" else 0
    # Видео начинается с 0.0 с, звук (синус 440 Гц) — с +0.40 с
    subprocess.run([
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=25:duration=2",
        "-itsoffset", "0.4", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.6",
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
        str(src),
    ], check=True, creationflags=flags)

    j = Job(src=str(src), dst=str(dst), start=0.0, end=2.0, fps=25.0, src_size=(160, 120),
            rotate=90, audio_index=0, audio_count=1)
    pl = plan(ffmpeg, j, str(tmp_path))
    for cmd in pl.commands:
        subprocess.run(cmd, check=True, cwd=str(tmp_path), creationflags=flags)

    # Проверяем, что первые ~300 мс звука — тишина, а синус начинается около 400 мс
    res = subprocess.run([
        ffmpeg, "-hide_banner", "-i", str(dst),
        "-af", "silencedetect=noise=-40dB:d=0.15", "-f", "null", "-",
    ], capture_output=True, text=True, check=True, creationflags=flags)
    import re
    m = re.search(r"silence_end:\s*([\d.]+)", res.stderr)
    assert m is not None, f"Audio delay was lost (no leading silence):\n{res.stderr}"
    silence_end = float(m.group(1))
    assert 0.28 <= silence_end <= 0.55, f"Unexpected audio start {silence_end:.3f}s"


def test_mp3_bitrate():
    (only,) = cmds(job(fmt="mp3", mp3_kbps=320))
    assert "-b:a 320k" in only and "-q:a" not in only
    (only,) = cmds(job(fmt="mp3"))
    assert "-q:a 2" in only


def test_fast_trim_is_skipped_with_custom_choices():
    plain = job(copy=True)
    assert not needs_reencode(plain)
    # кодек из настроек обрезке без перекодирования не мешает — только выбранный в Custom
    assert not needs_reencode(job(copy=True, codec="av1"))
    for kw, why in ((dict(codec="av1", codec_forced=True), "AV1"), (dict(height=720), "size"),
                    (dict(denoise="light"), "enhancements"), (dict(voice_clean=[True]), "enhancements")):
        j = job(copy=True, **kw)
        assert needs_reencode(j) and why in copy_blocker(j)


def test_time_estimate_is_sane():
    fast = estimate_seconds(job(target_mb=80, fit_speed="fast"))
    best = estimate_seconds(job(target_mb=80, fit_speed="best"))
    assert 0 < fast < best
    assert estimate_seconds(job(denoise="strong")) > estimate_seconds(job()) * 2
    aom = job(codec="av1", encoder="libaom-av1", target_mb=80)
    svt = job(codec="av1", encoder="libsvtav1", target_mb=80)
    assert estimate_seconds(aom) > estimate_seconds(svt) * 3


# --- настоящее кодирование со всеми улучшениями -----------------------------------------
@pytest.mark.slow
def test_real_encode_with_everything(qapp, ffmpeg, tmp_path):
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")
    encs, filters = available_encoders(ffmpeg), available_filters(ffmpeg)
    codec, enc = ("av1", "libsvtav1") if "libsvtav1" in encs else ("h264", "libx264")
    j = Job(src=str(src), dst=str(tmp_path / "out.mp4"), start=0, end=6, fps=30,
            src_size=(320, 240), audio_count=2, audio_index=0, audio_mode="mix",
            codec=codec, encoder=enc, denoise="light", sharpen=True, ten_bit=True,
            stabilize="vidstabdetect" in filters, loudnorm=True, voice_clean=[False, True],
            target_mb=0.4, fit_speed="fast")
    pl = plan(ffmpeg, j)
    e = Exporter()
    done = []
    e.finished.connect(lambda ok, msg: done.append((ok, msg)))
    e.start(pl.commands, pl.duration, j.dst)
    assert until(lambda: bool(done), 120_000)
    assert done[0][0], done[0][1]
    info = subprocess.run([ffmpeg, "-hide_banner", "-i", j.dst], capture_output=True, text=True).stderr
    assert "Audio:" in info and ("yuv420p10le" in info) == (codec == "av1")


# --- окно Custom ------------------------------------------------------------------------
@pytest.fixture
def win(make_window, media):
    w = make_window()
    open_video(w, media / "1.mp4")
    w._show_edit()
    wait(200)
    return w


def pick(combo, value):
    i = combo.findData(value)
    assert i >= 0, (value, [combo.itemData(k) for k in range(combo.count())])
    combo.setCurrentIndex(i)


def test_custom_apply_persists_and_resets(win, media):
    from silven.exportdialog import ExportDialog

    d = ExportDialog(win)
    pick(d.codec, "hevc")
    pick(d.size, 30)
    pick(d.denoise, "light")
    d.sharpen.setChecked(True)
    d._apply()
    assert win.saving.custom["codec"] == "hevc" and win.saving.custom["target_mb"] == 30
    assert win.edit.target_text().startswith("Custom: H.265")
    j = win._make_job(Path("a.mp4"), Path("b.mp4"))
    assert (j.codec, j.target_mb, j.denoise, j.sharpen) == ("hevc", 30, "light", True)
    vf = str(win.player.get("vf"))
    assert "hqdn3d" in vf and "cas" in vf, f"предпросмотр в плеере: {vf}"
    # другой файл — Custom остаётся
    win.open_files([str(media / "2.mp4")])
    assert until(lambda: (win.current_path or "").endswith("2.mp4") and win.duration > 0)
    wait(200)
    assert win.saving.custom is not None and win.edit.target_text().startswith("Custom")
    # «Reset to settings»
    win.edit.reset_custom()
    assert win.saving.custom is None and "hqdn3d" not in str(win.player.get("vf"))
    assert win.edit.target_text() == "Size: original"
    assert not win.edit.can_reset_custom()


def test_choosing_a_preset_ends_custom(win):
    win.apply_custom({"codec": "av1", "target_mb": 25}, "mp4", "one", False)
    assert win.edit.target_text().startswith("Custom")
    win.edit.select_target(10)
    assert win.saving.custom is None and win.cfg.target_mb == 10
    assert win.edit.target_text() == "Max 10 MB"


def test_dialog_follows_the_limit_until_touched(win):
    from silven.exportdialog import ExportDialog

    d = ExportDialog(win)
    assert d.speed.currentData() == "fast" and d.audio_kbps.currentData() == 192
    pick(d.size, 10)
    assert d.speed.currentData() == "quality" and d.audio_kbps.currentData() == 128
    assert not d.quality.isEnabled() and d.priority.isEnabled()
    pick(d.speed, "best")  # выбрал руками — дальше не подстраиваем
    pick(d.size, 0)
    assert d.speed.currentData() == "best"


def test_dialog_warnings_and_summary(win, monkeypatch):
    from silven.export import ffmpeg_graph
    from silven.exportdialog import ExportDialog

    monkeypatch.setattr(ffmpeg_graph, "available_filters", lambda ff: frozenset({"hqdn3d"}))
    d = ExportDialog(win)
    assert not d.stabilize.isEnabled(), "нет vidstab в ffmpeg"
    pick(d.size, -1)
    d.size_mb.setValue(0.5)
    pick(d.rate, 0)
    assert "≤ 0.5 MB" in d.summary.text() and "to save" in d.summary.text()
    # 1 МБ на 8 с и 10-битный AV1 ... — задали кадр руками, а бит мало
    if d.height.findData(240) >= 0:
        pick(d.height, 240)
    pick(d.denoise, "strong")
    assert "too slow to preview" in d.warning.text()
    pick(d.size, -1)
    d.size_mb.setValue(0.1)
    assert "Too long" in d.warning.text() and d.warning.property("bad") == "true"


def test_format_and_audio_are_shared_with_the_panel(win):
    from silven.exportdialog import ExportDialog

    d = ExportDialog(win)
    pick(d.fmt, "gif")
    assert d.video_sec[1].isHidden() and not d.gif_sec[1].isHidden() and d.mp3_sec[1].isHidden()
    pick(d.gif_width, 640)
    d.mute.setChecked(True)
    d._apply()
    assert win.cfg.export_format == "gif" and win.edit.export_card.format_btn.text().startswith("GIF")
    assert win.edit_state.mute_export
    j = win._make_job(Path("a.mp4"), Path("b.gif"))
    assert j.fmt == "gif" and j.gif_width == 640
    assert win.edit.target_text() == "Custom: GIF 640 px · 15 fps"


def test_save_as_defaults(win):
    from silven.exportdialog import ExportDialog

    d = ExportDialog(win)
    pick(d.codec, "av1")
    pick(d.size, 50)
    pick(d.quality, 22)
    d.speed.setCurrentIndex(d.speed.findData("best"))
    d._save_defaults()
    c = win.cfg
    assert (c.codec, c.target_mb, c.crf, c.fit_speed, c.preset) == ("av1", 50, 22, "best", "slower")
    assert win.saving.custom is None, "всё записано в настройки — Custom не нужен"
    assert win.edit.target_text() == "Max 50 MB"
    d = ExportDialog(win)
    pick(d.denoise, "light")
    d._save_defaults()
    assert win.saving.custom is not None and win.saving.custom["denoise"] == "light", "улучшения — только в Custom"


# --- очистка голоса на дорожках ------------------------------------------------------------
def test_voice_cleanup_per_track(make_window, ffmpeg, tmp_path, media):
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")
    w = make_window()
    open_video(w, src)
    assert until(lambda: len(w._audio_tracks()) == 2)
    w.toggle_edit()
    rows = w.edit.mix_rows()
    ids = [t["id"] for t in w._audio_tracks()]
    heard = w._chosen_aid()
    other = next(i for i in ids if i != heard)
    k_other = ids.index(other)
    # очистка на дорожке, которую не слышно — звук в плеере как был
    rows[k_other].voice.setChecked(True)
    assert w.audio_mixer.audio_clean[k_other] and not w.audio_mixer._lavfi
    # переключились на неё — слышно очищенной
    w.set_audio_track(other)
    assert w.audio_mixer._lavfi == f"[aid{other}]highpass=f=80,afftdn=nf=-25[ao]"
    # смесь: очистка только на своей дорожке
    w._set_audio_mode("mix")
    assert f"[aid{other}]highpass" in w.audio_mixer._lavfi and f"[aid{heard}]highpass" not in w.audio_mixer._lavfi
    j = w._make_job(Path(src), Path("x.mp4"))
    assert j.voice_clean[k_other] and not j.voice_clean[1 - k_other]
    assert "enhanced" in w.edit.summary.text()
    # выключили — обычный звук (смесь без фильтра)
    rows[k_other].voice.setChecked(False)
    assert "highpass" not in w.audio_mixer._lavfi
    # новый файл — очистка не переносится
    rows[k_other].voice.setChecked(True)
    w.open_files([str(media / "1.mp4")])
    assert until(lambda: (w.current_path or "").endswith("1.mp4") and w.duration > 0)
    wait(200)
    assert not any(w.audio_mixer.audio_clean)


def test_voice_cleanup_does_not_move_to_the_next_same_track_file(make_window, ffmpeg, tmp_path):
    """Два файла с одинаковым числом дорожек: очистка голоса с первого не переезжает."""
    a = _two_track_video(ffmpeg, tmp_path / "a.mp4")
    b = _two_track_video(ffmpeg, tmp_path / "b.mp4")
    w = make_window()
    open_video(w, a)
    assert until(lambda: len(w._audio_tracks()) == 2)
    w.toggle_edit()
    w.edit.mix_rows()[0].voice.setChecked(True)
    assert w.audio_mixer.audio_clean[0]
    w.open_files([str(b)])
    assert until(lambda: Path(w.current_path or "").name == "b.mp4" and w.duration > 0)
    assert until(lambda: len(w._audio_tracks()) == 2)
    wait(200)
    assert not any(w.audio_mixer.audio_clean), "фильтр mic с прошлого файла ушёл бы в клип"
    assert not w._make_job(Path(w.current_path), Path("x.mp4")).voice_clean[0]


def test_voice_cleanup_single_track_from_custom(win):
    win.apply_custom({"clean_voice": True}, "mp4", "one", False)
    assert "afftdn" in win.audio_mixer._lavfi
    assert win._make_job(Path("a.mp4"), Path("b.mp4")).voice_clean == [True]
    win.reset_custom()
    assert not win.audio_mixer._lavfi


# --- замена оригинала -----------------------------------------------------------------------
def test_replace_original_warns_about_codec_and_filters(win, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box.text()))
    src = Path(win.current_path)
    plain = win._make_job(src, src)
    assert win._replace_risk_ok(src, plain) and not shown, "H.264 без улучшений — без вопроса"
    win.apply_custom({"codec": "av1", "denoise": "light"}, "mp4", "one", False)
    risky = win._make_job(src, src)
    assert not win._replace_risk_ok(src, risky), "закрыли окно — не заменяем"
    assert shown and "AV1 10-bit + enhancements" in shown[0]
    # и из «Заменить оригинал» целиком: ничего не началось
    win.mark_in()
    win.cfg.set("confirm_replace", False)
    monkeypatch.setattr(win, "_encoder", lambda codec: "libsvtav1")
    win.replace_original()
    assert not win.exporter.running and len(shown) == 2


# --- просто смотришь — без лишнего ---------------------------------------------------------
def test_preview_only_while_edit_panel_is_open(make_window, ffmpeg, tmp_path):
    src = _two_track_video(ffmpeg, tmp_path / "obs.mp4")
    w = make_window()
    w.cfg.set("export_audio", "mix")
    open_video(w, src)
    assert until(lambda: len(w._audio_tracks()) == 2)
    assert not w.audio_mixer._lavfi, "панель закрыта — смесь дорожек не играем"
    w.apply_custom({"denoise": "light", "sharpen": True}, "mp4", "mix", False)
    assert "hqdn3d" not in str(w.player.get("vf")) and not w.player._vf_on
    w.toggle_edit()  # открыли монтаж — слышно и видно «как в клипе»
    assert "amix" in w.audio_mixer._lavfi and "hqdn3d" in str(w.player.get("vf"))
    hw = lambda: ",".join(w.player.get("hwdec")) if isinstance(w.player.get("hwdec"), list) \
        else w.player.get("hwdec")
    assert hw() == "auto-copy-safe"
    w.toggle_edit()  # закрыли — обычное воспроизведение, выбор не потерян
    assert not w.audio_mixer._lavfi and "hqdn3d" not in str(w.player.get("vf"))
    assert hw() == "auto-safe", "аппаратное декодирование вернулось как было"
    assert w.saving.custom["denoise"] == "light" and w.cfg.export_audio == "mix"
    j = w._make_job(Path(src), Path("x.mp4"))
    assert j.denoise == "light" and j.audio_mode == "mix", "в клип уходит как задано"
