"""Оформление окон Windows (DWM): тёмный заголовок, скругление, акрил/размытие, поверх всех окон."""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject, Qt

IS_WIN = sys.platform == "win32"


def style_native_window(widget) -> None:
    """Тёмный заголовок (Windows 10 20H1+/11) и скруглённые углы всплывающих окон (Windows 11)."""
    if not IS_WIN:
        return
    import ctypes

    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), ctypes.sizeof(on))  # DWMWA_USE_IMMERSIVE_DARK_MODE
        if widget.inherits("RoundMenu"):
            pass  # прозрачное окно со своим скруглением — Windows его не трогает
        elif (widget.inherits("QMenu") or widget.inherits("QComboBoxPrivateContainer")
                or widget.inherits("QTipLabel")):
            # Углы и рамку рисует Windows 11; в стилях у этих окон их нет (theme.POPUP_FRAME).
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
            border = ctypes.c_uint(0x003A3838)  # COLORREF 0x00BBGGRR = #38383a, как разделители
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border), ctypes.sizeof(border))
        elif widget.objectName() in ("Bottom", "SpeedPopup"):  # плавающие панели
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
            border = ctypes.c_uint(0x003C3A3A)  # COLORREF 0x00BBGGRR — тонкая серая рамка
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border), ctypes.sizeof(border))
    except Exception:
        pass


def enable_backdrop(widget) -> bool:
    """Полупрозрачный размытый фон окна (как в Windows Terminal): сквозь окно виден
    размытый рабочий стол. Окну нужен Qt.WA_TranslucentBackground, а рисовать фон
    нужно полупрозрачным. Windows 11 22H2+ — «акрил», Windows 10/11 21H2 — размытие.
    Возвращает True, если получилось."""
    if not IS_WIN:
        return False
    import ctypes
    from ctypes import wintypes

    hwnd = int(widget.winId())
    dwm = ctypes.windll.dwmapi
    try:
        class MARGINS(ctypes.Structure):
            _fields_ = [("l", ctypes.c_int), ("r", ctypes.c_int), ("t", ctypes.c_int), ("b", ctypes.c_int)]

        # «Стекло» на всё окно: прозрачные пиксели клиентской области пропускают фон
        dwm.DwmExtendFrameIntoClientArea(wintypes.HWND(hwnd), ctypes.byref(MARGINS(-1, -1, -1, -1)))
        # Тёмная тема DWM (20), но без заливки области системного заголовка (35 = DWMWA_COLOR_NONE),
        # иначе на Windows 11 верхние ~32 px безрамочных окон (особенно мини-аудиоплеера)
        # заливаются отдельной тёмной полосой поверх акрила.
        for attr, value in ((20, 1), (35, 0xFFFFFFFE), (36, 0x00F0F0F0)):
            v = ctypes.c_uint(value)
            dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), attr, ctypes.byref(v), ctypes.sizeof(v))
        build = sys.getwindowsversion().build
        if build >= 22621:
            backdrop = ctypes.c_int(3)  # DWMSBT_TRANSIENTWINDOW — акрил
            ok = dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 38, ctypes.byref(backdrop),
                                           ctypes.sizeof(backdrop)) == 0
            if ok:
                return True
        # Windows 10 и ранние 11: размытие через SetWindowCompositionAttribute
        class ACCENT(ctypes.Structure):
            _fields_ = [("state", ctypes.c_int), ("flags", ctypes.c_int),
                        ("color", ctypes.c_uint), ("anim", ctypes.c_int)]

        class WCAD(ctypes.Structure):
            _fields_ = [("attr", ctypes.c_int), ("data", ctypes.c_void_p), ("size", ctypes.c_size_t)]

        accent = ACCENT(3, 0, 0, 0)  # ACCENT_ENABLE_BLURBEHIND
        data = WCAD(19, ctypes.cast(ctypes.byref(accent), ctypes.c_void_p), ctypes.sizeof(accent))
        user32 = ctypes.windll.user32
        user32.SetWindowCompositionAttribute.argtypes = [wintypes.HWND, ctypes.POINTER(WCAD)]
        return bool(user32.SetWindowCompositionAttribute(wintypes.HWND(hwnd), ctypes.byref(data)))
    except Exception:
        import logging

        logging.getLogger("silven.windows").warning("translucent window failed", exc_info=True)
        return False


class WindowStyler(QObject):
    """Фильтр событий приложения: оформляет каждое новое окно при показе."""

    def eventFilter(self, obj, event):
        # Окна с WA_DontShowOnScreen на экране не появляются: так Qt помечает, например,
        # QFileDialog, за которым стоит системное окно «Открыть». winId() у такого окна
        # создал бы ему лишнее настоящее окно Windows — не трогаем.
        if (event.type() == QEvent.Show and obj.isWidgetType() and obj.isWindow()
                and not obj.testAttribute(Qt.WA_DontShowOnScreen)):
            pkg = sys.modules.get(__package__)
            fn = getattr(pkg, "style_native_window", style_native_window) if pkg is not None else style_native_window
            fn(obj)
        return False


def set_on_top(window, on: bool) -> None:
    """«Поверх всех окон» для любого окна (главного или окна фото)."""
    if IS_WIN:
        # SetWindowPos не пересоздаёт окно (setWindowFlag пересоздал бы его
        # и сломал встроенное окно mpv).
        import ctypes
        from ctypes import wintypes

        set_pos = ctypes.windll.user32.SetWindowPos
        # Без явных типов «особые» значения -1/-2 (поверх всех / обычное) уходили
        # в Windows 32-битными и не распознавались — поэтому режим не работал.
        set_pos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int, wintypes.UINT]
        set_pos.restype = wintypes.BOOL
        HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
        SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x2, 0x1, 0x10
        set_pos(int(window.winId()), HWND_TOPMOST if on else HWND_NOTOPMOST,
                0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    else:
        window.windowHandle().setFlag(Qt.WindowStaysOnTopHint, on)
