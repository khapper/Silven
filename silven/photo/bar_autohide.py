"""Контроллер размещения, анимации и автоскрытия нижней панели PhotoWindow."""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect

from .ports import BarAutohideHost


class BarAutohideController:
    """Управляет позиционированием нижней панели, её автоскрытием и скрытием курсора в fullscreen."""

    def __init__(self, host: BarAutohideHost) -> None:
        self.host = host
        parent = host.as_widget()
        self._placing_bar = False
        self._bar_offset = 0
        self._bar_opacity = 1.0
        self.anim: QVariantAnimation | None = None
        self.opacity: QGraphicsOpacityEffect | None = None
        self._cursor_timer = QTimer(parent, singleShot=True, interval=1700)
        self._cursor_timer.timeout.connect(self._hide_photo_cursor)
        self._cursor_pos = None
        self._cursor_hidden = False
        self._bar_poll = QTimer(parent, interval=80)
        self._bar_poll.timeout.connect(self.poll_cursor)
        self._bar_hide_timer = QTimer(parent, singleShot=True, interval=1200)
        self._bar_hide_timer.timeout.connect(self.autohide_bar)

    def place_bar(self) -> None:
        if self._placing_bar:
            return
        self._placing_bar = True
        try:
            h = self.host
            available = h.width() - 24
            size = h.bar.measure_for_width(available)
            w, bh = size.width(), size.height()
            base_y = h.height() - bh - 16
            h.bar.setGeometry((h.width() - w) // 2, base_y + self._bar_offset, w, bh)
            edit_bar = h.edit_bar_if_created()
            if edit_bar is not None and edit_bar.isVisible():
                esize = edit_bar.measure_for_width(available)
                ew, eh = esize.width(), esize.height()
                edit_bar.setGeometry((h.width() - ew) // 2, base_y - eh - 8, ew, eh)
        finally:
            self._placing_bar = False

    def auto_bar(self) -> bool:
        return bool(self.host.cfg.photo_autohide_bar or self.host.isFullScreen())

    def _hide_photo_cursor(self) -> None:
        h = self.host
        if (
            h.isFullScreen()
            and h.view.underMouse()
            and not self.bar_keep_open()
            and not h.view.is_dragging_pan()
        ):
            h.view.setCursor(Qt.BlankCursor)
            self._cursor_hidden = True

    def wake_cursor(self) -> None:
        self._cursor_timer.stop()
        if self._cursor_hidden:
            self._cursor_hidden = False
            if self.host.view.active_tool == "view":
                self.host.view.unsetCursor()

    def reset_cursor_pos(self) -> None:
        self._cursor_pos = None

    def bar_keep_open(self) -> bool:
        h = self.host
        return (
            h.view.editing
            or h.view.cropping
            or QApplication.activePopupWidget() is not None
        )

    def bar_wanted(self) -> bool:
        h = self.host
        if not h.isVisible() or h.isMinimized() or h.is_pure_mode() or h.is_empty_home():
            return False
        if QApplication.activeModalWidget() is not None:
            return False
        pos = QCursor.pos()
        fg = h.frameGeometry()
        over_bar = h.bar.isVisible() and h.bar.geometry().adjusted(-18, -18, 18, 18).contains(h.mapFromGlobal(pos))
        in_zone = fg.contains(pos) and pos.y() >= fg.bottom() - 80
        return over_bar or in_zone

    def _ensure_opacity(self) -> QGraphicsOpacityEffect:
        if self.opacity is None:
            eff = QGraphicsOpacityEffect(self.host.bar)
            eff.setOpacity(self._bar_opacity)
            self.host.bar.setGraphicsEffect(eff)
            self.opacity = eff
        return self.opacity

    def _clear_opacity(self) -> None:
        if self.opacity is not None:
            self.host.bar.setGraphicsEffect(None)
            self.opacity = None

    def sync(self, *, initial: bool = False) -> None:
        h = self.host
        if h.is_empty_home():
            self._bar_poll.stop()
            self._bar_hide_timer.stop()
            if self.anim is not None:
                self.anim.stop()
            self._bar_opacity = 1.0
            self._clear_opacity()
            h.bar.hide()
            edit_bar = h.edit_bar_if_created()
            if edit_bar is not None:
                edit_bar.hide()
            return
        want = self.auto_bar() and not h.is_pure_mode() and not h.is_closing()
        if not want:
            self._bar_poll.stop()
            self._bar_hide_timer.stop()
            if self.anim is not None:
                self.anim.stop()
            self._bar_offset = 0
            self._bar_opacity = 1.0
            self._clear_opacity()
            h.bar.setVisible(not h.is_pure_mode())
            self.place_bar()
            return
        if h.isVisible() and not h.isMinimized() and not self._bar_poll.isActive():
            self._bar_poll.start()
        if self.bar_keep_open() or self.bar_wanted():
            self.show_animated()
        elif initial:
            if self.anim is not None:
                self.anim.stop()
            self._bar_offset = 0
            self._bar_opacity = 1.0
            self._clear_opacity()
            h.bar.hide()

    def show_animated(self) -> None:
        h = self.host
        if not self.auto_bar() or h.is_pure_mode() or h.is_closing():
            return
        hiding = (
            self.anim is not None
            and self.anim.state() == QVariantAnimation.Running
            and self.anim.endValue() == 0.0
        )
        if hiding:
            self.anim.stop()
            self._animate_bar(True)
        if not h.bar.isVisible():
            if h.cfg.animations:
                self._bar_offset = 16
                self.place_bar()
                self._bar_opacity = 0.0
                self._ensure_opacity().setOpacity(0.0)
                h.bar.show()
                self._animate_bar(True)
            else:
                self._bar_offset = 0
                self.place_bar()
                self._bar_opacity = 1.0
                self._clear_opacity()
                h.bar.show()
        self._bar_hide_timer.start()

    def _animate_bar(self, show: bool) -> None:
        if self.anim is None:
            self.anim = QVariantAnimation(self.host.as_widget())
            self.anim.valueChanged.connect(self._bar_step)
            self.anim.finished.connect(self._bar_done)
        a = self.anim
        a.stop()
        self._ensure_opacity().setOpacity(self._bar_opacity)
        a.setStartValue(float(self._bar_opacity))
        a.setEndValue(1.0 if show else 0.0)
        a.setDuration(200 if show else 160)
        a.setEasingCurve(QEasingCurve.OutCubic)
        a.start()

    def _bar_step(self, v) -> None:
        val = float(v)
        self._bar_opacity = val
        if self.opacity is not None:
            self.opacity.setOpacity(val)
        if self.anim is not None and self.anim.endValue() == 1.0:
            off = round(16 * (1.0 - val))
            if off != self._bar_offset:
                self._bar_offset = off
                self.place_bar()

    def _bar_done(self) -> None:
        if self.anim is not None and self.anim.endValue() == 0.0:
            self.host.bar.hide()
        self._bar_opacity = 1.0
        self._clear_opacity()
        self._bar_offset = 0
        self.place_bar()

    def poll_cursor(self) -> None:
        h = self.host
        if h.isFullScreen() and not h.is_pure_mode():
            point = QCursor.pos()
            if point != self._cursor_pos or self.bar_keep_open():
                self._cursor_pos = point
                self.wake_cursor()
                if not self.bar_keep_open():
                    self._cursor_timer.start()
        if not self.auto_bar() or h.is_pure_mode() or h.is_closing():
            self._bar_poll.stop()
            return
        if not h.isVisible() or h.isMinimized() or QApplication.activeModalWidget() is not None:
            if h.bar.isVisible():
                h.bar.hide()
            return
        if self.bar_keep_open() or self.bar_wanted():
            self.show_animated()

    def autohide_bar(self) -> None:
        h = self.host
        if not self.auto_bar() or h.is_pure_mode() or h.is_closing():
            return
        if self.bar_keep_open() or self.bar_wanted():
            self._bar_hide_timer.start()
            return
        if h.cfg.animations and h.bar.isVisible():
            self._animate_bar(False)
        else:
            self._bar_opacity = 1.0
            self._clear_opacity()
            h.bar.hide()

    def stop_all(self) -> None:
        self._bar_poll.stop()
        self._bar_hide_timer.stop()
        self._cursor_timer.stop()
        if self.anim is not None:
            self.anim.stop()
