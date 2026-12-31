"""Секции настроек режима Video (воспроизведение, сохранение клипов, сжатие, скорость, скриншоты)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt

from .. import media
from .. import winintegration as wi
from ..paths import LIB_DIR
from ..settings import (
    CODEC_CHOICES,
    CODEC_HINTS,
    FIT_AUDIO,
    FIT_FPS,
    FIT_PRIORITY,
    FIT_PRIORITY_HINTS,
    FIT_SPEED,
    FIT_SPEED_HINTS,
    HWDEC_CHOICES,
    PRESET_HINTS,
    PRESETS,
    QUALITY,
    QUALITY_HINTS,
    SEGMENT_SPEEDS,
    SIZE_LIMIT_NOTE,
    Settings,
    default_screenshots_dir,
)
from ..widgets.common import Switch
from .widgets import (
    CONTROL_WIDTH,
    Card,
    FolderPicker,
    _NoWheelDoubleSpin,
    _combo,
    _spin,
    audio_device_combo,
)

if TYPE_CHECKING:
    from .dialog import SettingsDialog


def build_controls_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    from ..sound import VIDEO_SOUND

    dlg.video_sound = _combo(VIDEO_SOUND, settings.video_sound)
    dlg.video_hwdec = _combo(HWDEC_CHOICES, settings.video_hwdec)
    dlg.video_audio_device = audio_device_combo(
        dlg._mpv_audio_backend("player"),
        settings.video_audio_device,
    )
    dlg.video_audio_exclusive = Switch(settings.video_audio_exclusive)
    dlg.video_wheel = _spin(1, 25, settings.wheel_volume_step, " %")
    dlg.keys = _spin(1, 25, settings.key_volume_step, " %")
    dlg.seek = _NoWheelDoubleSpin(
        minimum=0.5,
        maximum=120,
        singleStep=0.5,
        suffix=" s",
        decimals=1,
        value=settings.seek_step,
    )
    dlg.seek.setAlignment(Qt.AlignRight)
    dlg.seek.setFixedWidth(CONTROL_WIDTH)
    dlg.video_resume_playback = Switch(settings.video_resume_playback)
    dlg.video_fit_window = Switch(settings.video_fit_window)
    dlg.video_lock_aspect = Switch(settings.video_lock_aspect)
    dlg.video_autohide_bar = Switch(settings.video_autohide_bar)
    dlg.show_osd = Switch(settings.show_osd)

    card.add_row("Playback sound", dlg.video_sound)
    card.add_row("Audio output", dlg.video_audio_device, "Separate output device for video playback")
    if wi.IS_WIN:
        card.add_row(
            "WASAPI exclusive mode",
            dlg.video_audio_exclusive,
            "Bypass Windows mixer for lower latency (mutes other apps while playing)",
        )
    card.add_row("Volume with mouse wheel", dlg.video_wheel, "Step per wheel notch")
    card.add_row("Volume with ↑ ↓ keys", dlg.keys)
    card.add_row("Seek with ← → keys", dlg.seek, "Shift — 1 s, Ctrl — 60 s")
    card.add_row(
        "Resume playback position",
        dlg.video_resume_playback,
        "Continue the last video and Video Queue branches where you left off",
    )
    card.add_row(
        "Resize window to video",
        dlg.video_fit_window,
        "Scale the window to fit each opened video (up to screen size)",
    )
    card.add_row(
        "Lock window aspect ratio",
        dlg.video_lock_aspect,
        "Keep the window proportional to the video so resizing adds no black bars",
    )
    card.add_row(
        "Auto-hide bottom bar",
        dlg.video_autohide_bar,
        "Show controls over the video when hovering near the bottom",
    )
    card.add_row(
        "Show on-screen notifications (OSD)",
        dlg.show_osd,
        "Brief status messages over the video (volume, seek, speed, edits)",
    )
    card.add_row(
        "Hardware decoding",
        dlg.video_hwdec,
        "Switch to Copy-back or Off if playback stutters or shows artifacts",
    )


def build_clips_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    dlg.clips = FolderPicker(
        settings.clips_dir,
        "Not set — will ask on first save",
        "Folder for clips",
    )
    dlg.auto_number = Switch(settings.auto_number)
    dlg.reveal = Switch(settings.reveal_after_save)
    dlg.quality = _combo(QUALITY, settings.crf)
    dlg.preset = _combo(PRESETS, settings.preset)
    dlg.fast_trim = Switch(settings.fast_trim)
    dlg.confirm = Switch(settings.confirm_replace)
    clips_row = card.add_row("Folder", dlg.clips, dlg.clips.display_text())
    dlg.clips.changed.connect(clips_row.hint.setText)  # type: ignore[attr-defined]
    card.add_row(
        "Number files in order",
        dlg.auto_number,
        "1.mp4, 2.mp4, 3.mp4 … — next number after the largest one in the folder",
    )
    card.add_row("Show file after saving", dlg.reveal)
    q_row = card.add_row("Quality", dlg.quality, " ")
    p_row = card.add_row("Encoding speed", dlg.preset, " ")

    def explain():
        q_row.hint.setText(QUALITY_HINTS.get(dlg.quality.currentData(), "") + SIZE_LIMIT_NOTE)  # type: ignore[attr-defined]
        p_row.hint.setText(PRESET_HINTS.get(dlg.preset.currentData(), ""))  # type: ignore[attr-defined]

    dlg.quality.currentIndexChanged.connect(explain)
    dlg.preset.currentIndexChanged.connect(explain)
    explain()

    from ..export import ffmpeg_graph
    from ..export.model import ENCODER_CHOICES, ENCODERS, HARDWARE_ENCODERS
    from ..widgets.encoderchoices import EncoderChoices

    dlg.codec = _combo(CODEC_CHOICES, settings.codec)
    ffmpeg = media.find_ffmpeg(LIB_DIR)

    def apply_codecs(available):
        if not available:
            return
        for index in range(dlg.codec.count()):
            codec = dlg.codec.itemData(index)
            supported = available.intersection(ENCODERS[codec]) or any(
                name in HARDWARE_ENCODERS and name.startswith(f"{codec}_") for name in available
            )
            dlg.codec.model().item(index).setEnabled(bool(supported))  # type: ignore[attr-defined]
        if not dlg.codec.model().item(dlg.codec.currentIndex()).isEnabled():  # type: ignore[attr-defined]
            for index in range(dlg.codec.count()):
                if dlg.codec.model().item(index).isEnabled():  # type: ignore[attr-defined]
                    dlg.codec.setCurrentIndex(index)
                    break

    initial_available = None
    if ffmpeg:
        if not hasattr(ffmpeg_graph.available_encoders, "cache_info"):
            initial_available = ffmpeg_graph.available_encoders(ffmpeg)
            apply_codecs(initial_available)
        else:
            cached = ffmpeg_graph.cached_available_encoders(ffmpeg)
            if cached is not None:
                initial_available = cached
                apply_codecs(cached)
    codec_row = card.add_row("Video codec", dlg.codec, " ")
    dlg.codec.currentIndexChanged.connect(
        lambda: codec_row.hint.setText(  # type: ignore[attr-defined]
            CODEC_HINTS.get(dlg.codec.currentData(), "")
        )
    )
    dlg.codec.currentIndexChanged.emit(dlg.codec.currentIndex())
    dlg.h264_encoder = _combo(ENCODER_CHOICES, settings.h264_encoder)
    encoder_row = card.add_row("Video encoder", dlg.h264_encoder, " ")
    dlg.export_ten_bit = Switch(settings.export_ten_bit)
    card.add_row("10-bit color", dlg.export_ten_bit, "Available for H.265 and AV1")
    dlg.encoder_choices = EncoderChoices(
        ffmpeg,
        dlg.codec,
        dlg.h264_encoder,
        dlg.export_ten_bit,
        encoder_row.hint,  # type: ignore[attr-defined]
        initial_available=initial_available,
    )
    dlg.encoder_choices.available_ready.connect(apply_codecs)
    card.add_row(
        "Trim without re-encoding",
        dlg.fast_trim,
        "Instant and lossless when nothing else changes, but cuts snap to keyframes",
    )
    card.add_row("Ask before “Replace original”", dlg.confirm)


def build_compress_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    dlg.fit_priority = _combo(FIT_PRIORITY, settings.fit_priority)
    dlg.fit_fps = _combo(FIT_FPS, settings.fit_fps)
    dlg.fit_speed = _combo(FIT_SPEED, settings.fit_speed)
    dlg.fit_single_pass = Switch(settings.fit_single_pass)
    dlg.fit_audio = _combo(FIT_AUDIO, settings.fit_audio_kbps)
    pr_row = card.add_row("When the limit is tight, keep", dlg.fit_priority, " ")
    card.add_row("Frame rate", dlg.fit_fps)
    sp_row = card.add_row("Encoding speed", dlg.fit_speed, " ")
    card.add_row(
        "Single-pass H.264 (CPU)",
        dlg.fit_single_pass,
        "Faster with a size limit. Two passes typically use more of the available budget.",
    )
    card.add_row(
        "Audio, per track",
        dlg.fit_audio,
        "If the file still comes out bigger than the limit, it is encoded once more",
    )

    def explain_fit():
        pr_row.hint.setText(FIT_PRIORITY_HINTS.get(dlg.fit_priority.currentData(), ""))  # type: ignore[attr-defined]
        sp_row.hint.setText(FIT_SPEED_HINTS.get(dlg.fit_speed.currentData(), ""))  # type: ignore[attr-defined]

    dlg.fit_priority.currentIndexChanged.connect(explain_fit)
    dlg.fit_speed.currentIndexChanged.connect(explain_fit)
    explain_fit()


def build_slow_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    dlg.slow_speed = _combo([(f"{sp:g}×", sp) for sp in SEGMENT_SPEEDS], settings.slow_speed)
    dlg.slow_audio = _combo(
        [("Slow down (pitch preserved)", "stretch"), ("Silence", "mute")],
        settings.slow_audio,
    )
    card.add_row("Default speed for a new segment", dlg.slow_speed)
    card.add_row("Audio in slow-motion segments", dlg.slow_audio)


def build_screenshots_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    dlg.shots = FolderPicker(
        settings.screenshots_dir,
        str(default_screenshots_dir()),
        "Folder for screenshots",
    )
    dlg.shot_format = _combo(
        [("PNG — lossless", "png"), ("JPEG — smaller", "jpg")],
        settings.screenshot_format,
    )
    shots_row = card.add_row("Folder", dlg.shots, dlg.shots.display_text())
    dlg.shots.changed.connect(shots_row.hint.setText)  # type: ignore[attr-defined]
    card.add_row("Format", dlg.shot_format, "Take a screenshot with S or the camera button")


def save_video_settings(dlg: SettingsDialog, s: Settings) -> None:
    s.set("wheel_volume_step", dlg.video_wheel.value())
    s.set("video_sound", dlg.video_sound.currentData())
    s.set("video_hwdec", dlg.video_hwdec.currentData())
    s.set("video_audio_device", dlg.video_audio_device.currentData())
    if wi.IS_WIN:
        s.set("video_audio_exclusive", dlg.video_audio_exclusive.isChecked())
    s.set("key_volume_step", dlg.keys.value())
    s.set("seek_step", dlg.seek.value())
    s.set("show_osd", dlg.show_osd.isChecked())
    s.set("video_resume_playback", dlg.video_resume_playback.isChecked())
    s.set("video_fit_window", dlg.video_fit_window.isChecked())
    s.set("video_lock_aspect", dlg.video_lock_aspect.isChecked())
    s.set("video_autohide_bar", dlg.video_autohide_bar.isChecked())
    s.set("clips_dir", dlg.clips.path)
    s.set("auto_number", dlg.auto_number.isChecked())
    s.set("reveal_after_save", dlg.reveal.isChecked())
    s.set("crf", dlg.quality.currentData())
    s.set("preset", dlg.preset.currentData())
    s.set("fast_trim", dlg.fast_trim.isChecked())
    if dlg._video_encoders_started and dlg.encoder_choices.valid:
        s.set("codec", dlg.codec.currentData())
        s.set("h264_encoder", dlg.h264_encoder.currentData())
        s.set("export_ten_bit", dlg.export_ten_bit.isChecked())
    s.set("fit_priority", dlg.fit_priority.currentData())
    s.set("fit_fps", dlg.fit_fps.currentData())
    s.set("fit_speed", dlg.fit_speed.currentData())
    s.set("fit_single_pass", dlg.fit_single_pass.isChecked())
    s.set("fit_audio_kbps", dlg.fit_audio.currentData())
    s.set("confirm_replace", dlg.confirm.isChecked())
    s.set("slow_speed", dlg.slow_speed.currentData())
    s.set("slow_audio", dlg.slow_audio.currentData())
    s.set("screenshots_dir", dlg.shots.path)
    s.set("screenshot_format", dlg.shot_format.currentData())
