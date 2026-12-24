"""Расчёты границ окна, зон захвата и пропорций медиа без Qt и вызовов Win32."""
from __future__ import annotations

from typing import Callable

from .constants import (
    _HTBOTTOM,
    _HTBOTTOMLEFT,
    _HTBOTTOMRIGHT,
    _HTCAPTION,
    _HTLEFT,
    _HTRIGHT,
    _HTTOP,
    _HTTOPLEFT,
    _HTTOPRIGHT,
)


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
    cur_size: tuple[int, int] | None = None,
) -> tuple[int, int, int, int]:
    """Удержать пропорции медиа при перетаскивании края или угла окна (WM_SIZING)."""
    left, top, right, bottom = rect
    req_w = right - left
    req_h = bottom - top
    if edge in (3, 6):  # WMSZ_TOP / WMSZ_BOTTOM
        by_height = True
    elif edge in (4, 5, 7, 8) and cur_size is not None:  # углы: ведущая ось по большему смещению
        asp = aspect if aspect and aspect > 0.05 else 16.0 / 9.0
        by_height = abs(req_h - cur_size[1]) * asp > abs(req_w - cur_size[0])
    else:
        by_height = False
    w, h = calc_aspect_window_size(
        req_w,
        req_h,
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
