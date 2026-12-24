"""Контроллер режима видео-мини (PiP): переключение, геометрия по экранам, пропорции и DPI."""
from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtWidgets import QApplication

from ..titlebar import (
    RESIZE_BORDER,
    set_dwm_transitions_disabled,
    set_win32_normal_rect,
    snap_compact_window,
)
from ..widgets import set_prop
from .common import calc_pip_size, snap_pip_sizing_rect, timer_ctx_of

if TYPE_CHECKING:
    from .ports import VideoMiniHost


class VideoMiniController:
    """Управление компактным режимом видео-мини (Picture-in-Picture)."""

    def __init__(self, host: VideoMiniHost) -> None:
        self.host = host
        self._restore: tuple[QRect, Any, Any, Any, bool, bool, bool] | None = None
        self._moving = False
        self._handle: Any = None
        ctx = timer_ctx_of(host)
        self._reflow = QTimer(ctx) if ctx is not None else QTimer()
        self._reflow.setSingleShot(True)
        self._reflow.setInterval(80)
        self._reflow.timeout.connect(self._settle)
        app = QApplication.instance()
        if app is not None:
            app.screenRemoved.connect(self.on_screen_change)

    def can_enter(self) -> bool:
        h = self.host
        return not h.idle and bool(h.current_path)

    def toggle(self) -> None:
        if self.host.video_mini_active:
            self.exit()
        elif self.can_enter():
            self.enter()

    def bind_window_handle(self) -> None:
        h = self.host
        handle = h.windowHandle()
        if handle and handle is not self._handle:
            self._handle = handle
            handle.screenChanged.connect(self.on_screen_change)

    def enter(self, previous_state: Any = None) -> None:
        h = self.host
        if h.video_mini_active or not self.can_enter():
            return
        state = h.windowState() if previous_state is None else previous_state
        was_maximized = bool(state & Qt.WindowMaximized)
        was_fullscreen = bool(state & Qt.WindowFullScreen)
        if h.isFullScreen():
            h.exit_fullscreen()
        if h.crop_ctrl.cropping:
            h.cancel_crop()
        h.editing.finish_panel_transition()
        edit = h.editing.existing_panel
        edit_visible = edit is not None and not edit.isHidden()
        is_maximized = h.isMaximized()
        rect = h.normalGeometry() if was_maximized or is_maximized or h.isMinimized() else h.geometry()
        if not rect.isValid():
            rect = h.geometry()
        self._restore = (
            QRect(rect),
            h.saveGeometry(),
            h.minimumSize(),
            h.maximumSize(),
            was_maximized,
            was_fullscreen,
            edit_visible,
        )
        target, min_w, min_h, max_w, max_h = self.calc_layout(rect, restore=True)
        suppress_dwm = is_maximized or was_maximized or was_fullscreen
        if suppress_dwm:
            set_dwm_transitions_disabled(h, True)
        h.setUpdatesEnabled(False)
        try:
            h.video_mini_active = True
            set_prop(h.central, "pip", "true")
            if edit is not None:
                edit.hide()
            h._titlebar.set_mode("pip")
            h._titlebar.sync_title()
            h.fullscreen.enter_mini_hud()
            if is_maximized:
                set_win32_normal_rect(h, target)
            h.showNormal()
            h.setMinimumSize(min_w, min_h)
            h.setMaximumSize(max_w, max_h)
            h.setGeometry(target)
        finally:
            h.setUpdatesEnabled(True)
            if suppress_dwm:
                set_dwm_transitions_disabled(h, False)
        # Синхронизируем слой кликов и HUD уже после setUpdatesEnabled(True),
        # иначе _sync_click_overlay() выходит досрочно и ClickOverlay остаётся старого размера.
        h._sync_click_overlay()
        h.fullscreen.sync_mini_overlays()

    def exit(self, *, maximize: bool = False) -> None:
        h = self.host
        if not h.video_mini_active:
            return
        self._reflow.stop()
        self._moving = False
        self.remember()
        restore = self._restore
        self._restore = None
        h.showNormal()
        h.video_mini_active = False
        set_prop(h.central, "pip", "false")
        h.fullscreen.exit_mini_hud()
        if restore is not None:
            rect, _, minimum, maximum, maximized, fullscreen, edit_visible = restore
            h.setMinimumSize(0, 0)
            h.setMaximumSize(maximum)
            h.setMinimumSize(minimum)
        else:
            rect = h.geometry()
            maximized = False
            fullscreen = False
            edit_visible = False
        h._titlebar.set_glass_frame(h._glass_frame)
        h._titlebar.set_mode("compact")
        h._titlebar.sync_title()
        if h.editing.existing_panel is not None:
            h.editing.existing_panel.setVisible(edit_visible and not h.idle)
        h.fullscreen.sync_autohide_mode()
        if not any(sc.availableGeometry().contains(rect.center()) for sc in QApplication.screens()):
            area = h.screen().availableGeometry()
            rect.setSize(rect.size().boundedTo(area.size()))
            rect = self.inside_area(rect, area)
        h.setGeometry(rect)
        if maximized or maximize:
            h.showMaximized()
        if fullscreen and not maximize and not h.idle:
            h.enter_fullscreen()
        h._fit_min_height()
        h._sync_click_overlay()

    def screen_key(self) -> str:
        scr = self.host.screen() or QApplication.primaryScreen()
        identity = "|".join((scr.name(), scr.manufacturer(), scr.model(), scr.serialNumber()))
        return "video_mini/" + hashlib.sha256(identity.encode()).hexdigest()[:20]

    def remember(self) -> None:
        h = self.host
        if h.isMinimized() or not h.video_mini_active:
            return
        area = h.screen().availableGeometry()
        rect = h.geometry()
        if not area.intersects(rect):
            return
        x = (rect.x() - area.x()) / max(1, area.width() - rect.width())
        y = (rect.y() - area.y()) / max(1, area.height() - rect.height())
        h.settings.setValue(h._mini_screen_key(), [rect.width(), x, y])
        h.settings.setValue("video_mini_width", rect.width())

    def geometry_for_close(self) -> Any:
        h = self.host
        if h.video_mini_active:
            self.remember()
            if self._restore is not None:
                return self._restore[1]
        return h.saveGeometry()

    def size_bounds(self, aspect: float) -> tuple[QRect, int, int, int, int]:
        scr = self.host.screen() or QApplication.primaryScreen()
        area = scr.availableGeometry()
        min_w, min_h = (280, 160) if aspect >= 1.0 else (240, 180)
        max_w = max(min_w, round(area.width() * 0.78))
        max_h = max(min_h, round(area.height() * 0.78))
        return area, min_w, min_h, max_w, max_h

    def calc_layout(self, rect: QRect, *, restore: bool = False) -> tuple[QRect, int, int, int, int]:
        h = self.host
        aspect = h.video_frame.aspect or 16 / 9
        area, min_w, min_h, max_w, max_h = self.size_bounds(aspect)
        pad = RESIZE_BORDER * 2 if h._titlebar.frameless_active else 0
        saved_w = rect.width()
        anchor = None
        if restore:
            try:
                record = h.settings.value(h._mini_screen_key())
                if isinstance(record, (tuple, list)) and len(record) == 3:
                    saved_w = int(record[0])
                    anchor = tuple(min(1.0, max(0.0, float(v))) for v in record[1:])
                else:
                    saved_w = int(h.settings.value("video_mini_width", 420))
            except (TypeError, ValueError, OverflowError):
                saved_w = 420
        width, height = calc_pip_size(
            saved_w if saved_w > 0 else 420,
            420,
            aspect,
            min_w=min_w,
            min_h=min_h,
            max_w=max_w,
            max_h=max_h,
            pad=pad,
            by_height=False,
        )
        target = QRect(rect.x(), rect.y(), width, height)
        if anchor:
            target.moveTo(
                area.x() + round(anchor[0] * (area.width() - width)),
                area.y() + round(anchor[1] * (area.height() - height)),
            )
        return self.inside_area(target, area), min_w, min_h, max_w, max_h

    def _apply_layout(self, rect: QRect, *, restore: bool = False) -> None:
        h = self.host
        target, min_w, min_h, max_w, max_h = self.calc_layout(rect, restore=restore)
        h.setMinimumSize(min_w, min_h)
        h.setMaximumSize(max_w, max_h)
        h.setGeometry(target)
        h._sync_click_overlay()
        h.fullscreen.sync_mini_overlays()

    @staticmethod
    def inside_area(rect: QRect, area: QRect) -> QRect:
        result = QRect(rect)
        result.moveLeft(max(area.left(), min(rect.left(), area.right() + 1 - rect.width())))
        result.moveTop(max(area.top(), min(rect.top(), area.bottom() + 1 - rect.height())))
        return result

    def on_screen_change(self, *_args: Any) -> None:
        h = self.host
        if h.video_mini_active and not h._closing:
            # Даём Qt завершить смену DPR всех вспомогательных окон.
            self._reflow.start()
            ctx = timer_ctx_of(h)
            if ctx is None:
                QTimer.singleShot(0, self._on_dpi_changed)
            else:
                QTimer.singleShot(0, ctx, self._on_dpi_changed)

    def _on_dpi_changed(self) -> None:
        h = self.host
        if h.video_mini_active and not h._closing:
            h._sync_click_overlay()
            h.fullscreen.sync_mini_overlays()

    def _settle(self) -> None:
        h = self.host
        if h.video_mini_active and not (self._moving or h._closing or h.isMinimized()):
            self._apply_layout(h.geometry())
            self.remember()

    def _snap(self) -> None:
        h = self.host
        if not h.video_mini_active or h._closing:
            return
        self._settle()
        snap_compact_window(h)
        self._on_dpi_changed()
        self._reflow.start()

    def on_resize(self) -> None:
        h = self.host
        if h.video_mini_active:
            h._sync_click_overlay()
            h.fullscreen.sync_mini_overlays()

    def handle_native_msg(self, msg: Any) -> tuple[bool, int]:
        """Обработка Win32-сообщений, специфичных для режима видео-мини."""
        h = self.host
        if msg.message == 0x0112:  # WM_SYSCOMMAND
            command = int(msg.wParam) & 0xFFF0
            if command == 0xF030:
                QTimer.singleShot(0, self.exit)
                return True, 0
        elif msg.message == 0x0231:  # WM_ENTERSIZEMOVE
            self._moving = True
            h.fullscreen.freeze_mini_motion()
        elif msg.message == 0x0214 and msg.lParam:  # WM_SIZING — держим пропорции PiP
            import ctypes
            from ctypes import wintypes

            rect = wintypes.RECT.from_address(int(msg.lParam))
            user32 = ctypes.windll.user32
            get_dpi = getattr(user32, "GetDpiForWindow", None)
            win_dpi = int(get_dpi(wintypes.HWND(msg.hWnd))) if get_dpi is not None else 0
            dpr = (win_dpi / 96.0) if win_dpi > 0 else max(float(h.devicePixelRatioF()), 1.0)
            pad = round(RESIZE_BORDER * 2 * dpr) if h._titlebar.frameless_active else 0
            frame_w = round((h.frameGeometry().width() - h.width()) * dpr) if h._system_frame else 0
            frame_h = round((h.frameGeometry().height() - h.height()) * dpr) if h._system_frame else 0
            nl, nt, nr, nb = snap_pip_sizing_rect(
                (rect.left, rect.top, rect.right - frame_w, rect.bottom - frame_h),
                int(msg.wParam),
                h.video_frame.aspect or 16 / 9,
                min_w=round(h.minimumWidth() * dpr),
                min_h=round(h.minimumHeight() * dpr),
                max_w=round(h.maximumWidth() * dpr),
                max_h=round(h.maximumHeight() * dpr),
                pad=pad,
            )
            rect.left, rect.top, rect.right, rect.bottom = nl, nt, nr + frame_w, nb + frame_h
            return True, 1
        elif msg.message == 0x02E0:  # WM_DPICHANGED — пересчёт лимитов экрана и оверлеев
            self.on_screen_change()
        elif msg.message == 0x0232:  # WM_EXITSIZEMOVE
            self._moving = False
            ctx = timer_ctx_of(h)
            if ctx is None:
                QTimer.singleShot(0, self._snap)
            else:
                QTimer.singleShot(0, ctx, self._snap)
        return False, 0
