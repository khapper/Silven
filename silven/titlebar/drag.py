"""Системное перемещение окна и восстановление состояния кнопок мыши в Qt."""
from __future__ import annotations

import sys
from typing import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtWidgets import QAbstractButton, QApplication, QWidget

from .constants import _HTCAPTION, _WM_LBUTTONUP, _WM_NCLBUTTONDOWN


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
