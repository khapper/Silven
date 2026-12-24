"""Интеграция AudioWindow с Windows SMTC и кнопками миниатюры на панели задач."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .common import log

if TYPE_CHECKING:
    from .ports import WinMediaHost


class AudioSystemMediaController:
    """Управляет Windows SMTC (MediaControls), TaskbarMediaControls и AUMID окна."""

    def __init__(self, host: WinMediaHost):
        self.host = host
        self._system_media: Any = None
        self._system_media_failed = False
        self._system_media_cover_path: Path | None = None
        self._identified_hwnd: int | None = None
        self._taskbar: Any = None

    def reset_failed(self) -> None:
        self._system_media_failed = False

    def set_cover_path(self, path: Path | None) -> None:
        self._system_media_cover_path = path

    def ensure_window_app_id(self) -> None:
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        hwnd = int(self.host.winId())
        if not hwnd or hwnd == self._identified_hwnd:
            return
        from ..winintegration.smtc import identify_audio_window

        if identify_audio_window(hwnd):
            self._identified_hwnd = hwnd

    def on_win_id_change(self) -> None:
        self._identified_hwnd = None
        self.ensure_window_app_id()
        if self._system_media is not None:
            QTimer.singleShot(0, self.sync_system_media)
        if self._taskbar is not None:
            QTimer.singleShot(0, lambda: self.sync_taskbar_controls(ensure_hwnd=True))

    def handle_native_event(self, event_type: Any, message: Any) -> tuple[bool, int]:
        if self._taskbar is not None:
            return self._taskbar.handle_native_event(event_type, message)
        return False, 0

    def sync_system_media(self) -> None:
        if self.host.is_closing():
            return
        if not self.host.cfg.audio_windows_media_controls:
            self.close_system_media()
            return
        if (
            self._system_media_failed
            or not self.host.isVisible()
            or QApplication.platformName() != "windows"
        ):
            return
        try:
            if self._system_media is None:
                from ..winintegration.smtc import MediaControls

                self._system_media = MediaControls(self.host.as_widget())
                self._system_media.command.connect(self._on_system_media_command)
            self._system_media.bind(int(self.host.winId()))
        except (AttributeError, ImportError, OSError, RuntimeError, TypeError):
            self._system_media_error()
            return
        self.publish_system_media()

    def publish_system_media(self) -> None:
        if self._system_media is None:
            return
        path = self.host.current_path
        tags = self.host.cached_tags(path) if path is not None else None
        title = (tags.title if tags else "") or (path.stem if path is not None else "")
        cover = (
            self.host.cover.cover_image()
            if path is not None and path == self._system_media_cover_path
            else None
        )
        try:
            self._system_media.publish(
                path,
                title,
                tags.artist if tags else "",
                tags.album if tags else "",
                paused=self.host.is_paused(),
                can_skip=len(self.host.queue) > 1,
                can_prev=path is not None,
                cover=cover,
            )
        except (AttributeError, OSError, RuntimeError, TypeError):
            self._system_media_error()

    def _system_media_error(self) -> None:
        self._system_media_failed = True
        log.warning("Windows media controls unavailable", exc_info=True)
        self.close_system_media()

    def close_system_media(self) -> None:
        media, self._system_media = self._system_media, None
        if media is not None:
            try:
                media.close()
            except (OSError, RuntimeError):
                log.debug("Could not close Windows media controls", exc_info=True)
            media.deleteLater()

    def _on_system_media_command(self, command: str) -> None:
        if (
            self.host.is_closing()
            or self._system_media is None
            or self.host.tag_writer.is_holding_file()
        ):
            return
        if command in ("next", "previous"):
            self.host.step(1 if command == "next" else -1)
        elif command in ("play", "pause"):
            self.host.set_playback_paused(command == "pause")

    def sync_taskbar_controls(self, *, ensure_hwnd: bool = False) -> None:
        if self.host.is_closing() or sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        if self._taskbar is None:
            from ..winintegration.taskbar import TaskbarMediaControls

            self._taskbar = TaskbarMediaControls(self.host.as_widget())
            self._taskbar.command.connect(self._on_taskbar_command)
        if ensure_hwnd and self.host.isVisible():
            self._taskbar.set_hwnd(int(self.host.winId()))
            self.sync_taskbar_state()
            self._taskbar.ensure_attached()

    def sync_taskbar_state(self) -> None:
        tb = self._taskbar
        if tb is None or self.host.is_closing():
            return
        queue = self.host.queue
        has_track = bool(queue) and self.host.current_path is not None
        tb.update_state(
            paused=self.host.is_paused(),
            has_track=has_track,
            can_skip=len(queue) > 1,
            muted=self.host.volume_ui.muted,
            **({"can_prev": True} if has_track and len(queue) == 1 else {}),
        )

    def close_taskbar_controls(self) -> None:
        tb, self._taskbar = self._taskbar, None
        if tb is not None:
            try:
                tb.close()
            except (OSError, RuntimeError):
                log.debug("Could not close taskbar media controls", exc_info=True)
            tb.deleteLater()

    def _on_taskbar_command(self, command: str) -> None:
        if self.host.is_closing() or self.host.tag_writer.is_holding_file():
            return
        if command in ("next", "previous"):
            self.host.step(1 if command == "next" else -1)
        elif command == "toggle_pause":
            self.host.toggle_pause()
        elif command == "toggle_mute":
            self.host.volume_ui.toggle_mute(show_feedback=False)

    def close(self) -> None:
        self.close_system_media()
        self.close_taskbar_controls()

