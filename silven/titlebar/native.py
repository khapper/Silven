"""Рамка Win32, отступы Qt и переходы DWM. До привязки mpv допустимо пересоздание HWND."""
from __future__ import annotations

import sys

from PySide6.QtCore import QMargins, QRect, Qt
from PySide6.QtWidgets import QApplication, QWidget

from .constants import (
    _WM_NCACTIVATE,
    _WM_NCCALCSIZE,
    _WM_NCPAINT,
    _WM_NCUAHDRAWCAPTION,
    _WM_NCUAHDRAWFRAME,
)
from .geometry import calc_maximized_client_rect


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
