"""Асинхронное редактирование и безопасная перезапись аудиотегов/обложки с освобождением файла от mpv."""
from __future__ import annotations

import time
from concurrent.futures import Future
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QMessageBox

from .. import APP_NAME
from ..audiotags import read_audio_tags, write_audio_tags
from ..media import find_ffmpeg
from .common import same_track_path
from .tag_dialog import AudioTagDialog
from .tag_cache import signature

if TYPE_CHECKING:
    from .ports import TagWriterHost


class AudioTagWriter(QObject):
    """Управляет жизненным циклом редактирования тегов и временным освобождением файла из mpv."""

    _replace_requested = Signal(object)
    _write_finished = Signal(object, object)

    def __init__(self, host: TagWriterHost):
        super().__init__(host.as_widget())
        self.host = host
        self._write_path: Path | None = None
        self._close_after_write = False
        self._resume: tuple[float, bool] | None = None
        self._replace_requested.connect(self._release_file, Qt.QueuedConnection)
        self._write_finished.connect(self._finish_write, Qt.QueuedConnection)

    @property
    def write_path(self) -> Path | None:
        return self._write_path

    def is_busy(self) -> bool:
        return self._write_path is not None

    def is_holding_file(self, path: Path | None = None) -> bool:
        if self._resume is None:
            return False
        if path is not None:
            return path == self._write_path
        return True

    def request_close_when_done(self) -> bool:
        if self._write_path is None:
            return False
        self._close_after_write = True
        return True

    def open_editor(self, staged_image: Path | None = None, *, path: Path | None = None) -> None:
        target = path or self.host.current_path
        if self._write_path is not None or target is None or not target.is_file():
            return
        ff = find_ffmpeg(self.host.lib_dir())
        if not ff:
            QMessageBox.warning(
                self.host.as_widget(),
                APP_NAME,
                "ffmpeg was not found. Run setup.bat again — it is required to save tags and covers.",
            )
            return
        cached = self.host.cached_tags(target)
        tags = cached if (cached is not None and cached.cover_bytes is not None) else read_audio_tags(target, ffmpeg=ff)
        dlg = AudioTagDialog(target, tags, staged_image=staged_image, parent=self.host.as_widget())
        try:
            if not dlg.exec():
                return
            new_tags, cover_action, cover_bytes = dlg.result_data()
            changed_fields = dlg.changed_fields()
        finally:
            dlg.deleteLater()
        disk = self.host.playlist.disk_tags
        self._write_path = target
        self.host.tags_btn.setEnabled(False)

        def release() -> None:
            ready: Future[None] = Future()
            self._replace_requested.emit(ready)
            try:
                ready.result(timeout=3)
            except TimeoutError:
                ready.cancel()
                raise

        def worker() -> None:
            try:
                write_audio_tags(
                    target,
                    new_tags,
                    ffmpeg=ff,
                    cover_action=cover_action,
                    cover_bytes=cover_bytes,
                    before_replace=release,
                    fields=changed_fields,
                )
                stamp = signature(target)
                generation = disk.manager.generation("tags") if disk else 0
                refreshed = read_audio_tags(target, ffmpeg=ff)
                if disk and stamp:
                    disk.save([(target, stamp, refreshed)], generation, full=True)
            except Exception as exc:
                self._write_finished.emit(None, exc)
            else:
                self._write_finished.emit(refreshed, None)

        Thread(target=worker, daemon=True).start()

    def _release_file(self, ready: Future) -> None:
        if ready.cancelled():
            return
        if self.host.replay.active == self._write_path:
            self.host.replay.reset()
        eng_path = self.host.engine.get("path")
        holds_target = bool(eng_path) and same_track_path(eng_path, self._write_path)
        if holds_target:
            if self.host.current_path == self._write_path:
                self._resume = (float(self.host.engine.get("time-pos", 0.0) or 0.0), self.host.is_paused())
            self.host.engine.cmd("stop")
        deadline = time.monotonic() + 1.2

        def check_idle() -> None:
            if ready.cancelled():
                return
            cur_eng = self.host.engine.get("path")
            still_held = bool(cur_eng) and same_track_path(cur_eng, self._write_path)
            released = (not still_held) or bool(self.host.engine.get("idle-active", False))
            if released and self.host.replay.active != self._write_path:
                ready.set_result(None)
            elif time.monotonic() >= deadline:
                ready.set_exception(TimeoutError("The player did not release the audio file"))
            else:
                QTimer.singleShot(20, self.host.as_widget(), check_idle)

        check_idle()

    def _finish_write(self, refreshed, error) -> None:
        path, self._write_path = self._write_path, None
        resume, self._resume = self._resume, None
        if refreshed is not None and path is not None:
            self.host.playlist.update_tags(path, refreshed)
            self.host.queue_panel.invalidate_thumb(path)
            self.host.sync_queue_sidebar()
            self.host.saved_playlists.on_tags_updated()
        if path is not None and self.host.current_path == path:
            if refreshed is not None:
                self.host.apply_tags_to_ui(path, refreshed)
            if resume is not None and self.host.engine.get("idle-active", False):
                self.host.resume_after_tag_write(path, resume[0], resume[1])
        self.host.tags_btn.setEnabled(self.host.current_path is not None)
        if error is not None and path is not None:
            QMessageBox.critical(
                self.host.as_widget(),
                APP_NAME,
                f"Could not save tags to {path.name}:\n\n{error}",
            )
        if self._close_after_write:
            self._close_after_write = False
            QTimer.singleShot(0, self.host.close)
