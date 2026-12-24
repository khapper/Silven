"""Ограничение пропорций фото и видео при ручном и программном изменении размера окна."""
from __future__ import annotations

import sys
from typing import Callable

from PySide6.QtWidgets import QWidget

from .constants import _WM_SIZING
from .geometry import calc_aspect_window_size, snap_aspect_sizing_rect
from .positioning import clamp_window_to_screen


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


def _window_invisible_frame_px(hwnd, wr) -> tuple[int, int]:
    """Толщина невидимых resize-полей системной рамки Windows 10/11 (GetWindowRect vs DWM extended bounds)."""
    import ctypes
    from ctypes import wintypes

    try:
        ef = wintypes.RECT()
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd, 9, ctypes.byref(ef), ctypes.sizeof(ef),  # DWMWA_EXTENDED_FRAME_BOUNDS
        )
        if res == 0:
            return (
                max(0, (wr.right - wr.left) - (ef.right - ef.left)),
                max(0, (wr.bottom - wr.top) - (ef.bottom - ef.top)),
            )
    except Exception:
        pass
    return 0, 0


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

    hwnd_int = int(msg.hWnd)
    hwnd = wintypes.HWND(hwnd_int)
    user32 = ctypes.windll.user32
    get_dpi = getattr(user32, "GetDpiForWindow", None)
    win_dpi = int(get_dpi(hwnd)) if get_dpi is not None else 0
    dpr = (win_dpi / 96.0) if win_dpi > 0 else max(float(window.devicePixelRatioF()), 1.0)

    sizemove = bool(getattr(window, "_sizemove_active", False))
    cache = getattr(window, "_aspect_sizing_cache", None) if sizemove else None
    cache_key = (hwnd_int, win_dpi)
    if cache is not None and cache[0] == cache_key:
        nc_w, nc_h, invis_w, invis_h, scr_w, scr_h, start_size = cache[1]
    else:
        wr = wintypes.RECT()
        has_wr = bool(user32.GetWindowRect(hwnd, ctypes.byref(wr)))
        start_size = (wr.right - wr.left, wr.bottom - wr.top) if has_wr else None
        nc_w, nc_h = _window_nc_overhead(hwnd, window, dpr)
        invis_w, invis_h = _window_invisible_frame_px(hwnd, wr) if has_wr else (0, 0)
        scr_w, scr_h = _monitor_work_size_px(hwnd, window, dpr)
        if sizemove:
            setattr(window, "_aspect_sizing_cache", (cache_key, (nc_w, nc_h, invis_w, invis_h, scr_w, scr_h, start_size)))

    chrome_px = max(0, round(chrome_h * dpr))
    min_w = nc_w + round(window.minimumWidth() * dpr)
    min_h = nc_h + round(window.minimumHeight() * dpr)
    if chrome_h_for_width is None:
        min_h = max(min_h, nc_h + chrome_px + 1)
    max_w = max(min_w, min(round(window.maximumWidth() * dpr) + nc_w, scr_w + invis_w))
    max_h = max(min_h, min(round(window.maximumHeight() * dpr) + nc_h, scr_h + invis_h))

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
        cur_size=start_size,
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
