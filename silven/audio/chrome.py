"""Нативная стеклянная рамка, кэш радиального фона и сплиттер очереди AudioWindow."""
from __future__ import annotations

import logging
import sys
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication

from .. import theme
from ..titlebar import (
    RESIZE_BORDER,
    _WM_DWMCOMPOSITIONCHANGED,
    _WM_NCACTIVATE,
    _WM_NCCALCSIZE,
    _WM_NCHITTEST,
    _WM_STYLECHANGING,
    _WM_THEMECHANGED,
    _signed_short,
    _strip_caption_on_stylechanging,
    calc_hit_test,
    handle_frameless_nc_message,
    handle_glass_nc_activate,
    handle_glass_nc_calcsize,
)
from .common import TRANSLUCENT, log

if TYPE_CHECKING:
    from .ports import AudioChromeHost


def _strip_mini_frame_style(msg) -> None:
    """Убрать WS_CAPTION | WS_THICKFRAME при WM_STYLECHANGING в компактном мини-режиме."""
    import ctypes
    from ctypes import wintypes

    if ctypes.c_int32(int(msg.wParam)).value != -16:  # GWL_STYLE
        return
    global _STYLE_STRUCT_CLS
    if _STYLE_STRUCT_CLS is None:
        class _StyleStruct(ctypes.Structure):
            _fields_ = [("styleOld", wintypes.DWORD), ("styleNew", wintypes.DWORD)]

        _STYLE_STRUCT_CLS = _StyleStruct
    st = _STYLE_STRUCT_CLS.from_address(msg.lParam)
    st.styleNew &= ~0x00C40000


_STYLE_STRUCT_CLS: Any = None


def audio_frame_event(msg, device_pixel_ratio: float):
    """Геометрия обычного окна: нативная рамка 1px против тряски и hit-test по границам окна."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = wintypes.HWND(msg.hWnd)
    if msg.message == _WM_NCCALCSIZE and msg.lParam:
        return handle_glass_nc_calcsize(msg)
    if msg.message == _WM_NCHITTEST:
        x = _signed_short(msg.lParam)
        y = _signed_short(msg.lParam >> 16)
        wr = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(wr)) and wr.left <= x < wr.right and wr.top <= y < wr.bottom:
            edge = calc_hit_test(
                x,
                y,
                (wr.left, wr.top, wr.right, wr.bottom),
                border=round(RESIZE_BORDER * device_pixel_ratio),
                maximized=bool(user32.IsZoomed(hwnd)),
            )
            return True, edge or 1  # HTCLIENT: кнопки и перетаскивание обрабатывает Qt
    return None


class _ResizeTrace:
    """Замеры одного ручного ресайза для --debug. Пишем в лог после отпускания мыши."""

    def __init__(self, edge, hwnd):
        import ctypes
        from ctypes import wintypes

        self.edge = edge
        self.hwnd = wintypes.HWND(hwnd)
        self.rect = wintypes.RECT()
        self.read_rect = ctypes.windll.user32.GetWindowRect
        self.ptr = ctypes.byref(self.rect)
        self.origin = self.bounds()
        self.drift = [0] * 4
        self.steps = self.samples = self.flushes = self.paints = 0

    def bounds(self):
        if self.read_rect(self.hwnd, self.ptr):
            r = self.rect
            return r.left, r.top, r.right, r.bottom
        return None

    def sample(self):
        bounds = self.bounds()
        if bounds is not None and self.origin is not None:
            self.samples += 1
            for i, (start, now) in enumerate(zip(self.origin, bounds)):
                self.drift[i] = max(self.drift[i], abs(now - start))

    def report(self):
        log.debug(
            "audio-resize edge=%s steps=%d samples=%d max_delta_px(L,T,R,B)=%s dwm_flushes=%d paints=%d",
            self.edge,
            self.steps,
            self.samples,
            self.drift,
            self.flushes,
            self.paints,
        )


class AudioChromeController:
    """Управляет сплиттером очереди, фоновым градиентом и Win32-событиями рамки/ресайза."""

    def __init__(self, host: AudioChromeHost):
        self.host = host
        self._queue_open = self._load_queue_open()
        self._live_resize = False
        self._resize_frame_pending = False
        self._resize_trace: _ResizeTrace | None = None
        self._bg_cache: QPixmap | None = None
        self._bg_cache_key: tuple | None = None
        self.layout_refresh_timer = QTimer(host.as_widget(), singleShot=True, interval=45)
        self.layout_refresh_timer.timeout.connect(lambda: self.host.track_meta.refresh_track_labels())
        self.queue_width_timer = QTimer(host.as_widget(), singleShot=True, interval=150)
        self.queue_width_timer.timeout.connect(self.persist_queue_width)

    # --- пропорции встроенной очереди и сплиттера --------------------------
    def _load_queue_open(self) -> bool:
        raw = self.host.qsettings().value("audio_queue_open", True)
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        return str(raw).strip().lower() not in ("0", "false", "no", "off", "")

    def queue_width(self) -> int:
        """Вернуть сохранённую ширину панели очереди в допустимых границах."""
        try:
            w = int(self.host.qsettings().value("audio_queue_width", self.host.QUEUE_DEFAULT_WIDTH))
        except Exception:
            w = self.host.QUEUE_DEFAULT_WIDTH
        return max(self.host.QUEUE_MIN_WIDTH, min(self.host.QUEUE_MAX_WIDTH, w))

    def is_queue_open(self) -> bool:
        return bool(self._queue_open)

    def min_window_size(self, queue_open: bool | None = None) -> tuple[int, int]:
        opened = self._queue_open if queue_open is None else bool(queue_open)
        width = self.host.FULL_MIN_SIZE[0] if opened else self.host.PLAYER_MIN_WIDTH
        height = self.host.FULL_MIN_SIZE[1] if self.host.cfg.audio_large_cover else self.host.COVERLESS_MIN_HEIGHT
        return width, height

    def geometry_setting_key(self) -> str:
        return "audio_geometry" if self.host.cfg.audio_large_cover else "audio_coverless_geometry"

    def default_window_height(self) -> int:
        return 580 if self.host.cfg.audio_large_cover else self.host.COVERLESS_HEIGHT

    def toggle_queue(self) -> None:
        self.set_queue_open(not self._queue_open)

    def set_queue_open(self, opened: bool) -> None:
        opened = bool(opened)
        changed = opened != self._queue_open
        if changed and not opened and self.queue_width_timer.isActive():
            # Сохраняем отложенную ручную правку до смены флага открытия.
            self.queue_width_timer.stop()
            self.persist_queue_width()
        self._queue_open = opened
        settings = self.host.qsettings()
        settings.setValue("audio_queue_open", opened)
        settings.sync()
        if hasattr(self.host, "queue_btn"):
            self.host.queue_btn.setChecked(opened)
            self.host.cover_queue.setChecked(opened)
        if not hasattr(self.host, "splitter") or not hasattr(self.host, "queue_panel"):
            return

        hw = self.host.splitter.handleWidth()
        if self.host.is_mini_mode():
            # Корректируем сохранённую полную геометрию, чтобы при выходе из мини-режима ширина совпала
            if changed:
                qw = max(self.host.queue_panel.minimumWidth(), self.queue_width())
                self.host.mini_ctrl.adjust_saved_width_for_queue(
                    opened,
                    handle_width=hw,
                    queue_width=qw,
                    full_min_width=self.host.FULL_MIN_SIZE[0],
                    player_min_width=self.host.PLAYER_MIN_WIDTH,
                )
            return

        self.host.playback.persist_queue_state()
        panel = self.host.queue_panel
        if not changed:
            return

        if not opened:
            self.sync_splitter_handle()
            self._finish_queue_close()
            return

        if self.host.isMaximized() or self.host.isFullScreen():
            panel.show()
            self.host.splitter.refresh()
            self.host.setMinimumSize(*self.min_window_size(True))
            self.restore_splitter_sizes()
            self.host.track_meta.refresh_track_labels()
            self.host.update()
        else:
            self._open_windowed_queue(hw)

    def _open_windowed_queue(self, hw: int) -> None:
        w = self.host.as_widget()
        pane = self.host.player_pane
        w.setUpdatesEnabled(False)
        try:
            cur_g = QRect(self.host.geometry())
            cur_pw = max(self.host.PLAYER_MIN_WIDTH, pane.width() if pane.width() > 0 else cur_g.width())
            qw = max(self.host.queue_panel.minimumWidth(), self.queue_width())
            scr = self.host.screen() or QApplication.primaryScreen()
            avail = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
            new_w = max(self.host.FULL_MIN_SIZE[0], min(avail.width(), cur_pw + hw + qw))
            nx = max(avail.left(), min(cur_g.x(), avail.right() + 1 - new_w))
            # Фиксируем ширину player_pane на время resize, чтобы сплиттер не растягивал обложку на всё окно до show() очереди.
            pane.setFixedWidth(cur_pw)
            # Сначала меняем размер окна, потом поднимаем minimumSize — иначе Qt делает два SetWindowPos подряд.
            if nx == cur_g.x():
                self.host.resize(new_w, cur_g.height())
            else:
                self.host.setGeometry(nx, cur_g.y(), new_w, cur_g.height())
            self.host.setMinimumSize(*self.min_window_size(True))
            self.host.queue_panel.show()
            # До следующего цикла событий Qt может включать ширину ещё скрытой
            # ручки в ширину очереди, в том числе при немедленном входе в мини.
            self.host.splitter.refresh()
            actual_qw = max(self.host.queue_panel.minimumWidth(), min(qw, new_w - hw - self.host.PLAYER_MIN_WIDTH))
            self.host.splitter.setSizes([new_w - hw - actual_qw, actual_qw])
            self.sync_splitter_handle()
            lay = w.layout()
            if lay is not None:
                lay.activate()
            self.host.track_meta.refresh_track_labels()
        finally:
            pane.setMinimumWidth(self.host.PLAYER_MIN_WIDTH)
            pane.setMaximumWidth(16777215)
            w.setUpdatesEnabled(True)
        w.repaint()

    def _finish_queue_close(self) -> None:
        if self._queue_open or self.host.is_mini_mode():
            return
        # Режим окна и ширина могли измениться за время анимации.
        w = self.host.as_widget()
        pane = self.host.player_pane
        windowed = not (self.host.isMaximized() or self.host.isFullScreen())
        width = max(self.host.PLAYER_MIN_WIDTH, pane.width())
        w.setUpdatesEnabled(False)
        try:
            if windowed:
                pane.setFixedWidth(width)
            self.host.setMinimumSize(*self.min_window_size(False))
            self.host.queue_panel.hide()
            self.host.splitter.refresh()
            if windowed:
                self.host.resize(width, self.host.height())
            lay = w.layout()
            if lay is not None:
                lay.activate()
            self.host.track_meta.refresh_track_labels()
        finally:
            if windowed:
                pane.setMinimumWidth(self.host.PLAYER_MIN_WIDTH)
                pane.setMaximumWidth(16777215)
            w.setUpdatesEnabled(True)
        w.update()

    def restore_splitter_sizes(self) -> None:
        if not hasattr(self.host, "splitter") or self.host.is_mini_mode() or not self._queue_open:
            return
        total = max(self.host.width(), self.host.FULL_MIN_SIZE[0])
        hw = self.host.splitter.handleWidth()
        pmin = self.host.player_pane.minimumWidth()
        qmin = self.host.queue_panel.minimumWidth()
        avail = max(qmin + pmin, total - hw)
        qw = max(qmin, min(self.queue_width(), avail - pmin))
        self.host.splitter.setSizes([avail - qw, qw])
        self.sync_splitter_handle()

    def sync_splitter_handle(self) -> None:
        """Включать перетаскивание и подсветку разделителя только когда есть заметный запас ширины."""
        if not hasattr(self.host, "splitter") or not hasattr(self.host, "queue_panel"):
            return
        handle = self.host.splitter.handle(1)
        if handle is None:
            return
        if self.host.is_mini_mode() or not self._queue_open:
            can_drag = False
        else:
            total = self.host.splitter.width() or self.host.width()
            slack = (
                total
                - self.host.splitter.handleWidth()
                - self.host.player_pane.minimumWidth()
                - self.host.queue_panel.minimumWidth()
            )
            can_drag = slack >= 16
        if handle.isEnabled() != can_drag:
            handle.setEnabled(can_drag)

    def persist_queue_width(self) -> None:
        if not hasattr(self.host, "splitter") or self.host.is_mini_mode() or not self._queue_open:
            return
        if not self.host.queue_panel.isVisible():
            return
        sizes = self.host.splitter.sizes()
        if len(sizes) >= 2 and sizes[1] >= self.host.QUEUE_MIN_WIDTH:
            settings = self.host.qsettings()
            settings.setValue("audio_queue_width", int(sizes[1]))
            settings.sync()

    def on_splitter_moved(self, _pos: int, _index: int) -> None:
        self.queue_width_timer.start()
        self.layout_refresh_timer.start()
        self.host.update()

    # --- live-ресайз, Win32-рамка и фоновый кэш -----------------------------
    def on_resize_event(self) -> None:
        self.sync_splitter_handle()
        if not self.host.is_mini_mode() and not self._live_resize:
            self.layout_refresh_timer.start()

    def set_live_resize(self, active: bool) -> None:
        if self._live_resize == active:
            return
        self._live_resize = active
        if active:
            self.layout_refresh_timer.stop()
        else:
            self.layout_refresh_timer.start()

    def stop_timers(self) -> None:
        self.queue_width_timer.stop()
        self.layout_refresh_timer.stop()

    def handle_win_native_event(self, event_type: Any, message: Any) -> tuple[bool, int] | None:
        return _dispatch_win_native_event(
            state=self,
            set_live_resize=self.set_live_resize,
            widget=self.host.as_widget(),
            mini=self.host.is_mini_mode(),
            system_frame=self.host.is_system_frame(),
            glass_frame=self.host.is_glass_frame_mode(),
            is_fullscreen=self.host.isFullScreen,
            dpr=self.host.devicePixelRatioF,
            on_maximize_mini=self.host.mini_ctrl.maximize_from_mini,
            on_place_mini=self.host.mini_ctrl.place_after_drag,
            on_theme_mini=lambda: self.host.mini_ctrl.set_mini_caption(False) if self.host.is_mini_mode() else None,
            event_type=event_type,
            message=message,
        )

    def ensure_bg_cache(self) -> QPixmap | None:
        w, h = self.host.width(), self.host.height()
        if w <= 0 or h <= 0:
            return None
        dpr = max(1.0, float(self.host.devicePixelRatioF()))
        glass_on = bool(TRANSLUCENT and self.host.cfg.audio_glass and self.host.backdrop)
        translucent_glass = bool(
            TRANSLUCENT and self.host.cfg.audio_glass and self.host.testAttribute(Qt.WA_TranslucentBackground)
        )
        mini = self.host.is_mini_mode()
        pane = (
            QRect(self.host.player_pane.mapTo(self.host.as_widget(), QPoint(0, 0)), self.host.player_pane.size())
            if not mini and hasattr(self.host, "player_pane") and self.host.player_pane.width() > 0
            else self.host.rect()
        )
        accent = self.host.accent_color()
        art = None
        if not mini and self.host.cover.isVisible():
            origin = self.host.cover.mapTo(self.host.as_widget(), QPoint())
            art = self.host.cover.cover_rect().translated(origin)
        key = (
            w,
            h,
            round(dpr, 3),
            mini,
            glass_on,
            translucent_glass,
            self.host.cfg.audio_tint_alpha,
            pane.x(),
            pane.y(),
            pane.width(),
            pane.height(),
            accent.rgba(), art,
        )
        if self._bg_cache is not None and self._bg_cache_key == key:
            return self._bg_cache

        pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        bp = QPainter(pm)
        bp.setRenderHint(QPainter.Antialiasing)
        bp.setCompositionMode(QPainter.CompositionMode_Source)
        if mini:
            if glass_on:
                bp.fillRect(self.host.rect(), theme.tint_color(0.55, tint_alpha=self.host.cfg.audio_tint_alpha))
            elif translucent_glass:
                bg = QColor(theme.SURFACE)
                bg.setAlphaF(0.76)
                bp.fillRect(self.host.rect(), bg)
            else:
                bp.fillRect(self.host.rect(), QColor(theme.SURFACE))
        elif translucent_glass:
            bp.fillRect(self.host.rect(), theme.tint_color(1.0, tint_alpha=self.host.cfg.audio_tint_alpha))
        else:
            bp.fillRect(self.host.rect(), QColor(theme.SURFACE))
        bp.setCompositionMode(QPainter.CompositionMode_SourceOver)

        glow = QRadialGradient(
            art.center().x() if art else pane.left() + 37 if mini else pane.center().x(),
            art.center().y() if art else pane.top() + pane.height() * 0.34,
            max(pane.width(), pane.height()) * 0.7,
        )
        c1 = QColor(accent)
        c1.setAlpha(82 if mini else 100 if art else 72)
        c0 = QColor(accent)
        c0.setAlpha(0)
        glow.setColorAt(0.0, c1)
        glow.setColorAt(1.0, c0)
        bp.fillRect(self.host.rect(), glow)
        if art:
            # Рисуем ореол в кэше окна, чтобы тень не обрезалась полями виджета.
            bp.setPen(Qt.NoPen)
            tint = QColor(accent)
            for spread in range(32, 0, -2):
                tint.setAlpha(round(5 * (1 - spread / 34)))
                bp.setBrush(tint)
                box = art.translated(0, 5).adjusted(-spread, -spread, spread, spread)
                bp.drawRoundedRect(box, 16 + spread, 16 + spread)
        bp.end()
        self._bg_cache = pm
        self._bg_cache_key = key
        return pm

    def paint_background(self) -> None:
        if self._resize_trace is not None:
            self._resize_trace.paints += 1
        pm = self.ensure_bg_cache()
        if pm is None:
            return
        p = QPainter(self.host.as_widget())
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.drawPixmap(0, 0, pm)
        p.end()


def _dispatch_win_native_event(
    *,
    state: Any,
    set_live_resize: Any,
    widget: Any,
    mini: bool,
    system_frame: bool,
    glass_frame: bool,
    is_fullscreen: Any,
    dpr: Any,
    on_maximize_mini: Any,
    on_place_mini: Any,
    on_theme_mini: Any,
    event_type: Any,
    message: Any,
) -> tuple[bool, int] | None:
    is_win_msg = (
        sys.platform == "win32"
        and QApplication.platformName() == "windows"
        and bytes(event_type) == b"windows_generic_MSG"
    )
    if not is_win_msg:
        return None
    from ctypes import wintypes

    msg = wintypes.MSG.from_address(int(message))
    if msg.message == 0x0214 and not mini:  # WM_SIZING
        if not getattr(state, "_live_resize", False) and log.isEnabledFor(logging.DEBUG):
            state._resize_trace = _ResizeTrace(int(msg.wParam), msg.hWnd)
        if getattr(state, "_resize_trace", None) is not None:
            state._resize_trace.steps += 1
        set_live_resize(True)
        # WMSZ_LEFT/TOP/TOPLEFT/TOPRIGHT/BOTTOMLEFT меняют начало окна.
        if getattr(state, "_resize_frame_pending", False) and int(msg.wParam) in (1, 3, 4, 5, 7):
            import ctypes

            state._resize_frame_pending = False
            # Отправляем отложенную отрисовку предыдущего размера до того,
            # как Windows передвинет окно ещё раз. Остальные события не запускаем.
            QApplication.sendPostedEvents(widget, QEvent.UpdateRequest)
            result = ctypes.windll.dwmapi.DwmFlush()
            if getattr(state, "_resize_trace", None) is not None and result == 0:
                state._resize_trace.flushes += 1
    elif msg.message == 0x0047 and getattr(state, "_live_resize", False):  # WM_WINDOWPOSCHANGED
        state._resize_frame_pending = True
        if getattr(state, "_resize_trace", None) is not None:
            state._resize_trace.sample()
    elif msg.message == 0x0232:  # WM_EXITSIZEMOVE
        if getattr(state, "_resize_trace", None) is not None:
            state._resize_trace.report()
            state._resize_trace = None
        elif not mini and log.isEnabledFor(logging.DEBUG):
            log.debug("audio-resize end without WM_SIZING (move or unobserved resize)")
        set_live_resize(False)
        state._resize_frame_pending = False

    if (
        not mini
        and glass_frame
        and msg.message == _WM_STYLECHANGING
        and "--audio-native-frame" not in sys.argv
        and not is_fullscreen()
    ):
        _strip_caption_on_stylechanging(msg)
        return False, 0
    if (
        not mini
        and glass_frame
        and msg.message in (_WM_NCACTIVATE, _WM_NCCALCSIZE, _WM_NCHITTEST)
        and "--audio-native-frame" not in sys.argv
        and not is_fullscreen()
    ):
        if msg.message == _WM_NCACTIVATE:
            return handle_glass_nc_activate(msg)
        frame_event = audio_frame_event(msg, dpr())
        if frame_event is not None:
            return frame_event
    if mini and not system_frame and msg.message == _WM_STYLECHANGING and msg.lParam:
        _strip_mini_frame_style(msg)
        return False, 0
    if mini and not system_frame:
        if msg.message == 0x0112 and (int(msg.wParam) & 0xFFF0) == 0xF030:
            QTimer.singleShot(0, on_maximize_mini)
            return True, 0
        if msg.message == 0x0232:  # WM_EXITSIZEMOVE
            QTimer.singleShot(0, on_place_mini)
        nc = handle_frameless_nc_message(msg, allow_maximized_adjust=False)
        if nc is not None:
            return nc
        if msg.message in (_WM_THEMECHANGED, _WM_DWMCOMPOSITIONCHANGED):
            QTimer.singleShot(0, on_theme_mini)
            return False, 0
        # В компактном мини-режиме считаем всю область клиентской, убирая рамки ресайза и нативные кнопки
        if msg.message == _WM_NCHITTEST:
            return True, 1
    return None
