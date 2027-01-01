"""Исправления после ревью: правки при автопереходе по плейлисту, Корзина на дисках
без неё, один экземпляр при одновременном запуске, ход экспорта из фонового потока,
«зависший» экспорт, имена файлов с «цифрами» вроде «²»."""
import shutil
import sys
import threading
from pathlib import Path

import pytest
from conftest import until, wait
from test_player import open_video, seek

from silven import winintegration as wi
from silven.export import Exporter, next_numbered_name
from silven.winintegration import TrashCancelled


@pytest.mark.parametrize("outcome", ["succeeded", "cancelled", "stale"])
def test_save_continuation_only_runs_for_matching_success(tmp_path, monkeypatch, outcome):
    from types import SimpleNamespace

    from silven.export.contracts import ExportResult, ExportStatus
    from silven.window.edit_state import EditState
    from silven.window.saving import SaveController

    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    destination = tmp_path / "copy.mp4"
    state = EditState(trim_in=1.0)
    callbacks = []
    starts = []
    notices = []
    host = SimpleNamespace(
        idle=False, current_path=str(source), edit_state=state,
        exporter=SimpleNamespace(running=False, start_copy=lambda *paths: starts.append(paths)),
        edit=SimpleNamespace(notice_busy=lambda *args: None, notice_done=lambda *args, **kw: None,
                             notice_info=lambda *args: notices.append(args)),
        _show_edit=lambda: None, _update_title=lambda: None, reset_edit=state.reset,
    )
    saver = SaveController(host)
    monkeypatch.setattr(saver, "_clips_folder", lambda: tmp_path)
    monkeypatch.setattr(saver, "_clip_name", lambda *_: destination)
    monkeypatch.setattr(saver, "_make_job", lambda *_: None)
    monkeypatch.setattr(saver, "_plain_copy", lambda *_: True)
    monkeypatch.setattr(saver, "_record_saved", lambda *args, **kw: None)
    saver.save_copy(after_success=lambda: callbacks.append(True))
    assert len(starts) == 1 and starts[0][0] == str(source)
    staged = Path(starts[0][1])
    assert staged != destination and staged.parent == destination.parent
    staged.write_bytes(b"copy")
    if outcome == "cancelled":
        destination.write_bytes(b"another program")
    assert not callbacks

    if outcome == "stale":
        state.trim_in = 2.0
    result = (ExportResult(ExportStatus.CANCELLED, "Cancelled by user")
              if outcome == "cancelled" else ExportResult(ExportStatus.SUCCEEDED))
    saver.on_export_completed(result)
    saver.on_export_completed(result)
    assert not staged.exists()
    assert destination.read_bytes() == (b"another program" if outcome == "cancelled" else b"copy")
    assert callbacks == ([True] if outcome == "succeeded" else [])
    assert bool(notices) == (outcome == "cancelled")
    if outcome == "stale":
        assert state.trim_in == 2.0 and state.has_unsaved()


@pytest.mark.parametrize("usable, stopped", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("encoder, target", [("h264_nvenc", None), ("h264_nvenc", 1), ("h264_qsv", 1)])
def test_auto_gpu_export_reports_errors_without_cpu_retry(tmp_path, monkeypatch, usable, stopped,
                                                        encoder, target):
    from types import SimpleNamespace

    from silven.export import Job, plan
    from silven.window import saving

    out = tmp_path / "out.mp4"
    job = Job(str(tmp_path / "in.mp4"), str(out), 0, 5, h264_encoder="auto", target_mb=target)
    starts = []
    notices = []
    exporter = SimpleNamespace(check_cancelled=lambda: None, start=lambda *args: starts.append(args))
    edit = SimpleNamespace(notice_busy=lambda *args, **kw: notices.append(args),
                           notice_info=lambda *args: notices.append(args),
                           notice_error=lambda *args: notices.append(args))
    saver = saving.SaveController(SimpleNamespace(exporter=exporter, edit=edit))
    monkeypatch.setattr(saving, "probe_hardware_encoder", lambda _, enc, *_args: usable and enc == encoder)
    ctx = {"mode": "copy", "job": job, "tries": 0}
    saver.set_export_output(job, out, ctx)
    software = plan("ffmpeg", job)

    if not usable:
        with pytest.raises(ValueError, match="No GPU encoder could start H.264"):
            saver.prepare_hardware_export("ffmpeg", job, software, lambda j: plan("ffmpeg", j), ctx)
        assert not starts
        return
    commands, _, dst = saver.prepare_hardware_export("ffmpeg", job, software, lambda j: plan("ffmpeg", j), ctx)

    assert dst == str(ctx["out"])
    assert encoder in commands[-1]
    assert job.encoder == ""
    saver.export_ctx = ctx
    saver._export_finished(False, "Export stopped" if stopped else "GPU device lost")
    if stopped:
        assert not starts
        assert notices[-1][0] == "Export stopped"
    else:
        assert not starts
        assert notices[-1] == ("Export failed", "GPU device lost")


@pytest.mark.parametrize("available", [False, True])
def test_explicit_av1_amf_never_uses_cpu(tmp_path, monkeypatch, available):
    from types import SimpleNamespace

    from silven.export import Job, plan
    from silven.window import saving

    dst = tmp_path / "clip.mp4"
    job = Job("source.mp4", str(dst), 0, 5, codec="av1", h264_encoder="h264_amf", ten_bit=True)
    probes = []

    def probe(*args):
        probes.append(args)
        return available

    monkeypatch.setattr(saving, "probe_hardware_encoder", probe)
    saver = saving.SaveController(SimpleNamespace(exporter=SimpleNamespace(check_cancelled=lambda: None)))
    ctx = {"mode": "copy", "job": job, "out": dst}
    software = plan("ffmpeg", job)

    if available:
        commands, _, _ = saver.prepare_hardware_export("ffmpeg", job, software, lambda j: plan("ffmpeg", j), ctx)
        assert "av1_amf" in commands[-1]
    else:
        with pytest.raises(ValueError, match=r"AV1 10-bit \(av1_amf\)"):
            saver.prepare_hardware_export("ffmpeg", job, software, lambda j: plan("ffmpeg", j), ctx)
    assert probes == [("ffmpeg", "av1_amf", job.crf, job.preset, None, True)]
    assert "cpu_fallback" not in ctx


def test_encoder_choices_disable_unavailable_gpu_for_codec_and_depth(qapp, monkeypatch):
    from PySide6.QtWidgets import QCheckBox, QLabel

    from silven.export import ffmpeg_graph
    from silven.export.model import ENCODER_CHOICES
    from silven.settings_ui import _combo
    from silven.widgets.encoderchoices import EncoderChoices

    monkeypatch.setattr(ffmpeg_graph, "available_encoders", lambda _: {
        "libx264", "libsvtav1", "h264_nvenc", "av1_amf",
    })
    monkeypatch.setattr(ffmpeg_graph, "probe_hardware_encoder",
                        lambda _, encoder, crf, preset, speed, depth: encoder == "h264_nvenc" or not depth)
    codec = _combo([("H.264", "h264"), ("AV1", "av1")], "h264")
    encoder = _combo(ENCODER_CHOICES, "h264_nvenc")
    depth, hint = QCheckBox(), QLabel()
    depth.setChecked(True)
    choices = EncoderChoices("ffmpeg", codec, encoder, depth, hint)

    def enabled(preference):
        return encoder.model().item(encoder.findData(preference)).isEnabled()

    choices.refresh()
    assert until(lambda: choices.valid)

    codec.setCurrentIndex(codec.findData("av1"))
    assert not choices.valid and not enabled("h264_nvenc")
    assert until(lambda: "unavailable" in hint.text())
    assert not enabled("auto") and not enabled("h264_amf")

    depth.setChecked(False)
    assert until(lambda: enabled("h264_amf"))
    assert enabled("auto") and not choices.valid
    encoder.setCurrentIndex(encoder.findData("h264_amf"))
    assert choices.valid


def test_export_dialogs_block_saving_an_unavailable_encoder(make_window, monkeypatch):
    from silven.export import ffmpeg_graph
    from silven.exportdialog import ExportDialog
    from silven.settings_ui import SettingsDialog

    win = make_window()
    win.cfg.set("codec", "av1")
    win.cfg.set("h264_encoder", "h264_nvenc")
    monkeypatch.setattr(ffmpeg_graph, "available_encoders", lambda _: {"libx264", "libsvtav1", "av1_amf"})
    monkeypatch.setattr(ffmpeg_graph, "available_filters", lambda _: frozenset())
    monkeypatch.setattr(ffmpeg_graph, "probe_hardware_encoder", lambda *_: True)
    custom = ExportDialog(win)
    settings = SettingsDialog(win.cfg, win)

    assert not custom.apply_btn.isEnabled() and not custom.defaults_btn.isEnabled()
    assert until(lambda: "unavailable" in custom.encoder_row.hint.text())
    assert custom.encoder.currentData() == "h264_nvenc"
    custom._apply()
    settings._save()
    assert win.saving.custom is None
    assert not settings.result()

    custom.encoder.setCurrentIndex(custom.encoder.findData("h264_amf"))
    assert custom.apply_btn.isEnabled()
    settings.h264_encoder.setCurrentIndex(settings.h264_encoder.findData("cpu"))
    assert settings.encoder_choices.valid
    custom.close()
    settings.close()


@pytest.mark.parametrize("size, collision, saved", [(524_288, False, True),
                                                   (524_289, False, False),
                                                   (524_288, True, True)])
@pytest.mark.parametrize("encoder", ["h264_amf", "h264_nvenc", "h264_qsv", "cpu"])
def test_gpu_limit_publishes_only_verified_file(tmp_path, size, collision, saved, encoder):
    from types import SimpleNamespace

    from silven.export import Job
    from silven.window.saving import SaveController

    dst = tmp_path / "clip.mp4"
    job = Job("source.mp4", str(dst), 0, 5, h264_encoder=encoder,
              target_mb=0.5 if encoder != "cpu" else None,
              source_limit_bytes=524_288 if encoder == "cpu" else 0)
    saver = SaveController(SimpleNamespace())
    ctx = {"mode": "copy", "job": job}
    saver.set_export_output(job, dst, ctx)
    assert ctx["out"].suffix == ".part"
    stage = ctx["out"]
    stage.write_bytes(b"x" * size)
    assert not dst.exists()
    if collision:
        dst.write_bytes(b"other file")

    ok, detail = saver._finish_staged_output(ctx, True, "")

    assert ok == saved
    assert not stage.exists()
    if collision:
        assert dst.read_bytes() == b"other file"
        published = ctx["size_checked_dst"]
        assert published != dst and published.stat().st_size == size
    elif saved:
        assert dst.stat().st_size == size
    else:
        assert not dst.exists()
        assert "524,289" in detail and "524,288" in detail


def test_source_limit_retry_lowers_rate_without_reducing_dimensions(tmp_path):
    from types import SimpleNamespace

    from silven.export import Job, plan
    from silven.window.saving import SaveController

    starts = []
    exporter = SimpleNamespace(start=lambda *args: starts.append(args))
    edit = SimpleNamespace(notice_busy=lambda *args, **kwargs: None)
    saver = SaveController(SimpleNamespace(exporter=exporter, edit=edit, _ffmpeg_path=lambda: "ffmpeg"))
    dst = tmp_path / "clip.mp4"
    job = Job("source.mp4", str(dst), 0, 5, src_size=(640, 360), fps=60, source_limit_bytes=500_000)
    ctx = {"mode": "copy", "job": job, "tries": 0}
    saver.set_export_output(job, dst, ctx)
    original = plan("ffmpeg", job).commands[-1]
    ctx["out"].write_bytes(b"x" * 550_000)

    assert saver._encode_again_if_too_big(ctx)
    retry = starts[0][0][-1]
    assert int(retry[retry.index("-b:v") + 1]) < int(original[original.index("-b:v") + 1])
    assert retry[retry.index("-filter_complex") + 1] == original[original.index("-filter_complex") + 1]
    assert not dst.exists()
    ctx["out"].write_bytes(b"x" * 490_000)
    assert saver._finish_staged_output(ctx, True, "") == (True, "")
    assert dst.stat().st_size == 490_000


@pytest.mark.parametrize("encoder", ["h264_amf", "h264_nvenc", "h264_qsv"])
def test_size_limit_retries_on_gpu_and_keeps_original(tmp_path, monkeypatch, encoder):
    from types import SimpleNamespace

    from silven.export import Job, plan
    from silven.window import saving

    src = tmp_path / "original.mp4"
    src.write_bytes(b"original")
    old_tmp = tmp_path / "temporary.mp4"
    job = Job(str(src), str(old_tmp), 0, 5, target_mb=1, h264_encoder="auto",
              fps=30, src_size=(640, 360), audio_count=3, audio_mode="all")
    starts = []
    errors = []
    exporter = SimpleNamespace(start=lambda *args: starts.append(args), check_cancelled=lambda: None)
    edit = SimpleNamespace(notice_busy=lambda *args, **kw: None, notice_error=lambda *args: errors.append(args))
    saver = saving.SaveController(SimpleNamespace(exporter=exporter, edit=edit, _ffmpeg_path=lambda: "ffmpeg"))
    ctx = {"mode": "replace", "src": src, "job": job, "tries": 0}
    saver.set_export_output(job, old_tmp, ctx)
    software = plan("ffmpeg", job)
    monkeypatch.setattr(saving, "probe_hardware_encoder", lambda _, enc, *_args: enc == encoder)
    commands, _, _ = saver.prepare_hardware_export("ffmpeg", job, software, lambda j: plan("ffmpeg", j), ctx)
    assert encoder in commands[-1]
    temporary = ctx["out"]
    assert ctx["tmp"] == temporary
    temporary.write_bytes(b"x" * 1_200_000)
    saver.export_ctx = ctx

    for attempt in range(1, saving.SaveController.MAX_GPU_SIZE_TRIES + 1):
        saver._export_finished(True, "")
        assert len(starts) == attempt and encoder in starts[-1][0][-1]
    assert job.audio_kbps < 128
    saver._export_finished(True, "")
    assert len(starts) == saving.SaveController.MAX_GPU_SIZE_TRIES and errors[-1][0] == "Export failed"
    assert src.read_bytes() == b"original"
    assert not temporary.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows rename semantics")
def test_replace_original_preserves_destination_created_during_export(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from silven.window.saving import SaveController

    host = SimpleNamespace(current_path=None, winId=lambda: 0)
    saver = SaveController(host)
    saved = []
    monkeypatch.setattr(saver, "_finish_swap", lambda src, out, *_: saved.append(out))
    monkeypatch.setattr(wi, "move_to_trash", lambda path, _: path.unlink())
    src = tmp_path / "clip.mkv"
    src.write_bytes(b"original")
    from silven.export import Job

    final = saver._replace_destination(src, ".mp4")
    ctx = {"mode": "replace", "src": src, "final": final}
    saver.set_export_output(Job(str(src), str(final), 0, 1), final, ctx)
    second = {"mode": "replace"}
    saver.set_export_output(Job(str(src), str(final), 0, 1), final, second)
    tmp = ctx["tmp"]
    assert tmp != second["tmp"]
    saver._finish_staged_output(second, False, "")
    tmp.write_bytes(b"export")
    final.write_bytes(b"file created during export")

    saver._finish_replace(ctx)

    assert final.read_bytes() == b"file created during export"
    assert len(saved) == 1
    assert saved[0].read_bytes() == b"export"
    assert not src.exists()


# --- 1. автопереход к следующему файлу не теряет правки ----------------------------
def test_playlist_autoadvance_keeps_unsaved_edits(make_window, media):
    w = make_window([str(media / "1.mp4"), str(media / "2.mp4")])
    assert until(lambda: not w.idle and w.duration > 0)
    first = w.current_path
    seek(w, 1.0); w.mark_in()
    seek(w, 3.0); w.mark_out()
    assert w._has_unsaved() and w.player.get("keep-open") == "always"

    seek(w, w.duration - 0.4)
    w.player.set("pause", False)
    assert until(lambda: w.player.get("pause"), 5000), "в конце файла должна встать пауза"
    wait(300)
    assert w.current_path == first, "плеер ушёл к следующему файлу и выбросил правки"
    assert w.edit_state.trim_in is not None and w.edit_state.trim_out is not None


def test_playlist_autoadvance_without_edits(make_window, media):
    w = make_window([str(media / "1.mp4"), str(media / "2.mp4")])
    assert until(lambda: not w.idle and w.duration > 0)
    first = w.current_path
    seek(w, 1.0); w.mark_in()
    w.revert_all()  # правок не осталось — обычный переход к следующему файлу
    assert w.player.get("keep-open") in ("yes", True)  # python-mpv отдаёт «yes» как True
    seek(w, w.duration - 0.4)
    w.player.set("pause", False)
    assert until(lambda: w.current_path != first, 6000)


# --- 2. «Заменить оригинал» на диске без Корзины ----------------------------------
def test_replace_keeps_original_when_trash_declined(make_window, media, tmp_path, monkeypatch):
    src = tmp_path / "movie.mp4"
    shutil.copy(media / "1.mp4", src)
    tmp = tmp_path / ".movie.silven-tmp.mp4"
    shutil.copy(media / "2.mp4", tmp)  # «новая версия»
    calls = []

    def declined(path, hwnd=0):
        calls.append(path)
        raise TrashCancelled("no Recycle Bin")

    monkeypatch.setattr(wi, "move_to_trash", declined)
    w = make_window()
    open_video(w, src)
    w._finish_replace({"src": src, "tmp": tmp, "final": src})
    wait(1500)  # повторных попыток быть не должно (каждая снова спросила бы)

    assert len(calls) == 1
    assert src.read_bytes() == (media / "1.mp4").read_bytes(), "оригинал должен остаться"
    copy = tmp_path / "movie_clip.mp4"
    assert copy.exists() and not tmp.exists()
    assert copy.read_bytes() == (media / "2.mp4").read_bytes()
    assert until(lambda: w.current_path and w.current_path.endswith("movie_clip.mp4"))


@pytest.mark.skipif(sys.platform != "win32", reason="Корзина Windows")
def test_move_to_trash_on_local_drive(tmp_path):
    """На обычном диске с Корзиной файл уходит в неё без вопросов (флаги верные)."""
    f = tmp_path / "silven-test-trash.txt"
    f.write_text("test")
    wi.move_to_trash(f)
    assert not f.exists()


def test_replace_does_not_steal_the_file_you_opened(make_window, media, tmp_path, monkeypatch):
    """Пока шла замена, открыли другой файл: его не выбрасываем и правки не теряем."""
    src = tmp_path / "movie.mp4"
    shutil.copy(media / "1.mp4", src)
    tmp = tmp_path / ".movie.silven-tmp.mp4"
    shutil.copy(media / "2.mp4", tmp)  # «новая версия»
    w = make_window()
    open_video(w, src)
    opened = []

    def replaced(final):
        opened.append(str(final))

    monkeypatch.setattr(wi, "move_to_trash", lambda path, hwnd=0: path.unlink())
    monkeypatch.setattr(w, "open_files", replaced)
    # пользователь уже открыл другой файл и что-то в нём наметил
    w.current_path = str(media / "12.mp4")
    w.edit_state.trim_in = 1.0
    w._finish_replace({"src": src, "tmp": tmp, "final": src})
    wait(300)

    assert opened == [], "плеер переключился на заменённый файл и выбросил открытый"
    assert src.exists() and not tmp.exists(), "замена всё равно произошла"
    assert w.edit_state.trim_in == 1.0, "правки открытого файла потерялись"


# --- 3. один экземпляр при одновременном запуске -----------------------------------
def test_hand_off_waits_for_starting_primary(monkeypatch):
    attempts = []
    monkeypatch.setattr(wi, "acquire_primary", lambda *a: False)  # первая копия уже запускается
    monkeypatch.setattr(wi, "send_to_running", lambda p, *a: attempts.append(p) or len(attempts) >= 4)
    assert wi.hand_off(["a.mp4"], wait_s=3) is True
    assert len(attempts) == 4


def test_hand_off_primary_does_not_wait(monkeypatch):
    monkeypatch.setattr(wi, "acquire_primary", lambda *a: True)
    monkeypatch.setattr(wi, "send_to_running", lambda p, *a: False)
    assert wi.hand_off(["a.mp4"], wait_s=3) is False


def test_startup_router_merges_neighbours(qapp, tmp_path):
    now = [100.0]
    r = wi.StartupRouter([str(tmp_path / "a.mp4")], clock=lambda: now[0])
    opened = []
    r.route([str(tmp_path / "b.mp4")])  # пришло до создания окна — копится
    r.attach(opened.append)
    assert until(lambda: bool(opened), 2000)
    assert [p.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] for p in opened[0]] == ["a.mp4", "b.mp4"]
    r.route([str(tmp_path / "c.mp4")])
    assert len(opened[-1]) == 3  # ещё один «сосед» — тот же плейлист
    now[0] += 10
    r.route([str(tmp_path / "d.mp4")])
    assert len(opened[-1]) == 1  # позже — обычное открытие файла


# --- 4. ход экспорта приходит в главный поток ---------------------------------------
def test_export_progress_is_handled_in_main_thread(make_window):
    w = make_window()
    seen = []
    encoder_seen = []
    w.edit.set_progress = lambda f: seen.append(threading.current_thread() is threading.main_thread())
    w.edit.notice_busy = lambda title, **kwargs: encoder_seen.append(
        (title, kwargs["passes"], threading.current_thread() is threading.main_thread())
    )
    w.saving.export_ctx = {"mode": "copy"}

    def report():
        w.exporter.encoder_started.emit("AMD AMF (av1_amf)", 1)
        w.exporter.progress.emit(0.5)

    t = threading.Thread(target=report)
    t.start()
    t.join()
    assert until(lambda: bool(seen), 2000)
    assert seen == [True]
    assert encoder_seen == [("Encoding · AMD AMF (av1_amf)", 1, True)]
    w.saving.export_ctx = None


# --- 5. непредвиденная ошибка в потоке экспорта -------------------------------------
def test_exporter_recovers_from_unexpected_error(qapp, tmp_path, monkeypatch):
    def broken(*a, **k):
        raise PermissionError("no temp folder")

    monkeypatch.setattr("silven.export.runner.tempfile.mkdtemp", broken)
    e = Exporter()
    done = []
    e.finished.connect(lambda ok, msg: done.append((ok, msg)))
    e.start([["ffmpeg", "-version"]], 1, str(tmp_path / "x.mp4"))
    assert until(lambda: bool(done), 3000)
    assert done[0][0] is False and "no temp folder" in done[0][1]
    assert not e.running


# --- 6. «цифры» вроде «²» в именах файлов -------------------------------------------
def test_numbered_name_ignores_superscript_digits(tmp_path):
    (tmp_path / "².mp4").write_bytes(b"")
    (tmp_path / "7.mp4").write_bytes(b"")
    assert next_numbered_name(tmp_path, ".mp4").name == "8.mp4"


def test_instance_server_from_another_process(qapp, monkeypatch, tmp_path):
    """Как в жизни: файлы передаёт отдельный процесс, который сразу закрывается."""
    import subprocess
    from pathlib import Path

    name = f"Silven-test-proc-{id(tmp_path)}"
    monkeypatch.setattr(wi, "_server_name", lambda *a: name)
    server = wi.InstanceServer()
    got = []
    server.files_received.connect(got.extend)
    root = Path(__file__).resolve().parents[1]
    script = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from PySide6.QtCore import QCoreApplication\n"
        "app = QCoreApplication([])\n"
        "from silven import winintegration as wi\n"
        "wi._server_name = lambda *a: sys.argv[2]\n"
        "sys.exit(0 if wi.send_to_running([sys.argv[3]]) else 1)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", script, str(root), name, str(tmp_path / "c.mp4")])
    assert until(lambda: proc.poll() is not None, 15000) and proc.returncode == 0
    assert until(lambda: len(got) == 1, 3000)
    assert got[0].endswith("c.mp4")
    server.server.close()


# --- замена оригинала: по событию mpv, а не по таймеру ------------------------------
def test_replace_original_waits_for_mpv_to_release_file(make_window, media, tmp_path, monkeypatch):
    import os
    from pathlib import Path

    src = tmp_path / "movie.mp4"
    shutil.copy(media / "1.mp4", src)
    seen = []

    def trash(path, hwnd=0):
        seen.append(w.idle)  # mpv к этому моменту должен уже закрыть файл
        os.remove(path)

    monkeypatch.setattr(wi, "move_to_trash", trash)
    w = make_window()
    open_video(w, src)
    seek(w, 1.0); w.mark_in()
    seek(w, 3.0); w.mark_out()
    w.replace_original(confirmed=True)
    assert until(lambda: bool(seen), 30000), "замена не началась"
    assert seen == [True], "оригинал трогаем только после того, как mpv закрыл файл"
    assert until(lambda: not w.idle and Path(w.current_path or "") == src and 0 < w.duration < 2.5, 10000)
    wait(1000)
    assert len(seen) == 1, "повторных попыток быть не должно"
    assert not list(tmp_path.glob(".silven-export-*")), "временный файл не должен оставаться"


def test_replace_busy_original_is_kept_without_retries(make_window, media, tmp_path, monkeypatch):
    src = tmp_path / "movie.mp4"
    shutil.copy(media / "1.mp4", src)
    tmp = tmp_path / ".movie.silven-tmp.mp4"
    shutil.copy(media / "2.mp4", tmp)
    calls = []

    def busy(path, hwnd=0):
        calls.append(path)
        raise OSError("used by another process")

    monkeypatch.setattr(wi, "move_to_trash", busy)
    w = make_window()
    open_video(w, src)
    w._finish_replace({"src": src, "tmp": tmp, "final": src})
    wait(1500)
    assert len(calls) == 1
    assert src.read_bytes() == (media / "1.mp4").read_bytes()
    assert (tmp_path / "movie_clip.mp4").read_bytes() == (media / "2.mp4").read_bytes()
    assert not tmp.exists()


@pytest.mark.parametrize("clear_in_flight", [False, True])
def test_thumbnailer_reuses_frame_between_pending_slots(qapp, monkeypatch, clear_in_flight):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    from silven.thumbs import Thumbnailer

    started = threading.Event()
    release = threading.Event()
    extractions = []
    delivered = {}

    def extract(path, seconds):
        extractions.append((path, seconds))
        first = len(extractions) == 1
        if first:
            started.set()
            if not release.wait(3.0):
                return None
        image = QImage(1, 1, QImage.Format_RGB32)
        image.fill(Qt.red if first else Qt.blue)
        return image

    worker = Thumbnailer()
    monkeypatch.setattr(worker, "_extract", extract)
    worker.ready.connect(lambda slot, image: delivered.update({slot: image.pixelColor(0, 0)}))
    try:
        worker.request("in", "video.mp4", 0.0)
        assert started.wait(2.0)
        if clear_in_flight:
            worker.clear()
            worker.request("in", "video.mp4", 0.0)
        worker.request("crop", "video.mp4", 0.0)
        release.set()

        assert until(lambda: set(delivered) == {"in", "crop"})
        expected = Qt.blue if clear_in_flight else Qt.red
        assert delivered["in"] == delivered["crop"] == expected
        assert len(extractions) == (2 if clear_in_flight else 1)
    finally:
        release.set()
        worker.shutdown()


def test_thumbnailer_cancel_stops_running_ffmpeg(qapp, monkeypatch):
    from silven import thumbs

    started = []

    class SlowFfmpeg:
        """Как ffmpeg, который долго достаёт кадр и держит файл, пока его не остановят."""

        def __init__(self, *a, **k):
            self._done = threading.Event()
            self.returncode = None
            started.append(self)

        def communicate(self, timeout=None):
            self._done.wait(timeout)
            return b"", b""

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9
            self._done.set()

        def wait(self, timeout=None):
            self._done.wait(timeout)
            return self.returncode

    monkeypatch.setattr(thumbs.subprocess, "Popen", SlowFfmpeg)
    t = thumbs.Thumbnailer()
    try:
        t.ffmpeg = "ffmpeg"
        t.request("in", "video.mp4", 1.0)
        assert until(lambda: t._proc is not None, 2000)
        t.cancel_running()
        assert started[0].returncode == -9
        assert until(lambda: t._proc is None, 2000)
    finally:
        t.shutdown()


# --- полный экран: слой для мыши и «поверх всех» — по событиям окна ----------------
def test_fullscreen_overlay_and_on_top_follow_window_events(make_window, media):
    from PySide6.QtCore import QPoint, QRect

    w = make_window()
    w.cfg.set("animations", False)
    open_video(w, media / "1.mp4")
    calls = []
    w.apply_on_top = lambda window, on: calls.append(on)  # без настоящего SetWindowPos
    w.on_top = True

    def overlay_on_video():
        vf = w.video_frame
        return (w.click_overlay.isVisible()
                and w.click_overlay.geometry() == QRect(vf.mapToGlobal(QPoint(0, 0)), vf.size()))

    w.enter_fullscreen()
    assert until(overlay_on_video, 2000)
    calls.clear()
    w.exit_fullscreen()
    assert calls and all(calls), "«поверх всех» возвращается сразу при смене состояния окна"
    assert until(overlay_on_video, 2000)


# --- пресет «Steam chat — 30 MB» ----------------------------------------------------
def test_steam_30mb_preset(make_window, media):
    from silven.exportdialog import SIZES

    assert ("Steam chat — 30 MB", 30) in SIZES
    w = make_window()
    open_video(w, media / "1.mp4")
    w.toggle_edit()
    w.edit.select_target(30)
    assert w.cfg.target_mb == 30
    assert w.edit.target_choice() == 30 and w.edit.target_text() == "Max 30 MB"
    job = w._make_job(media / "1.mp4", media / "x.mp4")  # в клип уйдёт лимит 30 МБ
    assert job.target_mb == 30


def test_replace_double_failure_reports_backup_path(make_window, media, tmp_path, monkeypatch):
    """При двойном сбое Replace Original сообщает путь к .silven-bak вместо 'original was kept'."""
    src = tmp_path / "movie.mp4"
    tmp = tmp_path / ".movie.silven-tmp.mp4"
    shutil.copy(media / "1.mp4", src)
    shutil.copy(media / "2.mp4", tmp)
    w = make_window()
    errors = []
    monkeypatch.setattr(w.edit, "notice_error", lambda title, detail="": errors.append((title, detail)))

    real_replace = w.saving._move_without_overwrite

    def flaky_replace(a, b):
        if Path(a) == tmp and Path(b) == src:
            raise OSError("dest locked")
        if Path(a).name.endswith(".silven-bak") and Path(b) == src:
            raise OSError("rollback denied")
        return real_replace(a, b)

    monkeypatch.setattr(w.saving, "_move_without_overwrite", flaky_replace)
    w.saving._finish_replace({"src": src, "tmp": tmp, "final": src})

    assert len(errors) == 1
    title, detail = errors[0]
    assert "restore backup manually" in title.lower()
    assert ".silven-bak" in detail and str(tmp) in detail


def test_acquire_or_hand_off_busy_does_not_launch_duplicate(monkeypatch):
    """Если мьютекс занят и IPC не отвечает до тайм-аута, второй экземпляр не запускается."""
    from silven import app as fa

    monkeypatch.setattr(wi, "send_to_running", lambda *a, **k: False)
    monkeypatch.setattr(wi, "acquire_primary", lambda *a, **k: False)
    assert wi.acquire_or_hand_off(["a.mp4"], mode=wi.VIDEO, wait_s=0.05) == "busy"

    monkeypatch.setattr(wi, "acquire_or_hand_off", lambda *a, **k: "busy")
    monkeypatch.setattr(fa, "_create_qapp", lambda: (_ for _ in ()).throw(AssertionError("must not start GUI")))
    monkeypatch.setattr(sys, "argv", ["Silven", "a.mp4"])
    assert fa.main() == 1


def test_thumbnailer_cancel_handles_pre_popen_race(qapp, monkeypatch):
    """Гонка cancel_running() во время запуска Popen убивает процесс и не отдаёт ready."""
    import time

    from silven import thumbs

    in_popen = threading.Event()
    allow_return = threading.Event()
    killed = []
    ready_calls = []

    class RacingProc:
        def __init__(self, *a, **k):
            self.returncode = None
            in_popen.set()
            allow_return.wait(timeout=2.0)

        def poll(self):
            return self.returncode

        def kill(self):
            self.returncode = -9
            killed.append(True)

        def communicate(self, timeout=None):
            return b"", b""

    monkeypatch.setattr(thumbs.subprocess, "Popen", RacingProc)
    t = thumbs.Thumbnailer()
    t.ready.connect(lambda slot, img: ready_calls.append(slot))
    try:
        t.ffmpeg = "ffmpeg"
        t.request("in", "video.mp4", 1.0)
        assert in_popen.wait(2.0)

        def _finish_popen():
            time.sleep(0.05)
            allow_return.set()

        threading.Thread(target=_finish_popen, daemon=True).start()
        t.cancel_running()
        assert killed == [True]
        qapp.processEvents()
        assert ready_calls == []
    finally:
        allow_return.set()
        t.shutdown()


def test_magic_backdrop_timer_respects_animations_and_visibility(qapp):
    from PySide6.QtWidgets import QWidget
    from silven.widgets.magic import MagicBackdrop

    anim = [True]
    w = QWidget()
    magic = MagicBackdrop(w, seed=1, animations=lambda: anim[0])
    try:
        w.resize(200, 200)
        w.show()
        magic.start()
        assert magic._timer.isActive()

        anim[0] = False
        magic.sync()
        assert not magic._timer.isActive()

        anim[0] = True
        magic.sync()
        assert magic._timer.isActive()

        w.hide()
        qapp.processEvents()
        assert not magic._timer.isActive()

        w.show()
        qapp.processEvents()
        assert magic._timer.isActive()
    finally:
        magic.stop()
        w.close()
