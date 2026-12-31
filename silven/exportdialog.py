"""Окно «Custom…»: все параметры сохранения клипа в одном месте.

Значения по умолчанию — из настроек; что задано здесь, действует поверх них до
«Reset to settings» (или до закрытия программы) — и на следующих файлах тоже.
Формат, выбор звуковых дорожек и «без звука» — общие с быстрыми кнопками панели
монтажа: меняются и тут, и там."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .export import ffmpeg_graph
from .export.ffmpeg_graph import out_fps, output_dims
from .export.model import (
    CODEC_NAMES,
    ENCODER_CHOICES,
    FIT_SPEEDS,
    _PRESET_SPEED,
    bits_per_pixel,
    copy_blocker,
    estimate_bytes,
    estimate_seconds,
    needs_reencode,
)
from .export.naming import fmt_bytes, fmt_duration, fmt_mb
from .media import find_ffmpeg
from .paths import LIB_DIR
from .widgets.encoderchoices import EncoderChoices
from .settings import (
    CODEC_CHOICES,
    CODEC_HINTS,
    FIT_PRIORITY,
    FIT_PRIORITY_HINTS,
    FIT_SPEED,
    FIT_SPEED_HINTS,
    QUALITY,
    QUALITY_HINTS,
)
from .settings_ui import Card, _combo, align_with_scrollbar
from .widgets import Switch

FORMATS = [("MP4 — video", "mp4"), ("GIF — animation", "gif"), ("MP3 — audio only", "mp3")]
SIZES = [("Automatic", 0), ("Discord — 10 MB", 10), ("Steam chat — 30 MB", 30),
         ("Discord Nitro Basic — 50 MB", 50), ("Telegram — 2 GB", 2000), ("Your size…", -1)]
HEIGHTS = (2160, 1440, 1080, 720, 540, 480, 360, 240)
RATES = (60, 50, 30, 25, 24, 15)
DENOISE = [("Off", "off"), ("Light", "light"), ("Strong — slow", "strong")]
AUDIO_KBPS = [("64 kbps — voice", 64), ("96 kbps", 96), ("128 kbps", 128),
              ("160 kbps", 160), ("192 kbps", 192), ("256 kbps — music", 256)]
AUDIO_MODES = [("The track you hear", "one"), ("All tracks, separately", "all"),
               ("Mix into one track", "mix")]
MP3_KBPS = [("Variable, high quality", 0), ("128 kbps", 128), ("192 kbps", 192),
            ("256 kbps", 256), ("320 kbps", 320)]
GIF_WIDTHS = [(f"{w} px wide", w) for w in (320, 480, 640, 800)]
GIF_RATES = [(f"{f} fps", f) for f in (10, 15, 20, 25)]


def custom_label(c: dict | None, fmt: str) -> str:
    """Подпись на кнопке размера, когда действует Custom: «Custom: AV1 · 720p60 · 25 MB»."""
    if c is None:
        return ""
    if fmt == "gif":
        return f"Custom: GIF {c.get('gif_width', 480)} px · {c.get('gif_fps', 15)} fps"
    if fmt == "mp3":
        kbps = c.get("mp3_kbps", 0)
        return f"Custom: MP3 {kbps} kbps" if kbps else "Custom: MP3"
    parts = [CODEC_NAMES.get(c.get("codec", "h264"), "H.264")]
    h, f = c.get("height"), c.get("fps")
    if h or f:
        parts.append(f"{h}p{f:g}" if h and f else (f"{h}p" if h else f"{f:g} fps"))
    mb = c.get("target_mb")
    parts.append(fmt_mb(mb) if mb else "auto size")
    if any(c.get(k) for k in ("sharpen", "stabilize", "loudnorm", "clean_voice")) or \
            c.get("denoise", "off") != "off":
        parts.append("✦")
    return "Custom: " + " · ".join(parts)


def _as_number(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class ExportDialog(QDialog):
    def __init__(self, win, parent=None):
        super().__init__(parent or win)
        self.win = win
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("Custom export")
        self.setWindowModality(Qt.WindowModal)
        self.resize(600, 760)
        cfg = win.cfg
        c = dict(win.export_state.custom or {})
        ff = find_ffmpeg(LIB_DIR)
        self.filters = ffmpeg_graph.available_filters(ff) if ff else frozenset()
        self.tracks = len(win.audio_tracks())
        _, src_h, _, _ = win.oriented_size()
        self.src_h = src_h
        self.src_fps = _as_number(win.player.get("container-fps")) or 30.0

        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(20, 18, 20, 18)
        col.setSpacing(6)

        def section(title: str) -> tuple[QLabel, Card]:
            if col.count():
                col.addSpacing(14)
            label = QLabel(title.upper(), objectName="SectionTitle")
            col.addWidget(label)
            card = Card()
            col.addWidget(card)
            return label, card

        # --- формат ---
        _, card = section("Format")
        self.fmt = _combo(FORMATS, cfg.export_format)
        card.add_row("Save as", self.fmt)

        # --- видео (MP4) ---
        self.video_sec = section("Video")
        card = self.video_sec[1]
        self.codec = _combo(CODEC_CHOICES, c.get("codec", cfg.codec))
        self.codec_row = card.add_row("Codec", self.codec, " ")
        self.encoder = _combo(ENCODER_CHOICES, c.get("h264_encoder", cfg.h264_encoder))
        self.encoder_row = card.add_row("Encoder", self.encoder, " ")
        self.ten_bit = Switch(c.get("ten_bit", cfg.export_ten_bit))
        self.ten_row = card.add_row(
            "10-bit color", self.ten_bit,
            "Smooth gradients without bands (sky, dark scenes) at the same size. AV1 and H.265 only")
        self.encoder_choices = EncoderChoices(ff, self.codec, self.encoder, self.ten_bit, self.encoder_row.hint)

        self._limit_valid = True
        raw_target = c["target_mb"] if "target_mb" in c else cfg.target_mb
        target = 0 if not raw_target else raw_target
        size_box = QWidget()
        sh = QHBoxLayout(size_box)
        sh.setContentsMargins(0, 0, 0, 0)
        sh.setSpacing(8)
        self.size = _combo(SIZES, target if target in [v for _, v in SIZES] else -1)
        self.size_mb = QDoubleSpinBox(minimum=0.1, maximum=100000, decimals=1, singleStep=1,
                                      suffix=" MB", value=target if target and target > 0 else 25)
        self.size_mb.setAlignment(Qt.AlignRight)
        self.size_mb.setFixedWidth(100)
        sh.addWidget(self.size_mb)
        sh.addWidget(self.size)
        card.add_row("File size", size_box,
                     "Automatic uses the source bitrate for trims. Set a size to use your own limit.")
        self.quality = _combo(QUALITY, c.get("crf", cfg.crf))
        self.quality_row = card.add_row("Quality", self.quality, " ")
        self.height = _combo([("Auto", 0)] + [(f"{h}p", h) for h in HEIGHTS if (win.idle and not src_h) or h < src_h],
                             c.get("height", 0))
        self.height_row = card.add_row("Resolution", self.height, " ")
        self.rate = _combo([("Auto", 0)] + [(f"{r} fps", r) for r in RATES if r < self.src_fps - 0.5],
                           c.get("fps", 0))
        self.rate_row = card.add_row("Frame rate", self.rate, " ")
        self.priority = _combo(FIT_PRIORITY, c.get("priority", cfg.fit_priority))
        self.priority_row = card.add_row("When the limit is tight, keep", self.priority, " ")
        speed = c.get("speed") or (cfg.fit_speed if target else _PRESET_SPEED.get(cfg.preset, "fast"))
        self.speed = _combo(FIT_SPEED, speed if speed in FIT_SPEEDS else "quality")
        # Скорость не трогали руками — она следует за лимитом: под размер — из настроек
        # сжатия («Better quality»), без лимита — из обычной скорости сохранения.
        self._speed_auto = "speed" not in c
        # свои подстановки делаем с заблокированными сигналами — значит, любая смена,
        # о которой узнали, сделана пользователем
        self.speed.currentIndexChanged.connect(lambda _: setattr(self, "_speed_auto", False))
        self.speed_row = card.add_row("Encoding speed", self.speed, " ")

        # --- улучшения (MP4 и GIF) ---
        self.enh_sec = section("Enhance")
        card = self.enh_sec[1]
        self.denoise = _combo(DENOISE, c.get("denoise", "off"))
        card.add_row("Noise reduction", self.denoise,
                     "Removes grain and noise; the bits go to the picture instead. "
                     "For phone, webcam and dark videos; on clean game footage it only smooths detail")
        self.sharpen = Switch(c.get("sharpen", False))
        card.add_row("Sharpen", self.sharpen, "Light adaptive sharpening — good after making the picture smaller")
        self.stabilize = Switch(c.get("stabilize", False))
        stab_hint = ("Smooths out camera shake (handheld, phone). Edges are slightly cropped; "
                     "adds an analysis pass")
        if self.filters and "vidstabdetect" not in self.filters:
            self.stabilize.setChecked(False)
            self.stabilize.setEnabled(False)
            stab_hint = "Not in your ffmpeg — run setup.bat to update it"
        card.add_row("Stabilize", self.stabilize, stab_hint)

        # --- звук (MP4) ---
        self.audio_sec = section("Audio")
        card = self.audio_sec[1]
        self.audio_mode = _combo(AUDIO_MODES, cfg.export_audio)
        self.audio_mode_row = card.add_row("Audio tracks", self.audio_mode,
                                           "Volumes of each track — in the Audio menu of the edit panel")
        self.audio_mode_row.setVisible(self.tracks > 1)
        kbps = c.get("audio_kbps", cfg.fit_audio_kbps if target else 192)
        self.audio_kbps = _combo(AUDIO_KBPS, kbps)
        self._kbps_auto = "audio_kbps" not in c  # как скорость: следует за лимитом, пока не тронули
        self.audio_kbps.currentIndexChanged.connect(lambda _: setattr(self, "_kbps_auto", False))
        card.add_row("Audio bitrate, per track", self.audio_kbps)
        self.loudnorm = Switch(c.get("loudnorm", False))
        card.add_row("Even out loudness", self.loudnorm,
                     "The clip won’t be too quiet or too loud — like YouTube and Discord. "
                     "Applied when saving (not while playing)")
        self.clean_voice = Switch(c.get("clean_voice", False))
        clean_hint = ("Cuts low hum and background noise of a microphone. You hear it while playing"
                      if self.tracks <= 1 else
                      "This file has several tracks: turn it on for the voice track in the "
                      "Audio menu (🎙) — you hear each track there")
        self.clean_row = card.add_row("Clean up voice", self.clean_voice, clean_hint)
        self.clean_voice.setVisible(self.tracks <= 1)
        self.mute = Switch(win.edit_state.mute_export)
        card.add_row("No audio", self.mute)

        # --- GIF / MP3 ---
        self.gif_sec = section("GIF")
        card = self.gif_sec[1]
        self.gif_width = _combo(GIF_WIDTHS, c.get("gif_width", 480))
        self.gif_fps = _combo(GIF_RATES, c.get("gif_fps", 15))
        card.add_row("Width", self.gif_width)
        card.add_row("Frame rate", self.gif_fps)
        self.mp3_sec = section("MP3")
        card = self.mp3_sec[1]
        self.mp3_kbps = _combo(MP3_KBPS, c.get("mp3_kbps", 0))
        card.add_row("Bitrate", self.mp3_kbps)
        col.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        scroll.setFrameShape(QFrame.NoFrame)
        align_with_scrollbar(scroll, col)

        # --- итог и кнопки ---
        self.summary = QLabel("", objectName="ExportSummary")
        self.summary.setWordWrap(True)
        self.warning = QLabel("", objectName="ExportWarning")
        self.warning.setWordWrap(True)
        foot = QVBoxLayout()
        foot.setContentsMargins(20, 10, 20, 0)
        foot.setSpacing(4)
        foot.addWidget(self.summary)
        foot.addWidget(self.warning)
        defaults = self.defaults_btn = QPushButton("Save as Defaults")
        defaults.setToolTip("Also write format, codec, quality, size, speed and audio bitrate to "
                            "Settings. Resolution, frame rate and enhancements stay in Custom")
        defaults.clicked.connect(self._save_defaults)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setProperty("primary", True)
        self.apply_btn.setDefault(True)
        self.apply_btn.clicked.connect(self._apply)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(20, 10, 20, 16)
        buttons.setSpacing(10)
        buttons.addWidget(defaults)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(self.apply_btn)
        for b in (cancel, self.apply_btn):
            b.setMinimumWidth(96)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(scroll, 1)
        lay.addLayout(foot)
        lay.addLayout(buttons)

        for w in (self.fmt, self.codec, self.encoder, self.size, self.quality, self.height, self.rate,
                  self.priority, self.speed, self.denoise, self.audio_mode, self.audio_kbps,
                  self.gif_width, self.gif_fps, self.mp3_kbps):
            w.currentIndexChanged.connect(self._update)
        for w in (self.ten_bit, self.sharpen, self.stabilize, self.loudnorm, self.clean_voice, self.mute):
            w.toggled.connect(self._update)
        self.size_mb.valueChanged.connect(self._update)
        self.encoder_choices.changed.connect(self._update_actions)
        self.encoder_choices.available_ready.connect(lambda *_: self._update_summary())
        self.encoder_choices.refresh()
        self._update()

    # --- значения -------------------------------------------------------------
    def target_mb(self) -> float | None:
        v = self.size.currentData()
        if v == -1:
            return float(self.size_mb.value())
        return float(v) or None

    def values(self) -> dict:
        """Параметры Custom (без общих: формата, дорожек, «без звука»)."""
        return {
            "codec": self.codec.currentData(), "ten_bit": self.ten_bit.isChecked(),
            "h264_encoder": self.encoder.currentData(),
            "target_mb": self.target_mb(), "crf": self.quality.currentData(),
            "height": self.height.currentData(), "fps": self.rate.currentData(),
            "priority": self.priority.currentData(), "speed": self.speed.currentData(),
            "denoise": self.denoise.currentData(), "sharpen": self.sharpen.isChecked(),
            "stabilize": self.stabilize.isChecked(), "loudnorm": self.loudnorm.isChecked(),
            "clean_voice": self.clean_voice.isChecked() and self.tracks <= 1,
            "audio_kbps": self.audio_kbps.currentData(), "mp3_kbps": self.mp3_kbps.currentData(),
            "gif_width": self.gif_width.currentData(), "gif_fps": self.gif_fps.currentData(),
        }

    def shared(self) -> tuple[str, str, bool]:
        return self.fmt.currentData(), self.audio_mode.currentData(), self.mute.isChecked()

    def job(self):
        fmt, mode, mute = self.shared()
        return self.win.export_builder.make_job(
            Path(self.win.current_path or "x.mp4"),
            Path("out.mp4"),
            custom=dict(self.values(), fmt=fmt, audio_mode=mode, mute=mute),
            cache_only=True,
        )

    # --- обновление -------------------------------------------------------------
    def _update(self):
        fmt = self.fmt.currentData()
        for (label, card), show in ((self.video_sec, fmt == "mp4"), (self.enh_sec, fmt != "mp3"),
                                    (self.audio_sec, fmt == "mp4"), (self.gif_sec, fmt == "gif"),
                                    (self.mp3_sec, fmt == "mp3")):
            label.setVisible(show)
            card.setVisible(show)
        codec = self.codec.currentData()
        limit = self.target_mb()
        self.size_mb.setVisible(self.size.currentData() == -1)
        if self._kbps_auto:
            want = self.win.cfg.fit_audio_kbps if limit else 192
            if self.audio_kbps.currentData() != want:
                self.audio_kbps.blockSignals(True)
                self.audio_kbps.setCurrentIndex(max(0, self.audio_kbps.findData(want)))
                self.audio_kbps.blockSignals(False)
        if self._speed_auto:
            cfg = self.win.cfg
            want = cfg.fit_speed if limit else _PRESET_SPEED.get(cfg.preset, "fast")
            if self.speed.currentData() != want:
                self.speed.blockSignals(True)
                self.speed.setCurrentIndex(max(0, self.speed.findData(want)))
                self.speed.blockSignals(False)
        job = self.job() if not self.win.idle and self.win.duration else None
        source_limit = job.source_limit_bytes if job is not None else 0
        limited = bool(limit or source_limit)
        self.quality.setEnabled(not limited)
        self.priority.setEnabled(bool(limit) and not (self.height.currentData() and self.rate.currentData()))
        self.codec_row.hint.setText(CODEC_HINTS.get(codec, ""))
        self.quality_row.hint.setText(
            "Set by the size limit" if limit else "Set by the source bitrate for this trim"
            if source_limit else QUALITY_HINTS.get(self.quality.currentData(), ""))
        auto = "picked to fit the size limit" if limit else "same as the video"
        h_note = f" ({self.src_h}p)" if self.src_h else ""
        self.height_row.hint.setText(f"Auto — {auto}{h_note}. Never made larger")
        self.rate_row.hint.setText(f"Auto — {auto} ({self.src_fps:g} fps)")
        self.priority_row.hint.setText(FIT_PRIORITY_HINTS.get(self.priority.currentData(), "")
                                       if self.priority.isEnabled() else
                                       "Only with a size limit and Auto resolution or frame rate")
        self.speed_row.hint.setText(FIT_SPEED_HINTS.get(self.speed.currentData(), "") if limited else
                                    "Without a size limit: slower — a bit smaller file, same quality")
        self.audio_mode.model().item(1).setEnabled(fmt == "mp4")
        if fmt == "mp3" and self.audio_mode.currentData() == "all":
            self.audio_mode.blockSignals(True)
            idx = self.audio_mode.findData("mix")
            if idx >= 0:
                self.audio_mode.setCurrentIndex(idx)
            self.audio_mode.blockSignals(False)
        self._update_summary(job)
        self._update_actions()

    def _update_actions(self):
        allowed = self._limit_valid and (self.fmt.currentData() != "mp4" or self.encoder_choices.valid)
        self.apply_btn.setEnabled(allowed)
        self.defaults_btn.setEnabled(allowed)

    def _update_summary(self, job=None):
        win = self.win
        warn, bad = [], ""
        if win.idle or not win.duration:
            self._limit_valid = True
            self.summary.setText("")
            self.warning.setText("")
            return
        job = job if job is not None else self.job()
        parts = []
        try:
            dims = output_dims(job)
            if job.fmt == "gif" and dims:
                parts.append(f"GIF {dims[0]} × {dims[1]} @ {job.gif_fps} fps")
            elif job.fmt == "mp4" and dims:
                ten = " 10-bit" if job.ten_bit and job.codec in ("hevc", "av1") else ""
                parts.append(f"{dims[0]} × {dims[1]} @ {round(out_fps(job)):g} fps")
                if not job.copy or needs_reencode(job):
                    parts.append(f"{CODEC_NAMES.get(job.codec, job.codec)}{ten}")
            elif job.fmt == "mp3":
                parts.append(f"MP3 {job.mp3_kbps} kbps" if job.mp3_kbps else "MP3")
            if job.target_mb:
                parts.append(f"≤ {fmt_mb(job.target_mb)}")
                bpp, need = bits_per_pixel(job)
                if dims and (job.height or job.out_fps) and bpp < need * 0.7:
                    warn.append(f"Too few bits for {dims[1]}p @ {round(out_fps(job)):g} fps in "
                                f"{fmt_mb(job.target_mb)}: the picture will break into blocks. "
                                "Set Resolution / Frame rate to Auto or pick a bigger size.")
            else:
                size, capped = estimate_bytes(job, win.export_state.source_size, win.duration)
                if size:
                    parts.append(f"{'≤' if capped else '≈'} {fmt_bytes(size)}")
            parts.append(f"≈ {fmt_duration(estimate_seconds(job))} to save")
        except ValueError as exc:
            bad = str(exc)
        if job.fmt != "mp3" and (job.denoise == "strong" or job.stabilize):
            warn.append("Strong noise reduction and stabilization are too slow to preview — "
                        "you’ll see them in the saved file.")
        if win.cfg.fast_trim and job.fmt == "mp4" and copy_blocker(job):
            warn.append(f"“Trim without re-encoding” is off for this clip: {copy_blocker(job)}.")
        self._limit_valid = not bool(bad)
        self.summary.setText("   ·   ".join(parts))
        self.warning.setText(bad or "\n".join(warn))
        self.warning.setProperty("bad", "true" if bad else "false")
        self.warning.style().unpolish(self.warning)
        self.warning.style().polish(self.warning)
        self._update_actions()

    # --- кнопки -------------------------------------------------------------------
    def _apply(self):
        if not self.apply_btn.isEnabled():
            return
        fmt, mode, mute = self.shared()
        self.win.apply_custom(self.values(), fmt, mode, mute)
        self.accept()

    def _save_defaults(self):
        if not self.defaults_btn.isEnabled():
            return
        fmt, mode, mute = self.shared()
        self.win.save_custom_defaults(self.values(), fmt, mode, mute)
        self.accept()


