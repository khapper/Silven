"""Секции настроек режимов Audio и Photo."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtWidgets import QGraphicsOpacityEffect

from .. import winintegration as wi
from ..settings import Settings
from ..widgets.common import Switch
from .widgets import Card, PercentSlider, _combo, _spin, audio_device_combo

if TYPE_CHECKING:
    from .dialog import SettingsDialog


def build_audio_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    from ..sound import REPLAY_GAIN

    dlg.replaygain = _combo(REPLAY_GAIN, settings.audio_replaygain)
    dlg.audio_device = audio_device_combo(
        dlg._mpv_audio_backend("engine"),
        settings.audio_device,
    )
    dlg.audio_exclusive = Switch(settings.audio_exclusive)
    dlg.audio_wheel = _spin(1, 25, settings.wheel_volume_step, " %")
    dlg.audio_start_paused = Switch(settings.audio_start_paused)
    dlg.audio_resume_playback = Switch(settings.audio_resume_playback)
    dlg.audio_large_cover = Switch(settings.audio_large_cover)
    dlg.audio_dynamic_accent = Switch(settings.audio_dynamic_accent)
    dlg.audio_show_album = Switch(settings.audio_show_album)
    dlg.audio_folder_cover = Switch(settings.audio_folder_cover)
    dlg.audio_saved_playlists = Switch(settings.audio_saved_playlists)
    dlg.audio_autohide_scrollbar = Switch(settings.audio_autohide_scrollbar)

    card.add_row("Normalize volume", dlg.replaygain, "Analyzes untagged tracks individually in the background")
    card.add_row("Audio output", dlg.audio_device, "Separate output device for music playback")
    if wi.IS_WIN:
        card.add_row(
            "WASAPI exclusive mode",
            dlg.audio_exclusive,
            "Bypass Windows mixer for direct output (mutes other apps while playing)",
        )
    card.add_row("Wheel volume step", dlg.audio_wheel, "Per mouse wheel notch")
    card.add_row(
        "Start paused on player launch",
        dlg.audio_start_paused,
        "Pause the restored track when opening the audio player directly",
    )
    card.add_row(
        "Resume last track position",
        dlg.audio_resume_playback,
        "Continue the last audio track from where you closed the player",
    )
    card.add_row("Show large cover", dlg.audio_large_cover, "Hide the cover to reduce the window height")
    card.add_row(
        "Dynamic accent from cover",
        dlg.audio_dynamic_accent,
        "Tint active audio controls, queue highlight, and mini-player progress from the track cover",
    )
    card.add_row(
        "Show album name",
        dlg.audio_show_album,
        "Show album after the artist name under the track title",
    )
    card.add_row(
        "Folder cover fallback",
        dlg.audio_folder_cover,
        "Use cover.jpg / folder.jpg if track tags have no embedded art",
    )
    card.add_row(
        "Saved playlists",
        dlg.audio_saved_playlists,
        "Create named playlists from tracks in different folders",
    )
    card.add_row(
        "Auto-hide scrollbar",
        dlg.audio_autohide_scrollbar,
        "Align track cards with the search bar and fade scrollbar in when scrolling",
    )
    if wi.IS_WIN:
        dlg.audio_windows_media_controls = Switch(settings.audio_windows_media_controls)
        card.add_row(
            "Windows media controls",
            dlg.audio_windows_media_controls,
            "Show the current track in Windows and support media keys on headsets and keyboards",
        )


def build_audio_display_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    from ..marquee import MARQUEE_FPS_CHOICES, MARQUEE_SPEED_CHOICES

    dlg.audio_marquee = Switch(settings.audio_marquee)
    dlg.audio_queue_marquee = Switch(settings.audio_queue_marquee)
    dlg.audio_marquee_speed = _combo(
        [(f"{label}  ·  {speed} px/s", speed) for label, speed in MARQUEE_SPEED_CHOICES],
        settings.audio_marquee_speed,
    )
    dlg.audio_marquee_fps = _combo(
        [("Auto (recommended)", 0)] + [(f"{fps} fps", fps) for fps in MARQUEE_FPS_CHOICES],
        settings.audio_marquee_fps,
    )
    dlg.audio_live_bitrate = Switch(settings.audio_live_bitrate)
    dlg._marquee_rows = [
        card.add_row(
            "Scroll track title",
            dlg.audio_marquee,
            "Scroll long titles under the cover, in the title bar and in the mini player",
        ),
        card.add_row(
            "Scroll queue & playlist tracks",
            dlg.audio_queue_marquee,
            "Scroll long names on the current track and the track under the pointer",
        ),
        card.add_row(
            "Scrolling speed",
            dlg.audio_marquee_speed,
            "Choose how fast long titles and artist names move",
        ),
        card.add_row(
            "Scrolling frame rate",
            dlg.audio_marquee_fps,
            "Auto follows the display refresh rate up to 60 fps",
        ),
    ]
    dlg._marquee_hint = dlg._marquee_rows[0].hint.text()  # type: ignore[attr-defined]
    dlg.animations.toggled.connect(dlg._update_marquee_rows)
    dlg.audio_marquee.toggled.connect(dlg._update_marquee_rows)
    dlg.audio_queue_marquee.toggled.connect(dlg._update_marquee_rows)
    dlg._update_marquee_rows()
    card.add_row(
        "Live bitrate (kbps)",
        dlg.audio_live_bitrate,
        "Update the bitrate once per second while playing with track details visible",
    )


def update_marquee_rows(dlg: SettingsDialog) -> None:
    enabled = dlg.animations.isChecked()
    scrolling = dlg.audio_marquee.isChecked() or dlg.audio_queue_marquee.isChecked()
    dlg._marquee_rows[0].hint.setText(  # type: ignore[attr-defined]
        dlg._marquee_hint if enabled else "Turn on Animations in General to enable scrolling"
    )
    for row in dlg._marquee_rows:
        active = enabled and (scrolling or row not in dlg._marquee_rows[2:])
        row.setEnabled(active)
        if not active and row.graphicsEffect() is None:
            dim = QGraphicsOpacityEffect(row)
            dim.setOpacity(0.55)
            row.setGraphicsEffect(dim)
        elif active and row.graphicsEffect() is not None:
            row.setGraphicsEffect(None)


def build_photo_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    dlg.photo_loop = Switch(settings.photo_loop)
    dlg.photo_sort = _combo(
        [
            ("Name (natural)", "name"),
            ("Modified date", "mtime"),
            ("File size", "size"),
        ],
        settings.photo_sort,
    )
    dlg.photo_jpeg_quality = PercentSlider(70, 100, settings.photo_jpeg_quality / 100.0)
    dlg.photo_pure_fullscreen = Switch(settings.photo_pure_fullscreen)
    dlg.photo_drop_as_layer = Switch(settings.photo_drop_as_layer)
    dlg.photo_fit_window = Switch(settings.photo_fit_window)
    dlg.photo_lock_aspect = Switch(settings.photo_lock_aspect)
    dlg.photo_drag_window = Switch(settings.photo_drag_window)
    dlg.photo_autohide_bar = Switch(settings.photo_autohide_bar)
    card.add_row(
        "Loop folder navigation",
        dlg.photo_loop,
        "Wrap around from the last photo to the first (and back)",
    )
    card.add_row("Folder sort order", dlg.photo_sort, "Order when stepping through photos")
    card.add_row(
        "Resize window to image",
        dlg.photo_fit_window,
        "Scale the window to fit each opened photo (up to screen size)",
    )
    card.add_row(
        "Lock window aspect ratio",
        dlg.photo_lock_aspect,
        "Keep the window proportional to the photo while resizing",
    )
    card.add_row(
        "Drag window by photo",
        dlg.photo_drag_window,
        "Move the window by dragging the image when it fits in the window",
    )
    card.add_row(
        "Auto-hide bottom bar",
        dlg.photo_autohide_bar,
        "Fade out controls when idle and reveal on bottom hover",
    )
    card.add_row("JPEG save quality", dlg.photo_jpeg_quality, "Quality for cropped / rotated copies")
    card.add_row(
        "Scale to full screen in Pure mode",
        dlg.photo_pure_fullscreen,
        "Off keeps the photo in place without moving or scaling",
    )
    card.add_row(
        "Drop image as Layer 2",
        dlg.photo_drop_as_layer,
        "Drag & drop overlays a picture on top instead of opening it separately (Shift+Drop always overlays)",
    )


def save_audio_settings(dlg: SettingsDialog, s: Settings) -> None:
    s.set("audio_folder_cover", dlg.audio_folder_cover.isChecked())
    s.set("audio_large_cover", dlg.audio_large_cover.isChecked())
    s.set("audio_dynamic_accent", dlg.audio_dynamic_accent.isChecked())
    s.set("audio_show_album", dlg.audio_show_album.isChecked())
    s.set("audio_saved_playlists", dlg.audio_saved_playlists.isChecked())
    s.set("audio_autohide_scrollbar", dlg.audio_autohide_scrollbar.isChecked())
    if wi.IS_WIN:
        s.set("audio_windows_media_controls", dlg.audio_windows_media_controls.isChecked())
    s.set("audio_replaygain", dlg.replaygain.currentData())
    s.set("audio_device", dlg.audio_device.currentData())
    if wi.IS_WIN:
        s.set("audio_exclusive", dlg.audio_exclusive.isChecked())
    s.set("audio_marquee", dlg.audio_marquee.isChecked())
    s.set("audio_queue_marquee", dlg.audio_queue_marquee.isChecked())
    s.set("audio_marquee_speed", dlg.audio_marquee_speed.currentData())
    s.set("audio_marquee_fps", dlg.audio_marquee_fps.currentData())
    s.set("audio_live_bitrate", dlg.audio_live_bitrate.isChecked())
    s.set("audio_start_paused", dlg.audio_start_paused.isChecked())
    s.set("audio_resume_playback", dlg.audio_resume_playback.isChecked())


def save_photo_settings(dlg: SettingsDialog, s: Settings) -> None:
    s.set("photo_loop", dlg.photo_loop.isChecked())
    s.set("photo_fit_window", dlg.photo_fit_window.isChecked())
    s.set("photo_lock_aspect", dlg.photo_lock_aspect.isChecked())
    s.set("photo_drag_window", dlg.photo_drag_window.isChecked())
    s.set("photo_autohide_bar", dlg.photo_autohide_bar.isChecked())
    s.set("photo_sort", dlg.photo_sort.currentData())
    s.set("photo_jpeg_quality", round(dlg.photo_jpeg_quality.value() * 100))
    s.set("photo_pure_fullscreen", dlg.photo_pure_fullscreen.isChecked())
    s.set("photo_drop_as_layer", dlg.photo_drop_as_layer.isChecked())
