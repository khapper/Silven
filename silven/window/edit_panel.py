"""Подключение панели монтажа к окну, внешним командам и HUD."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from .common import timer_ctx_of

if TYPE_CHECKING:
    from ..widgets import EditBar
    from .ports import EditPanelHost


class EditPanelLayout:
    def __init__(self, host: EditPanelHost) -> None:
        self.host = host

    def attach(self, e: EditBar) -> None:
        h = self.host
        h._bottom_layout.insertWidget(0, e)
        e.format_changed.connect(h.export_options.set_format)
        e.target_changed.connect(h.export_options.set_target)
        e.mute_changed.connect(h.export_options.set_mute)
        e.audio_mode_changed.connect(h.audio_mixer.set_audio_mode)
        e.mix_changed.connect(h.audio_mixer.set_mix)
        e.solo_changed.connect(h.audio_mixer.set_solo)
        e.clean_changed.connect(h.audio_mixer.set_clean)
        e.custom_requested.connect(h.export_options.open_custom_export)
        e.custom_reset.connect(h.export_options.reset_custom)
        e.join_add.connect(h.add_to_join)
        e.join_open.connect(h.open_join)
        e.ffmpeg_terminal.connect(h.open_ffmpeg_terminal)
        e.set_audio(count=len(h.audio_mixer.audio_tracks()), mode=h.cfg.export_audio,
                    fmt=h.cfg.export_format, mute=h.edit_state.mute_export)
        h.audio_mixer.push_mix()
        e.crop_toggle.connect(h.toggle_crop)
        e.crop_ratio.connect(h.set_crop_ratio)
        e.crop_reset.connect(h.reset_crop)
        e.save_copy.connect(h.save_copy)
        e.replace_original.connect(h.replace_original)
        e.cancel_export.connect(h.exporter.cancel)
        e.reveal_last.connect(h.reveal_last_saved)

    def can_animate(self) -> bool:
        h = self.host
        return h.isVisible() and (not h.isFullScreen() or h._hud_shown())

    def fit_height(self) -> None:
        self.host._fit_min_height()

    def sync_visibility(self) -> None:
        h = self.host

        def _after_non_anim():
            h._fit_min_height()
            h._sync_locked_aspect()

        ctx = timer_ctx_of(self.host)
        if ctx is not None:
            QTimer.singleShot(0, ctx, _after_non_anim)
        else:
            QTimer.singleShot(0, _after_non_anim)
        if h.isFullScreen():
            if h._hud_shown():
                h._show_bar_temporarily()
        else:
            h._sync_edit_hud(finished=True)

    def relayout(self) -> None:
        h = self.host
        h._bottom_layout.invalidate()
        h.bottom.updateGeometry()
        h._sync_edit_hud(finished=True)
        if h.bottom.parentWidget() is h.central:
            h._fit_min_height()
            h.layout_.invalidate()
            h.layout_.activate()
        h._bottom_layout.activate()

    def finish_animation(self) -> None:
        self.relayout()
        self.host._sync_locked_aspect()
        self.host._overlay_timer.start()
