"""Контроллер очереди видео и запоминания позиции воспроизведения (resume)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from PySide6.QtWidgets import QMessageBox

from .. import APP_NAME
from ..widgets import fmt_time
from .common import same_file
from .queue_store import normalize_resume_position, save_last_position

if TYPE_CHECKING:
    from .ports import VideoQueueHost


class VideoQueueController:
    """Оркестрация веток очереди видео (VideoQueueDialog / VideoQueueStore / mpv playlist) и resume."""

    def __init__(self, host: VideoQueueHost) -> None:
        self.host = host
        self._pending_resume: tuple[str, float] | None = None
        self._queue_branch_map: list[int | None] | None = None

    def open_video_queue(self) -> None:
        from .video_queue import VideoQueueDialog

        h = self.host
        self.persist_playback_position()
        if h.video_mini_active:
            h._hide_mini_hud(animate=False)
        parent = cast(Any, h)
        dialog = VideoQueueDialog(parent)
        accepted = dialog.exec()
        dialog.deleteLater()
        if accepted and dialog.selection:
            branch_id = dialog.selected_branch_id
            entries = list(zip(dialog.branch_index_map, dialog.selection))
            branch_index = dialog.branch_index
            resume = dialog.resume_without_reload
            position = float(getattr(dialog, "resume_position", 0.0) or 0.0)

            def _start() -> None:
                available = [(i, path) for i, path in entries if Path(path).is_file()]
                if not available:
                    QMessageBox.information(parent, APP_NAME, "No available videos in this branch.")
                    return
                branch_map, paths = map(list, zip(*available))
                if branch_index not in branch_map:
                    QMessageBox.information(parent, APP_NAME, "The selected video is no longer available.")
                    return
                idx = branch_map.index(branch_index)
                if resume:
                    h.queue_store.set_active(branch_id, branch_map[idx])
                    h.sync_queue_branch_around_current(paths, idx, branch_map=branch_map)
                    return
                pos = position
                h.queue_store.set_active(branch_id, branch_map[idx], position=pos)
                h.play_queue_branch(paths, idx, branch_map=branch_map, resume_pos=pos)

            h._guard(_start)
        elif dialog.active_items_modified:
            active = h.queue_store.active_branch()
            if active is not None and not h.idle and h.current_path:
                available = [(i, p) for i, p in enumerate(active["items"]) if Path(p).is_file()]
                if available:
                    branch_map, paths = map(list, zip(*available))
                    cur_i = next((pos for pos, p in enumerate(paths) if same_file(p, h.current_path)), None)
                    if cur_i is not None:
                        h.sync_queue_branch_around_current(paths, cur_i, branch_map=branch_map)

    def set_pending_resume(self, path: str | None, pos: float | None) -> None:
        if path and pos is not None and float(pos) > 0.0:
            self._pending_resume = (str(path), float(pos))
        else:
            self._pending_resume = None

    def clear_pending_resume(self) -> None:
        self._pending_resume = None

    def apply_pending_resume(self) -> None:
        h = self.host
        pending = self._pending_resume
        if pending is None or not h.current_path or h.duration <= 0.0:
            return
        target_path, target_pos = pending
        if not same_file(h.current_path, target_path):
            return
        self._pending_resume = None
        if target_pos <= 0.0 or target_pos >= h.duration - 2.0 or h._has_unsaved():
            return
        h.player.seek(target_pos, exact=True)
        if getattr(h.cfg, "show_osd", True):
            h.player.osd(f"Resumed at {fmt_time(target_pos)}", 1800)

    def persist_playback_position(self) -> None:
        """Сохранить текущую секунду для активной ветки и как последний открытый файл."""
        h = self.host
        if h.idle or not h.current_path:
            return
        if not getattr(h.cfg, "video_resume_playback", True):
            return
        raw_pos = h.player.get("time-pos", None)
        dur = float(h.duration or 0.0)
        save_last_position(h.settings, "video", h.current_path, raw_pos, dur)
        if h.queue_store.active_id() is not None:
            h.queue_store.update_active_position(normalize_resume_position(raw_pos, dur))

    def reset_position_on_eof(self) -> None:
        """Сбросить сохранённую позицию в 0 при досмотре файла до конца."""
        h = self.host
        if not h._has_unsaved() and h.current_path:
            save_last_position(h.settings, "video", h.current_path, 0.0, h.duration)
            if h.queue_store.active_id() is not None:
                h.queue_store.update_active_position(0.0)

    def remap_queue_branch(self, branch_id: str, new_indices: dict[int, int]) -> None:
        mapping = self._queue_branch_map
        if mapping is not None and branch_id == self.host.queue_store.active_id():
            self._queue_branch_map = [new_indices.get(i) if i is not None else None for i in mapping]

    def sync_queue_branch_around_current(
        self,
        paths: list[str],
        start_index: int = 0,
        *,
        branch_map: list[int] | None = None,
    ) -> None:
        """Обновить соседние элементы плейлиста mpv без перезагрузки текущего видео."""
        if not paths:
            return
        h = self.host
        self._queue_branch_map = list(branch_map) if branch_map is not None else None
        idx = max(0, min(start_index, len(paths) - 1))
        cur_pos = h.player.get("playlist-pos", None)
        count = int(h.player.get("playlist-count", 0) or 0)
        if not isinstance(cur_pos, int) or cur_pos < 0 or cur_pos >= count:
            h.play_queue_branch(paths, idx, branch_map=branch_map)
            return
        for i in range(count - 1, cur_pos, -1):
            h.player.cmd("playlist-remove", i)
        for _ in range(cur_pos):
            h.player.cmd("playlist-remove", 0)
        for p in paths[idx + 1:]:
            h.player.cmd("loadfile", p, "append")
        tail_len = len(paths) - idx
        for i, p in enumerate(paths[:idx]):
            h.player.cmd("loadfile", p, "append")
            h.player.cmd("playlist-move", tail_len + i, i)
        h._update_file_nav()

    def play_queue_branch(
        self,
        paths: list[str],
        start_index: int = 0,
        *,
        branch_map: list[int] | None = None,
        resume_pos: float = 0.0,
    ) -> None:
        """Открыть ветку очереди, начиная с указанного индекса."""
        if not paths:
            return
        h = self.host
        self.persist_playback_position()
        self._queue_branch_map = list(branch_map) if branch_map is not None else None
        h.files.clear_pending_subtitles()
        idx = max(0, min(start_index, len(paths) - 1))
        first = Path(paths[idx])
        if first.exists():
            h.settings.setValue("last_dir", str(first.parent))
        h.current_path = None
        h.reset_edit()
        self.set_pending_resume(paths[idx], resume_pos)
        if idx == 0:
            h.player.load(paths)
            return
        h.player.cmd("loadfile", paths[idx], "replace")
        for p in paths[idx + 1:]:
            h.player.cmd("loadfile", p, "append")
        tail_len = len(paths) - idx
        for i, p in enumerate(paths[:idx]):
            h.player.cmd("loadfile", p, "append")
            h.player.cmd("playlist-move", tail_len + i, i)

    def leave_video_queue(self) -> None:
        """Выйти из активной ветки очереди, не удаляя её и не прерывая текущее видео."""
        h = self.host
        self.persist_playback_position()
        h.queue_store.leave_active()
        self._queue_branch_map = None
        if not h.idle:
            count = h.player.get("playlist-count", 0) or 0
            pos = h.player.get("playlist-pos", 0) or 0
            if count > 1 and isinstance(pos, int) and 0 <= pos < count:
                for i in range(count - 1, pos, -1):
                    h.player.cmd("playlist-remove", i)
                for _ in range(pos):
                    h.player.cmd("playlist-remove", 0)
        h._update_title()
        h._update_file_nav()
        h._sync_taskbar_state()

    def sync_playlist_pos(self) -> None:
        """Синхронизировать активный индекс ветки очереди при смене playlist-pos в mpv."""
        h = self.host
        if h.queue_store.active_id() is None:
            return
        pos = h.player.get("playlist-pos", -1)
        branch = h.queue_store.active_branch()
        if not isinstance(pos, int) or pos < 0 or branch is None or not branch["items"]:
            return
        bmap = self._queue_branch_map
        if bmap is not None and pos < len(bmap):
            mapped = bmap[pos]
            if mapped is not None and 0 <= mapped < len(branch["items"]):
                h.queue_store.update_active_index(mapped)
            return
        cur_fn = h.player.get(f"playlist/{pos}/filename", "") or ""
        if cur_fn:
            cur_norm = os.path.normcase(os.path.abspath(cur_fn))
            items = branch["items"]
            matched = None
            for i, p in enumerate(items):
                if os.path.normcase(os.path.abspath(p)) == cur_norm:
                    matched = i
                    break
            if matched is None:
                cur_name = Path(cur_fn).name.casefold()
                for i, p in enumerate(items):
                    if Path(p).name.casefold() == cur_name and Path(p).is_file():
                        matched = i
                        break
            if matched is not None:
                h.queue_store.update_active_index(matched)
        elif pos < len(branch["items"]):
            h.queue_store.update_active_index(pos)
