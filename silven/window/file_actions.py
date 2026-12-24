"""Qt and playback effects used by the file controller."""
from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from .. import APP_NAME
from ..media import PLAYLIST_EXTS, VIDEO_AND_AUDIO_EXTS
from ..widgets.common import confirm_move_to_trash, restore_minimized
from ..winintegration.shell import TrashCancelled, move_to_trash
from .common import pick_open_files, same_file
from .ports import FileEditChoice, PendingFileEdits, TrashStatus

if TYPE_CHECKING:
    from .main import MainWindow


class QtFileHost:
    """Keep the parent window inside the adapter for file operations."""

    def __init__(self, window: MainWindow) -> None:
        self._window = window

    @property
    def idle(self) -> bool:
        return self._window.idle

    @property
    def current_path(self) -> str | None:
        return self._window.current_path

    @property
    def saving_busy(self) -> bool:
        return self._window.saving.busy

    @property
    def replacing_file(self) -> bool:
        return self._window.saving.swapping

    def has_unsaved(self) -> bool:
        return self._window.edit_state.has_unsaved()

    def pending_edits(self) -> PendingFileEdits:
        window = self._window
        state = window.edit_state
        return PendingFileEdits(window.current_path, state.snapshot()._replace(zoom=None),
                                tuple(state.unsaved_summary()))

    def choose_edit_action(self, edits: PendingFileEdits) -> FileEditChoice:
        name = Path(edits.source or "").name or "video"
        box = QMessageBox(self._window)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(f"Save your edits to “{name}”?")
        box.setInformativeText(f"You have unsaved edits ({', '.join(edits.summary)}). "
                               "They’ll be lost if you don’t save them.")
        save = box.addButton("Save Copy", QMessageBox.AcceptRole)
        replace = box.addButton("Replace Original", QMessageBox.AcceptRole)
        discard = box.addButton("Don’t Save", QMessageBox.DestructiveRole)
        box.addButton("Cancel", QMessageBox.RejectRole)
        box.setDefaultButton(save)
        box.exec()
        box.deleteLater()
        clicked = box.clickedButton()
        if clicked is save:
            return FileEditChoice.SAVE_COPY
        if clicked is replace:
            return FileEditChoice.REPLACE
        if clicked is discard:
            return FileEditChoice.DISCARD
        return FileEditChoice.CANCEL

    def notify(self, message: str) -> None:
        self._window.player.osd(message, 2000)

    def save_then(self, action: Callable[[], None]) -> None:
        self._window.saving.save_copy(after_success=action)

    def replace_then(self, action: Callable[[], None]) -> None:
        self._window.saving.replace_original(confirmed=True, after_success=action)

    def reset_edit(self) -> None:
        self._window.reset_edit()

    def set_keep_open(self, value: str) -> None:
        self._window.player.set("keep-open", value)

    def choose_files(self) -> list[str]:
        window = self._window
        start = window.settings.value("last_dir", str(Path.home()))
        patterns = " ".join(f"*.{ext}" for ext in sorted(VIDEO_AND_AUDIO_EXTS | PLAYLIST_EXTS))
        return pick_open_files(window, "Open", start, f"Media & playlists ({patterns});;All files (*)")

    def show_window(self) -> None:
        window = self._window
        if not window.isVisible():
            window.show()
        restore_minimized(window)
        window.raise_()
        window.activateWindow()

    def stop_video(self) -> None:
        window = self._window
        if window.isFullScreen():
            window.exit_fullscreen()
        window.persist_playback_position()
        window.clear_pending_resume()
        window.player.cmd("stop")
        window.player.cmd("playlist-clear")
        window.current_path = None
        window.placeholder.set_error("")
        window.reset_edit()
        window.editing.hide_for_file_close()
        window.bar.edit.setChecked(False)
        window._preview_changed()
        window._refresh_recent()

    def open_files(self, paths: list[str]) -> None:
        self._window.open_files(paths)

    def load_videos(self, paths: list[str], *, from_queue: bool) -> None:
        from .queue_store import load_last_position

        window = self._window
        window.persist_playback_position()
        if not from_queue:
            window.queue_store.leave_active()
        first = Path(paths[0])
        if first.exists():
            window.settings.setValue("last_dir", str(first.parent))
        if not from_queue and not window._has_unsaved() and getattr(window.cfg, "video_resume_playback", True):
            resume_pos = load_last_position(window.settings, "video", str(first))
            window.set_pending_resume(str(first), resume_pos)
        else:
            window.clear_pending_resume()
        window.current_path = None  # даже тот же файл — новое состояние монтажа
        window.reset_edit()
        window.player.load(paths)

    def append_video(self, path: str) -> None:
        self._window.player.cmd("loadfile", path, "append-play")

    def reopen_in_queue(self, source: Path, output: Path) -> bool:
        window = self._window
        branch = window.queue_store.active_branch()
        if branch is None:
            return False
        items = list(branch["items"])
        for index, path in enumerate(items):
            if same_file(path, str(source)) or same_file(path, str(output)):
                items[index] = str(output)
                window.queue_store.set_items(branch["id"], items, current_index=index)
                available = [(i, p) for i, p in enumerate(items) if Path(p).is_file()]
                branch_map = [i for i, _p in available]
                if index in branch_map:
                    window.play_queue_branch([p for _i, p in available], branch_map.index(index),
                                             branch_map=branch_map)
                else:
                    window.open_files([str(output)], from_queue=True)
                return True
        return False

    def add_subtitle(self, path: str) -> None:
        self._window.add_subtitle(path)

    def confirm_move_to_trash(self, path: Path) -> bool:
        return confirm_move_to_trash(self._window, path, self._window.cfg)

    def prepare_delete_advance(self, path: Path) -> Callable[[], None]:
        window = self._window

        def close_after_delete() -> None:
            if window.video_mini_active:
                window.exit_video_mini()
            window.files.close_video_now()

        # 1. Активная ветка очереди
        branch = window.queue_store.active_branch()
        if branch is not None:
            branch_id = str(branch["id"])
            orig_items = list(branch["items"])
            cur_idx = next(
                (i for i, p in enumerate(orig_items) if same_file(p, str(path))),
                int(branch.get("current_index", 0) or 0),
            )

            def advance_queue() -> None:
                active = window.queue_store.active_branch()
                if active is None or str(active["id"]) != branch_id:
                    close_after_delete()
                    return
                items = [p for p in active["items"] if not same_file(p, str(path))]
                available = [(i, p) for i, p in enumerate(items) if Path(p).is_file()]
                if not available:
                    window.queue_store.set_items(branch_id, items)
                    window.leave_video_queue()
                    close_after_delete()
                    return
                branch_map, paths = map(list, zip(*available))
                target_pos = next((pos for pos, idx in enumerate(branch_map) if idx >= cur_idx), len(branch_map) - 1)
                window.queue_store.set_items(branch_id, items, current_index=branch_map[target_pos])
                window.play_queue_branch(paths, target_pos, branch_map=branch_map)

            return advance_queue

        # 2. Многофайловый плейлист mpv (вне очереди)
        count = int(window.player.get("playlist-count", 0) or 0)
        if count > 1:
            pos = int(window.player.get("playlist-pos", 0) or 0)
            entries = [str(window.player.get(f"playlist/{i}/filename", "") or "") for i in range(count)]
            remaining = [p for p in entries if p and not same_file(p, str(path))]
            if remaining:
                next_idx = min(max(pos, 0), len(remaining) - 1)

                def advance_playlist() -> None:
                    if next_idx == 0:
                        window.open_files(remaining)
                    else:
                        window.play_queue_branch(remaining, next_idx, branch_map=None)

                return advance_playlist
            return close_after_delete

        # 3. Обычный режим папки
        items, raw_pos = window.playback._neighbors()
        remaining_folder = [str(f) for f in items if f is not None and not same_file(str(f), str(path))]
        if not remaining_folder:
            return close_after_delete
        idx = int(raw_pos) if raw_pos == int(raw_pos) else int(raw_pos + 0.5)
        next_file = remaining_folder[min(max(idx, 0), len(remaining_folder) - 1)]
        return lambda: window.open_files([next_file])

    def release_media_for_delete(self) -> Callable[[], None]:
        window = self._window
        player = window.player
        path = window.current_path
        position = window.now()
        paused = bool(player.get("pause", False))
        index = int(player.get("playlist-pos", 0) or 0)
        entries = [item.get("filename") for item in player.get("playlist", [])]
        count = len(entries)

        def restore() -> None:
            # Монтаж и привязка очереди остаются в окне. Обычное открытие сбросило бы их.
            if not path or window.current_path != path or window._closing:
                return

            def resume() -> None:
                if window.current_path == path and same_file(player.get("path"), path):
                    if position > 0:
                        player.seek_to(position)
                    player.set("pause", paused)

            player.file_loaded.connect(resume, Qt.SingleShotConnection)
            player.load([path])
            if 0 <= index < count and all(entries) and same_file(entries[index], path):
                for entry in entries[index + 1:]:
                    player.cmd("loadfile", entry, "append")
                for i, entry in enumerate(entries[:index]):
                    player.cmd("loadfile", entry, "append")
                    player.cmd("playlist-move", count - index + i, i)

        window.bar.clear_hover()
        if window.editing.thumbs is not None:
            window.editing.thumbs.cancel_running()
        window.player.cmd("stop")
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            if bool(window.player.get("idle-active", False)) or not window.player.get("path"):
                break
            QApplication.processEvents()
            time.sleep(0.02)
        return restore

    def move_to_trash(self, path: Path) -> tuple[TrashStatus, str]:
        try:
            move_to_trash(path, hwnd=int(self._window.winId()))
        except TrashCancelled:
            return TrashStatus.CANCELLED, ""
        except OSError as exc:
            return TrashStatus.ERROR, str(exc)
        return TrashStatus.OK, ""
