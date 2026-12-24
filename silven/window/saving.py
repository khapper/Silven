"""Контроллер сохранения клипа: копия, замена оригинала, ход экспорта."""
from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QMessageBox,
)

from .. import APP_NAME
from .. import winintegration as wi
from ..export import (
    CODEC_NAMES,
    DENOISE,
    SHARPEN,
    SPEED_PRESET,
    Job,
    Segment,
    audio_kbps_for_retry,
    audio_outputs,
    available_encoders,
    copy_blocker,
    fmt_bytes,
    fmt_mb,
    has_enhancements,
    next_numbered_name,
    next_suffixed_name,
    pick_encoder,
    pix_fmt,
    plan,
    retry_scale,
)
from ..export.ffmpeg_graph import Plan, hardware_candidates, probe_hardware_encoder
from ..export.contracts import ExportResult, ExportStatus, PreparedExport
from ..export.model import HARDWARE_ENCODERS, _PRESET_SPEED, limit_trim_to_source, target_plan
from ..winintegration import (
    TrashCancelled,
    reveal_in_explorer,
)
from .export_context import ExportContext
from .common import same_file

if TYPE_CHECKING:
    from .ports import SaveHost

log = logging.getLogger("silven.export")


class SaveController:
    """Сохранение клипа: копия, замена оригинала, ход экспорта."""

    MAX_TRIES = 2  # повторов, если файл вышел больше лимита
    MAX_GPU_SIZE_TRIES = 3

    def __init__(self, host: SaveHost) -> None:
        self.host = host
        self.custom: dict[str, Any] | None = None
        self.export_ctx: ExportContext | None = None
        self.last_saved: Path | None = None
        self._after_save: Callable[[], Any] | None = None
        self._after_idle: Callable[[], Any] | None = None
        self._idle_timer: QTimer | None = None
        self._file_bytes: int = 0

    # ======================================================================
    # Монтаж: сохранение
    # ======================================================================
    def _source(self) -> Path | None:
        h = self.host
        if h.idle or not h.current_path:
            return None
        p = Path(h.current_path)
        if not p.is_file():
            self._fail("Only files on disk can be exported.")
            return None
        return p

    @property
    def busy(self) -> bool:
        return self.host.exporter.running or self.export_ctx is not None or self.swapping

    @property
    def swapping(self) -> bool:
        return self._after_idle is not None

    @property
    def source_size(self) -> int:
        return self._file_bytes

    def update_source_size(self, path: str | None) -> None:
        try:
            self._file_bytes = os.path.getsize(path) if path else 0
        except OSError:
            self._file_bytes = 0

    def start_join_export(
        self, job: Job, prepare: Callable[[ExportContext], PreparedExport], on_start: Callable[[], None],
    ) -> bool:
        if self.busy:
            return False
        context: ExportContext = {"mode": "join", "job": job, "tries": 0}
        self.export_ctx = context
        on_start()
        self.host.exporter.start_prepared(lambda: prepare(context))
        return True

    def finish_after_idle(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.stop()
        action, self._after_idle = self._after_idle, None
        if action is not None:
            action()

    def _fail(self, text: str) -> None:
        h = self.host
        self._after_save = None
        h._show_edit()
        h.edit.notice_error("Can’t export", text)

    def _make_job(self, src: Path, dst: Path, custom=..., *, cache_only: bool = False) -> Job:
        """Задача для ffmpeg: правки монтажа + параметры сохранения."""
        h = self.host
        st = h.edit_state
        c = (self.custom if custom is ... else custom) or {}
        cfg = h.cfg
        audio_index = h._audio_index()
        fps = h._num(h.player.get("container-fps")) or h._num(h.player.get("estimated-vf-fps"))
        w, h_px, _, _ = h._oriented_size()
        fmt = c.get("fmt", cfg.export_format)  # окно Custom показывает итог до «Apply»
        tracks = h._audio_tracks()
        target = c["target_mb"] if "target_mb" in c else (cfg.target_mb or None)
        clean = (h._clean_flags(len(tracks)) if len(tracks) > 1
                 else [bool(c.get("clean_voice"))] * len(tracks))
        enc = self._encode_params(c, cache_only=cache_only)
        enc["target_mb"] = target if fmt == "mp4" else None
        job = Job(
            src=str(src), dst=str(dst),
            start=st.trim_in or 0.0,
            end=st.trim_out if st.trim_out is not None else h.duration,
            slows=[Segment(s.start, s.end, s.speed) for s in st.slows],
            cuts=list(st.cuts),
            ramp=cfg.ramp,
            audio_index=audio_index, fps=fps,
            audio_count=len(tracks),
            audio_mode=c.get("audio_mode", cfg.export_audio),
            audio_meta=[(t.get("lang") or "", t.get("title") or "") for t in tracks],
            audio_volumes=h._mix_volumes(),
            slow_audio=cfg.slow_audio,
            copy=cfg.fast_trim,
            crop=st.crop, rotate=st.rotate, hflip=st.hflip,
            fmt=fmt,
            mute=c.get("mute", st.mute_export),
            src_size=(w, h_px),
            voice_clean=clean,
            **enc,
        )
        if (st.trim_in is not None or st.trim_out is not None or st.cuts) and not st.slows and not st.inserts:
            limit_trim_to_source(job, self.source_size, h.duration)
        return job

    def _encode_params(self, c: dict, *, cache_only: bool = False) -> dict:
        """Параметры кодирования: настройки + то, что задано в окне Custom (c)."""
        h = self.host
        cfg = h.cfg
        codec = c.get("codec", cfg.codec)
        speed = c.get("speed")
        enc_name = self._encoder(codec, cache_only=cache_only) if cache_only else h._encoder(codec)
        return dict(
            crf=c.get("crf", cfg.crf),
            preset=SPEED_PRESET[speed] if speed else cfg.preset,
            codec=codec, encoder=enc_name,
            codec_forced="codec" in c and c["codec"] != cfg.codec,
            fit_priority=c.get("priority", cfg.fit_priority), fit_fps=float(cfg.fit_fps),
            fit_speed=speed or cfg.fit_speed,
            fit_single_pass=cfg.fit_single_pass,
            h264_encoder=c.get("h264_encoder", cfg.h264_encoder),
            audio_kbps=c.get("audio_kbps", cfg.fit_audio_kbps),
            quality_audio_kbps=c.get("audio_kbps", 192),
            height=c.get("height", 0), out_fps=float(c.get("fps", 0)),
            ten_bit=c.get("ten_bit", cfg.export_ten_bit),
            denoise=c.get("denoise", "off"), sharpen=c.get("sharpen", False),
            stabilize=c.get("stabilize", False), loudnorm=c.get("loudnorm", False),
            mp3_kbps=c.get("mp3_kbps", 0),
            gif_width=c.get("gif_width", 480), gif_fps=c.get("gif_fps", 15),
        )

    def _output_template(self, dst: Path) -> Job:
        """Параметры сохранения без правок конкретного файла — для склейки (всегда MP4)."""
        h = self.host
        c = self.custom or {}
        target = c["target_mb"] if "target_mb" in c else (h.cfg.target_mb or None)
        return Job(src="", dst=str(dst), start=0.0, end=0.0, fmt="mp4", target_mb=target,
                   copy=h.cfg.fast_trim, **self._encode_params(c))

    # --- окно Custom ---------------------------------------------------------------
    def open_custom_export(self, allow_idle: bool = False) -> None:
        from ..exportdialog import ExportDialog

        h = self.host
        if h.idle and not allow_idle:
            return
        dialog = ExportDialog(h)
        dialog.exec()
        dialog.deleteLater()

    def apply_custom(self, values: dict, fmt: str, audio_mode: str, mute: bool) -> None:
        """Параметры из окна Custom действуют поверх настроек до «Reset to settings»."""
        self.custom = dict(values)
        self._apply_shared(fmt, audio_mode, mute)
        self._custom_changed()

    def reset_custom(self) -> None:
        if self.clear_custom():
            self.host.player.osd("Export: back to Settings")

    def clear_custom(self) -> bool:
        if self.custom is None:
            return False
        self.custom = None
        self._custom_changed()
        return True

    def save_custom_defaults(self, values: dict, fmt: str, audio_mode: str, mute: bool) -> None:
        """«Save as Defaults»: то, что есть в настройках, записать туда; остальное в Custom."""
        h = self.host
        cfg, v = h.cfg, values
        if fmt == "mp4":
            cfg.set("codec", v["codec"])
            if "h264_encoder" in v:
                cfg.set("h264_encoder", v["h264_encoder"])
            if "ten_bit" in v:
                cfg.set("export_ten_bit", v["ten_bit"])
        cfg.set("crf", v["crf"])
        cfg.set("target_mb", float(v["target_mb"] or 0))
        cfg.set("fit_speed", v["speed"])
        cfg.set("preset", SPEED_PRESET[v["speed"]])
        cfg.set("fit_priority", v["priority"])
        if v["target_mb"]:
            cfg.set("fit_audio_kbps", v["audio_kbps"])
        extras = (any(v.get(k) for k in ("height", "fps", "sharpen", "stabilize", "loudnorm",
                                         "clean_voice", "mp3_kbps"))
                  or v.get("denoise", "off") != "off" or not v.get("ten_bit", True)
                  or v.get("gif_width", 480) != 480 or v.get("gif_fps", 15) != 15
                  or (not v.get("target_mb") and v.get("audio_kbps", 192) != 192))
        self.custom = dict(v) if extras else None
        self._apply_shared(fmt, audio_mode, mute)
        if h.editing.existing_panel is not None:
            h.edit.set_export(target=cfg.target_mb or None)
        self._custom_changed()

    def _apply_shared(self, fmt: str, audio_mode: str, mute: bool) -> None:
        """Формат, дорожки и «без звука» — общие с кнопками панели монтажа."""
        h = self.host
        st = h.edit_state
        if fmt != h.cfg.export_format:
            h._set_format(fmt)
        if audio_mode != h.cfg.export_audio:
            h._set_audio_mode(audio_mode)
        if mute != st.mute_export:
            h._set_mute(mute)
            if h.editing.existing_panel is not None:
                h.edit.set_export(mute=mute)

    def _custom_changed(self) -> None:
        h = self.host
        self._apply_custom_preview()
        h._apply_audio_preview()  # очистка голоса у файла с одной дорожкой
        h._update_summary()
        h.joining.update_summary_if_open()

    def _apply_custom_preview(self) -> None:
        """Шумодав и резкость видны в плеере сразу."""
        h = self.host
        c = (self.custom or {}) if h._preview_on() else {}
        chain = []
        if c.get("denoise") == "light":
            chain.append(DENOISE["light"])
        if c.get("sharpen"):
            chain.append(SHARPEN)
        h.player.set_enhance_preview(",".join(chain))

    def _encoder(self, codec: str, *, cache_only: bool = False) -> str:
        """Кодировщик ffmpeg для кодека ("" — в этом ffmpeg такого нет или ffmpeg не найден)."""
        h = self.host
        ff = h._ffmpeg_path()
        if not ff:
            return ""
        if cache_only and hasattr(available_encoders, "cache_info"):
            from ..export.ffmpeg_graph import cached_available_encoders

            avail = cached_available_encoders(ff)
            return (pick_encoder(codec, avail) or "") if avail is not None else ""
        return pick_encoder(codec, available_encoders(ff)) or ""

    @staticmethod
    def _missing_codec_message(job: Job, where: str) -> str | None:
        """Текст ошибки, если выбранный MP4-кодек отсутствует в ffmpeg (иначе None)."""
        if job.fmt != "mp4" or job.encoder or job.h264_encoder != "cpu":
            return None
        return (f"Your ffmpeg can’t encode {CODEC_NAMES.get(job.codec, job.codec)}. "
                f"Run setup.bat to update it, or pick another codec in {where}.")

    def _codec_missing(self, job: Job) -> bool:
        """Кодек из настроек не умеет этот ffmpeg — сказать, что делать."""
        err = self._missing_codec_message(job, "Settings → Saving clips")
        if not err:
            return False
        self._fail(err)
        return True

    def _audio_index(self) -> int | None:
        """Номер звуковой дорожки для ffmpeg (0 — первая)."""
        return self.host.audio_mixer.audio_index()

    def open_ffmpeg_terminal(self) -> None:
        """Консоль с ffmpeg программы: папка открытого видео, его путь — в %IN%."""
        h = self.host
        ff = h._ffmpeg_path()
        if not ff:
            QMessageBox.warning(h, APP_NAME, "ffmpeg was not found. Run setup.bat again — "
                                "it will download it.")
            return
        video = h.current_path if (not h.idle and h.current_path
                                   and Path(h.current_path).is_file()) else None
        folder = Path(video).parent if video else Path(h.settings.value("last_dir", str(Path.home())))
        if not folder.is_dir():
            folder = Path.home()
        try:
            wi.open_ffmpeg_terminal(Path(ff).parent, folder, video)
        except OSError as exc:
            QMessageBox.warning(h, APP_NAME, f"Couldn’t open the ffmpeg terminal: {exc}")

    def _ffmpeg(self) -> str | None:
        h = self.host
        ff = h._ffmpeg_path()
        if not ff:
            self._fail("ffmpeg was not found. Run setup.bat again — it will download it.")
        return ff

    def _preflight_encode(self, job: Job) -> str | None:
        """Проверить наличие ffmpeg и поддержку выбранного кодека перед экспортом."""
        ff = self._ffmpeg()
        if not ff or self._codec_missing(job):
            return None
        return ff

    def _clips_folder(self) -> Path | None:
        h = self.host
        folder = h.cfg.clips_path()
        if folder is None:
            start = str(Path.home() / "Videos")
            path = QFileDialog.getExistingDirectory(h, "Where should clips be saved?", start)
            if not path:
                return None
            h.cfg.set("clips_dir", path)
            folder = Path(path)
        return folder

    def _plain_copy(self, job: Job) -> bool:
        """Ничего не меняется — достаточно скопировать файл как есть."""
        h = self.host
        audio_as_is = job.audio_count <= 1 or audio_outputs(job) == list(range(job.audio_count))
        return (not h._has_edits() and job.fmt == "mp4" and not job.target_mb and not job.mute
                and audio_as_is and not copy_blocker(job))

    def save_copy(self, *, after_success: Callable[[], None] | None = None) -> None:
        h = self.host
        st = h.edit_state
        if self.busy:
            return
        src = self._source()
        if src is None:
            self._after_save = None
            return
        folder = self._clips_folder()
        if folder is None:
            self._after_save = None
            return

        snapshot = st.snapshot()
        job = self._make_job(src, src)
        h._show_edit()
        if self._plain_copy(job):
            dst = self._clip_name(folder, src, src.suffix)
            self._after_save = after_success
            ctx = {"mode": "copy", "dst": dst, "src": src, "snapshot": snapshot}
            try:
                self._stage_output(dst, ctx, dst.suffix)
            except OSError as exc:
                self._fail(str(exc))
                return
            self.export_ctx = ctx
            h.edit.notice_busy(f"Copying to {dst.name}…")
            h.exporter.start_copy(str(src), str(ctx["out"]))
            return
        ff = self._preflight_encode(job)
        if not ff:
            return
        if st.inserts:  # со вставками клип собирается склейкой
            if self._inserts_need_mp4(job):
                return
            self._after_save = after_success
            dst = self._clip_name(folder, src, ".mp4")
            self._start_with_inserts(ff, "copy", dst, {"dst": dst, "src": src, "snapshot": snapshot},
                                     f"Exporting {dst.name}")
            return

        def prepare_copy(ext: str):
            dst = self._clip_name(folder, src, ext)
            return dst, {"mode": "copy", "dst": dst, "src": src, "snapshot": snapshot}, f"Exporting {dst.name}"

        self._after_save = after_success
        self._start_planned_export(ff, job, prepare_copy)

    # --- клип со вставками (Insert) ------------------------------------------------------
    def _inserts_need_mp4(self, job: Job) -> bool:
        if job.fmt == "mp4":
            return False
        self._fail("Inserted photos and videos are saved only to MP4 — switch the format to MP4.")
        return True

    def _start_with_inserts(self, ff: str, mode: str, out_path: Path, ctx: dict, busy: str) -> None:
        """Клип со вставками: части клипа и вставки — кусками склейки."""
        from .. import join
        from ..images import read_image

        h = self.host
        st = h.edit_state
        exporter = h.exporter
        main = h.joining.capture_piece()
        prepare_photos = h.joining.prepare_photos
        inserts = tuple(st.inserts)
        out = self._output_template(out_path)
        out.mute = st.mute_export
        opts = h._insert_options()
        audio_mode = (self.custom or {}).get("audio_mode", h.cfg.export_audio)
        if audio_mode in ("one", "mix") and opts.audio == "separate":
            opts.audio = "mix"

        def prepare():
            workdir = tempfile.mkdtemp(prefix="silven-insert-")
            ctx["workdir"] = workdir
            prepared = []
            for ins in inserts:
                exporter.check_cancelled()
                prepared.append((ins.at, ins.make_piece(ff, read_image)))
            pieces = join.with_inserts(main, prepared)
            photos = prepare_photos(pieces, workdir, exporter.check_cancelled)

            def replan(job=out):
                return join.plan(ff, pieces, opts, job, workdir, photos, [], main.id)

            ctx["replan"] = replan
            if out.target_mb:
                ctx["budget_job"] = join.output_job(pieces, opts, out, main.id)[0]
            self.set_export_output(out, out_path, ctx)
            return self.prepare_hardware_export(ff, out, replan(), replan, ctx)

        ctx.update(mode=mode, job=out, tries=0)
        self.export_ctx = ctx
        h.edit.notice_busy(busy)
        exporter.start_prepared(prepare)

    def _start_planned_export(self, ff: str, job: Job, prepare_paths, show_edit: bool = False) -> None:
        """Спланировать экспорт с учётом итогового расширения и запустить Exporter."""
        h = self.host
        ctx = {}
        try:
            ext = plan(ff, job).ext
            out_path, ctx, busy = prepare_paths(ext)
            self.set_export_output(job, out_path, ctx)
            pl = plan(ff, job)
        except (OSError, ValueError) as exc:
            self._discard_staged_output(ctx)
            self._fail(str(exc))
            return
        if show_edit:
            h._show_edit()
        ctx.setdefault("job", job)
        ctx.setdefault("tries", 0)
        self.export_ctx = ctx
        candidates = hardware_candidates(job, pl)
        title = f"{busy} · Checking GPU encoder…" if candidates else busy
        h.edit.notice_busy(title, passes=len(pl.commands))
        if candidates:
            def prepare():
                return self.prepare_hardware_export(ff, job, pl, lambda selected: plan(ff, selected), ctx)

            h.exporter.start_prepared(prepare)
        else:
            h.exporter.start(pl.commands, pl.duration, str(ctx["out"]))

    @staticmethod
    def _stage_output(dst: Path, ctx: ExportContext, suffix: str) -> None:
        fd, name = tempfile.mkstemp(prefix=".silven-export-", suffix=suffix, dir=dst.parent)
        ctx["out"] = Path(name)
        ctx["staged"] = True
        os.close(fd)

    @staticmethod
    def set_export_output(job: Job, dst: Path, ctx: ExportContext) -> None:
        """Каждая операция пишет в собственный временный файл рядом с итогом."""
        checked = job.source_limit_bytes or job.wants_hardware_size_limit
        SaveController._stage_output(dst, ctx, ".part" if checked else dst.suffix)
        if checked:
            ctx["size_checked_dst"] = dst
        if ctx["mode"] == "replace":
            ctx["tmp"] = ctx["out"]
        job.dst = str(ctx["out"])

    def prepare_hardware_export(
        self, ff: str, job: Job, software: Plan, build: Callable[[Job], Plan], ctx: ExportContext,
    ) -> PreparedExport:
        """На потоке экспорта выбрать проверенный кодировщик."""
        candidates = hardware_candidates(job, software)
        check_cancelled = self.host.exporter.check_cancelled
        fit_speed = None
        if job.target_mb:
            fit_speed = job.fit_speed
        elif job.source_limit_bytes:
            fit_speed = _PRESET_SPEED.get(job.preset, "fast")
        for encoder in candidates:
            check_cancelled()
            usable = probe_hardware_encoder(ff, encoder, job.crf, job.preset, fit_speed, job.ten_bit)
            check_cancelled()
            if usable:
                selected = build(replace(job, encoder=encoder))
                ctx["hardware_used"] = encoder
                ctx["encoder_note"] = f"Encoded with {HARDWARE_ENCODERS[encoder]} ({encoder})"
                return selected.commands, selected.duration, str(ctx["out"])
        if candidates:
            depth = " 10-bit" if job.ten_bit and job.codec != "h264" else ""
            encoder = candidates[0]
            video_format = f"{CODEC_NAMES[job.codec]}{depth}"
            if job.h264_encoder == "auto":
                raise ValueError(f"No GPU encoder could start {video_format}. Choose CPU or another codec.")
            raise ValueError(f"{HARDWARE_ENCODERS[encoder]} could not start {video_format} ({encoder}). "
                             "Choose CPU or another encoder.")
        return software.commands, software.duration, str(ctx["out"])

    def _output_name(self, folder: Path, stem: str, ext: str) -> Path:
        h = self.host
        return (next_numbered_name(folder, ext) if h.cfg.auto_number
                else next_suffixed_name(folder, stem, ext))

    def _clip_name(self, folder: Path, src: Path, ext: str) -> Path:
        return self._output_name(folder, src.stem, ext)

    @staticmethod
    def _replace_destination(src: Path, ext: str) -> Path:
        final = src.with_suffix(ext)
        if final != src and final.exists():
            final = next_suffixed_name(src.parent, src.stem, ext)
        return final

    @staticmethod
    def _file_sig(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
            return st.st_size, st.st_mtime_ns
        except OSError:
            return None

    def replace_original(self, confirmed: bool = False, *, after_success: Callable[[], None] | None = None) -> None:
        h = self.host
        st = h.edit_state
        if self.busy:
            return
        src = self._source()
        if src is None:
            self._after_save = None
            return
        snapshot = st.snapshot()
        job = self._make_job(src, src)
        if job.fmt != "mp4":
            self._fail("Only MP4 can replace the original. Save GIF and MP3 as a copy.")
            return
        if self._plain_copy(job):
            h.player.osd("Nothing to change: trim (I/O), cut (X), change speed (Z) "
                         "or crop (C) first", 2500)
            self._after_save = None
            return
        ff = self._preflight_encode(job)
        if not ff:
            return
        if not confirmed and h.cfg.confirm_replace and not self._confirm_replace(src):
            self._after_save = None
            return
        if not h._replace_risk_ok(src, job):
            self._after_save = None
            return
        if not same_file(str(src), h.current_path) or not st.matches_saved_edits(snapshot):
            self._fail("The current clip or its edits changed. Start the export again.")
            return
        if self.busy:
            return
        self._after_save = after_success
        src_sig = self._file_sig(src)
        if st.inserts:
            final = self._replace_destination(src, ".mp4")
            h._show_edit()
            self._start_with_inserts(ff, "replace", final,
                                     {"src": src, "final": final, "snapshot": snapshot, "src_sig": src_sig},
                                     f"Replacing {src.name}")
            return

        def prepare_replace(ext: str):
            final = self._replace_destination(src, ext)
            ctx = {"mode": "replace", "src": src, "final": final, "snapshot": snapshot, "src_sig": src_sig}
            return final, ctx, f"Replacing {src.name}"

        self._start_planned_export(ff, job, prepare_replace, show_edit=True)

    def _replace_risk_ok(self, src: Path, job: Job) -> bool:
        """Заменить оригинал файлом в AV1 / H.265 или с улучшениями — предупреждение."""
        h = self.host
        what = []
        if job.codec != "h264":
            ten = " 10-bit" if pix_fmt(job) != "yuv420p" else ""
            what.append(f"{CODEC_NAMES.get(job.codec, job.codec)}{ten}")
        if has_enhancements(job):
            what.append("enhancements")
        if not what:
            return True
        box = QMessageBox(h)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Replace Original")
        box.setText(f"Replace “{src.name}” with a file in {' + '.join(what)}?")
        lines = []
        if job.codec != "h264":
            lines.append("Older phones, TVs and some players can’t play "
                         f"{CODEC_NAMES.get(job.codec, job.codec)} — keep a copy if you’ll share it there.")
        if has_enhancements(job):
            lines.append("Enhancements (noise reduction, sharpening, stabilization, loudness, "
                         "voice cleanup) can’t be undone in the new file.")
        lines.append("The original goes to the Recycle Bin.")
        box.setInformativeText("\n\n".join(lines))
        yes = box.addButton("Replace Anyway", QMessageBox.AcceptRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.exec()
        box.deleteLater()
        return box.clickedButton() is yes

    def _confirm_replace(self, src: Path) -> bool:
        h = self.host
        box = QMessageBox(h)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle("Replace Original")
        box.setText(f"Overwrite “{src.name}”?")
        box.setInformativeText("The original will be moved to the Recycle Bin, so you can restore it.")
        yes = box.addButton("Replace", QMessageBox.AcceptRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        dont_ask = QCheckBox("Don’t ask again")
        box.setCheckBox(dont_ask)
        box.exec()
        box.deleteLater()
        if box.clickedButton() is not yes:
            return False
        if dont_ask.isChecked():
            h.cfg.set("confirm_replace", False)
        return True

    def _on_export_progress(self, fraction: float) -> None:
        h = self.host
        if self.export_ctx and self.export_ctx.get("mode") == "join":
            h.join_window().set_progress(fraction)
        else:
            h.edit.set_progress(fraction)

    def show_export_encoder(self, encoder: str, passes: int) -> None:
        ctx = self.export_ctx
        if ctx is None:
            return
        text = f"Encoding · {encoder}"
        h = self.host
        if ctx["mode"] == "join":
            h.join_window().busy(text)
        else:
            h.edit.notice_busy(text, passes=passes)

    def _finish_export_workdir(self, ctx, ok: bool) -> bool:
        """При перелёте лимита запустить повторное кодирование, иначе убрать временную папку."""
        if ok and self._encode_again_if_too_big(ctx):
            return True
        workdir = ctx.get("workdir") or (ctx.get("tmp") if ctx.get("mode") == "join" else "")
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        return False

    def _export_finished(self, ok: bool, message: str) -> None:
        self.on_export_completed(ExportResult.from_legacy(ok, message))

    def on_export_completed(self, result: ExportResult) -> None:
        h = self.host
        ctx, self.export_ctx = self.export_ctx, None
        if ctx is None:
            return
        if result.ok and getattr(h.exporter, "cancelled", False):
            result = ExportResult(ExportStatus.CANCELLED, "Export stopped")
            out = ctx.get("out")
            if out:
                try:
                    Path(out).unlink(missing_ok=True)
                except OSError:
                    pass
        if self._finish_export_workdir(ctx, result.ok):
            return
        if ctx.get("staged"):
            ok, message = self._finish_staged_output(ctx, result.ok, result.message)
            if result.ok and not ok:
                result = ExportResult(ExportStatus.FAILED, message)
        if ctx["mode"] == "join":
            h._join_finished(ctx, result)
            return
        if not result.ok:
            self._after_save = None
            if result.status is ExportStatus.CANCELLED:
                h.edit.notice_info("Export stopped", "The unfinished file was deleted.")
            else:
                h.edit.notice_error("Export failed", result.message)
            return
        if ctx["mode"] == "copy":
            dst = ctx["dst"]
            title, detail = f"Saved {dst.name}", ctx.get("over") or str(dst.parent)
            if ctx.get("encoder_note"):
                detail = f"{detail}  ·  {ctx['encoder_note']}"
            if same_file(str(ctx["src"]), h.current_path):
                h.edit_state.mark_saved(ctx["snapshot"])
                if not h.edit_state.matches_saved_edits(ctx["snapshot"]):
                    self._after_save = None
                self._saved(dst, title, detail)
            else:
                self._after_save = None
                self._saved_elsewhere(dst, title, detail)
            return
        if not same_file(str(ctx["src"]), h.current_path):
            self._after_save = None
            self._finish_replace(ctx)
            return
        if not h.edit_state.matches_saved_edits(ctx["snapshot"]):
            self._after_save = None
            self._keep_as_copy(ctx, "The original was kept because the edits changed during export",
                               keep_editing=True)
            return
        h.edit.notice_busy("Swapping files…", indeterminate=True)
        if h.idle:
            self._finish_replace(ctx)
            return
        self._arm_idle_replace(ctx)

    def _arm_idle_replace(self, ctx) -> None:
        h = self.host
        if not h.player.cmd("stop"):
            self._after_save = None
            self._keep_as_copy(ctx, "The original was kept because playback could not be stopped")
            return
        self._after_idle = lambda: self._finish_replace(ctx)
        if self._idle_timer is None:
            self._idle_timer = QTimer(h if isinstance(h, QObject) else None)
            self._idle_timer.setSingleShot(True)
        else:
            self._idle_timer.stop()
            try:
                self._idle_timer.timeout.disconnect()
            except (RuntimeError, TypeError):
                pass

        def _on_timeout() -> None:
            if self._after_idle is None:
                return
            self._after_idle = None
            self._after_save = None
            self._keep_as_copy(ctx, "The original was kept because the file stayed in use")

        self._idle_timer.timeout.connect(_on_timeout)
        self._idle_timer.start(4000)

    @staticmethod
    def _discard_staged_output(ctx) -> None:
        if ctx.get("staged"):
            try:
                Path(ctx["out"]).unlink(missing_ok=True)
            except OSError:
                log.warning("Could not remove temporary export %s", ctx["out"], exc_info=True)

    @staticmethod
    def _move_without_overwrite(src: Path, dst: Path) -> None:
        if sys.platform == "win32":
            os.rename(src, dst)
        else:
            os.link(src, dst)
            src.unlink()

    def _finish_staged_output(self, ctx, ok: bool, message: str) -> tuple[bool, str]:
        if not ok:
            self._discard_staged_output(ctx)
            return ok, message
        out = Path(ctx["out"])
        try:
            size = out.stat().st_size
            if "size_checked_dst" in ctx:
                limit = ctx["job"].size_limit_bytes
                if size > limit:
                    raise ValueError(f"The export is {size:,} bytes. The limit is {limit:,} bytes.")
            if size == 0:
                raise ValueError("The export is empty.")
            if ctx["mode"] != "replace":
                key = "dst" if "dst" in ctx else "size_checked_dst"
                target = Path(ctx[key])
                try:
                    self._move_without_overwrite(out, target)
                except FileExistsError:
                    published = None
                    for n in range(2, 1000):
                        cand = target.with_name(f"{target.stem} ({n}){target.suffix}")
                        try:
                            self._move_without_overwrite(out, cand)
                            published = cand
                            break
                        except FileExistsError:
                            continue
                    if published is None:
                        raise
                    ctx[key] = published
        except (OSError, ValueError) as exc:
            self._discard_staged_output(ctx)
            return False, str(exc)
        return True, message

    def _encode_again_if_too_big(self, ctx) -> bool:
        """Повторное кодирование при перелёте лимита."""
        h = self.host
        job = ctx.get("job")
        if job is None or not job.size_limit_bytes:
            return False
        limit = job.size_limit_bytes
        try:
            size = os.path.getsize(ctx["out"])
        except OSError:
            return False
        if size <= limit:
            return False
        ff = h._ffmpeg_path()
        limit_text = fmt_bytes(limit) if job.source_limit_bytes else fmt_mb(job.target_mb)
        over = f"{fmt_bytes(size)} - over the {limit_text} limit"
        gpu = ctx.get("hardware_used")
        max_tries = self.MAX_GPU_SIZE_TRIES if gpu else self.MAX_TRIES
        if ctx["tries"] >= max_tries or not ff:
            ctx["over"] = over
            return False
        if job.source_limit_bytes:
            job.bitrate_scale *= 0.9 * limit / size
        else:
            budget_prev = replace(ctx.get("budget_job", job), audio_kbps=job.audio_kbps)
            prev_vbit = target_plan(budget_prev)[2]
            job.audio_kbps = audio_kbps_for_retry(budget_prev, size)
            job.bitrate_scale = retry_scale(job, size)
            budget_next = replace(budget_prev, audio_kbps=job.audio_kbps, bitrate_scale=job.bitrate_scale)
            new_vbit = target_plan(budget_next)[2]
            max_vbit = prev_vbit * (limit / size)
            if prev_vbit > 0 and new_vbit > max_vbit > 0:
                job.bitrate_scale *= max_vbit / new_vbit
            if gpu:
                # Аппаратные однопроходные кодеки (особенно AMD AMF) часто перелетают битрейт на 3–8%.
                job.bitrate_scale = max(job.bitrate_scale * 0.94, 0.25)
        candidate = replace(job, encoder=gpu) if gpu else job
        try:
            pl = ctx["replan"](candidate) if "replan" in ctx else plan(ff, candidate)
        except ValueError:
            ctx["over"] = over
            return False
        ctx["tries"] += 1
        self.export_ctx = ctx
        text = f"{fmt_bytes(size)} is over {limit_text} - encoding again a bit smaller"
        if ctx["mode"] == "join":
            h.join_window().busy(text)
        else:
            h.edit.notice_busy(text, passes=len(pl.commands))
        h.exporter.start(pl.commands, pl.duration, str(ctx["out"]))
        return True

    def _finish_replace(self, ctx) -> None:
        h = self.host
        src, tmp, final = ctx["src"], ctx["tmp"], ctx["final"]
        if same_file(str(src), h.current_path) and h.editing.thumbs is not None:
            h.editing.thumbs.cancel_running()
        expected_sig = ctx.get("src_sig")
        if expected_sig is not None and self._file_sig(src) != expected_sig:
            self._keep_as_copy(ctx, "The original changed on disk during export and was kept")
            return
        backup = src.with_name(f".{src.name}.silven-bak")
        n = 2
        try:
            while True:
                try:
                    self._move_without_overwrite(src, backup)
                    break
                except FileExistsError:
                    backup = src.with_name(f".{src.name}.silven-bak-{n}")
                    n += 1
        except OSError as exc:
            self._keep_as_copy(ctx, f"The original is in use by another program and was kept ({exc})")
            return
        try:
            if expected_sig is not None and self._file_sig(backup) != expected_sig:
                self._move_without_overwrite(backup, src)
                self._keep_as_copy(ctx, "The original changed on disk during export and was kept")
                return
            if final == src:
                self._move_without_overwrite(tmp, final)
            else:
                while True:
                    try:
                        self._move_without_overwrite(tmp, final)
                        break
                    except FileExistsError:
                        final = next_suffixed_name(src.parent, src.stem, final.suffix)
                ctx["final"] = final
        except OSError as exc:
            self._after_save = None
            try:
                self._move_without_overwrite(backup, src)
            except OSError as rb_exc:
                if backup.exists():
                    h.edit.notice_error(
                        "Replacing the original failed; restore backup manually",
                        f"{exc}. Backup: {backup} ({rb_exc}). File: {tmp}",
                    )
                    return
            h.edit.notice_error("Replacing the original failed; the original file was kept",
                                f"{exc}. File: {tmp}")
            return
        try:
            recycled = wi.move_to_trash(backup, int(h.winId()))
        except TrashCancelled:
            self._rollback_after_trash_error(
                ctx, backup, "The original was kept: this drive has no Recycle Bin"
            )
            return
        except OSError as exc:
            self._rollback_after_trash_error(
                ctx, backup, f"The original is in use by another program and was kept ({exc})"
            )
            return
        detail = (
            "The old version is in the Recycle Bin"
            if recycled is not False
            else "The old version was permanently deleted (this drive has no Recycle Bin)"
        )
        if ctx.get("encoder_note"):
            detail = f"{detail}  ·  {ctx['encoder_note']}"
        self._finish_swap(src, final, f"Replaced {final.name}", detail)

    def _rollback_after_trash_error(self, ctx, backup: Path, reason: str) -> None:
        """Откатывает замену после ошибки удаления бэкапа; при сбое отката сообщает путь к .silven-bak."""
        h = self.host
        src, tmp, final = ctx["src"], ctx["tmp"], ctx["final"]
        try:
            if not tmp.exists() and final.exists():
                self._move_without_overwrite(final, tmp)
            if backup.exists():
                self._move_without_overwrite(backup, src)
        except OSError as rb_exc:
            if backup.exists():
                self._after_save = None
                saved = final if final.exists() else tmp
                h.edit.notice_error(
                    "Replacing the original failed; restore backup manually",
                    f"{reason}. Backup: {backup} ({rb_exc}). File: {saved}",
                )
                return
        self._keep_as_copy(ctx, reason)

    def _keep_as_copy(self, ctx, reason: str, *, keep_editing: bool = False) -> None:
        h = self.host
        src, tmp = ctx["src"], ctx["tmp"]
        try:
            while True:
                copy = next_suffixed_name(src.parent, src.stem, Path(ctx["final"]).suffix)
                try:
                    self._move_without_overwrite(tmp, copy)
                except FileExistsError:
                    continue
                break
        except OSError as exc:
            self._after_save = None
            h.edit.notice_error("The original was kept, but saving the new version failed",
                                f"{exc}. File: {tmp}")
            if not keep_editing and same_file(str(src), h.current_path):
                h.open_files([str(src)])
            return
        if keep_editing:
            self._saved_elsewhere(copy, f"Saved {copy.name}", reason)
        else:
            self._finish_swap(src, copy, f"Saved {copy.name}", reason)

    def _finish_swap(self, src: Path, out: Path, title: str, detail: str) -> None:
        """Завершить замену/копию после переименования: не трогать чужой файл в плеере."""
        h = self.host
        still_shown = same_file(str(src), h.current_path) or same_file(str(out), h.current_path)
        if self._after_save is None and not still_shown:
            self._saved_elsewhere(out, title, detail)
            return
        if self._after_save is None:
            h.reopen_replaced_media(src, out)
        else:
            h.current_path = None
            h.reset_edit()
        self._saved(out, title, detail)

    def _record_saved(self, path: Path, title: str, update_nav: bool = False) -> None:
        """Общие действия после записи файла: запомнить путь, показать OSD и открыть в Проводнике."""
        h = self.host
        self.last_saved = Path(path)
        if update_nav:
            h._update_file_nav()
        h.player.osd(title, 2500)
        if h.cfg.reveal_after_save:
            reveal_in_explorer(self.last_saved)

    def _saved_elsewhere(self, path: Path, title: str, detail: str = "") -> None:
        """Файл записан, но в плеере уже открыт другой."""
        h = self.host
        if h.editing.existing_panel is not None:
            h.edit.notice_done(title, detail, can_reveal=True)
        self._record_saved(path, title)

    def _saved(self, path: Path, title: str, detail: str = "") -> None:
        h = self.host
        h._update_title()
        h.edit.notice_done(title, detail, can_reveal=True)
        self._record_saved(path, title, update_nav=True)
        if self._after_save is not None:
            action, self._after_save = self._after_save, None
            h.reset_edit()
            action()
