"""Управление мини-режимом AudioWindow: переключение, геометрия, нативная рамка Win32."""
from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication

from ..titlebar import (
    apply_on_top,
    refresh_window_frame,
    snap_compact_window,
    sync_titlebar_on_show,
)
from .common import log

if TYPE_CHECKING:
    from .ports import MiniModeHost


class MiniModeController:
    """Переключает AudioWindow между полным окном и компактной полосой MiniPlayerBar."""

    def __init__(self, host: MiniModeHost):
        self.host = host
        self._active = False
        self._saved_geometry: QRect | None = None
        self._was_maximized = False

    @property
    def active(self) -> bool:
        return self._active

    @active.setter
    def active(self, value: bool) -> None:
        self._active = bool(value)

    @property
    def saved_geometry(self) -> QRect | None:
        return self._saved_geometry

    @saved_geometry.setter
    def saved_geometry(self, value: QRect | None) -> None:
        self._saved_geometry = value

    def toggle(self) -> None:
        if self._active:
            self.exit()
        else:
            self.enter()

    def minimize_from_mini(self) -> None:
        """Свернуть плеер из мини-режима: выключить Always on Top и свернуть в панель задач."""
        if self.host.on_top:
            self.host.on_top = False
            apply_on_top(self.host.as_widget(), False, sync_titlebar=True)
        self.host.minimize_native()

    def enter(self) -> None:
        if self._active or self.host.is_closing():
            return
        self._was_maximized = self.host.isMaximized()
        self._saved_geometry = QRect(
            self.host.normalGeometry() if self._was_maximized else self.host.geometry()
        )
        self.host.persist_queue_width()
        self.host.playback.persist_queue_state()
        self.host.playback.set_scrubbing(False)
        self._active = True
        self.host.unsetCursor()

        if self.host.isMaximized() or self.host.isFullScreen():
            self.host.showNormal()

        tb = self.host.titlebar_controller()
        if tb is not None:
            tb.set_suppressed(True)

        self.host.splitter.hide()
        self.host.mini_pane.show()
        self.sync_from_current()

        if self.host.is_system_frame():
            mw, mh = 350, 66
            self.host.setFixedSize(mw, mh)
        else:
            hint = self.host.mini_pane.sizeHint()
            mw = max(self.host.mini_pane.MINI_SIZE[0], hint.width())
            mh = max(self.host.mini_pane.MINI_SIZE[1], hint.height())
            self.host.setFixedSize(mw, mh)
        scr = self.host.screen() or QApplication.primaryScreen()
        avail = scr.availableGeometry()
        nx = max(avail.left(), min(self._saved_geometry.x(), avail.right() + 1 - mw))
        ny = max(avail.top(), min(self._saved_geometry.y(), avail.bottom() + 1 - mh))
        self.host.setGeometry(nx, ny, mw, mh)
        self.set_mini_caption(False)
        if self.host.on_top:
            apply_on_top(self.host.as_widget(), True)
        self.host.update()

    def exit(self) -> None:
        if not self._active or self.host.is_closing():
            return
        saved_g = (
            QRect(self._saved_geometry)
            if self._saved_geometry is not None
            else QRect(500, 150, 680, 580)
        )
        was_max = self._was_maximized
        self.host.playback.set_scrubbing(False)
        self._active = False
        if self.host.is_system_frame():
            self.host.mini_pane.cancel_scrub()

        self.host.mini_pane.hide()
        self.host.splitter.show()
        self.host.queue_panel.setVisible(self.host.is_queue_open())
        min_w, min_h = self.host.min_window_size()
        self.host.setMinimumSize(min_w, min_h)
        self.host.setMaximumSize(16777215, 16777215)
        self.set_mini_caption(True)

        tb = self.host.titlebar_controller()
        if tb is not None:
            tb.set_suppressed(False)

        lay = self.host.layout()
        if lay is not None:
            lay.activate()
        if was_max:
            self.host.setGeometry(saved_g)
            self.host.showMaximized()
        else:
            scr = self.host.screen() or QApplication.primaryScreen()
            avail = scr.availableGeometry()
            w = max(min_w, saved_g.width())
            h = max(min_h, saved_g.height())
            nx = max(avail.left(), min(saved_g.x(), avail.right() + 1 - w))
            ny = max(avail.top(), min(saved_g.y(), avail.bottom() + 1 - h))
            self.host.setGeometry(nx, ny, w, h)
        if self.host.is_queue_open():
            self.host.restore_splitter_sizes()

        sync_titlebar_on_show(self.host.as_widget(), mini_mode=False)
        if self.host.on_top:
            apply_on_top(self.host.as_widget(), True)
        self.host.track_meta.refresh_track_labels()
        self.host.update()

    def sync_from_current(self) -> None:
        self.host.mini_pane.set_paused(self.host.is_paused())
        self.host.mini_pane.set_nav_enabled(
            len(self.host.queue) > 1,
            has_track=self.host.current_path is not None,
        )
        self.host.mini_pane.set_repeat_mode(self.host.repeat_mode, flash=False)
        vol = self.host.volume_ui.read_volume(self.host.volume_ui.vol.value())
        muted = bool(self.host.engine.get("mute", False))
        self.host.mini_pane.set_volume_state(vol, muted)
        path = self.host.current_path
        if path is not None:
            tags = self.host.cached_tags(path)
            title = (tags.title if tags and tags.title else "") or path.stem
            artist = (tags.artist if tags and tags.artist else "")
            self.host.mini_pane.set_title(title, artist)
            self.host.mini_pane.cover.set_image(self.host.cover.cover_image())
            pos = float(self.host.engine.get("time-pos", 0.0) or 0.0)
            self.host.mini_pane.set_progress(pos, self.host.duration)
        else:
            self.host.mini_pane.set_title("No audio loaded", "")
            self.host.mini_pane.cover.set_image(None)
            self.host.mini_pane.set_progress(0.0, 0.0)

    def place_after_drag(self) -> None:
        if not self._active or self.host.is_closing():
            return
        snap_compact_window(self.host.as_widget())

    def maximize_from_mini(self) -> None:
        if self._active and not self.host.is_closing():
            self._was_maximized = True
            self.host.showNormal()
            self.exit()

    def compact_geometry(self) -> QRect:
        """Вернуть геометрию полного плеера (даже если закрыт в мини-режиме) для сохранения."""
        if self._active and self._saved_geometry is not None and self._saved_geometry.isValid():
            return self._saved_geometry
        return self.host.normalGeometry() if self.host.isMaximized() else self.host.geometry()

    def update_saved_height(self, height: int) -> bool:
        if self._active and self._saved_geometry is not None:
            self._saved_geometry.setHeight(height)
            return True
        return False

    def adjust_saved_width_for_queue(
        self,
        opened: bool,
        *,
        handle_width: int,
        queue_width: int,
        full_min_width: int,
        player_min_width: int,
    ) -> None:
        if not self._active or self._saved_geometry is None or self._was_maximized:
            return
        g = QRect(self._saved_geometry)
        if opened:
            scr = self.host.screen() or QApplication.primaryScreen()
            avail = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
            nw = max(full_min_width, min(avail.width(), g.width() + handle_width + queue_width))
            nx = max(avail.left(), min(g.x(), avail.right() + 1 - nw))
            g.setX(nx)
            g.setWidth(nw)
        else:
            g.setWidth(max(player_min_width, g.width() - (handle_width + queue_width)))
        self._saved_geometry = g

    def save_width_on_close(self) -> None:
        return

    def set_mini_caption(self, enabled: bool) -> None:
        """Переключить системную рамку на Windows без пересоздания HWND."""
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        if self.host.is_system_frame():
            try:
                hwnd = int(self.host.winId())
                if not hwnd:
                    return
                import ctypes
                from ctypes import wintypes

                user32 = ctypes.windll.user32
                gwl_style = -16
                # В системном мини-режиме снимаем WS_THICKFRAME | WS_MAXIMIZEBOX,
                # чтобы запретить ресайз и Windows Aero Snap (растягивание/улёт в угол у краёв экрана).
                resize_snap_style = 0x00050000  # WS_THICKFRAME | WS_MAXIMIZEBOX
                style = user32.GetWindowLongW(wintypes.HWND(hwnd), gwl_style)
                new_style = (style | resize_snap_style) if enabled else (style & ~resize_snap_style)
                if new_style != style:
                    user32.SetWindowLongW(wintypes.HWND(hwnd), gwl_style, new_style)
                    swp_flags = 0x0020 | 0x0002 | 0x0001 | 0x0004 | 0x0010
                    user32.SetWindowPos(wintypes.HWND(hwnd), 0, 0, 0, 0, 0, swp_flags)
            except Exception:
                log.debug("Could not update system mini-mode resize flags", exc_info=True)
            return
        try:
            hwnd = int(self.host.winId())
            if not hwnd:
                return
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            gwl_style = -16
            frame_style = 0x00C40000  # WS_CAPTION | WS_THICKFRAME
            style = user32.GetWindowLongW(wintypes.HWND(hwnd), gwl_style)
            if not enabled:
                desired = 0
            elif "--audio-native-frame" in sys.argv or not self.host.is_glass_frame_mode():
                desired = frame_style
            else:
                # Оставляем только WS_THICKFRAME без WS_CAPTION, чтобы при развороте/свороте Windows не рисовала ─ □ ✕
                desired = 0x00040000
            new_style = (style & ~frame_style) | desired
            if new_style != style:
                user32.SetWindowLongW(wintypes.HWND(hwnd), gwl_style, new_style)
            tb = self.host.titlebar_controller()
            frameless = True if not enabled else (tb.frameless_active if tb is not None else True)
            refresh_window_frame(self.host.as_widget(), frameless)
            # На Windows 11 гарантируем отсутствие системной заливки заголовка (35 = DWMWA_COLOR_NONE),
            # чтобы верхняя половина мини-плеера не отличалась по цвету от нижней.
            if sys.getwindowsversion().build >= 22000:
                dwm = ctypes.windll.dwmapi
                no_caption_fill = ctypes.c_uint(0xFFFFFFFE)  # DWMWA_COLOR_NONE
                dwm.DwmSetWindowAttribute(
                    wintypes.HWND(hwnd), 35, ctypes.byref(no_caption_fill), ctypes.sizeof(no_caption_fill)
                )
        except Exception:
            log.debug("Could not update mini-mode caption frame", exc_info=True)
