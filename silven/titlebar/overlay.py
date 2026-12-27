"""Плавающее окно шапки поверх нативного видеовывода mpv."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QWidget

from .content import TitleBarContent
from .drag import start_system_drag


class TitleOverlay(QWidget):
    """Всплывающая поверх окна (и поверх HWND mpv) шапка для режима autohide."""

    def __init__(self, target: QWidget, *, tooltips: bool = True, on_pin: Callable[[], None] | None = None,
                 on_queue: Callable[[], None] | None = None, on_mini: Callable[[], None] | None = None,
                 on_settings: Callable[[], None] | None = None, highlight_active: bool = False,
                 animations: Callable[[], bool] | None = None,
                 marquee_enabled: Callable[[], bool] | None = None):
        super().__init__(
            target,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint,
        )
        self.setObjectName("TitleOverlay")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.bar = TitleBarContent(
            target,
            floating=True,
            highlight_active=highlight_active,
            animations=animations,
            marquee_enabled=marquee_enabled,
            tooltips=tooltips,
            on_drag=lambda: start_system_drag(target, source=self),
            on_pin=on_pin,
            on_queue=on_queue,
            on_mini=on_mini,
            on_settings=on_settings,
            parent=self,
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.bar)

    def wheelEvent(self, event):
        owner = self.parentWidget()
        if owner is not None and getattr(owner, "video_mini_active", False):
            owner.wheelEvent(event)
        else:
            super().wheelEvent(event)
