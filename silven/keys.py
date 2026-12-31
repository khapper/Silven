"""Превращает нажатие клавиши Qt в строку вида "Ctrl+o", "Shift+LEFT", "[".

На Windows используется виртуальный код клавиши, поэтому горячие клавиши
работают одинаково в русской и английской раскладке.
Имена спецклавиш совпадают с именами mpv (SPACE, LEFT, ENTER, ...),
чтобы один словарь обслуживал и клавиатуру, и мышь из mpv.
"""
from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent, QWheelEvent

_VK = {
    0x08: "BS", 0x09: "TAB", 0x0D: "ENTER", 0x1B: "ESC", 0x20: "SPACE",
    0x21: "PGUP", 0x22: "PGDWN", 0x23: "END", 0x24: "HOME",
    0x25: "LEFT", 0x26: "UP", 0x27: "RIGHT", 0x28: "DOWN", 0x2E: "DEL",
    0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/",
    0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xE2: "\\", 0x6B: "=", 0x6D: "-",
    **{0x70 + i: f"F{i + 1}" for i in range(12)},
}


def _v(x) -> int:
    return x.value if hasattr(x, "value") else int(x)


_QT = {
    _v(Qt.Key_Backspace): "BS", _v(Qt.Key_Tab): "TAB", _v(Qt.Key_Return): "ENTER", _v(Qt.Key_Enter): "ENTER",
    _v(Qt.Key_Escape): "ESC", _v(Qt.Key_Space): "SPACE",
    _v(Qt.Key_PageUp): "PGUP", _v(Qt.Key_PageDown): "PGDWN",
    _v(Qt.Key_End): "END", _v(Qt.Key_Home): "HOME",
    _v(Qt.Key_Left): "LEFT", _v(Qt.Key_Up): "UP", _v(Qt.Key_Right): "RIGHT",
    _v(Qt.Key_Down): "DOWN", _v(Qt.Key_Delete): "DEL",
    _v(Qt.Key_Equal): "=", _v(Qt.Key_Plus): "=", _v(Qt.Key_Comma): ",",
    _v(Qt.Key_Minus): "-", _v(Qt.Key_Period): ".", _v(Qt.Key_Slash): "/",
    _v(Qt.Key_BracketLeft): "[", _v(Qt.Key_Backslash): "\\", _v(Qt.Key_BracketRight): "]",
    **{_v(Qt.Key_F1) + i: f"F{i + 1}" for i in range(12)},
}

_MOD_KEY = {
    _v(Qt.Key_Alt): "ALT",
    _v(Qt.Key_Control): "CTRL",
    _v(Qt.Key_Shift): "SHIFT",
}


def modifier_name(event: QKeyEvent) -> str | None:
    """Имя одиночной клавиши-модификатора (ALT / CTRL / SHIFT), если нажата она."""
    return _MOD_KEY.get(_v(event.key()))


def key_name(event: QKeyEvent) -> str | None:
    base = None
    if sys.platform == "win32":
        vk = event.nativeVirtualKey()
        if 0x41 <= vk <= 0x5A:
            base = chr(vk).lower()
        elif 0x30 <= vk <= 0x39:
            base = chr(vk)
        elif 0x60 <= vk <= 0x69:  # цифры на NumPad
            base = chr(vk - 0x30)
        else:
            base = _VK.get(vk)
    if base is None:
        k = _v(event.key())
        if _v(Qt.Key_A) <= k <= _v(Qt.Key_Z):
            base = chr(k).lower()
        elif _v(Qt.Key_0) <= k <= _v(Qt.Key_9):
            base = chr(k)
        else:
            base = _QT.get(k)
    if base is None:
        return None

    mods = event.modifiers()
    prefix = ""
    if mods & Qt.ControlModifier:
        prefix += "Ctrl+"
    if mods & Qt.AltModifier:
        prefix += "Alt+"
    if mods & Qt.ShiftModifier:
        prefix += "Shift+"
    return prefix + base


def wheel_name(event: QWheelEvent) -> str | None:
    """Преобразовать вертикальную прокрутку колеса мыши в строку бинда (WHEEL_UP / WHEEL_DOWN)."""
    dy = event.angleDelta().y()
    if not dy:
        return None
    mods = event.modifiers()
    prefix = ""
    if mods & Qt.ControlModifier:
        prefix += "Ctrl+"
    if mods & Qt.AltModifier:
        prefix += "Alt+"
    if mods & Qt.ShiftModifier:
        prefix += "Shift+"
    return prefix + ("WHEEL_UP" if dy > 0 else "WHEEL_DOWN")
