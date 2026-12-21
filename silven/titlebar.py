"""Настраиваемый заголовок окна: компактная тёмная полоса, компактный мини-режим (PiP)
или стандартный системный заголовок Windows.

На Windows в безрамочных режимах (compact / pip) перехватывает WM_NCCALCSIZE и
WM_NCHITTEST: убирает нативную белую/прозрачную полосу заголовка, сохраняя тень DWM,
скруглённые углы Windows 11, ресайз за все края и прилипание окон (Aero Snap).
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QMargins,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QIcon,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QWidget,
)

from . import APP_NAME, theme

MODE_COMPACT = "compact"
MODE_PIP = "pip"
VALID_MODES = (MODE_COMPACT, MODE_PIP)

TITLEBAR_HEIGHT = 32
TRIGGER_HEIGHT = 20     # верхняя полоса окна (px), где всплывает скрытый заголовок
RESIZE_BORDER = 6       # толщина невидимой рамки для ресайза за края
HIDE_DELAY_MS = 650

# Коды Windows HT* для WM_NCHITTEST и сообщений WM_NC*
_WM_STYLECHANGING = 0x007C
_WM_NCCALCSIZE = 0x0083
_WM_NCHITTEST = 0x0084
_WM_NCPAINT = 0x0085
_WM_NCACTIVATE = 0x0086
_WM_NCLBUTTONDOWN = 0x00A1
_WM_NCUAHDRAWCAPTION = 0x00AE
_WM_NCUAHDRAWFRAME = 0x00AF
_WM_LBUTTONUP = 0x0202
_WM_SIZING = 0x0214
_WM_ENTERSIZEMOVE = 0x0231
_WM_EXITSIZEMOVE = 0x0232
_WM_WINDOWPOSCHANGED = 0x0047
_WM_THEMECHANGED = 0x031A
_WM_DWMCOMPOSITIONCHANGED = 0x031E

_HTCAPTION = 2
_HTLEFT = 10
_HTRIGHT = 11
_HTTOP = 12
_HTTOPLEFT = 13
_HTTOPRIGHT = 14
_HTBOTTOM = 15
_HTBOTTOMLEFT = 16
_HTBOTTOMRIGHT = 17


# ==========================================================================
# Чистая геометрия для WM_NCHITTEST / WM_NCCALCSIZE (легко тестируется)
# ==========================================================================
def calc_maximized_client_rect(
    rect: tuple[int, int, int, int],
    frame_x: int,
    frame_y: int,
    work_rect: tuple[int, int, int, int] | None = None,
    monitor_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    """Скорректировать rgrc[0] для развёрнутого (IsZoomed) безрамочного окна, чтобы края
    не уходили за пределы экрана на толщину скрытой системной рамки."""
    left, top, right, bottom = rect
    left += max(frame_x, 0)
    top += max(frame_y, 0)
    right -= max(frame_x, 0)
    bottom -= max(frame_y, 0)
    if work_rect is not None and monitor_rect is not None and work_rect == monitor_rect:
        # Автоскрытая панель задач Windows: оставляем 1 px снизу, чтобы она могла всплыть.
        bottom = min(bottom, monitor_rect[3] - 1)
    return left, top, right, bottom


def calc_hit_test(
    x: int,
    y: int,
    win_rect: tuple[int, int, int, int],
    *,
    border: int,
    maximized: bool,
    caption_rect: tuple[int, int, int, int] | None = None,
    interactive_rects: list[tuple[int, int, int, int]] | None = None,
) -> int | None:
    """Вернуть Win32 HT*-код для точки (x, y) или None, если событие отдаётся Qt."""
    wl, wt, wr, wb = win_rect
    if not maximized and border > 0:
        on_l = wl <= x < wl + border
        on_r = wr - border <= x < wr
        on_t = wt <= y < wt + border
        on_b = wb - border <= y < wb
        if on_t and on_l:
            return _HTTOPLEFT
        if on_t and on_r:
            return _HTTOPRIGHT
        if on_b and on_l:
            return _HTBOTTOMLEFT
        if on_b and on_r:
            return _HTBOTTOMRIGHT
        if on_l:
            return _HTLEFT
        if on_r:
            return _HTRIGHT
        if on_t:
            return _HTTOP
        if on_b:
            return _HTBOTTOM

    if caption_rect is not None:
        cl, ct, cr, cb = caption_rect
        if cl <= x < cr and ct <= y < cb:
            for il, it, ir, ib in interactive_rects or ():
                if il <= x < ir and it <= y < ib:
                    return None
            return _HTCAPTION
    return None


def _signed_short(val: int) -> int:
    val &= 0xFFFF
    return val - 0x10000 if val & 0x8000 else val


# ==========================================================================
# Win32 / DWM интеграция безрамочного режима
# ==========================================================================
def refresh_window_frame(window: QWidget, frameless: bool) -> None:
    """Пересчитать неклиентскую рамку Windows на лету и сохранить скругление углов."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    try:
        hwnd = int(window.winId())
        if not hwnd:
            return
    except Exception:
        return
    import ctypes
    from ctypes import wintypes

    try:
        dwm = ctypes.windll.dwmapi
        # DWMWCP_DONOTROUND for PiP, otherwise restore ROUND / DEFAULT.
        pip = getattr(window, "video_mini_active", False)
        pref = ctypes.c_int(1 if pip else (2 if frameless else 0))
        dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass
    try:
        SWP_FLAGS = 0x0020 | 0x0002 | 0x0001 | 0x0004 | 0x0010  # FRAMECHANGED|NOMOVE|NOSIZE|NOZORDER|NOACTIVATE
        ctypes.windll.user32.SetWindowPos(wintypes.HWND(hwnd), 0, 0, 0, 0, 0, SWP_FLAGS)
    except Exception:
        pass


def set_dwm_transitions_disabled(window: QWidget, disabled: bool) -> None:
    """Временно отключить или вернуть DWM-анимации переходов (DWMWA_TRANSITIONS_FORCEDISABLED)."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    if not window.testAttribute(Qt.WA_WState_Created):
        return
    try:
        hwnd = int(window.winId())
        if not hwnd:
            return
        import ctypes
        from ctypes import wintypes

        val = ctypes.c_int(1 if disabled else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 3, ctypes.byref(val), ctypes.sizeof(val),
        )
    except Exception:
        pass


def set_win32_normal_rect(window: QWidget, target: QRect) -> None:
    """Обновить rcNormalPosition перед showNormal(), чтобы не было кадра по старому normalGeometry."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    if not window.testAttribute(Qt.WA_WState_Created):
        return
    try:
        hwnd = int(window.winId())
        if not hwnd:
            return
    except Exception:
        return
    import ctypes
    from ctypes import wintypes

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    class _WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.UINT),
            ("flags", wintypes.UINT),
            ("showCmd", wintypes.UINT),
            ("ptMinPosition", wintypes.POINT),
            ("ptMaxPosition", wintypes.POINT),
            ("rcNormalPosition", wintypes.RECT),
        ]

    try:
        user32 = ctypes.windll.user32
        hwnd_w = wintypes.HWND(hwnd)
        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
        if not user32.GetWindowPlacement(hwnd_w, ctypes.byref(wp)):
            return
        scr = QApplication.screenAt(target.center()) or window.screen() or QApplication.primaryScreen()
        if scr is None:
            return
        scr_geo = scr.geometry()
        mon = user32.MonitorFromWindow(hwnd_w, 2)  # MONITOR_DEFAULTTONEAREST
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if mon and user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            mw = max(1, mi.rcMonitor.right - mi.rcMonitor.left)
            mh = max(1, mi.rcMonitor.bottom - mi.rcMonitor.top)
            sx = mw / max(1, scr_geo.width())
            sy = mh / max(1, scr_geo.height())
            left = mi.rcMonitor.left + round((target.x() - scr_geo.x()) * sx) - (mi.rcWork.left - mi.rcMonitor.left)
            top = mi.rcMonitor.top + round((target.y() - scr_geo.y()) * sy) - (mi.rcWork.top - mi.rcMonitor.top)
            right = left + max(1, round(target.width() * sx))
            bottom = top + max(1, round(target.height() * sy))
        else:
            dpr = max(float(scr.devicePixelRatio() or 1.0), 1.0)
            left = round(target.x() * dpr)
            top = round(target.y() * dpr)
            right = left + max(1, round(target.width() * dpr))
            bottom = top + max(1, round(target.height() * dpr))
        wp.rcNormalPosition = wintypes.RECT(left, top, right, bottom)
        user32.SetWindowPlacement(hwnd_w, ctypes.byref(wp))
    except Exception:
        pass


def handle_frameless_nc_message(msg, *, allow_maximized_adjust: bool = True) -> tuple[bool, int] | None:
    """Обработать неклиентские сообщения Win32, чтобы при переключении окон не вылезали рамка и ─ □ ×."""
    m = msg.message
    if m in (_WM_NCUAHDRAWCAPTION, _WM_NCUAHDRAWFRAME, _WM_NCPAINT):
        return True, 0
    if m == _WM_NCACTIVATE:
        if sys.platform != "win32":
            return True, 1
        import ctypes
        from ctypes import wintypes

        # При переключении окон и разворачивании DefWindowProc рисует системный заголовок
        # поверх клиентской области; возврат TRUE (1) разрешает смену активности без перерисовки рамки.
        if msg.wParam or not ctypes.windll.user32.IsIconic(wintypes.HWND(msg.hWnd)):
            return True, 1
        return False, 0
    if m == _WM_NCCALCSIZE:
        if allow_maximized_adjust and msg.wParam and sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class _MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            user32 = ctypes.windll.user32
            hwnd = wintypes.HWND(msg.hWnd)
            if user32.IsZoomed(hwnd):
                rect = ctypes.cast(msg.lParam, ctypes.POINTER(wintypes.RECT)).contents
                get_dpi = getattr(user32, "GetDpiForWindow", None)
                get_metric_dpi = getattr(user32, "GetSystemMetricsForDpi", None)
                dpi = int(get_dpi(hwnd)) if get_dpi is not None else 0
                if dpi > 0 and get_metric_dpi is not None:
                    fx = get_metric_dpi(32, dpi) + get_metric_dpi(92, dpi)
                    fy = get_metric_dpi(33, dpi) + get_metric_dpi(92, dpi)
                else:
                    fx = user32.GetSystemMetrics(32) + user32.GetSystemMetrics(92)  # CXFRAME + CXPADDEDBORDER
                    fy = user32.GetSystemMetrics(33) + user32.GetSystemMetrics(92)  # CYFRAME + CXPADDEDBORDER
                mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                work = mon_r = None
                if mon and user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                    work = (mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom)
                    mon_r = (mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom)
                nl, nt, nr, nb = calc_maximized_client_rect(
                    (rect.left, rect.top, rect.right, rect.bottom),
                    fx, fy, work_rect=work, monitor_rect=mon_r,
                )
                rect.left, rect.top, rect.right, rect.bottom = nl, nt, nr, nb
        return True, 0
    return None


def clear_native_caption_style(window: QWidget, *, thickframe: bool = True) -> None:
    """Убрать WS_CAPTION (чтобы Windows не рисовала ─ □ ✕ при развороте/свороте), сохранив WS_THICKFRAME."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    try:
        hwnd = int(window.winId())
        if not hwnd:
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(wintypes.HWND(hwnd), -16)
        desired = 0x00040000 if thickframe else 0
        new_style = (style & ~0x00C40000) | desired
        if new_style != style:
            user32.SetWindowLongW(wintypes.HWND(hwnd), -16, new_style)
    except Exception:
        pass


def apply_custom_frame_margins(window: QWidget, *, border_px: int = 1) -> None:
    """Задать _q_windowsCustomMargins до создания QWindowsWindow, чтобы клиентская область Qt совпадала с 1px рамкой Win32."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32
        window.createWinId()
        wh = window.windowHandle()
        if wh is None:
            return
        dpr = max(float(window.devicePixelRatioF()), 1.0)
        dpi = round(96 * dpr)
        get_metric = getattr(user32, "GetSystemMetricsForDpi", None)
        fx = (get_metric(32, dpi) + get_metric(92, dpi)) if get_metric is not None else (
            user32.GetSystemMetrics(32) + user32.GetSystemMetrics(92)
        )
        inset = max(round((fx - border_px) / dpr), 0)
        margins = QMargins(-inset, 0, -inset, -inset)
        if wh.property("_q_windowsCustomMargins") != margins:
            wh.destroy()
            wh.setProperty("_q_windowsCustomMargins", margins)
            wh.create()
        clear_native_caption_style(window, thickframe=True)
    except Exception:
        pass


def handle_glass_nc_activate(msg) -> tuple[bool, int]:
    """Передать смену активности Windows без перерисовки неклиентской рамки."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = wintypes.HWND(msg.hWnd)
    if not msg.wParam and user32.IsIconic(hwnd):
        return False, 0
    return True, user32.DefWindowProcW(
        hwnd, msg.message, wintypes.WPARAM(msg.wParam), wintypes.LPARAM(-1),
    )


def handle_glass_nc_calcsize(msg) -> tuple[bool, int]:
    """Обработать WM_NCCALCSIZE с нативной 1px рамкой (устраняет тряску стекла при ресайзе)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = wintypes.HWND(msg.hWnd)
    if user32.IsZoomed(hwnd):
        nc = handle_frameless_nc_message(msg, allow_maximized_adjust=True)
        return nc if nc is not None else (True, 0)
    rect = wintypes.RECT.from_address(msg.lParam)
    left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
    result = user32.DefWindowProcW(hwnd, msg.message, wintypes.WPARAM(msg.wParam),
                                   wintypes.LPARAM(msg.lParam))
    rect.left = min(rect.left, left + 1)
    rect.right = max(rect.right, right - 1)
    rect.bottom = max(rect.bottom, bottom - 1)
    rect.top = top
    return True, result


def _strip_caption_on_stylechanging(msg) -> None:
    """Не давать Windows/Qt возвращать WS_CAPTION при развороте/восстановлении окна."""
    import ctypes
    from ctypes import wintypes

    if ctypes.c_int32(int(msg.wParam)).value != -16 or not msg.lParam:
        return

    class _STYLESTRUCT(ctypes.Structure):
        _fields_ = [("styleOld", wintypes.DWORD), ("styleNew", wintypes.DWORD)]

    st = _STYLESTRUCT.from_address(msg.lParam)
    st.styleNew &= ~0x00C00000


def sync_maximized_margins(window: QWidget) -> None:
    """Компенсирует перелёт ширины/высоты Qt поверх рабочей области при IsZoomed с _q_windowsCustomMargins."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    wh = window.windowHandle()
    if wh is None or wh.property("_q_windowsCustomMargins") is None:
        return
    cw = window.centralWidget() if hasattr(window, "centralWidget") else None
    lay = cw.layout() if cw is not None else window.layout()
    if lay is None:
        return
    right = bottom = 0
    if window.isMaximized() and not window.isFullScreen():
        scr = window.screen() or QApplication.primaryScreen()
        if scr is not None:
            avail = scr.availableGeometry()
            right = max(0, window.width() - avail.width())
            bottom = max(0, window.height() - avail.height())
    if lay.contentsMargins() != QMargins(0, 0, right, bottom):
        lay.setContentsMargins(0, 0, right, bottom)
        lay.activate()


def _restore_system_mouse_release(window: QWidget, _retries: int = 200) -> None:
    """Вернуть Qt пропущенный отпуск ЛКМ после системного перемещения или ресайза."""
    if not window.isVisible() or QApplication.activePopupWidget() is not None:
        return
    if not QApplication.mouseButtons() & Qt.LeftButton:
        return

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    # GetAsyncKeyState читает физические кнопки, учитываем обмен кнопок в настройках Windows.
    left, right = (0x02, 0x01) if user32.GetSystemMetrics(23) else (0x01, 0x02)
    if user32.GetAsyncKeyState(left) & 0x8000:
        # Кнопка ещё удерживается (например, системное перетаскивание завершилось досрочно);
        # ждём реального отпускания, иначе Qt навсегда останется с LeftButton и убьёт hover/клики.
        if _retries > 0 and isinstance(window, QObject):
            QTimer.singleShot(30, window, lambda: _restore_system_mouse_release(window, _retries - 1))
        return
    hwnd = window.effectiveWinId()
    if not hwnd:
        return
    hwnd = wintypes.HWND(int(hwnd))
    point = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)) or not user32.ScreenToClient(hwnd, ctypes.byref(point)):
        return
    keys = 0
    for vk, flag in ((right, 0x0002), (0x10, 0x0004), (0x11, 0x0008),
                     (0x04, 0x0010), (0x05, 0x0020), (0x06, 0x0040)):
        if user32.GetAsyncKeyState(vk) & 0x8000:
            keys |= flag
    position = (point.x & 0xFFFF) | ((point.y & 0xFFFF) << 16)
    # Нативное сообщение проходит через обработчик ввода Qt, который обновляет состояние кнопок.
    user32.SendMessageW(hwnd, _WM_LBUTTONUP, keys, wintypes.LPARAM(position))


def _queue_system_mouse_release(window: QWidget) -> None:
    # Выполняем после выхода из системного цикла и только пока окно существует.
    QTimer.singleShot(0, window, lambda: _restore_system_mouse_release(window))


def start_system_drag(window: QWidget, *, source: QWidget | None = None) -> None:
    """Начать системное перемещение окна (с Aero Snap на Windows)."""
    if sys.platform == "win32" and QApplication.platformName() == "windows":
        import ctypes
        from ctypes import wintypes

        release_window = source.window() if source is not None else window
        window._system_drag_active = True
        try:
            user32 = ctypes.windll.user32
            started = False
            try:
                hwnd = int(window.winId())
                cursor = wintypes.POINT()
                if user32.GetCursorPos(ctypes.byref(cursor)):
                    # WM_NCLBUTTONDOWN ждёт экранные координаты, в том числе при
                    # восстановлении развёрнутого окна во время перетаскивания.
                    position = (cursor.x & 0xFFFF) | ((cursor.y & 0xFFFF) << 16)
                    user32.ReleaseCapture()
                    user32.SendMessageW(
                        wintypes.HWND(hwnd), _WM_NCLBUTTONDOWN, _HTCAPTION,
                        wintypes.LPARAM(position),
                    )
                    started = True
            except Exception:
                started = False
            if not started:
                wh = window.windowHandle()
                started = wh is not None and wh.startSystemMove()
            if started or (QApplication.mouseButtons() & Qt.LeftButton):
                _queue_system_mouse_release(release_window)
        finally:
            window._system_drag_active = False
        return
    wh = window.windowHandle()
    if wh is not None:
        wh.startSystemMove()


class _BodyDragFilter(QObject):
    """Перетаскивание окна за пустую область виджета (после порога startDragDistance)."""

    def __init__(self, widget: QWidget, *, ignore_pred: Callable[[QWidget], bool] | None = None):
        super().__init__(widget)
        self._host = widget
        self._ignore_pred = ignore_pred
        self._origin: QPoint | None = None

    def _is_interactive_at(self, pos: QPoint) -> bool:
        cur = self._host.childAt(pos)
        while cur is not None and cur is not self._host:
            if isinstance(cur, QAbstractButton):
                return True
            if self._ignore_pred is not None and self._ignore_pred(cur):
                return True
            cur = cur.parentWidget()
        return False

    def _blocked(self, win: QWidget) -> bool:
        return (
            win.isFullScreen()
            or QApplication.activePopupWidget() is not None
            or QApplication.activeModalWidget() is not None
        )

    def eventFilter(self, watched, event):
        if watched is not self._host:
            return False
        kind = event.type()
        if kind in (QEvent.Hide, QEvent.UngrabMouse, QEvent.MouseButtonDblClick):
            self._origin = None
            return False
        if kind == QEvent.MouseButtonPress:
            if event.button() == Qt.LeftButton:
                win = self._host.window()
                if not self._blocked(win) and not self._is_interactive_at(event.position().toPoint()):
                    self._origin = event.globalPosition().toPoint()
                    return True
            self._origin = None
            return False
        if kind == QEvent.MouseMove and self._origin is not None:
            win = self._host.window()
            if not (event.buttons() & Qt.LeftButton) or self._blocked(win):
                self._origin = None
                return False
            if (event.globalPosition().toPoint() - self._origin).manhattanLength() >= QApplication.startDragDistance():
                self._origin = None
                start_system_drag(win, source=self._host)
                return True
            return False
        if kind == QEvent.MouseButtonRelease and self._origin is not None:
            self._origin = None
            return True
        return False


def install_body_drag(
    widget: QWidget,
    *,
    ignore_pred: Callable[[QWidget], bool] | None = None,
) -> _BodyDragFilter:
    """Включить перетаскивание окна за пустое пространство виджета (хабы/заставки)."""
    filt = _BodyDragFilter(widget, ignore_pred=ignore_pred)
    widget.installEventFilter(filt)
    return filt


def snap_compact_window(window: QWidget) -> None:
    """Привязать видимую часть окна к рабочей области после перетаскивания."""
    screen = QApplication.screenAt(QCursor.pos()) or window.screen()
    if screen is None:
        return
    area = screen.availableGeometry()
    client = window.geometry()
    right = max(area.left(), area.right() + 1 - client.width())
    bottom = max(area.top(), area.bottom() + 1 - client.height())
    x, y = client.x(), client.y()
    snap = 16
    x = area.left() if x <= area.left() + snap else right if x >= right - snap else x
    y = area.top() if y <= area.top() + snap else bottom if y >= bottom - snap else y
    delta = QPoint(x, y) - client.topLeft()
    if not delta.isNull():
        window.move(window.pos() + delta)


def place_tool_overlay(
    host: QWidget,
    overlay: QWidget,
    rel_x: int,
    rel_y: int,
    width: int,
    height: int,
) -> tuple[bool, bool]:
    """Позиционировать дочернее Qt.Tool-окно ровно по координатам host без сбоев DPI между мониторами.

    На Windows между экранами с разным масштабированием Qt-шные mapToGlobal/setGeometry берут
    DPR того экрана, где оказался левый верхний угол, и раздувают/сжимают оверлей (напр. 1.25x).
    Через ClientToScreen + GetDpiForWindow + SetWindowPos оверлей всегда совпадает с host
    пиксель-в-пиксель. Возвращает (moved, resized)."""
    w = max(1, int(width))
    h = max(1, int(height))
    if (
        sys.platform == "win32"
        and QApplication.platformName() == "windows"
        and host.testAttribute(Qt.WA_WState_Created)
        and overlay.testAttribute(Qt.WA_WState_Created)
    ):
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        host_hwnd = wintypes.HWND(int(host.winId()))
        ov_hwnd = wintypes.HWND(int(overlay.winId()))
        pt = wintypes.POINT(0, 0)
        cr = wintypes.RECT()
        if user32.ClientToScreen(host_hwnd, ctypes.byref(pt)) and user32.GetClientRect(host_hwnd, ctypes.byref(cr)):
            get_dpi = getattr(user32, "GetDpiForWindow", None)
            host_dpi = int(get_dpi(host_hwnd)) if get_dpi is not None else 0
            dpr = (host_dpi / 96.0) if host_dpi > 0 else max(float(host.devicePixelRatioF()), 1.0)
            host_cw = max(1, cr.right - cr.left)
            host_ch = max(1, cr.bottom - cr.top)
            px = pt.x + round(rel_x * dpr)
            py = pt.y + round(rel_y * dpr)
            pw = host_cw if (rel_x == 0 and w == host.width()) else max(1, round(w * dpr))
            ph = host_ch if (rel_y == 0 and h == host.height()) else max(1, round(h * dpr))
            cur = wintypes.RECT()
            have_cur = bool(user32.GetWindowRect(ov_hwnd, ctypes.byref(cur)))
            moved = (not have_cur) or (cur.left, cur.top) != (px, py)
            resized = (not have_cur) or (cur.right - cur.left, cur.bottom - cur.top) != (pw, ph)
            if moved or resized:
                flags = 0x0004 | 0x0010 | 0x0200  # SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER
                if not moved:
                    flags |= 0x0002  # SWP_NOMOVE
                if not resized:
                    flags |= 0x0001  # SWP_NOSIZE
                user32.SetWindowPos(ov_hwnd, 0, px, py, pw, ph, flags)
                # Если оверлей пересёк границу мониторов с разным DPI, Qt мог поменять размер
                # на WM_DPICHANGED — фиксируем его повторно уже на новом DPI без цикла.
                after = wintypes.RECT()
                if user32.GetWindowRect(ov_hwnd, ctypes.byref(after)):
                    if (after.left, after.top, after.right - after.left, after.bottom - after.top) != (px, py, pw, ph):
                        user32.SetWindowPos(ov_hwnd, 0, px, py, pw, ph, 0x0004 | 0x0010 | 0x0200)
            return moved, resized
    tl = host.mapToGlobal(QPoint(0, 0))
    rect = QRect(tl.x() + int(rel_x), tl.y() + int(rel_y), w, h)
    moved = overlay.pos() != rect.topLeft()
    resized = overlay.size() != rect.size()
    if overlay.geometry() != rect:
        overlay.setGeometry(rect)
    return moved, resized


def flush_overlay_resize(overlay: QWidget) -> None:
    """Синхронно переложить и перерисовать плавающее окно, чтобы HUD не отставал при ресайзе."""
    lay = overlay.layout()
    if lay is not None:
        lay.activate()
    QApplication.sendPostedEvents(overlay, QEvent.LayoutRequest)
    overlay.repaint()


def clamp_window_to_screen(window: QWidget, area: QRect | None = None) -> None:
    """Удержать окно целиком внутри рабочей области экрана с минимальным сдвигом."""
    if area is None:
        scr = window.screen()
        if scr is None:
            return
        area = scr.availableGeometry()
    frame = window.frameGeometry()
    if area.contains(frame):
        return
    max_x = max(area.left(), area.right() + 1 - frame.width())
    max_y = max(area.top(), area.bottom() + 1 - frame.height())
    nx = max(area.left(), min(frame.x(), max_x))
    ny = max(area.top(), min(frame.y(), max_y))
    delta = QPoint(nx, ny) - frame.topLeft()
    if not delta.isNull():
        window.move(window.pos() + delta)


def fit_window_to_content(
    window: QWidget,
    content_w: float,
    content_h: float,
    *,
    chrome_h: int = 0,
    cap: float = 1.0,
    min_w: int | None = None,
    center: bool = False,
) -> QRect | None:
    """Подогнать размер окна под логический размер контента (в пределах cap доли экрана)."""
    scr = window.screen()
    if scr is None:
        return None
    screen = scr.availableGeometry()
    frame = window.frameGeometry()
    extra_w = max(0, frame.width() - window.width())
    extra_h = max(0, frame.height() - window.height())
    avail_w = max(1, screen.width() - extra_w)
    avail_h = max(1, screen.height() - extra_h)
    max_w = max(float(window.minimumWidth()), avail_w * cap)
    max_h = max(1.0, avail_h * cap - chrome_h)
    scale = min(1.0, max_w / max(content_w, 1.0), max_h / max(content_h, 1.0))
    lo_w = max(window.minimumWidth(), min_w or 0)
    new_w = max(lo_w, min(avail_w, int(round(content_w * scale))))
    new_h = max(window.minimumHeight(), min(avail_h, int(round(content_h * scale)) + chrome_h))
    window.resize(new_w, new_h)
    if center:
        frame = window.frameGeometry()
        nx = screen.left() + max(0, (screen.width() - frame.width()) // 2)
        ny = screen.top() + max(0, (screen.height() - frame.height()) // 2)
        delta = QPoint(nx, ny) - frame.topLeft()
        if not delta.isNull():
            window.move(window.pos() + delta)
    else:
        clamp_window_to_screen(window, screen)
    return screen


def calc_aspect_window_size(
    width: int,
    height: int,
    aspect: float,
    *,
    min_w: int,
    min_h: int,
    max_w: int,
    max_h: int,
    extra_w: int = 0,
    extra_h: int = 0,
    by_height: bool = False,
    extra_h_for_width: Callable[[int], int] | None = None,
) -> tuple[int, int]:
    """Подогнать размер окна под aspect области медиа с учётом рамок и панелей."""
    asp = aspect if aspect and aspect > 0.05 else 16.0 / 9.0
    max_w = max(min_w, max_w)
    max_h = max(min_h, max_h)

    def _eh(win_w: int) -> int:
        if extra_h_for_width is not None:
            return extra_h_for_width(max(win_w - extra_w, 1))
        return extra_h

    if by_height:
        h = max(min_h, min(max_h, round(height)))
        w = max(min_w, min(max_w, round(max(h - _eh(round(width)), 1) * asp) + extra_w))
        for _ in range(3 if extra_h_for_width is not None else 1):
            eh = _eh(w)
            w_next = max(min_w, min(max_w, round(max(h - eh, 1) * asp) + extra_w))
            if w_next == w:
                break
            w = w_next
        eh = _eh(w)
        if w != round(max(h - eh, 1) * asp) + extra_w:
            h = max(min_h, min(max_h, max(eh + 1, round(max(w - extra_w, 1) / asp) + eh)))
    else:
        w = max(min_w, min(max_w, round(width)))
        eh = _eh(w)
        h_raw = round(max(w - extra_w, 1) / asp) + eh
        h = max(min_h, min(max_h, max(eh + 1, h_raw)))
        if h != h_raw:
            for _ in range(3 if extra_h_for_width is not None else 1):
                w_next = max(min_w, min(max_w, round(max(h - _eh(w), 1) * asp) + extra_w))
                eh_next = _eh(w_next)
                h_next = max(min_h, min(max_h, max(eh_next + 1, round(max(w_next - extra_w, 1) / asp) + eh_next)))
                if (w_next, h_next) == (w, h):
                    break
                w, h = w_next, h_next
    return w, h


def snap_aspect_sizing_rect(
    rect: tuple[int, int, int, int],
    edge: int,
    aspect: float,
    *,
    min_w: int,
    min_h: int,
    max_w: int,
    max_h: int,
    extra_w: int = 0,
    extra_h: int = 0,
    extra_h_for_width: Callable[[int], int] | None = None,
) -> tuple[int, int, int, int]:
    """Удержать пропорции медиа при перетаскивании края или угла окна (WM_SIZING)."""
    left, top, right, bottom = rect
    by_height = edge in (3, 6)  # WMSZ_TOP / WMSZ_BOTTOM
    w, h = calc_aspect_window_size(
        right - left,
        bottom - top,
        aspect,
        min_w=min_w,
        min_h=min_h,
        max_w=max_w,
        max_h=max_h,
        extra_w=extra_w,
        extra_h=extra_h,
        by_height=by_height,
        extra_h_for_width=extra_h_for_width,
    )
    if edge in (1, 4, 7):
        left = right - w
    else:
        right = left + w
    if edge in (3, 4, 5):
        top = bottom - h
    else:
        bottom = top + h
    return left, top, right, bottom


def _window_nc_overhead(hwnd, window: QWidget, dpr: float) -> tuple[int, int]:
    """Толщина неклиентской рамки окна в физических пикселях (работает во всех режимах рамки)."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    wr = wintypes.RECT()
    cr = wintypes.RECT()
    if user32.GetWindowRect(hwnd, ctypes.byref(wr)) and user32.GetClientRect(hwnd, ctypes.byref(cr)):
        return (
            max(0, (wr.right - wr.left) - (cr.right - cr.left)),
            max(0, (wr.bottom - wr.top) - (cr.bottom - cr.top)),
        )
    fg = window.frameGeometry()
    return (
        max(0, round((fg.width() - window.width()) * dpr)),
        max(0, round((fg.height() - window.height()) * dpr)),
    )


def _monitor_work_size_px(hwnd, window: QWidget, dpr: float) -> tuple[int, int]:
    """Размер рабочей области монитора в физических пикселях."""
    import ctypes
    from ctypes import wintypes

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    user32 = ctypes.windll.user32
    mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    if mon:
        mi = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
        if user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return (
                max(1, mi.rcWork.right - mi.rcWork.left),
                max(1, mi.rcWork.bottom - mi.rcWork.top),
            )
    scr = window.screen()
    if scr is not None:
        avail = scr.availableGeometry()
        return max(1, round(avail.width() * dpr)), max(1, round(avail.height() * dpr))
    return 16777215, 16777215


def apply_media_aspect_sizing_msg(
    window: QWidget,
    message: int,
    aspect: float | None,
    *,
    chrome_h: int = 0,
    chrome_h_for_width: Callable[[int], int] | None = None,
) -> bool:
    """Поджать прямоугольник WM_SIZING под пропорции медиа. Возвращает True, если обработано."""
    if sys.platform != "win32" or not aspect or aspect <= 0.05:
        return False
    if window.isFullScreen() or window.isMaximized() or getattr(window, "video_mini_active", False):
        return False

    import ctypes
    from ctypes import wintypes

    msg = wintypes.MSG.from_address(int(message))
    if msg.message != _WM_SIZING or not msg.lParam:
        return False

    hwnd = wintypes.HWND(msg.hWnd)
    user32 = ctypes.windll.user32
    get_dpi = getattr(user32, "GetDpiForWindow", None)
    win_dpi = int(get_dpi(hwnd)) if get_dpi is not None else 0
    dpr = (win_dpi / 96.0) if win_dpi > 0 else max(float(window.devicePixelRatioF()), 1.0)

    nc_w, nc_h = _window_nc_overhead(hwnd, window, dpr)
    scr_w, scr_h = _monitor_work_size_px(hwnd, window, dpr)
    chrome_px = max(0, round(chrome_h * dpr))
    min_w = nc_w + round(window.minimumWidth() * dpr)
    min_h = nc_h + round(window.minimumHeight() * dpr)
    if chrome_h_for_width is None:
        min_h = max(min_h, nc_h + chrome_px + 1)
    max_w = max(min_w, min(round(window.maximumWidth() * dpr), scr_w))
    max_h = max(min_h, min(round(window.maximumHeight() * dpr), scr_h))

    extra_h_fn = None
    if chrome_h_for_width is not None:
        def extra_h_fn(client_w_px: int) -> int:
            return nc_h + max(0, round(chrome_h_for_width(max(1, round(client_w_px / dpr))) * dpr))

    rect = wintypes.RECT.from_address(int(msg.lParam))
    nl, nt, nr, nb = snap_aspect_sizing_rect(
        (rect.left, rect.top, rect.right, rect.bottom),
        int(msg.wParam),
        aspect,
        min_w=min_w,
        min_h=min_h,
        max_w=max_w,
        max_h=max_h,
        extra_w=nc_w,
        extra_h=nc_h + chrome_px,
        extra_h_for_width=extra_h_fn,
    )
    rect.left, rect.top, rect.right, rect.bottom = nl, nt, nr, nb
    return True


def fit_window_aspect_preserving_size(
    window: QWidget,
    aspect: float | None,
    *,
    chrome_h: int = 0,
    chrome_h_for_width: Callable[[int], int] | None = None,
) -> bool:
    """Подстроить высоту/ширину окна под пропорции медиа, сохраняя текущий размер в пределах экрана."""
    if not aspect or aspect <= 0.05:
        return False
    if window.isFullScreen() or window.isMaximized() or getattr(window, "video_mini_active", False):
        return False
    scr = window.screen()
    if scr is None:
        return False
    screen = scr.availableGeometry()
    frame = window.frameGeometry()
    extra_w = max(0, frame.width() - window.width())
    extra_h = max(0, frame.height() - window.height())
    avail_w = max(window.minimumWidth(), screen.width() - extra_w)
    avail_h = max(window.minimumHeight(), screen.height() - extra_h)
    cur_w = max(window.minimumWidth(), window.width())
    eh = chrome_h_for_width(cur_w) if chrome_h_for_width is not None else chrome_h
    new_w, new_h = calc_aspect_window_size(
        cur_w,
        round(max(cur_w, 1) / aspect) + eh,
        aspect,
        min_w=window.minimumWidth(),
        min_h=window.minimumHeight(),
        max_w=min(window.maximumWidth(), avail_w),
        max_h=min(window.maximumHeight(), avail_h),
        extra_w=0,
        extra_h=chrome_h,
        by_height=False,
        extra_h_for_width=chrome_h_for_width,
    )
    if (new_w, new_h) == (window.width(), window.height()):
        return False
    had_flag = hasattr(window, "_programmatic_move")
    prev_flag = getattr(window, "_programmatic_move", False)
    if had_flag:
        window._programmatic_move = True
    try:
        window.resize(new_w, new_h)
        clamp_window_to_screen(window, screen)
    finally:
        if had_flag:
            window._programmatic_move = prev_flag
    return True


# ==========================================================================
# Общий каркас окна (иконка, заголовок, translucent, backdrop, on_top)
# ==========================================================================
_APP_ICON_CACHE: tuple[Path, QIcon] | None = None


def load_app_icon() -> QIcon:
    """Загрузить иконку приложения (app.ico) из ASSETS_DIR с кешированием."""
    global _APP_ICON_CACHE
    from .paths import ASSETS_DIR

    path = ASSETS_DIR / "app.ico"
    if _APP_ICON_CACHE is not None and _APP_ICON_CACHE[0] == path:
        return _APP_ICON_CACHE[1]
    icon = QIcon(str(path)) if path.exists() else QIcon()
    _APP_ICON_CACHE = (path, icon)
    return icon


def setup_window_chrome(
    window: QWidget,
    *,
    title: str = APP_NAME,
    translucent: bool = False,
    accept_drops: bool = True,
    min_size: tuple[int, int] | None = None,
    init_attrs: bool = True,
) -> None:
    """Базовая настройка окна: заголовок, иконка, прозрачный фон и минимальный размер."""
    window.setWindowTitle(title)
    icon = QApplication.windowIcon()
    if icon.isNull():
        icon = load_app_icon()
    if not icon.isNull():
        window.setWindowIcon(icon)
    if translucent:
        window.setAttribute(Qt.WA_TranslucentBackground)
    if accept_drops:
        window.setAcceptDrops(True)
    if min_size is not None:
        window.setMinimumSize(*min_size)
    if init_attrs:
        if not hasattr(window, "backdrop"):
            window.backdrop = False
        if not hasattr(window, "on_top"):
            window.on_top = False


def window_frame_options(translucent: bool, frame_mode: str) -> tuple[bool, bool]:
    """Единый выбор рамки 1 px и подсветки шапки 0 px до создания HWND."""
    native = frame_mode == "native_1px"
    return bool(translucent and native), not native


def resolve_glass_frame(translucent: bool, frame_mode: str) -> bool:
    return window_frame_options(translucent, frame_mode)[0]


def attach_window_chrome(
    window: QWidget,
    *,
    frame_mode: str,
    title: str = APP_NAME,
    translucent: bool = False,
    accept_drops: bool = True,
    min_size: tuple[int, int] | None = None,
    init_attrs: bool = True,
    mode: str = "compact",
    border_px: int = 1,
    apply_margins: bool = True,
    **titlebar_kwargs,
) -> "WindowTitleController":
    """Единая точка настройки безрамочного окна Silven:
    базовый chrome + согласованный режим 0px/1px + _q_windowsCustomMargins + WindowTitleController."""
    system = frame_mode == "system"
    translucent = translucent and not system
    glass_frame, highlight = window_frame_options(translucent, frame_mode)
    setup_window_chrome(
        window,
        title=title,
        translucent=translucent,
        accept_drops=accept_drops,
        min_size=min_size,
        init_attrs=init_attrs,
    )
    if glass_frame and apply_margins:
        apply_custom_frame_margins(window, border_px=border_px)
    return WindowTitleController(
        window,
        mode=mode,
        glass_frame=glass_frame,
        system_frame=system,
        highlight_active=highlight,
        **titlebar_kwargs,
    )


def apply_backdrop(
    window: QWidget,
    *,
    enabled: bool = True,
    enable_fn: Callable[[QWidget], bool] | None = None,
    on_applied: Callable[[], None] | None = None,
) -> bool:
    """Однократно включить DWM/blur backdrop на окне и сохранить результат в window.backdrop."""
    current = bool(getattr(window, "backdrop", False))
    if not enabled or current or getattr(window, "_system_frame", False):
        return current
    if enable_fn is None:
        from .winintegration import enable_backdrop as enable_fn
    ok = bool(enable_fn(window))
    window.backdrop = ok
    if on_applied is not None:
        on_applied()
    return ok


def apply_on_top(
    window: QWidget,
    on: bool,
    *,
    set_fn: Callable[[QWidget, bool], None] | None = None,
    sync_titlebar: bool = False,
) -> None:
    """Применить режим «поверх всех окон» и при необходимости обновить шапку."""
    if set_fn is None:
        from .winintegration import set_on_top as set_fn
    set_fn(window, bool(on))
    if sync_titlebar:
        tb = getattr(window, "_titlebar", None)
        if tb is not None:
            tb.sync_title()


def sync_titlebar_on_show(window: QWidget, *, mini_mode: bool = False) -> None:
    """Синхронизировать контроллер шапки и рамку DWM при показе окна."""
    tb = getattr(window, "_titlebar", None)
    if tb is not None and not mini_mode:
        tb.sync_layout()
        if tb.frameless_active:
            if getattr(tb, "_glass_frame", False):
                clear_native_caption_style(window, thickframe=True)
            refresh_window_frame(window, True)


# ==========================================================================
# Виджет содержимого шапки (используется и в compact, и внутри TitleOverlay)
# ==========================================================================
class _PipMiniButton(QToolButton):
    """Кнопка возврата из PiP: в капсуле системной рамки рисует ту же векторную иконку, что и аудио мини-плеер."""

    def paintEvent(self, event):
        if not self.property("expandIcon"):
            super().paintEvent(event)
            return
        from .widgets.common import paint_expand_player_icon

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.isDown() or self.underMouse():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 42 if self.isDown() else 22))
            painter.drawRoundedRect(QRectF(self.rect()), 5, 5)
        paint_expand_player_icon(painter, QRectF(self.rect()), QColor(theme.TEXT), QColor(theme.ACCENT_HI))
        painter.end()


class _PipCloseButton(QToolButton):
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.isDown() or self.underMouse():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#a3241d" if self.isDown() else "#c42b1c"))
            painter.drawRoundedRect(QRectF(self.rect()), 5, 5)
        painter.setPen(QPen(QColor("#ffffff" if self.underMouse() else theme.TEXT),
                            1.4, Qt.SolidLine, Qt.RoundCap))
        painter.translate(self.width() / 2, self.height() / 2)
        painter.drawLine(QPointF(-5, -5), QPointF(5, 5))
        painter.drawLine(QPointF(-5, 5), QPointF(5, -5))
        painter.end()


class TitleBarContent(QFrame):
    """Компактная строка заголовка: иконка, название, кнопка Pin и системные ─ □ ✕."""

    def __init__(
        self,
        target: QWidget,
        *,
        floating: bool = False,
        tooltips: bool = True,
        highlight_active: bool = False,
        marquee_enabled: Callable[[], bool] | None = None,
        on_drag: Callable[[], None] | None = None,
        on_toggle_max: Callable[[], None] | None = None,
        on_pin: Callable[[], None] | None = None,
        on_queue: Callable[[], None] | None = None,
        on_mini: Callable[[], None] | None = None,
        on_settings: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._target = target
        self._floating = floating
        self._actions_only = False
        self._inline_actions = False
        self._tooltips = tooltips
        self._highlight_active = highlight_active
        self._highlighted = False
        self._marquee_enabled_cb = marquee_enabled
        self._on_drag = on_drag
        self._on_toggle_max = on_toggle_max
        self._on_pin = on_pin
        self._on_queue = on_queue
        self._on_mini = on_mini
        self._on_settings = on_settings
        self._icon_key: int | None = None
        self._floating_tier: tuple[bool, bool, bool, bool] | None = None
        self.setObjectName("TitleBarContent")
        self.setFixedHeight(TITLEBAR_HEIGHT)
        self.setMouseTracking(True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 0, 1)
        lay.setSpacing(6)
        self._lay = lay

        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(16, 16)
        self.icon_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(self.icon_lbl)

        from .marquee import MarqueeLabel

        self.title_lbl = MarqueeLabel(
            APP_NAME,
            font_px=12,
            weight=QFont.Normal,
            color=theme.SECONDARY,
            parent=self,
        )
        self.title_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.title_lbl.setMinimumWidth(0 if floating else 40)
        lay.addWidget(self.title_lbl, 1)
        if floating:
            self.setMinimumWidth(1)

        self.pin_btn = self._make_btn("pin", "Always on top (T)", 9.5, checkable=True)
        self.pin_btn.setVisible(on_pin is not None)
        if on_pin is not None:
            self.pin_btn.clicked.connect(on_pin)

        self.queue_btn = self._make_btn("queue", "Video queue", 9.5)
        self.queue_btn.setAccessibleName("Video queue")
        self.queue_btn.setVisible(on_queue is not None)
        if on_queue is not None:
            self.queue_btn.clicked.connect(on_queue)

        self.settings_btn = self._make_btn("settings", "Settings (Ctrl+,)", 9.5)
        self.settings_btn.setAccessibleName("Settings")
        self.settings_btn.setVisible(on_settings is not None)
        if on_settings is not None:
            self.settings_btn.clicked.connect(on_settings)

        self.mini_btn = self._make_btn("mini", "Mini player", 9.5, checkable=True)
        self.mini_btn.setAccessibleName("Mini player")
        self.mini_btn.setVisible(on_mini is not None)
        if on_mini is not None:
            self.mini_btn.clicked.connect(on_mini)

        self.min_btn = self._make_btn("win_min", "Minimize", 9.5)
        self.min_btn.clicked.connect(target.showMinimized)

        self.max_btn = self._make_btn("win_max", "Maximize", 9.5)
        self.max_btn.clicked.connect(self._handle_toggle_max)

        self.close_btn = self._make_btn("win_close", "Close", 9.5, danger=True)
        self.close_btn.clicked.connect(target.close)

        btn_lay = QHBoxLayout()
        btn_lay.setContentsMargins(0, 0, 0, 0)
        btn_lay.setSpacing(0)
        for b in (self.queue_btn, self.settings_btn, self.mini_btn, self.pin_btn, self.min_btn, self.max_btn, self.close_btn):
            btn_lay.addWidget(b)
        lay.addLayout(btn_lay)

        self.sync_from_target()
        self.restyle()

    def _make_btn(self, icon_name: str, tip: str, size: float, *, checkable: bool = False, danger: bool = False) -> QToolButton:
        if danger and self._floating:
            b: QToolButton = _PipCloseButton()
        elif icon_name == "mini" and self._floating:
            b = _PipMiniButton()
        else:
            b = QToolButton()
        b.setObjectName("TitleBarBtn")
        b.setProperty("tbDanger", danger)
        b.setProperty("tbAccent", checkable)
        f = theme.icon_font(size)
        if f is not None:
            b.setFont(f)
        b.setText(theme.icon(icon_name))
        if self._tooltips and tip:
            b.setToolTip(tip)
        b.setCheckable(checkable)
        b.setFixedSize(38, TITLEBAR_HEIGHT - 1)
        b.setFocusPolicy(Qt.NoFocus)
        b.setCursor(Qt.ArrowCursor)
        return b

    def use_actions(self, *, inline=False):
        """Reuse only app actions inside the client area of a native Windows frame."""
        self._actions_only = True
        self._inline_actions = inline
        for widget in (self.icon_lbl, self.title_lbl, self.min_btn, self.max_btn, self.close_btn):
            widget.hide()
        if self._floating:
            self.queue_btn.hide()
            self.settings_btn.hide()
            self.mini_btn.setProperty("expandIcon", True)
            self.mini_btn.setText("")
            self.mini_btn.setCheckable(False)
            self.mini_btn.setToolTip("Return to player")
            self.mini_btn.setAccessibleName("Return to player")
        self.pin_btn.setAccessibleName("Always on top")
        self._lay.setSpacing(2)
        pad = 0 if inline else 4
        self._lay.setContentsMargins(pad, 0, pad, 0)
        count = 0
        for button in (self.queue_btn, self.settings_btn, self.mini_btn, self.pin_btn):
            if not button.isHidden():
                count += 1
                button.setFixedSize(28, 26)
                button.setCursor(Qt.PointingHandCursor)
                if not button.toolTip():
                    button.setToolTip(button.accessibleName())
        self.setFixedSize(2 * pad + max(0, count * 30 - 2), 28 if inline else TITLEBAR_HEIGHT)
        self.setAttribute(Qt.WA_NoMousePropagation)
        self.setCursor(Qt.ArrowCursor)
        self.restyle()

    def place_actions(self, parent_width: int | None = None):
        parent = self.parentWidget()
        if self._actions_only and not self._inline_actions and not self._floating and parent:
            pw = parent.width() if parent_width is None else parent_width
            self.move(max(0, pw - self.width() - 12), 12)
            self.raise_()

    def _marquee_enabled(self) -> bool:
        if self._marquee_enabled_cb is not None:
            return bool(self._marquee_enabled_cb())
        from .settings import Settings

        return bool(Settings().animations)

    def restyle(self) -> None:
        color = "#ffffff" if self._highlighted else theme.SECONDARY
        self.title_lbl.set_color(color)
        self.title_lbl.set_marquee_enabled(self._marquee_enabled())
        highlighted = bool(self._highlighted)
        floating = bool(self._floating)
        actions_only = bool(self._actions_only)
        self.setProperty("highlighted", highlighted)
        self.setProperty("floating", floating)
        self.setProperty("actionsOnly", actions_only)
        for b in (
            self.queue_btn,
            self.settings_btn,
            self.pin_btn,
            self.mini_btn,
            self.min_btn,
            self.max_btn,
            self.close_btn,
        ):
            b.setProperty("tbHighlighted", highlighted)
            b.setProperty("tbFloating", floating)
            b.setProperty("tbActionsOnly", actions_only)
            st = b.style()
            st.unpolish(b)
            st.polish(b)
        self.update()

    def _handle_toggle_max(self) -> None:
        if self._on_toggle_max is not None:
            self._on_toggle_max()
            return
        if self._target.isMaximized():
            self._target.showNormal()
        else:
            self._target.showMaximized()

    def sync_from_target(self) -> None:
        self.sync_highlight()
        ic = self._target.windowIcon()
        if ic.isNull():
            ic = load_app_icon()
        if not ic.isNull() and ic.cacheKey() != self._icon_key:
            self._icon_key = ic.cacheKey()
            self.icon_lbl.setPixmap(ic.pixmap(16, 16))
        title = self._target.windowTitle() or APP_NAME
        self.title_lbl.set_marquee_enabled(self._marquee_enabled())
        self.title_lbl.setText(title)
        is_max = self._target.isMaximized()
        self.max_btn.setText(theme.icon("win_restore" if is_max else "win_max"))
        if self._tooltips:
            self.max_btn.setToolTip("Restore" if is_max else "Maximize")
        if self._actions_only or self.pin_btn.isVisible():
            self.pin_btn.setChecked(bool(getattr(self._target, "on_top", False)))
        if self._actions_only or self.mini_btn.isVisible():
            is_mini = bool(getattr(self._target, "video_mini_active", False) or getattr(self._target, "_mini_mode", False))
            self.mini_btn.setChecked(is_mini and not self._floating)
            if hasattr(self._target, "idle"):
                self.mini_btn.setEnabled(not bool(getattr(self._target, "idle", False)))

    def sync_highlight(self) -> None:
        if self._highlight_active:
            highlighted = self._target.isActiveWindow() or bool(getattr(self._target, "on_top", False))
            if self._highlighted != highlighted:
                self._highlighted = highlighted
                self.restyle()

    def interactive_buttons(self) -> list[QWidget]:
        return [
            b for b in (self.queue_btn, self.settings_btn, self.mini_btn, self.pin_btn,
                        self.min_btn, self.max_btn, self.close_btn)
            if b.isVisible()
        ]

    def _adapt_floating_layout(self, width: int) -> None:
        """Поджимает кнопки и отступы плавающей шапки под узкий мини-плеер."""
        if self._actions_only or not self._floating:
            return
        w = max(int(width), 1)
        compact = w < 360
        tight = w < 300
        pip = bool(getattr(self._target, "video_mini_active", False))
        show_extra = w >= 275 and not pip
        tier = (compact, tight, show_extra, pip)
        if tier == self._floating_tier:
            return
        self._floating_tier = tier
        btn_w = 28 if tight else (32 if compact else 38)
        self._lay.setContentsMargins(6 if tight else (8 if compact else 10), 0, 0, 1)
        if pip:
            self._lay.setContentsMargins(9, 0, 4, 0)
        self._lay.setSpacing(2 if tight else (4 if compact else 6))
        self.mini_btn.setVisible(self._on_mini is not None)
        self.mini_btn.setProperty("expandIcon", pip)
        self.mini_btn.setText("" if pip else theme.icon("mini"))
        self.mini_btn.setCheckable(not pip)
        self.mini_btn.update()
        label = "Return to player" if pip else "Mini player"
        self.mini_btn.setAccessibleName(label)
        if self._tooltips:
            self.mini_btn.setToolTip(label)
        self.min_btn.setVisible(not pip)
        self.queue_btn.setVisible(self._on_queue is not None and show_extra)
        self.settings_btn.setVisible(self._on_settings is not None and show_extra)
        for b in (self.queue_btn, self.settings_btn, self.mini_btn, self.pin_btn,
                  self.min_btn, self.max_btn, self.close_btn):
            side = TITLEBAR_HEIGHT - (6 if pip else 1)
            b.setFixedSize(side if pip else btn_w, side)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._adapt_floating_layout(self.width())
        self.sync_from_target()

    def changeEvent(self, e):
        if e.type() in (QEvent.ApplicationPaletteChange, QEvent.PaletteChange):
            self.restyle()
        super().changeEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        bg = QColor(theme.PANEL)
        alpha = theme.PANEL_ALPHA if self._floating else (max(theme.PANEL_ALPHA, 0.92) if getattr(self._target, "backdrop", False) else 1.0)
        bg.setAlphaF(min(max(alpha, 0.72), 1.0))
        if self._inline_actions:
            p.end()
            return
        if self._actions_only or (self._floating and getattr(self._target, "video_mini_active", False)):
            p.setRenderHint(QPainter.Antialiasing)
            p.setBrush(QColor(18, 19, 24, 219))
            p.setPen(QColor(255, 255, 255, 41))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 8, 8)
            p.end()
            return
        p.fillRect(self.rect(), bg)
        # Еле заметный нижний разделитель отделяет шапку от видео/интерфейса
        p.fillRect(0, self.height() - 1, self.width(), 1, QColor(255, 255, 255, 18))
        p.end()

    def mousePressEvent(self, e):
        if not self._actions_only and e.button() == Qt.LeftButton and self._on_drag is not None:
            self._on_drag()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e):
        if not self._actions_only and e.button() == Qt.LeftButton:
            self._handle_toggle_max()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)


class TitleOverlay(QWidget):
    """Всплывающая поверх окна (и поверх HWND mpv) шапка для режима autohide."""

    def __init__(self, target: QWidget, *, tooltips: bool = True, on_pin: Callable[[], None] | None = None,
                 on_queue: Callable[[], None] | None = None, on_mini: Callable[[], None] | None = None,
                 on_settings: Callable[[], None] | None = None, highlight_active: bool = False,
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


# ==========================================================================
# Контроллер шапки: объединяет nativeEvent, compact и autohide для любого окна
# ==========================================================================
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

        self.compact_bar = TitleBarContent(
            window,
            floating=False,
            tooltips=tooltips,
            highlight_active=highlight_active,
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

    def overlay_shown(self) -> bool:
        return self._overlay is not None and self._overlay.isVisible()

    def set_mode(self, mode: str) -> None:
        if mode not in VALID_MODES:
            mode = MODE_COMPACT
        changed = mode != self.mode
        self.mode = mode
        self.sync_layout()
        if changed and not self._system_frame:
            refresh_window_frame(self.win, self.frameless_active)

    def restyle(self) -> None:
        self.compact_bar.restyle()
        if self._overlay is not None:
            self._overlay.bar.restyle()

    def sync_title(self) -> None:
        self.compact_bar.sync_from_target()
        if self._overlay is not None:
            self._overlay.bar.sync_from_target()

    def compact_actions_wanted(self) -> bool:
        return self.mode == MODE_COMPACT and not self.win.isFullScreen() and not self._suppressed

    def sync_layout(self) -> None:
        """Обновить видимость постоянной шапки или всплывающей шапки PiP."""
        in_fs = self.win.isFullScreen()
        want_compact = self.compact_actions_wanted()
        self.compact_bar.place_actions()
        self.compact_bar.setVisible(want_compact and (not self._system_frame or self._has_actions))
        self.sync_title()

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
            elif t == QEvent.Resize:
                self.compact_bar.place_actions()
                sync_maximized_margins(self.win)
                if self.overlay_shown():
                    self._position_overlay()
            elif t == QEvent.Move and self.overlay_shown():
                self._position_overlay()
            elif t in (QEvent.Hide, QEvent.Close):
                self._poll_timer.stop()
                self._hide_timer.stop()
                self._hide_overlay_now()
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
                                         marquee_enabled=self._marquee_enabled)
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
