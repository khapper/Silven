"""Qt and playback effects used by the file controller."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Callable

from PySide6.QtWidgets import QMessageBox

from .. import APP_NAME
from ..media import PLAYLIST_EXTS, VIDEO_AND_AUDIO_EXTS
from ..widgets.common import restore_minimized
from .common import pick_open_files, same_file
from .ports import FileEditChoice, PendingFileEdits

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
