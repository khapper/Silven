"""Контроллер шапки, маршрутизация событий Qt и Win32, видимость и анимация PiP."""
from __future__ import annotations

import sys
from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QRect, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget

from .constants import (
    HIDE_DELAY_MS,
    MODE_COMPACT,
    MODE_PIP,
    RESIZE_BORDER,
    TITLEBAR_HEIGHT,
    TRIGGER_HEIGHT,
    VALID_MODES,
    _HTCAPTION,
    _WM_DWMCOMPOSITIONCHANGED,
    _WM_ENTERSIZEMOVE,
    _WM_EXITSIZEMOVE,
    _WM_NCACTIVATE,
    _WM_NCCALCSIZE,
    _WM_NCHITTEST,
    _WM_NCPAINT,
    _WM_NCUAHDRAWCAPTION,
    _WM_NCUAHDRAWFRAME,
    _WM_SIZING,
    _WM_STYLECHANGING,
    _WM_THEMECHANGED,
    _WM_WINDOWPOSCHANGED,
)
from .content import TitleBarContent
from .drag import _queue_system_mouse_release, start_system_drag
from .geometry import _signed_short, calc_hit_test
from .native import (
    _strip_caption_on_stylechanging,
    clear_native_caption_style,
    handle_frameless_nc_message,
    handle_glass_nc_activate,
    handle_glass_nc_calcsize,
    refresh_window_frame,
    sync_maximized_margins,
)
from .overlay import TitleOverlay
from .positioning import flush_overlay_resize, place_tool_overlay


class WindowTitleController(QObject):
    """Управляет постоянной компактной шапкой окна (и всплывающим TitleOverlay в PiP-миниплеере)."""

    def __init__(
        self,
        window: QWidget,
        *,
        mode: str = MODE_COMPACT,
        tooltips: bool = True,
        animations: Callable[[], bool] | None = None,
        marquee_enabled: Callable[[], bool] | None = None,
        on_pin: Callable[[], None] | None = None,
        on_queue: Callable[[], None] | None = None,
        on_mini: Callable[[], None] | None = None,
        on_settings: Callable[[], None] | None = None,
        is_busy: Callable[[], bool] | None = None,
        native_frame: bool = False,
        system_frame: bool = False,
        glass_frame: bool = False,
        highlight_active: bool = False,
    ):
        super().__init__(window)
        self.win = window
        self.mode = mode if mode in VALID_MODES else MODE_COMPACT
        self._tooltips = tooltips
        self._animations = animations or (lambda: True)
        self._marquee_enabled = marquee_enabled
        self._on_pin = on_pin
        self._on_queue = on_queue
        self._on_mini = on_mini
        self._on_settings = on_settings
        self._is_busy = is_busy or (lambda: False)
        self._highlight_active = highlight_active
        self._system_frame = system_frame
        window._system_frame = system_frame
        self._native_frame = native_frame or system_frame
        self._glass_frame = bool(glass_frame)
        self._live_resize = False
        self._native_left_drag = False
        self._resize_frame_pending = False
        self._suppressed = False
        self._accent = None

        self.compact_bar = TitleBarContent(
            window,
            floating=False,
            tooltips=tooltips,
            highlight_active=highlight_active,
            animations=self._animations,
            marquee_enabled=marquee_enabled,
            on_pin=on_pin,
            on_queue=on_queue,
            on_mini=on_mini,
            on_settings=on_settings,
            parent=window,
        )
        self._has_actions = any((on_pin, on_queue, on_mini, on_settings))
        if system_frame:
            self.compact_bar.use_actions()
        self.compact_bar.hide()

        self._overlay: TitleOverlay | None = None
        self._overlay_anim: QVariantAnimation | None = None
        self._overlay_offset = 0
        self._overlay_layout_key: tuple | None = None
        self._pip_host: QWidget | None = None
        self._pip_bar: TitleBarContent | None = None

        self._poll_timer = QTimer(self, interval=70)
        self._poll_timer.timeout.connect(self._poll_cursor)
        self._hide_timer = QTimer(self, singleShot=True, interval=HIDE_DELAY_MS)
        self._hide_timer.timeout.connect(self._on_hide_timeout)

        window.windowTitleChanged.connect(lambda *_: self.sync_title())
        window.windowIconChanged.connect(lambda *_: self.sync_title())
        window.installEventFilter(self)

    @property
    def frameless_active(self) -> bool:
        return not self._native_frame and not self.win.isFullScreen()

    def set_glass_frame(self, enabled: bool) -> None:
        self._glass_frame = bool(enabled)
        if not self._glass_frame:
            self._live_resize = False
            self._resize_frame_pending = False

    def compact_height(self) -> int:
        if self._system_frame:
            return 0
        if not self._suppressed and self.mode == MODE_COMPACT and not self.win.isFullScreen():
            return TITLEBAR_HEIGHT
        return 0

    def is_suppressed(self) -> bool:
        return self._suppressed

    def set_suppressed(self, suppressed: bool) -> None:
        """Временно полностью подавить встроенную и всплывающую шапку (напр., в мини-режиме)."""
        val = bool(suppressed)
        if val == self._suppressed:
            return
        self._suppressed = val
        self.sync_layout()

    @property
    def pip_bar(self) -> TitleBarContent | None:
        """Встроенная шапка PiP внутри общего оверлея (None вне режима PiP)."""
        return self._pip_bar if self._pip_host is not None else None

    def attach_pip_bar(self, host: QWidget | None) -> TitleBarContent | None:
        """Привязать шапку PiP как дочерний виджет общего оверлея (без отдельного TitleOverlay)."""
        if host is None:
            self._pip_host = None
            if self._pip_bar is not None:
                self._pip_bar.setGraphicsEffect(None)
                self._pip_bar.hide()
            return None
        self._pip_host = host
        self._poll_timer.stop()
        self._hide_timer.stop()
        self._hide_overlay_now()
        if self._pip_bar is None:
            self._pip_bar = TitleBarContent(
                self.win,
                floating=True,
                highlight_active=self._highlight_active,
                animations=self._animations,
                marquee_enabled=self._marquee_enabled,
                tooltips=self._tooltips,
                on_drag=lambda: start_system_drag(self.win, source=self._pip_host),
                on_pin=self._on_pin,
                on_queue=self._on_queue,
                on_mini=self._on_mini,
                on_settings=self._on_settings,
                parent=host,
            )
            if self._accent is not None:
                self._pip_bar.set_accent(self._accent)
            if self._system_frame:
                self._pip_bar.use_actions()
            self._pip_bar.setCursor(Qt.ArrowCursor)
        elif self._pip_bar.parentWidget() is not host:
            self._pip_bar.setParent(host)
        self._pip_bar.setGraphicsEffect(None)
        self._pip_bar.sync_from_target()
        self._pip_bar.hide()
        return self._pip_bar

    def position_pip_bar(self, *, y_offset: int = 0) -> None:
        """Разместить встроенную шапку PiP в локальных координатах общего оверлея."""
        host = self._pip_host
        bar = self._pip_bar
        if host is None or bar is None or self.mode != MODE_PIP or self._suppressed or self.win.isMinimized() or self.win.isFullScreen():
            return
        hw = host.width()
        if hw <= 0:
            return
        border = RESIZE_BORDER if (self.frameless_active and not self.win.isMaximized() and not self.win.isFullScreen()) else 0
        inset = max(2, 8 - border)
        if self._system_frame:
            width = bar.width()
            x = max(inset, hw - width - inset)
        else:
            width = max(1, hw - 2 * inset)
            x = inset
            bar.setMinimumWidth(1)
            bar.setMaximumWidth(16777215)
        y = inset + y_offset
        rect = QRect(x, y, width, TITLEBAR_HEIGHT)
        if bar.geometry() != rect:
            bar.setGeometry(rect)
        bar._adapt_floating_layout(width)
        bar.raise_()

    def overlay_shown(self) -> bool:
        if self._pip_host is not None:
            return self._pip_bar is not None and self._pip_bar.isVisible()
        return self._overlay is not None and self._overlay.isVisible()

    def set_mode(self, mode: str) -> None:
        if mode not in VALID_MODES:
            mode = MODE_COMPACT
        changed = mode != self.mode
        self.mode = mode
        self.sync_layout()
        if changed and not self._system_frame:
            refresh_window_frame(self.win, self.frameless_active)

    def set_accent(self, color) -> None:
        self._accent = color
        self.compact_bar.set_accent(color)
        if self._overlay is not None:
            self._overlay.bar.set_accent(color)
        if self._pip_bar is not None:
            self._pip_bar.set_accent(color)

    def restyle(self) -> None:
        self.compact_bar.restyle()
        if self._overlay is not None:
            self._overlay.bar.restyle()
        if self._pip_bar is not None:
            self._pip_bar.restyle()

    def sync_title(self) -> None:
        self.compact_bar.sync_from_target()
        if self._overlay is not None:
            self._overlay.bar.sync_from_target()
        if self._pip_bar is not None:
            self._pip_bar.sync_from_target()

    def compact_actions_wanted(self) -> bool:
        return self.mode == MODE_COMPACT and not self.win.isFullScreen() and not self._suppressed

    def sync_layout(self) -> None:
        """Обновить видимость постоянной шапки или всплывающей шапки PiP."""
        in_fs = self.win.isFullScreen()
        want_compact = self.compact_actions_wanted()
        self.compact_bar.place_actions()
        self.compact_bar.setVisible(want_compact and (not self._system_frame or self._has_actions))
        self.sync_title()

        if self._pip_host is not None:
            self._poll_timer.stop()
            self._hide_timer.stop()
            self._hide_overlay_now()
            if (
                self.mode != MODE_PIP
                or in_fs
                or self._suppressed
                or not self.win.isVisible()
                or self.win.isMinimized()
            ):
                if self._pip_bar is not None:
                    self._pip_bar.setGraphicsEffect(None)
                    self._pip_bar.hide()
            elif self._pip_bar is not None and self._pip_bar.isVisible():
                self.position_pip_bar()
            return

        if (
            self.mode == MODE_PIP
            and not in_fs
            and not self._suppressed
            and self.win.isVisible()
            and not self.win.isMinimized()
        ):
            if not self._poll_timer.isActive():
                self._poll_timer.start()
            if self.overlay_shown():
                self._position_overlay()
        else:
            self._poll_timer.stop()
            self._hide_timer.stop()
            self._hide_overlay_now()

    def raise_overlay_if_shown(self) -> None:
        if self._pip_host is not None:
            if self._pip_bar is not None and self._pip_bar.isVisible():
                self._pip_bar.raise_()
            return
        if self.overlay_shown() and self._overlay is not None:
            self._overlay.raise_()

    # --- eventFilter / nativeEvent ------------------------------------------
    def eventFilter(self, obj, event):
        if obj is self.win:
            t = event.type()
            if t == QEvent.WindowStateChange:
                sync_maximized_margins(self.win)
                self.sync_layout()
                if not self._suppressed and not self._system_frame:
                    if self.frameless_active and self._glass_frame:
                        clear_native_caption_style(self.win, thickframe=True)
                    refresh_window_frame(self.win, self.frameless_active)
            elif t in (QEvent.Show, QEvent.WindowTitleChange, QEvent.WindowIconChange):
                if t == QEvent.Show:
                    sync_maximized_margins(self.win)
                self.sync_layout()
            elif t == QEvent.ActivationChange:
                self.compact_bar.sync_highlight()
                if self._overlay is not None:
                    self._overlay.bar.sync_highlight()
                if self._pip_bar is not None:
                    self._pip_bar.sync_highlight()
            elif t == QEvent.Resize:
                self.compact_bar.place_actions()
                sync_maximized_margins(self.win)
                if self._pip_host is not None:
                    if self._pip_bar is not None and self._pip_bar.isVisible():
                        self.position_pip_bar()
                elif self.overlay_shown():
                    self._position_overlay()
            elif t == QEvent.Move and self._pip_host is None and self.overlay_shown():
                self._position_overlay()
            elif t in (QEvent.Hide, QEvent.Close):
                self._poll_timer.stop()
                self._hide_timer.stop()
                self._hide_overlay_now()
                if self._pip_bar is not None:
                    self._pip_bar.setGraphicsEffect(None)
                    self._pip_bar.hide()
        return False

    def handle_native_event(self, event_type, message, *, restoring_maximized=False) -> tuple[bool, int]:
        """Обработка WM_NCCALCSIZE, WM_NCACTIVATE, WM_NCPAINT и WM_NCHITTEST на Windows."""
        if (getattr(self, "_system_frame", False) or sys.platform != "win32"
                or QApplication.platformName() != "windows"
                or bytes(event_type) != b"windows_generic_MSG"):
            return False, 0

        import ctypes
        from ctypes import wintypes

        msg = wintypes.MSG.from_address(int(message))
        if msg.message == _WM_ENTERSIZEMOVE:
            self._native_left_drag = (not getattr(self.win, "_system_drag_active", False)
                                      and bool(QApplication.mouseButtons() & Qt.LeftButton))
        elif msg.message == _WM_EXITSIZEMOVE:
            if self._native_left_drag:
                _queue_system_mouse_release(self.win)
            self._native_left_drag = False
        # При выходе из FullScreen заранее обслуживаем только сообщения рамки.
        restore_frame = restoring_maximized and not self._native_frame and msg.message in (
            _WM_STYLECHANGING, _WM_NCCALCSIZE, _WM_NCACTIVATE, _WM_NCPAINT,
            _WM_NCUAHDRAWCAPTION, _WM_NCUAHDRAWFRAME,
        )
        if not self.frameless_active and not restore_frame:
            if (msg.message == _WM_STYLECHANGING
                    and not getattr(self, "_native_frame", False)
                    and getattr(self, "_glass_frame", False)):
                _strip_caption_on_stylechanging(msg)
            return False, 0
        if self._glass_frame:
            if msg.message == _WM_SIZING:
                self._live_resize = True
                if self._resize_frame_pending and int(msg.wParam) in (1, 3, 4, 5, 7):
                    self._resize_frame_pending = False
                    QApplication.sendPostedEvents(self.win, QEvent.UpdateRequest)
                    ctypes.windll.dwmapi.DwmFlush()
            elif msg.message == _WM_WINDOWPOSCHANGED and self._live_resize:
                self._resize_frame_pending = True
            elif msg.message == _WM_EXITSIZEMOVE:
                self._live_resize = False
                self._resize_frame_pending = False
            elif msg.message == _WM_STYLECHANGING:
                _strip_caption_on_stylechanging(msg)
                return False, 0
            elif msg.message == _WM_NCCALCSIZE and msg.lParam:
                return handle_glass_nc_calcsize(msg)
            elif msg.message == _WM_NCACTIVATE:
                return handle_glass_nc_activate(msg)
        nc = handle_frameless_nc_message(msg, allow_maximized_adjust=True)
        if nc is not None:
            return nc
        if msg.message in (_WM_THEMECHANGED, _WM_DWMCOMPOSITIONCHANGED):
            QTimer.singleShot(0, lambda: refresh_window_frame(self.win, self.frameless_active))
            return False, 0

        if msg.message == _WM_NCHITTEST:
            user32 = ctypes.windll.user32
            hwnd = wintypes.HWND(msg.hWnd)
            wr = wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(wr)):
                return False, 0
            x = _signed_short(msg.lParam)
            y = _signed_short(msg.lParam >> 16)
            dpr = max(float(self.win.devicePixelRatioF()), 1.0)
            border = round(RESIZE_BORDER * dpr)
            maximized = bool(user32.IsZoomed(hwnd))

            cap_rect = None
            inter: list[tuple[int, int, int, int]] = []
            if self.mode == MODE_COMPACT and self.compact_bar.isVisible():
                pt = wintypes.POINT(x, y)
                if user32.ScreenToClient(hwnd, ctypes.byref(pt)):
                    qlocal = QPoint(round(pt.x / dpr), round(pt.y / dpr))
                else:
                    qlocal = QPoint(round((x - wr.left) / dpr), round((y - wr.top) / dpr))
                bar_pt = self.compact_bar.mapFrom(self.win, qlocal)
                if self.compact_bar.rect().contains(bar_pt):
                    # Сначала пропускаем верхнюю/боковую границы ресайза если окно не развёрнуто
                    edge_hit = calc_hit_test(
                        x, y, (wr.left, wr.top, wr.right, wr.bottom),
                        border=border, maximized=maximized,
                    )
                    if edge_hit is not None:
                        return True, edge_hit
                    for btn in self.compact_bar.interactive_buttons():
                        if btn.geometry().contains(bar_pt):
                            return False, 0
                    return True, _HTCAPTION

            hit = calc_hit_test(
                x, y, (wr.left, wr.top, wr.right, wr.bottom),
                border=border, maximized=maximized,
                caption_rect=cap_rect, interactive_rects=inter,
            )
            if hit is not None:
                return True, hit
        return False, 0

    # --- логика всплытия/скрытия в режиме PiP ------------------------------
    def _ensure_overlay(self) -> TitleOverlay:
        if self._overlay is None:
            self._overlay = TitleOverlay(self.win, tooltips=self._tooltips, on_pin=self._on_pin,
                                         on_queue=self._on_queue, on_mini=self._on_mini,
                                         on_settings=self._on_settings, highlight_active=self._highlight_active,
                                         animations=self._animations,
                                         marquee_enabled=self._marquee_enabled)
            if self._accent is not None:
                self._overlay.bar.set_accent(self._accent)
            if self._system_frame:
                self._overlay.bar.use_actions()
            self._overlay.bar.sync_from_target()
        return self._overlay

    def _top_origin(self) -> tuple[QPoint, int]:
        """Экранный верхний-левый угол и ширина для всплывающей шапки."""
        return self.win.mapToGlobal(QPoint(0, 0)), max(self.win.width(), 120)

    def _position_overlay(self) -> None:
        if self.mode != MODE_PIP or self._suppressed or self.win.isMinimized() or self.win.isFullScreen():
            return
        ov = self._ensure_overlay()
        _, w = self._top_origin()
        pip = bool(getattr(self.win, "video_mini_active", False))
        inset = 8 if pip else 0
        if self._system_frame:
            width = ov.bar.width()
            x = w - width - inset
        else:
            width = w - 2 * inset
            x = inset
        y = inset if inset else self._overlay_offset
        key = (w, width, x, y, self._system_frame, pip)
        if self._overlay_layout_key == key and ov.isVisible():
            _, resized = place_tool_overlay(self.win, ov, x, y, width, TITLEBAR_HEIGHT)
            if resized:
                ov.bar._adapt_floating_layout(ov.width())
                flush_overlay_resize(ov)
            return
        self._overlay_layout_key = key
        ov.setMinimumSize(1, TITLEBAR_HEIGHT)
        ov.setMaximumSize(16777215, TITLEBAR_HEIGHT)
        if not self._system_frame:
            ov.bar.setMinimumWidth(1)
            ov.bar.setMaximumWidth(16777215)
        _, resized = place_tool_overlay(self.win, ov, x, y, width, TITLEBAR_HEIGHT)
        ov.bar._adapt_floating_layout(ov.width())
        if resized and ov.isVisible():
            flush_overlay_resize(ov)

    def _trigger_wanted(self, pos: QPoint | None = None) -> bool:
        if (
            self._suppressed
            or self.mode != MODE_PIP
            or self.win.isFullScreen()
            or not self.win.isVisible()
            or self.win.isMinimized()
        ):
            return False
        if self._is_busy():
            return False
        if pos is None:
            pos = QCursor.pos()
        tl, w = self._top_origin()
        trigger = QRect(tl.x(), tl.y(), w, TRIGGER_HEIGHT)
        if trigger.contains(pos):
            return True
        if self._pip_host is not None:
            if self._pip_bar is not None and self._pip_bar.isVisible():
                bar_tl = self._pip_bar.mapToGlobal(QPoint(0, 0))
                return QRect(bar_tl, self._pip_bar.size()).adjusted(0, -4, 0, 8).contains(pos)
            return False
        if self.overlay_shown() and self._overlay is not None:
            return self._overlay.frameGeometry().adjusted(0, -4, 0, 8).contains(pos)
        return False

    def _poll_cursor(self) -> None:
        if self._suppressed or self.mode != MODE_PIP or self.win.isFullScreen() or not self.win.isVisible():
            self._poll_timer.stop()
            self._hide_overlay_now()
            return
        if QApplication.mouseButtons() != Qt.NoButton and not self.overlay_shown():
            # Пока пользователь тянет слайдер/рамку кропа, случайный проход к верху не открывает панель.
            return
        if self._trigger_wanted():
            self.show_overlay()

    def show_overlay(self, *, auto_hide: bool = True) -> None:
        if self._suppressed or self.mode != MODE_PIP or self.win.isFullScreen():
            return
        if self._pip_host is not None:
            bar = self._pip_bar
            if bar is not None:
                bar.sync_from_target()
                self.position_pip_bar()
                bar.show()
                bar.raise_()
            self._hide_timer.stop()
            return
        ov = self._ensure_overlay()
        ov.bar.sync_from_target()
        hiding = (
            self._overlay_anim is not None
            and self._overlay_anim.state() == QVariantAnimation.Running
            and self._overlay_anim.endValue() == 0.0
        )
        if hiding:
            self._overlay_anim.stop()
            self._animate_overlay(True)
        self._position_overlay()
        if not ov.isVisible():
            if self._animations():
                self._overlay_offset = -10
                ov.setWindowOpacity(0.0)
                self._position_overlay()
                self._animate_overlay(True)
            else:
                ov.setWindowOpacity(1.0)
            ov.show()
            ov.raise_()
            # После первого показа Tool-окна Qt на Windows может сдвинуть HWND — поправляем безусловно
            self._position_overlay()
            QTimer.singleShot(0, self._position_overlay)
        if auto_hide:
            self._hide_timer.start()
        else:
            self._hide_timer.stop()

    def hide_overlay(self, *, animate: bool = True) -> None:
        if self._pip_host is not None:
            if self._pip_bar is not None:
                self._pip_bar.setGraphicsEffect(None)
                self._pip_bar.hide()
            return
        if not self.overlay_shown():
            return
        if animate and self._animations():
            anim = self._overlay_anim
            if anim is None or anim.state() != QVariantAnimation.Running or anim.endValue() != 0.0:
                self._animate_overlay(False)
        else:
            self._hide_overlay_now()

    def _on_hide_timeout(self) -> None:
        if self.mode != MODE_PIP or self.win.isFullScreen():
            self._hide_overlay_now()
            return
        if QApplication.activePopupWidget() is not None or self._trigger_wanted():
            self._hide_timer.start()
            return
        if self._animations() and self.overlay_shown():
            self._animate_overlay(False)
        else:
            self._hide_overlay_now()

    def _animate_overlay(self, show: bool) -> None:
        ov = self._ensure_overlay()
        if self._overlay_anim is None:
            self._overlay_anim = QVariantAnimation(self)
            self._overlay_anim.valueChanged.connect(self._anim_step)
            self._overlay_anim.finished.connect(self._anim_done)
        a = self._overlay_anim
        a.stop()
        a.setStartValue(float(ov.windowOpacity()))
        a.setEndValue(1.0 if show else 0.0)
        a.setDuration(140 if show else 160)
        a.setEasingCurve(QEasingCurve.OutCubic)
        a.start()

    def _anim_step(self, v) -> None:
        if self._overlay is None:
            return
        fv = float(v)
        self._overlay.setWindowOpacity(fv)
        if self._overlay_anim is not None and self._overlay_anim.endValue() == 1.0:
            self._overlay_offset = round(-10 * (1.0 - fv))
            self._position_overlay()

    def _anim_done(self) -> None:
        if self._overlay_anim is not None and self._overlay_anim.endValue() == 0.0:
            self._hide_overlay_now()
        self._overlay_offset = 0

    def _hide_overlay_now(self) -> None:
        if self._overlay_anim is not None:
            self._overlay_anim.stop()
        self._overlay_offset = 0
        if self._overlay is not None and self._overlay.isVisible():
            self._overlay.hide()
            self._overlay.setWindowOpacity(1.0)
