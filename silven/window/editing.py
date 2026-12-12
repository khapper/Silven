"""Контроллер монтажа: панель (с анимацией), приближение полосы, история правок, точки In/Out, вырезанные куски, участки скорости, поворот."""
from __future__ import annotations

from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (
    QEasingCurve,
    QObject,
    QPoint,
    QRectF,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QInputDialog,
    QSizePolicy,
)

from ..crop import RATIOS
from ..export import (
    CODEC_NAMES,
    MIN_SPEED_PIECE,
    audio_outputs,
    copy_blocker,
    estimate_bytes,
    fmt_bytes,
    has_enhancements,
    output_dims,
    output_duration,
    pix_fmt,
    target_plan,
)
from ..export.model import encoder_selection_label, needs_reencode
from ..join import Insert
from ..media import PHOTO_EXTS, VIDEO_AND_AUDIO_EXTS, find_ffmpeg, is_photo
from ..paths import LIB_DIR
from ..settings import SEGMENT_SPEEDS
from ..thumbs import Thumbnailer
from ..widgets import (
    EditBar,
    RoundMenu,
    fmt_percent,
    fmt_time,
)
from ..winintegration import reveal_in_explorer
from .common import pick_open_file, timer_ctx_of

if TYPE_CHECKING:
    from .ports import EditHost, PreviewPlaybackActions


class EditController:
    """Монтаж: панель (с анимацией), приближение полосы, история правок, точки In/Out, вырезанные куски, участки скорости, поворот."""

    def __init__(self, host: EditHost, playback: PreviewPlaybackActions) -> None:
        self.host = host
        self._playback = playback
        self._edit: EditBar | None = None
        self._edit_anim: QVariantAnimation | None = None
        self._edit_effect: QGraphicsOpacityEffect | None = None
        self._edit_target: bool = False
        self._edit_from: int = 0
        self._edit_to: int = 0
        self._win_from: int = 0
        self._win_to: int = 0
        self._thumb_keys: dict[str, tuple] = {}
        self.thumbs: Thumbnailer | None = None
        ctx = host if isinstance(host, QObject) else None
        self._thumb_timer = QTimer(ctx, singleShot=True, interval=120)
        self._thumb_timer.timeout.connect(self._request_thumbs)

    # ======================================================================
    # Панель монтажа (ленивое создание)
    # ======================================================================
    @property
    def edit(self) -> EditBar:
        if self._edit is None:
            self._build_edit()
        return self._edit

    @property
    def existing_panel(self) -> EditBar | None:
        return self._edit

    @property
    def panel_animating(self) -> bool:
        return self._edit_anim is not None and self._edit_anim.state() == QVariantAnimation.Running

    def fit_panel_to_width(self, width: int) -> None:
        panel = self._edit
        if panel is not None and not self.panel_animating:
            height = panel.heightForWidth(width)
            if height > 0 and panel.minimumHeight() != height:
                panel.setMinimumHeight(height)

    def hide_for_file_close(self) -> None:
        if self._edit is not None:
            self._edit_target = False
            self._stop_edit_anim()
            self._edit.hide()
            self.host._fit_min_height()

    def _build_edit(self) -> None:
        h = self.host
        st = h.edit_state
        e = EditBar(SEGMENT_SPEEDS, RATIOS)
        e.hide()
        e.set_slow_speed(h.cfg.slow_speed)
        e.set_export(fmt=h.cfg.export_format, target=h.cfg.target_mb or None,
                     mute=st.mute_export, ramp=h.cfg.ramp)
        self.thumbs = Thumbnailer(timer_ctx_of(self.host))
        self.thumbs.ffmpeg = find_ffmpeg(LIB_DIR)
        self.thumbs.ready.connect(e.set_thumb)
        h._bottom_layout.insertWidget(0, e)
        self._edit = e
        e.set_in.connect(h.mark_in)
        e.zoom.connect(h.toggle_zoom)
        e.set_out.connect(h.mark_out)
        e.nudge.connect(self.nudge_point)
        e.jump_to.connect(self._jump_to)
        e.cut_mark.connect(h.mark_cut)
        e.cut_remove.connect(self._cut_remove)
        e.clear_cuts.connect(self._clear_cuts)
        e.ramp_changed.connect(self._set_ramp)
        e.rotate.connect(h.rotate_video)
        e.flip.connect(h.flip_video)
        e.format_changed.connect(self._set_format)
        e.target_changed.connect(self._set_target)
        e.mute_changed.connect(self._set_mute)
        e.audio_mode_changed.connect(self._set_audio_mode)
        e.mix_changed.connect(h._set_mix)
        e.solo_changed.connect(h._set_solo)
        e.clean_changed.connect(h._set_clean)
        e.custom_requested.connect(h.open_custom_export)
        e.custom_reset.connect(h.reset_custom)
        e.join_add.connect(h.add_to_join)
        e.join_open.connect(h.open_join)
        e.insert_media.connect(h.insert_media)
        e.insert_remove.connect(self._insert_remove)
        e.insert_look.connect(self._insert_look)
        e.clear_inserts.connect(self._clear_inserts)
        e.ffmpeg_terminal.connect(h.open_ffmpeg_terminal)
        e.set_audio(count=len(h._audio_tracks()), mode=h.cfg.export_audio,
                    fmt=h.cfg.export_format, mute=st.mute_export)
        h._push_mix()
        e.slow_mark.connect(h.mark_slow)
        e.segment_speed.connect(self._segment_speed)
        e.segment_remove.connect(self._segment_remove)
        e.clear_slows.connect(self._clear_slows)
        e.crop_toggle.connect(h.toggle_crop)
        e.crop_ratio.connect(h.set_crop_ratio)
        e.crop_reset.connect(h.reset_crop)
        e.undo.connect(h.undo)
        e.revert_all.connect(h.revert_all)
        e.save_copy.connect(h.save_copy)
        e.replace_original.connect(h.replace_original)
        e.cancel_export.connect(h.exporter.cancel)
        e.reveal_last.connect(lambda: h.saving.last_saved and reveal_in_explorer(h.saving.last_saved))
        self._update_edit()

    # ======================================================================
    # Монтаж: отметки и история
    # ======================================================================
    def _edit_visible(self) -> bool:
        return self._edit is not None and not self._edit.isHidden()

    def toggle_edit(self) -> None:
        h = self.host
        show = not h._edit_wanted()
        if h.idle and show:
            return
        h.bar.edit.setChecked(show)
        h._preview_changed()
        hud_hidden = h.isFullScreen() and not h._hud_shown()
        if h.cfg.animations and not hud_hidden and h.isVisible():
            self._animate_edit(show)
        else:
            h._stop_edit_anim()
            self.edit.setVisible(show)
            ctx = timer_ctx_of(self.host)
            if ctx is not None:
                QTimer.singleShot(0, ctx, h._fit_min_height)
            else:
                QTimer.singleShot(0, h._fit_min_height)
            if h.isFullScreen():
                if h._hud_shown():
                    h._show_bar_temporarily()
            else:
                h._sync_edit_hud(finished=True)

    def _preview_on(self) -> bool:
        h = self.host
        return h.bar.edit.isChecked()

    def _preview_changed(self) -> None:
        h = self.host
        h._apply_custom_preview()
        h._apply_audio_preview()

    def _edit_wanted(self) -> bool:
        anim = self._edit_anim
        if anim is not None and anim.state() == QVariantAnimation.Running:
            return self._edit_target
        return self._edit_visible()

    def _stop_edit_anim(self) -> None:
        anim = self._edit_anim
        if anim is not None and anim.state() == QVariantAnimation.Running:
            anim.stop()
            self._finish_edit_anim()

    def _apply_edit_anim_height(self, cur: int) -> None:
        """Синхронно обновляет высоту EditBar и BottomPanel/central, чтобы ControlBar не дёргался."""
        h = self.host
        e = self._edit
        if e is None:
            return
        docked = h.bottom.parentWidget() is h.central
        if not docked:
            e.setFixedHeight(cur)
            return
        m = h._bottom_layout.contentsMargins()
        spacing = h._bottom_layout.spacing() if not e.isHidden() else 0
        bar_h = h.bar.height() if (h.bar.isVisible() and h.bar.height() > 0) else max(h.bar.sizeHint().height(), 1)
        bottom_h = m.top() + cur + spacing + bar_h + m.bottom()
        h.bottom.setUpdatesEnabled(False)
        try:
            e.setFixedHeight(cur)
            h.bottom.setFixedHeight(bottom_h)
            h.layout_.activate()
            h._bottom_layout.activate()
        finally:
            h.bottom.setUpdatesEnabled(True)

    def _animate_edit(self, show: bool) -> None:
        h = self.host
        e = self.edit
        if self._edit_anim is None:
            self._edit_anim = QVariantAnimation(timer_ctx_of(self.host))
            self._edit_anim.setStartValue(0.0)
            self._edit_anim.setEndValue(1.0)
            self._edit_anim.valueChanged.connect(self._edit_anim_step)
            self._edit_anim.finished.connect(self._finish_edit_anim)
        anim = self._edit_anim
        running = anim.state() == QVariantAnimation.Running
        anim.stop()
        start = e.height() if (running or not e.isHidden()) else 0
        dock = show and h._window_hud_active()
        # Measure in the destination layout before the first animation frame.
        if dock or (show and h.isFullScreen() and e.isHidden()):
            e.setFixedHeight(start)
            e.show()
            h._sync_edit_hud(finished=True)
        m = h._bottom_layout.contentsMargins()
        available = h.width() if dock else h.bottom.width()
        width = max(available - m.left() - m.right(), 200)
        full = e.heightForWidth(width)
        if full <= 0:
            full = e.minimumSizeHint().height()
        self._edit_target = show
        self._edit_from, self._edit_to = start, (full if show else 0)
        e.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        if h.bottom.parentWidget() is h.central:
            h.bottom.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        if self._edit_effect is None:
            self._edit_effect = QGraphicsOpacityEffect(e)
            self._edit_effect.setOpacity(0.0 if show else 1.0)
            e.setGraphicsEffect(self._edit_effect)
        e.show()
        self._apply_edit_anim_height(start)
        self._win_from = self._win_to = h.height()
        if show and not (h.isFullScreen() or h.isMaximized() or h._window_hud_active()):
            spacing = h._bottom_layout.spacing() if start == 0 else 0
            need = h.height() - h.video_frame.height() + 120 + (full - start) + spacing
            avail = h.screen().availableGeometry()
            need = min(need, avail.height())
            if need > h.height():
                self._win_to = need
                over = h.frameGeometry().top() + (h.frameGeometry().height() - h.height()) + need - avail.bottom()
                if over > 0:
                    h.move(h.x(), max(avail.top(), h.y() - over))
        anim.setDuration(230 if show else 170)
        anim.setEasingCurve(QEasingCurve.OutCubic if show else QEasingCurve.InOutCubic)
        anim.start()

    def _edit_anim_step(self, v) -> None:
        h = self.host
        e = self._edit
        if e is None:
            return
        v = float(v)
        cur = round(self._edit_from + (self._edit_to - self._edit_from) * v)
        if self._edit_effect is not None:
            if self._edit_target:
                op = min(max((v - 0.3) / 0.7, 0.0), 1.0)
            else:
                op = max(1.0 - v * 1.8, 0.0)
            self._edit_effect.setOpacity(op)
        if self._win_to != self._win_from:
            h.resize(h.width(), round(self._win_from + (self._win_to - self._win_from) * v))
        self._apply_edit_anim_height(cur)
        h._sync_edit_hud(finished=False)

    def _finish_edit_anim(self) -> None:
        h = self.host
        e = self._edit
        if e is None:
            return
        docked = h.bottom.parentWidget() is h.central
        h.bottom.setUpdatesEnabled(False)
        try:
            e.setGraphicsEffect(None)
            self._edit_effect = None
            e.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            e.setMinimumHeight(0)
            e.setMaximumHeight(16777215)
            h.bottom.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            h.bottom.setMinimumHeight(0)
            h.bottom.setMaximumHeight(16777215)
            if not self._edit_target:
                e.hide()
            h._fit_min_height()
            if docked:
                h.layout_.activate()
                h._bottom_layout.activate()
        finally:
            h.bottom.setUpdatesEnabled(True)
        h._sync_edit_hud(finished=True)
        h._overlay_timer.start()

    def _show_edit(self) -> None:
        if not self._edit_visible():
            self.toggle_edit()

    # --- приближение полосы к отрезку обрезки ---------------------------------
    def _clip_range(self) -> tuple[float, float]:
        h = self.host
        st = h.edit_state
        return st.clip_range(h.duration)

    def _zoom_mode(self) -> str:
        h = self.host
        st = h.edit_state
        return st.zoom_mode(h.idle, h.duration)

    def toggle_zoom(self) -> None:
        """Полоса перемотки = выбранный отрезок."""
        h = self.host
        st = h.edit_state
        mode = self._zoom_mode()
        if mode == "off":
            h.player.osd("Set In / Out first — then the timeline can zoom to that part")
            return
        self._begin_edit()
        if mode == "out":
            st.zoom = None
            h.player.osd("Timeline: full video")
        else:
            st.zoom = self._clip_range()
            h.player.osd(f"Timeline: {fmt_time(st.zoom[0])} – {fmt_time(st.zoom[1])}")
            if not (st.zoom[0] <= h.now() <= st.zoom[1]):
                h.player.seek_to(st.zoom[0])
        h.bar.set_view(st.zoom)
        self._commit_edit()

    def _snapshot(self) -> tuple:
        h = self.host
        st = h.edit_state
        return st.snapshot()

    def _remember(self) -> None:
        h = self.host
        st = h.edit_state
        st.remember()

    def _begin_edit(self) -> None:
        h = self.host
        st = h.edit_state
        st.begin_edit()

    def _commit_edit(self, *, show_panel: bool = False) -> None:
        """Синхронизировать полосу, заголовок и карточку правок после изменения состояния."""
        h = self.host
        if show_panel:
            h._show_edit()
        h._update_edit()

    def _commit_frame_change(self, *, refresh_thumb: bool = True, show_panel: bool = False) -> None:
        """Синхронизировать предпросмотр кадра в плеере, карточку Frame и миниатюру."""
        h = self.host
        h._preview_crop()
        self._commit_edit(show_panel=show_panel)
        if refresh_thumb:
            self._refresh_crop_thumb()

    def _restore(self, snap: tuple) -> None:
        h = self.host
        st = h.edit_state
        if h.crop_ctrl.cropping:
            h._hide_crop_overlay()
        st.restore(snap)
        self._playback.clear_zoom_seek()
        h.bar.set_view(st.zoom)
        self._playback.invalidate_speed()
        h._apply_speed(h.now())
        self._commit_frame_change()

    def undo(self) -> None:
        h = self.host
        st = h.edit_state
        if st.pending_slow is not None or st.pending_cut is not None:
            st.pending_slow = st.pending_cut = None
            self._commit_edit()
            h.player.osd("Mark cancelled")
            return
        st.nudge_mark = None
        if not st.history:
            self._commit_edit()
            return
        self._restore(st.history.pop())
        h.player.osd("Undone")

    def revert_all(self) -> None:
        h = self.host
        st = h.edit_state
        if not h._has_edits() and not h.crop_ctrl.cropping:
            if st.pending_slow is not None or st.pending_cut is not None:
                st.pending_slow = st.pending_cut = None
                self._commit_edit()
                h.player.osd("Mark cancelled")
            return
        self._remember()
        self._restore((None, None, [], None, [], 0, False, [], None))
        h.player.osd("All edits reset")

    def reset_edit(self) -> None:
        """Новый файл — чистый лист (без истории)."""
        h = self.host
        st = h.edit_state
        h._clear_audio_preview()
        self._playback.reset_end_diagnostics()
        had_zoom = st.zoom is not None
        had_mute = st.mute_export
        st.reset()
        if had_zoom:
            h.bar.set_view(None)
        self._thumb_keys = {}
        if self.thumbs is not None:
            self.thumbs.cancel_running()
        if self._edit is not None and self.thumbs is not None:
            self.thumbs.clear()
            for slot in ("in", "out", "crop"):
                self._edit.set_thumb(slot, None)
        if had_mute and self._edit is not None:
            self._edit.set_export(mute=False)
        if h.crop_ctrl.cropping:
            h._hide_crop_overlay()
        self._playback.invalidate_speed()
        if not h.exporter.running and self._edit is not None:
            self._edit.hide_status()
        h._reset_file_specific()
        self._commit_frame_change(refresh_thumb=False)

    def _last_frame(self) -> float:
        h = self.host
        return max(h.duration - self._frame(), 0.0)

    def _sync_zoom(self) -> None:
        h = self.host
        st = h.edit_state
        if st.zoom is None:
            return
        if st.sync_zoom(h.duration):
            self._playback.clear_zoom_seek()
            h.bar.set_view(st.zoom)

    def _update_edit(self) -> None:
        h = self.host
        st = h.edit_state
        self._sync_zoom()
        s = h.bar.seek
        s.trim = (st.trim_in, st.trim_out)
        s.slows = [(x.start, x.end, x.speed) for x in st.slows]
        s.cuts = list(st.cuts)
        s.inserts = [i.at for i in st.inserts]
        s.pending_slow = st.pending_slow
        s.pending_cut = st.pending_cut
        s.update()
        h._update_title()
        if self._edit is None:
            return
        e = self.edit
        e.set_trim(st.trim_in, st.trim_out, h.duration)
        e.set_zoom(self._zoom_mode())
        e.set_cuts(st.cuts, st.pending_cut is not None)
        e.set_inserts(st.inserts)
        e.set_slows(st.slows)
        e.set_pending(st.pending_slow is not None)
        self._update_crop_card()
        pending = st.pending_slow is not None or st.pending_cut is not None
        hist = st.history
        e.set_history(bool(hist) or pending, h._has_edits() or pending)
        h._update_join_link()
        self._update_summary()
        if e.isVisible():
            self._thumb_timer.start()

    def _update_crop_card(self, live_norm: QRectF | None = None, live_size: tuple[int, int] | None = None) -> None:
        h = self.host
        if self._edit is None:
            return
        st = h.edit_state
        w, h_px, _, _ = h._oriented_size()
        norm = live_norm
        if norm is None and st.crop and w and h_px:
            x, y, cw, ch = st.crop
            norm = QRectF(x / w, y / h_px, cw / w, ch / h_px)
        self.edit.set_crop(st.crop, h.crop_ctrl.cropping, st.rotate, st.hflip, norm, live_size)

    # --- сводка и миниатюры ---------------------------------------------------
    def _update_summary(self) -> None:
        h = self.host
        if self._edit is None:
            return
        st = h.edit_state
        from ..exportdialog import custom_label

        self.edit.set_custom(custom_label(h.saving.custom, h.cfg.export_format))
        if h.idle or not h.duration:
            self.edit.set_summary("")
            return
        job = h._make_job(Path(h.current_path or "x"), Path("x"))
        out_len = output_duration(job)
        parts = []
        length = fmt_time(out_len)
        if abs(out_len - h.duration) > 0.05:
            length = f"{fmt_time(h.duration)} → {fmt_time(out_len)}"
        parts.append(length)
        if st.inserts:
            n = len(st.inserts)
            parts.append(f"+ {n} insert{'s' if n > 1 else ''}")
        dims = output_dims(job)
        if dims:
            size = f"{dims[0]} × {dims[1]}"
            if job.target_mb:
                try:
                    size += f" @ {round(target_plan(job)[1]):g} fps"
                except ValueError:
                    pass
            parts.append(size)
        fmt = {"gif": "GIF", "mp3": "MP3"}.get(job.fmt, "MP4")
        if (job.fmt == "mp4" and (not job.copy or needs_reencode(job))
                and job.codec != "h264"):
            ten = " 10-bit" if pix_fmt(job) != "yuv420p" else ""
            fmt += f" ({CODEC_NAMES.get(job.codec, job.codec)}{ten})"
        parts.append(fmt)
        if (h._has_edits() or job.target_mb or st.mute_export) and job.fmt == "mp4" and not st.inserts:
            parts.append(encoder_selection_label(job))
        if has_enhancements(job):
            parts.append("enhanced")
        if job.copy and job.fmt == "mp4" and copy_blocker(job):
            parts.append(f"re-encoded: {copy_blocker(job)}")
        outs = audio_outputs(job)
        if job.audio_count > 1 and outs:
            parts.append(f"{len(outs)} audio tracks" if len(outs) > 1
                         else ("custom mix" if any(abs(v - 1) > 1e-9 for v in job.audio_volumes)
                               else "audio mixed") if outs[0] is None
                         else f"audio track {outs[0] + 1}")
        if job.target_mb:
            try:
                target_plan(job)
            except ValueError as exc:
                self.edit.set_summary(f"⚠  {exc}")
                return
        size, capped = estimate_bytes(job, h.saving.source_size, h.duration)
        if size:
            parts.append(("≤ " if capped else "≈ ") + fmt_bytes(size))
        lead = "Output:" if (h._has_edits() or job.fmt != "mp4" or job.target_mb
                              or st.mute_export) else "Source:"
        self.edit.set_summary(f"{lead}  " + "   ·   ".join(parts))

    def _request_thumbs(self) -> None:
        h = self.host
        if self._edit is None or h.idle or not h.current_path or not h.duration:
            return
        st = h.edit_state
        fps = h._num(h.player.get("container-fps")) or 30.0
        wanted = {
            "in": st.trim_in if st.trim_in is not None else 0.0,
            "out": st.trim_out if st.trim_out is not None else max(h.duration - 2 / fps, 0),
        }
        if "crop" not in self._thumb_keys or self._thumb_keys.get("crop_force"):
            wanted["crop"] = h.now()
            self._thumb_keys.pop("crop_force", None)
        for slot, t in wanted.items():
            key = (h.current_path, round(t, 3))
            if self._thumb_keys.get(slot) != key:
                self._thumb_keys[slot] = key
                self.thumbs.request(slot, h.current_path, t)

    def _refresh_crop_thumb(self) -> None:
        self._thumb_keys["crop_force"] = True
        self._thumb_timer.start()

    # --- In / Out ----------------------------------------------------------------
    def _frame(self) -> float:
        h = self.host
        return 1.0 / (h._num(h.player.get("container-fps")) or 30.0)

    def _norm_in(self, t: float | None) -> float | None:
        return None if t is None or t <= 1e-3 else t

    def _norm_out(self, t: float | None) -> float | None:
        h = self.host
        return None if t is None or t >= h.duration - 1e-3 else t

    def mark_in(self) -> None:
        h = self.host
        st = h.edit_state
        if h.idle:
            return
        t = h.now()
        frame = self._frame()
        if t >= h.duration - frame / 2:
            h.player.osd("In can’t be at the very end — the clip would be empty")
            return
        h._show_edit()
        new_out = st.trim_out
        note = ""
        if new_out is not None and t > new_out - frame / 2:
            new_out = None
            note = "   ·   Out removed (it was before In)"
        new_in = self._norm_in(t)
        if (new_in, new_out) != (st.trim_in, st.trim_out):
            self._begin_edit()
            st.trim_in, st.trim_out = new_in, new_out
            self._commit_edit()
        h.player.osd(f"In  {fmt_time(t, ms=True)}{note}", 2000 if note else 1000)

    def mark_out(self) -> None:
        h = self.host
        st = h.edit_state
        if h.idle:
            return
        t = h.now()
        frame = self._frame()
        if t <= frame / 2:
            h.player.osd("Out can’t be at the very start — the clip would be empty")
            return
        h._show_edit()
        new_in = st.trim_in
        note = ""
        if new_in is not None and t < new_in + frame / 2:
            new_in = None
            note = "   ·   In removed (it was after Out)"
        new_out = self._norm_out(t)
        if (new_in, new_out) != (st.trim_in, st.trim_out):
            self._begin_edit()
            st.trim_in, st.trim_out = new_in, new_out
            self._commit_edit()
        h.player.osd(f"Out  {fmt_time(t, ms=True)}{note}", 2000 if note else 1000)

    def nudge_point(self, which: str, step: int) -> None:
        """‹ › у миниатюр: сдвинуть начало/конец ровно на кадр."""
        h = self.host
        if h.idle or not h.duration:
            return
        st = h.edit_state
        frame = self._frame()
        changed, new, blocked = st.nudge(which, step, h.duration, frame)
        if changed:
            self._commit_edit()
        elif blocked:
            h.player.osd(blocked)
        h.player.set("pause", True)
        h.player.seek_to(new if which == "in" or st.trim_out is not None
                          else max(h.duration - 0.1, 0.0))

    def _jump_to(self, t: float) -> None:
        h = self.host
        if t < 0:
            t = max(h.duration - 0.1, 0)
        h.player.seek_to(t)

    # --- вставки: фото или видео в точке плеера ---------------------------------------
    def insert_media(self) -> None:
        """Ctrl+I / «+ Insert»: меню — файл, кусок из списка Join или настройки вставки."""
        h = self.host
        if h.idle or not h.duration:
            h.player.osd("Open a video first")
            return
        t = h.now()
        h.player.set("pause", True)
        h._show_edit()
        m = RoundMenu(h)
        act_file = m.addAction("Photo or video file…")
        sub = m.addMenu("From Join list")
        pieces = h._join_pieces()
        for n, p in enumerate(pieces, 1):
            ins = self._new_insert(t, p.path, piece=asdict(p))
            sub.addAction(f"{n}.  {ins.label()}", lambda ins=ins: self._add_insert(ins))
        sub.setEnabled(bool(pieces))
        m.addSeparator()
        act_settings = m.addAction("Settings for new inserts…")
        btn = self.edit.insert_button()
        pos = btn.mapToGlobal(QPoint(0, btn.height())) if btn.isVisible() else QCursor.pos()
        chosen = m.exec(pos)
        if chosen is act_file:
            self.insert_file(t)
        elif chosen is act_settings:
            self.insert_settings()

    def insert_file(self, t: float) -> None:
        """Вставить файл целиком (фото — на заданное число секунд)."""
        h = self.host
        start = h.settings.value("insert_dir") or (
            str(Path(h.current_path).parent) if h.current_path else "")
        exts = " ".join(f"*.{e}" for e in sorted(VIDEO_AND_AUDIO_EXTS | PHOTO_EXTS))
        path = pick_open_file(
            h,
            "Insert a photo or video",
            start,
            f"Photos and videos ({exts});;All files (*)",
        )
        if not path:
            return
        h.settings.setValue("insert_dir", str(Path(path).parent))
        seconds = 0.0
        if is_photo(path):
            seconds, ok = QInputDialog.getDouble(h, "Insert photo", "Show the photo for, seconds:",
                                                 float(h.settings.value("insert_seconds", 3.0)),
                                                 0.5, 60.0, 1)
            if not ok:
                return
            h.settings.setValue("insert_seconds", seconds)
        self._add_insert(self._new_insert(t, path, seconds))

    def _new_insert(self, t: float, path: str, seconds: float = 0.0, piece=None) -> Insert:
        h = self.host
        o = h._insert_options()
        return Insert(t, path, seconds, piece, transition=o.transition, trans_dur=o.trans_dur,
                      fill=o.fill)

    def _add_insert(self, ins: Insert) -> None:
        h = self.host
        st = h.edit_state
        st.add_insert(ins)
        self._commit_edit(show_panel=True)
        h.player.osd(f"Inserted {Path(ins.path).name} at {fmt_time(ins.at, ms=True)} — "
                     "it goes into the clip when you save", 3000)

    def insert_settings(self) -> None:
        """Оформление НОВЫХ вставок и звук клипа со вставками."""
        h = self.host
        o = h._insert_options()
        from .insert_dialog import open_insert_look_dialog

        res = open_insert_look_dialog(
            h,
            "Settings for new inserts",
            "Used for the next inserts. Inserts already made keep their own — "
            "change them in the “Inserted” menu.",
            o.transition, o.trans_dur, o.fill, o.audio,
        )
        if res is None:
            return
        for key, value in zip(("transition", "trans_dur", "fill", "audio"), res):
            h.settings.setValue(f"insert/{key}", value)
        self._update_summary()

    def _insert_look(self, i: int) -> None:
        """Оформление одной вставки (из меню «Inserted»)."""
        h = self.host
        st = h.edit_state
        if not 0 <= i < len(st.inserts):
            return
        ins = st.inserts[i]
        from .insert_dialog import open_insert_look_dialog

        res = open_insert_look_dialog(
            h,
            f"Insert at {fmt_time(ins.at, ms=True)}",
            f"{Path(ins.path).name}: the transition is used on both sides "
            "of this insert.",
            ins.transition, ins.trans_dur, ins.fill,
        )
        if res is None:
            return
        new = replace(ins, transition=res[0], trans_dur=res[1], fill=res[2])
        if new != ins:
            st.replace_insert(i, new)
            self._commit_edit()

    def _insert_remove(self, i: int) -> None:
        h = self.host
        st = h.edit_state
        if st.remove_insert(i):
            self._commit_edit()

    def _clear_inserts(self) -> None:
        h = self.host
        st = h.edit_state
        if st.clear_inserts():
            self._commit_edit()

    def mark_cut(self) -> None:
        """X: начало вырезаемого куска, второй раз — конец."""
        h = self.host
        st = h.edit_state
        if h.idle:
            return
        t = h.now()
        h._show_edit()
        if st.pending_cut is None:
            st.pending_cut = t
            self._commit_edit()
            h.player.osd(f"Cut starts at {fmt_time(t, ms=True)} — press X at the end", 2000)
            return
        a, b = sorted((st.pending_cut, t))
        st.pending_cut = None
        if b - a < 0.05:
            h.player.osd("Part is too short")
        else:
            st.add_cut(a, b)
            h.player.osd(f"Cut {fmt_time(a, ms=True)} – {fmt_time(b, ms=True)}")
        self._commit_edit()

    def _cut_remove(self, i: int) -> None:
        h = self.host
        st = h.edit_state
        if st.remove_cut(i):
            self._commit_edit()

    def _clear_cuts(self) -> None:
        h = self.host
        st = h.edit_state
        if st.clear_cuts():
            self._commit_edit()

    def rotate_video(self) -> None:
        h = self.host
        st = h.edit_state
        if h.idle:
            return
        st.rotate_cw()
        self._commit_frame_change()
        h.player.osd(f"Rotation  {st.rotate}°" if st.rotate else "No rotation")

    def flip_video(self) -> None:
        h = self.host
        st = h.edit_state
        if h.idle:
            return
        st.toggle_hflip()
        self._commit_frame_change()
        h.player.osd("Flipped" if st.hflip else "Not flipped")

    # --- параметры сохранения (не правки — в историю не попадают) ---------------
    def _set_format(self, fmt: str) -> None:
        h = self.host
        h.cfg.set("export_format", fmt)
        if self._edit is not None:
            self._edit.set_export(fmt=fmt)
            self._edit.set_audio(fmt=fmt)
        h._update_summary()
        h.joining.update_summary_if_open()

    def _set_audio_mode(self, mode: str) -> None:
        h = self.host
        h.cfg.set("export_audio", mode)
        if mode != "mix":
            h.audio_mixer.clear_solo()
        if self._edit is not None:
            self._edit.set_audio(mode=mode)
        h._apply_audio_preview()
        h._update_summary()

    def _set_target(self, mb: Any) -> None:
        h = self.host
        h.saving.clear_custom()
        h.cfg.set("target_mb", float(mb or 0))
        if self._edit is not None:
            self._edit.set_export(target=mb)
        h._update_summary()
        h.joining.update_summary_if_open()

    def _set_mute(self, on: bool) -> None:
        h = self.host
        st = h.edit_state
        st.mute_export = on
        if self._edit is not None:
            self._edit.set_audio(mute=on)
        h._update_summary()

    def _set_ramp(self, on: bool) -> None:
        h = self.host
        h.cfg.set("ramp", on)
        self._playback.invalidate_speed()
        h._apply_speed(h.now())
        h._update_summary()

    def mark_slow(self) -> None:
        h = self.host
        st = h.edit_state
        if h.idle:
            return
        t = h.now()
        h._show_edit()
        if st.pending_slow is None:
            st.pending_slow = t
            self._commit_edit()
            h.player.osd(f"Segment starts at {fmt_time(t, ms=True)} — press Z at the end", 2000)
            return
        a, b = sorted((st.pending_slow, t))
        st.pending_slow = None
        if b - a < MIN_SPEED_PIECE:
            h.player.osd("Segment is too short")
        else:
            speed = self.edit.current_slow_speed() if self._edit else h.cfg.slow_speed
            self._begin_edit()
            self._add_slow(a, b, speed)
            h.player.osd(f"Segment {fmt_time(a, ms=True)} – {fmt_time(b, ms=True)}  ·  {fmt_percent(speed)}")
        self._commit_edit()

    def _add_slow(self, a: float, b: float, speed: float) -> None:
        h = self.host
        st = h.edit_state
        st.add_slow(a, b, speed)
        self._playback.invalidate_speed()
        h._apply_speed(h.now())

    def _segment_speed(self, i: int, speed: float) -> None:
        h = self.host
        st = h.edit_state
        if not st.set_segment_speed(i, speed):
            return
        self._playback.invalidate_speed()
        h._apply_speed(h.now())
        self._commit_edit()

    def _segment_remove(self, i: int) -> None:
        h = self.host
        st = h.edit_state
        if not st.remove_segment(i):
            return
        h._apply_speed(h.now())
        self._commit_edit()

    def _clear_slows(self) -> None:
        h = self.host
        st = h.edit_state
        st.clear_slows()
        h._apply_speed(h.now())
        self._commit_edit()
