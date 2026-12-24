"""Управление воспроизведением, очередью треков, событиями mpv и транспортом AudioWindow."""
from __future__ import annotations

import json
import os
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer

from .. import theme
from ..widgets.common import fmt_time
from .common import ROLE_INDEX, log, same_track_path

if TYPE_CHECKING:
    from .ports import PlaybackHost


class AudioPlaybackController:
    """Координирует загрузку треков, очередь, шафл/повтор, события mpv и перемотку."""

    def __init__(self, host: PlaybackHost):
        self.host = host
        self.duration = 0.0
        self.repeat_mode = "all"  # off | all | one
        self.paused = True
        self.scrubbing = False
        self._scrub_was_playing = False
        self._pending_restore: tuple[Path, float, bool] | None = None
        self._startup_resume_eligible = True
        self._back_tracks: deque[Path] = deque(maxlen=500)
        self._forward_tracks: deque[Path] = deque(maxlen=500)
        self.undo_queue: deque = deque(maxlen=10)
        self._restart_until = 0.0
        self._file_check = 0
        self._pending_track_load: tuple[Path, float | None, bool] | None = None
        self._last_track_switch_ts = 0.0
        self._track_load_timer = QTimer(host.as_widget(), singleShot=True, interval=55)
        self._track_load_timer.timeout.connect(self._flush_track_load)

    def set_scrubbing(self, value: bool) -> None:
        self.scrubbing = bool(value)

    @property
    def pending_track_load(self) -> tuple[Path, float | None, bool] | None:
        return self._pending_track_load

    @pending_track_load.setter
    def pending_track_load(self, value: tuple[Path, float | None, bool] | None) -> None:
        self._pending_track_load = value

    def has_undo(self) -> bool:
        return bool(self.undo_queue)

    def set_paused_ui(self, paused: bool) -> None:
        self.paused = bool(paused)
        self.host.play_btn.setText(theme.icon("play" if self.paused else "pause"))
        if hasattr(self.host, "mini_pane"):
            self.host.mini_pane.set_paused(self.paused)
        self.host.track_meta.sync_live_bitrate_timer()
        self.host.win_media.publish_system_media()
        self.host.win_media.sync_taskbar_state()

    def queue_source_key(self) -> str:
        active = self.host.saved_playlists.active_id
        if active:
            return f"saved:{active}"
        if self.host.playlist._playlist_file is not None:
            return f"m3u:{os.path.normcase(str(self.host.playlist._playlist_file))}"
        if self.host.playlist._playlist_folder is not None:
            return f"dir:{os.path.normcase(str(self.host.playlist._playlist_folder))}"
        return ""

    def persist_queue_state(self) -> None:
        settings = self.host.qsettings()
        settings.setValue("audio_shuffle", bool(self.host.shuffle_enabled))
        src = self.queue_source_key()
        if self.host.shuffle_enabled and self.host.queue and src:
            settings.setValue("audio_shuffle_source", src)
            settings.setValue(
                "audio_shuffle_queue",
                json.dumps([str(p) for p in self.host.queue], ensure_ascii=False),
            )
        elif not self.host.shuffle_enabled:
            settings.remove("audio_shuffle_source")
            settings.remove("audio_shuffle_queue")

    def _try_restore_shuffled_queue(self, target_track: Path | None) -> int | None:
        src = self.queue_source_key()
        pl = self.host.playlist
        if not (pl.shuffle_enabled and src and pl.ordered_queue):
            return None
        settings = self.host.qsettings()
        if str(settings.value("audio_shuffle_source", "")) != src:
            return None
        raw = settings.value("audio_shuffle_queue", "")
        if not isinstance(raw, str) or not raw:
            return None
        try:
            saved_paths = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(saved_paths, list) or not saved_paths:
            return None
        by_key = {_norm_path_key(p): p for p in pl.ordered_queue}
        restored: list[Path] = []
        seen: set[str] = set()
        for item in saved_paths:
            if not isinstance(item, str) or not item:
                continue
            key = _norm_path_key(item)
            if key in by_key and key not in seen:
                seen.add(key)
                restored.append(by_key[key])
        if not restored:
            return None
        for p in pl.ordered_queue:
            key = _norm_path_key(p)
            if key not in seen:
                seen.add(key)
                restored.append(p)
        pl.queue = restored
        if target_track is not None:
            tkey = _norm_path_key(target_track)
            for idx, p in enumerate(restored):
                if _norm_path_key(p) == tkey:
                    return idx
        return 0

    def load_tracks(
        self,
        tracks: list[Path],
        start_index: int = 0,
        *,
        preserve_order: bool = False,
        paused: bool = False,
        saved_playlist_id: str | None = None,
        playlist_file: Path | None = None,
        playlist_folder: Path | None = None,
        restore_shuffled: bool = False,
    ) -> None:
        self._back_tracks.clear()
        self._forward_tracks.clear()
        self.reset_removals()
        self.host.queue_panel.list.clearSelection()
        self.host.queue_panel.missing_paths.clear()
        self.host.saved_playlists.set_active(saved_playlist_id)
        target_track = tracks[start_index] if 0 <= start_index < len(tracks) else None
        chosen = self.host.playlist.load_tracks(
            tracks,
            start_index,
            preserve_order=preserve_order,
            playlist_file=playlist_file,
            playlist_folder=playlist_folder,
        )
        if restore_shuffled and self.host.playlist.shuffle_enabled:
            restored_idx = self._try_restore_shuffled_queue(target_track)
            if restored_idx is not None:
                chosen = restored_idx
        self.persist_queue_state()
        if hasattr(self.host, "queue_panel"):
            self.host.queue_panel.clear_thumbs()
            self.host.queue_panel.set_reorder_enabled(True)
            if self.host.queue_panel.search.text():
                self.host.queue_panel.search.blockSignals(True)
                self.host.queue_panel.search.clear()
                self.host.queue_panel.search.blockSignals(False)
        if chosen >= 0:
            self.index_queue_tags(self.host.playlist.ordered_queue)
            if self._play_first_available(range(chosen, len(self.host.queue)), paused=paused):
                return
            if self._play_first_available(range(chosen), paused=paused):
                return
        self.clear_loaded_track()

    def toggle_shuffle(self, on: bool) -> None:
        was_empty = self.host.current_path is None
        self.reset_removals()
        self.host.playlist.toggle_shuffle(on)
        self.persist_queue_state()
        if hasattr(self.host, "queue_panel"):
            self.host.queue_panel.set_reorder_enabled(True)
        multi = len(self.host.queue) > 1
        self.host.prev_btn.setEnabled(multi or self.host.current_path is not None)
        self.host.next_btn.setEnabled(multi)
        self.host.mini_pane.set_nav_enabled(multi, has_track=self.host.current_path is not None)
        if not on and was_empty and self.host.queue:
            self.sync_queue_sidebar(force_rebuild=True, ensure_visible=True)
            self._play_first_available(range(len(self.host.queue)), paused=True)
            return
        self.sync_queue_sidebar(force_rebuild=True, ensure_visible=True)

    def sync_queue_sidebar(self, *, ensure_visible: bool = False, force_rebuild: bool = False) -> None:
        self.host.win_media.publish_system_media()
        self.host.win_media.sync_taskbar_state()
        if self.host.replay.current == self.host.current_path and self.host.current_path is not None:
            self.host.replay.update_following(self.upcoming_tracks(), queue=self.host.playlist.ordered_queue)
        if hasattr(self.host, "queue_panel"):
            self.host.queue_panel.set_data(
                self.host.queue,
                self.host.index,
                self.host.playlist.tag_cache,
                ensure_visible=ensure_visible,
                force_rebuild=force_rebuild,
            )
        self.host.saved_playlists.sync_playback_state()

    def on_queue_reordered(self, order: list[int]) -> None:
        """Применить новый порядок треков после перетаскивания."""
        self.reset_removals()
        self.host.playlist.reorder_from_indices(order)
        self.persist_queue_state()
        self.sync_queue_sidebar(force_rebuild=True)

    def move_in_default_order(self, queue_idx: int, *, target_pos: int | None = None, delta: int | None = None) -> None:
        """Переместить трек в дефолтном порядке (до шафла) и сохранить на диск."""
        if self.host.playlist.move_in_default_order(queue_idx, target_pos=target_pos, delta=delta):
            self.reset_removals()
            self.sync_queue_sidebar(force_rebuild=True)

    def play_next_in_queue(self, queue_idx: int) -> None:
        self.play_next_many([queue_idx])

    def play_next_many(self, indices) -> None:
        if self.host.playlist.play_next_many(indices):
            self.host.queue_panel.list.clearSelection()
            self.reset_removals()
            self._forward_tracks.clear()
            self.persist_queue_state()
            self.sync_queue_sidebar(force_rebuild=True)

    def reset_removals(self) -> None:
        self.undo_queue.clear()
        self.host.undo_notice_widget().hide()

    def undo_removal(self) -> None:
        if not self.undo_queue:
            return
        self.host.undo_notice_widget().hide()
        current = self.host.current_path
        pl = self.host.playlist
        pl.queue, pl.ordered_queue, old, active = self.undo_queue.pop()
        self.host.saved_playlists.set_active(active, remember_path=(current or old) if active else None)
        self.persist_queue_state()
        self.index_queue_tags(pl.queue)
        if current in pl.queue:
            pl.index = pl.queue.index(current)
            multi = len(pl.queue) > 1
            self.host.prev_btn.setEnabled(True)
            self.host.next_btn.setEnabled(multi)
            self.host.mini_pane.set_nav_enabled(multi, has_track=True)
            self.sync_queue_sidebar(force_rebuild=True)
        elif old not in pl.queue or not self.play_index(pl.queue.index(old), paused=True):
            self.clear_loaded_track()

    def remove_from_queue(self, queue_idx: int) -> None:
        self.remove_many([queue_idx])

    def remove_many(self, indices) -> None:
        rows = sorted({i for i in indices if 0 <= i < len(self.host.queue)}, reverse=True)
        if not rows:
            return
        self.host.queue_panel.list.clearSelection()
        self.undo_queue.append(
            (
                list(self.host.queue),
                list(self.host.ordered_queue()),
                self.host.current_path,
                self.host.saved_playlists.active_id,
            )
        )
        _, was_current = self.host.playlist.remove_rows(rows)
        self.persist_queue_state()
        notice = self.host.undo_notice_widget()
        notice.setText(("Track removed" if len(rows) == 1 else f"{len(rows)} tracks removed") + "    Undo")
        notice.adjustSize()
        notice.move(
            max(0, (self.host.width() - notice.width()) // 2),
            max(0, self.host.height() - notice.height() - 12),
        )
        notice.show()
        notice.raise_()
        self.host.notice_timer().start()
        if not self.host.queue:
            self.host.saved_playlists.set_active(None)
            self.clear_loaded_track()
            return
        multi = len(self.host.queue) > 1
        self.host.prev_btn.setEnabled(multi or self.host.current_path is not None)
        self.host.next_btn.setEnabled(multi)
        self.host.mini_pane.set_nav_enabled(multi, has_track=self.host.current_path is not None)
        if was_current:
            rem_indices = ((self.host.index + offset) % len(self.host.queue) for offset in range(len(self.host.queue)))
            if not self._play_first_available(rem_indices, paused=self.paused):
                self.clear_loaded_track()
        else:
            self.sync_queue_sidebar(force_rebuild=True)

    def clear_loaded_track(self) -> None:
        self.host.playlist.clear_current_track()
        self._pending_track_load = self._pending_restore = None
        self._track_load_timer.stop()
        self.host.replay.reset()
        self.host.engine.cmd("stop")
        self.duration = 0.0
        self.host.seek.setRange(0, 0)
        self.update_time_labels(0.0)
        self.host.tags_btn.setEnabled(False)
        self.host.prev_btn.setEnabled(bool(self.host.queue))
        self.host.next_btn.setEnabled(bool(self.host.queue))
        self.host.track_meta.clear_display()
        self.set_paused_ui(True)
        self.host.setWindowTitle("Audio")
        self.host.mini_ctrl.sync_from_current()
        self.sync_queue_sidebar(force_rebuild=True)

    def selected_rows(self) -> list[int]:
        return sorted(it.data(ROLE_INDEX) for it in self.host.queue_panel.list.selectedItems())

    def remove_unavailable(self) -> None:
        self.check_files(remove=True)

    def check_files(self, *, remove: bool = False) -> None:
        self._file_check += 1
        token = self._file_check
        paths = tuple(self.host.queue)

        def ready(missing) -> None:
            if (not remove and token != self._file_check) or tuple(self.host.queue) != paths:
                return
            if not remove and missing == self.host.queue_panel.missing_paths:
                return
            self.host.queue_panel.missing_paths = missing
            if remove and missing:
                self.remove_many([i for i, p in enumerate(paths) if p in missing])
            else:
                self.sync_queue_sidebar()

        self.host.playlist.check_files(paths, ready, explicit=remove)

    def _on_queue_tags_indexed(self) -> None:
        if not self.host.is_closing() and hasattr(self.host, "queue_panel") and self.host.queue_panel.isVisible():
            self.sync_queue_sidebar()
        self.host.saved_playlists.on_tags_updated()

    def index_queue_tags(self, paths: list[Path]) -> None:
        """Быстро проиндексировать только текстовые теги всей очереди в фоне (0 байт картинок в кэше)."""
        self.check_files()
        self.host.playlist.index_queue_tags(paths, on_ready=self._on_queue_tags_indexed)

    def upcoming_tracks(self) -> list[Path]:
        if self.repeat_mode == "one" or self.host.index < 0:
            return []
        paths: list[Path] = []
        queue = self.host.queue
        write_path = self.host.tag_writer.write_path
        for offset in range(1, min(3, len(queue))):
            i = self.host.index + offset
            if i >= len(queue) and self.repeat_mode != "all":
                break
            path = queue[i % len(queue)]
            if path != write_path and path not in paths:
                paths.append(path)
        return paths

    def play_index(
        self,
        idx: int,
        *,
        start: float | None = None,
        paused: bool = False,
        ensure_visible: bool = True,
        navigating: bool = False,
    ) -> bool:
        if not (0 <= idx < len(self.host.queue)) or not self.host.queue[idx].is_file():
            return False
        if self.host.tag_writer.is_holding_file(self.host.queue[idx]):
            return False
        previous = self.host.current_path
        p = self.host.playlist.select_index(idx)
        if p is None:
            return False
        if previous is not None and previous != p and not navigating and previous in self.host.queue:
            self._back_tracks.append(previous)
            self._forward_tracks.clear()
        self._restart_until = 0.0
        self.host.saved_playlists.remember_played_track(p)
        self.host.replay.discard_track()
        self.scrubbing = False
        self._pending_restore = None
        if hasattr(self.host, "mini_pane") and hasattr(self.host.mini_pane, "cover"):
            self.host.mini_pane.cancel_scrub()
        self.duration = 0.0
        self.host.seek.setRange(0, 0)
        self.host.time_l.setText("0:00")
        self.host.time_r.setText("0:00")
        self.host.tags_btn.setEnabled(True)
        multi = len(self.host.queue) > 1
        self.host.prev_btn.setEnabled(multi or self.host.current_path is not None)
        self.host.next_btn.setEnabled(multi)
        self.host.mini_pane.set_nav_enabled(multi, has_track=self.host.current_path is not None)
        self.host.mini_pane.set_progress(0.0, 0.0)
        self.host.track_meta.set_track_caption(p.stem)
        self.host.mini_pane.set_title(p.stem)
        self.set_paused_ui(paused)
        self.sync_queue_sidebar(ensure_visible=ensure_visible)
        if start is None and self._startup_resume_eligible:
            self._startup_resume_eligible = False
            if getattr(self.host.cfg, "audio_resume_playback", False):
                from ..window.queue_store import load_last_position

                saved = load_last_position(self.host.qsettings(), "audio", p)
                if saved > 0.0:
                    start = saved
        else:
            self._startup_resume_eligible = False
        now = time.monotonic()
        if now - self._last_track_switch_ts >= 0.09 and not self._track_load_timer.isActive():
            self._last_track_switch_ts = now
            self.commit_track_load(p, start=start, paused=paused)
        else:
            self._last_track_switch_ts = now
            self._pending_track_load = (p, start, paused)
            self._track_load_timer.start()
        return True

    def _flush_track_load(self) -> None:
        pending, self._pending_track_load = self._pending_track_load, None
        if pending is None or self.host.is_closing():
            return
        p, start, paused = pending
        self.commit_track_load(p, start=start, paused=paused)

    def commit_track_load(self, p: Path, *, start: float | None = None, paused: bool = False) -> None:
        if self.host.is_closing():
            return
        self.host.track_meta.request_tags_and_cover(p)

        def load() -> None:
            if not self.host.is_closing() and self.host.current_path == p:
                self.host.engine.load_file(p, start=start, paused=paused)

        if self.host.cfg.audio_replaygain != "no" and self.host.engine.get("path"):
            self.host.engine.cmd("stop")
        self.host.replay.select(
            p,
            self.upcoming_tracks(),
            self.host.cfg.audio_replaygain,
            load,
            queue=self.host.playlist.ordered_queue,
        )

    def resume_after_tag_write(self, path: Path, pos: float, paused: bool) -> None:
        self._pending_restore = (path, pos, paused)
        self.commit_track_load(path, start=pos, paused=paused)

    def step(self, delta: int) -> None:
        if delta < 0 and self.host.current_path is not None and self._pending_track_load is None:
            now = time.monotonic()
            pos_s = float(self.host.engine.get("time-pos", 0.0) or 0.0)
            if pos_s <= 0.0:
                pos_s = self.host.seek.value() / 1000.0
            if len(self.host.queue) == 1 or (pos_s >= 3.0 and now >= self._restart_until):
                self._restart_until = now + 0.6
                self.host.engine.seek_to(0.0)
                self.on_prop("time-pos", 0.0)
                return
        source, target = self._back_tracks, self._forward_tracks
        if delta > 0:
            source, target = target, source
        current = self.host.current_path
        while source:
            path = source.pop()
            if path != current and path in self.host.queue and self.play_index(
                self.host.queue.index(path), paused=self.paused, navigating=True
            ):
                if current is not None:
                    target.append(current)
                return
        nxt = self.host.playlist.step_index(delta)
        if nxt is not None:
            direction = 1 if delta >= 0 else -1
            indices = ((nxt + offset * direction) % len(self.host.queue) for offset in range(len(self.host.queue)))
            for idx in indices:
                if self.play_index(idx, paused=self.paused, navigating=True):
                    if current is not None and current != self.host.current_path:
                        target.append(current)
                    break

    def _play_first_available(self, indices, *, paused: bool = False) -> bool:
        return any(self.play_index(idx, paused=paused) for idx in indices)

    # --- события mpv --------------------------------------------------------
    def on_prop(self, name: str, value: Any) -> None:
        if self.host.is_closing():
            return
        if self.host.current_path is None and name in ("time-pos", "duration", "pause", "eof-reached"):
            return
        if name == "time-pos":
            if not self.scrubbing and value is not None:
                if self.host.isMinimized():
                    return
                pos = float(value)
                if self.host.is_mini_mode():
                    self.host.mini_pane.set_progress(pos, self.duration)
                    return
                target_ms = int(round(pos * 1000))
                dur_ms = max(1, self.host.seek.maximum())
                seek_w = max(1, self.host.seek.width())
                subpx_steps = max(4, int(round(self.host.devicePixelRatioF() * 4)))
                step_ms = max(1, int(dur_ms / (seek_w * subpx_steps)))
                cur_ms = self.host.seek.value()
                if abs(target_ms - cur_ms) >= step_ms or target_ms == 0 or target_ms >= dur_ms:
                    self.host.seek.blockSignals(True)
                    self.host.seek.setValue(target_ms)
                    self.host.seek.blockSignals(False)
                self.update_time_labels(pos)
        elif name == "duration":
            self.duration = float(value or 0.0)
            self.host.track_meta.refresh_caption_for_duration()
            self.host.seek.setRange(0, int(round(self.duration * 1000)))
            cur_pos = min(self.duration, max(0.0, self.host.seek.value() / 1000.0)) if self.duration > 0 else 0.0
            self.update_time_labels(cur_pos)
            self.host.mini_pane.set_progress(cur_pos, self.duration)
            self.host.track_meta.refresh_tech_label()
            if self._pending_restore is not None:
                restore_path, pos, was_paused = self._pending_restore
                self._pending_restore = None
                if restore_path == self.host.current_path:
                    if pos > 0.2 and self.duration > 0:
                        self.host.engine.seek_to(min(pos, max(self.duration - 0.1, 0.0)))
                    self.host.engine.set("pause", was_paused)
        elif name == "pause":
            self.set_paused_ui(bool(value))
        elif name == "eof-reached" and value:
            self.on_eof_reached()
        elif name == "mute":
            self.host.volume_ui.on_engine_mute(value)
        elif name == "volume":
            self.host.volume_ui.on_engine_volume(value)
        elif name in ("audio-codec-name", "audio-params"):
            self.host.track_meta.refresh_tech_label()
        elif name == "metadata" and isinstance(value, dict) and self.host.current_path is not None:
            self._on_metadata_prop(value)

    def on_eof_reached(self) -> None:
        if self._pending_track_load:
            return
        if self.host.tag_writer.is_holding_file(self.host.current_path):
            return
        eng_path = self.host.engine.get("path")
        if eng_path and self.host.current_path is not None and not same_track_path(eng_path, self.host.current_path):
            return
        if self.repeat_mode == "one" or (self.repeat_mode == "all" and len(self.host.queue) == 1):
            if self.host.current_path is not None and self.host.current_path.is_file():
                self.host.engine.seek_to(0.0)
                self.host.engine.set("pause", False)
            else:
                self.host.engine.set("pause", True)
                self.set_paused_ui(True)
                self.sync_queue_sidebar()
            return
        if self._play_first_available(range(self.host.index + 1, len(self.host.queue))):
            return
        if self.repeat_mode == "all":
            if self._play_first_available(range(self.host.index)):
                return
            if self.host.current_path is not None and self.host.current_path.is_file():
                self.host.engine.seek_to(0.0)
                self.host.engine.set("pause", False)
                return
        self.host.engine.set("pause", True)

    def _on_metadata_prop(self, value: dict) -> None:
        path = self.host.current_path
        if path is None:
            return
        cached = self.host.cached_tags(path)
        if cached is not None and not cached.title:
            lower = {str(k).lower(): str(v) for k, v in value.items() if v is not None}
            if lower.get("title"):
                cached.title = lower["title"]
                cached.artist = cached.artist or lower.get("artist", "")
                cached.album = cached.album or lower.get("album", "")
                self.host.track_meta.apply_tags_to_ui(
                    path,
                    cached,
                    update_cover=cached.cover_bytes is not None,
                )

    def on_error(self, msg: str) -> None:
        log.warning("Audio player error: %s", msg)

    def update_time_labels(self, pos: float) -> None:
        pos = max(pos, 0.0)
        rem = max(self.duration - pos, 0.0)
        left = fmt_time(pos)
        right = "-" + fmt_time(rem) if self.duration > 0 else "0:00"
        if self.host.time_l.text() != left:
            self.host.time_l.setText(left)
        if self.host.time_r.text() != right:
            self.host.time_r.setText(right)

    # --- транспорт и перемотка ----------------------------------------------
    def toggle_pause(self) -> None:
        if self.host.current_path is None:
            return
        if self._pending_track_load is not None:
            self.set_playback_paused(not self._pending_track_load[2])
            return
        at_end = bool(self.host.engine.get("eof-reached", False))
        paused = bool(self.host.engine.get("pause", self.paused))
        self.set_playback_paused(not paused and not at_end)

    def set_playback_paused(self, paused: bool) -> None:
        if self.host.current_path is None:
            return
        if self._pending_track_load is not None:
            path, start, _ = self._pending_track_load
            self._pending_track_load = (path, start, paused)
            self.set_paused_ui(paused)
            return
        at_end = bool(self.host.engine.get("eof-reached", False))
        if not paused and at_end:
            self.host.engine.seek_to(0.0)
        if paused != bool(self.host.engine.get("pause", self.paused)) or (not paused and at_end):
            self.host.engine.set("pause", paused)
        self.set_paused_ui(paused)

    def stop_playback(self) -> None:
        if self.host.current_path is None:
            return
        self.set_playback_paused(True)
        self.host.engine.seek_to(0.0)
        self.host.seek.blockSignals(True)
        self.host.seek.setValue(0)
        self.host.seek.blockSignals(False)
        self.update_time_labels(0.0)
        self.host.mini_pane.set_progress(0.0, self.duration)

    def on_seek_press(self) -> None:
        self.scrubbing = True
        self.host.volume_ui.cancel_gesture(immediate=True)
        self._scrub_was_playing = not self.paused
        if self._scrub_was_playing:
            self.host.engine.set("pause", True)
        self.host.engine.seek_to(self.host.seek.value() / 1000.0)

    def on_seek_move(self, ms: int) -> None:
        t = ms / 1000.0
        self.update_time_labels(t)
        self.host.mini_pane.set_progress(t, self.duration)
        self.host.engine.seek_to(t)

    def seek_fraction(self, frac: float) -> None:
        if self.duration <= 0:
            return
        t = max(0.0, min(self.duration, float(frac) * self.duration))
        self.update_time_labels(t)
        self.host.engine.seek_to(t)

    def on_mini_scrub_start(self) -> None:
        self.scrubbing = True
        self.host.volume_ui.cancel_gesture(immediate=True)
        self._scrub_was_playing = not self.paused
        if self._scrub_was_playing:
            self.host.engine.set("pause", True)

    def on_mini_scrub_end(self) -> None:
        if self._scrub_was_playing:
            self.host.engine.set("pause", False)
        self.scrubbing = False

    def on_seek_release(self) -> None:
        self.host.engine.seek_to(self.host.seek.value() / 1000.0)
        if self._scrub_was_playing:
            self.host.engine.set("pause", False)
        self.scrubbing = False

    def locate_current_track(self) -> None:
        """Открыть очередь (если закрыта) и прокрутить ровно к играющему треку."""
        if self.host.current_path is None or not self.host.has_tracks():
            return
        opened_now = not self.host.is_queue_open()
        if opened_now:
            self.host.set_queue_open(True)
        self.host.queue_panel.show_queue()
        lay = self.host.layout()
        if lay is not None:
            lay.activate()
        self.host.queue_panel.scroll_to_current()
        if opened_now:
            QTimer.singleShot(0, self._scroll_queue_if_open)

    def _scroll_queue_if_open(self) -> None:
        if not self.host.is_closing() and self.host.is_queue_open() and self.host.queue_panel.isVisible():
            self.host.queue_panel.scroll_to_current()

    def cycle_repeat(self) -> None:
        order = ("all", "one", "off")
        self.repeat_mode = order[(order.index(self.repeat_mode) + 1) % len(order)]
        self.host.replay.update_following(self.upcoming_tracks(), queue=self.host.playlist.ordered_queue)
        self.host.repeat_btn.set_state(self.repeat_mode)
        self.host.repeat_btn.setAccessibleName(
            {"all": "Repeat: All", "one": "Repeat: Track", "off": "Repeat: Off"}[self.repeat_mode]
        )
        if hasattr(self.host, "mini_pane"):
            self.host.mini_pane.set_repeat_mode(self.repeat_mode, flash=self.host.is_mini_mode())

    def save_resume_position_on_close(self) -> None:
        path = self.host.current_path
        if (
            path is not None
            and getattr(self.host.cfg, "audio_resume_playback", False)
            and self._pending_track_load is None
            and same_track_path(self.host.engine.get("path", None), path)
        ):
            from ..window.queue_store import save_last_position

            cur_pos = self.host.engine.get("time-pos", None)
            save_last_position(self.host.qsettings(), "audio", path, cur_pos, self.duration)

    def shutdown(self) -> None:
        self._track_load_timer.stop()
        self._pending_track_load = None


def _norm_path_key(path: Path | str) -> str:
    """Нормализовать путь для сопоставления в шафле без падения на OSError."""
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except OSError:
        return os.path.normcase(str(path))
