"""Размещение окна и плавающих панелей с учётом масштаба монитора."""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget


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
