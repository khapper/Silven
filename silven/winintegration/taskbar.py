"""Кнопки управления воспроизведением под миниатюрой окна на панели задач Windows (ITaskbarList3)."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import sys
from uuid import UUID

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication

log = logging.getLogger("silven.audio.taskbar")

BTN_PREVIOUS = 101
BTN_PLAY_PAUSE = 102
BTN_NEXT = 103
BTN_MUTE = 104

_COMMAND_BY_ID: dict[int, str] = {
    BTN_PREVIOUS: "previous",
    BTN_PLAY_PAUSE: "toggle_pause",
    BTN_NEXT: "next",
    BTN_MUTE: "toggle_mute",
}

THB_ICON = 0x2
THB_TOOLTIP = 0x4
THB_FLAGS = 0x8

THBF_ENABLED = 0x0
THBF_DISABLED = 0x1

WM_COMMAND = 0x0111
THBN_CLICKED = 0x1800

_GUID_BYTES = ctypes.c_ubyte * 16
_CLSID_TASKBAR_LIST = _GUID_BYTES.from_buffer_copy(UUID("56FDF344-FD6D-11d0-958A-006097C9A090").bytes_le)
_IID_ITASKBAR_LIST3 = _GUID_BYTES.from_buffer_copy(UUID("EA1AFB91-9E28-4B86-90E9-9E9F8A5EEFAF").bytes_le)


class THUMBBUTTON(ctypes.Structure):
    """Нативная структура кнопки панели миниатюры Windows Shell (ShObjIdl_core.h)."""

    _fields_ = [
        ("dwMask", wintypes.DWORD),
        ("iId", wintypes.UINT),
        ("iBitmap", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", ctypes.c_wchar * 260),
        ("dwFlags", wintypes.DWORD),
    ]


def render_taskbar_icon_image(kind: str, size: int = 24) -> QImage:
    """Нарисовать векторную иконку с мягкой тенью-контуром, читаемую на светлой и тёмной теме."""
    img = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    s = float(size)
    u = s / 24.0

    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)

    fg = QColor(246, 246, 248, 255)
    shadow = QColor(0, 0, 0, 115)

    def draw_glyph(col: QColor, offset_x: float = 0.0, offset_y: float = 0.0, pad: float = 0.0) -> None:
        p.save()
        p.translate(offset_x, offset_y)
        if kind == "play":
            path = QPainterPath()
            path.moveTo(8.5 * u, 5.2 * u)
            path.lineTo(18.2 * u, 12.0 * u)
            path.lineTo(8.5 * u, 18.8 * u)
            path.closeSubpath()
            p.setPen(QPen(col, (1.5 + pad) * u, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(col)
            p.drawPath(path)
        elif kind == "pause":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(7.2 * u - pad * 0.5, 5.5 * u - pad * 0.5, 3.2 * u + pad, 13.0 * u + pad), 1.4 * u, 1.4 * u)
            p.drawRoundedRect(QRectF(13.6 * u - pad * 0.5, 5.5 * u - pad * 0.5, 3.2 * u + pad, 13.0 * u + pad), 1.4 * u, 1.4 * u)
        elif kind == "previous":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(5.6 * u - pad * 0.5, 5.8 * u - pad * 0.5, 2.3 * u + pad, 12.4 * u + pad), 1.0 * u, 1.0 * u)
            tri = QPainterPath()
            tri.moveTo(17.8 * u, 5.8 * u)
            tri.lineTo(9.4 * u, 12.0 * u)
            tri.lineTo(17.8 * u, 18.2 * u)
            tri.closeSubpath()
            p.setPen(QPen(col, (1.2 + pad) * u, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(tri)
        elif kind == "next":
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(16.1 * u - pad * 0.5, 5.8 * u - pad * 0.5, 2.3 * u + pad, 12.4 * u + pad), 1.0 * u, 1.0 * u)
            tri = QPainterPath()
            tri.moveTo(6.2 * u, 5.8 * u)
            tri.lineTo(14.6 * u, 12.0 * u)
            tri.lineTo(6.2 * u, 18.2 * u)
            tri.closeSubpath()
            p.setPen(QPen(col, (1.2 + pad) * u, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(tri)
        elif kind in ("volume", "mute"):
            horn = QPainterPath()
            horn.moveTo(4.0 * u, 9.5 * u)
            horn.lineTo(7.6 * u, 9.5 * u)
            horn.lineTo(12.0 * u, 5.8 * u)
            horn.lineTo(12.0 * u, 18.2 * u)
            horn.lineTo(7.6 * u, 14.5 * u)
            horn.lineTo(4.0 * u, 14.5 * u)
            horn.closeSubpath()
            p.setPen(QPen(col, (1.1 + pad) * u, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(col)
            p.drawPath(horn)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(col, (1.8 + pad) * u, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            if kind == "volume":
                p.drawArc(QRectF(11.4 * u, 8.2 * u, 5.2 * u, 7.6 * u), -50 * 16, 100 * 16)
                p.drawArc(QRectF(11.6 * u, 5.4 * u, 8.8 * u, 13.2 * u), -50 * 16, 100 * 16)
            else:
                p.drawLine(QPointF(15.2 * u, 9.2 * u), QPointF(20.0 * u, 14.8 * u))
                p.drawLine(QPointF(20.0 * u, 9.2 * u), QPointF(15.2 * u, 14.8 * u))
        p.restore()

    draw_glyph(shadow, offset_y=0.6 * u, pad=0.8)
    draw_glyph(fg)
    p.end()
    return img


class _ComTaskbarBackend:
    """Низкоуровневая обёртка над ITaskbarList3 и HICON-ресурсами."""

    def __init__(self):
        self._ptr = None
        self._hr_init = None
        self._add_fn = None
        self._upd_fn = None
        self._rel_fn = None
        self._icons: dict[str, int] = {}
        self.taskbar_created_msg: int = 0
        if sys.platform == "win32":
            self.taskbar_created_msg = int(ctypes.windll.user32.RegisterWindowMessageW("TaskbarButtonCreated"))

    def allow_window_messages(self, hwnd: int) -> None:
        if sys.platform != "win32" or not hwnd or not self.taskbar_created_msg:
            return
        try:
            ctypes.windll.user32.ChangeWindowMessageFilterEx(
                wintypes.HWND(hwnd), wintypes.UINT(self.taskbar_created_msg), wintypes.DWORD(1), None
            )
        except (AttributeError, OSError):
            log.debug("ChangeWindowMessageFilterEx unavailable", exc_info=True)

    def _ensure_icons(self) -> dict[str, int]:
        if not self._icons:
            for kind in ("previous", "play", "pause", "next", "volume", "mute"):
                img = render_taskbar_icon_image(kind)
                hicon = int(img.toHICON())
                if hicon:
                    self._icons[kind] = hicon
        return self._icons

    def _ensure_com(self) -> bool:
        if self._ptr is not None:
            return True
        if sys.platform != "win32":
            return False
        if not ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None):
            return False
        ole32 = ctypes.OleDLL("ole32")
        tb = ctypes.c_void_p()
        try:
            ole32.CoCreateInstance(
                ctypes.byref(_CLSID_TASKBAR_LIST),
                None,
                1,
                ctypes.byref(_IID_ITASKBAR_LIST3),
                ctypes.byref(tb),
            )
        except OSError:
            log.debug("CoCreateInstance(ITaskbarList3) failed", exc_info=True)
            return False
        if not tb:
            return False
        vt = ctypes.cast(tb, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        rel_fn = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(vt[2])
        hr_init_fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vt[3])
        if hr_init_fn(tb) < 0:
            rel_fn(tb)
            return False
        self._ptr = tb
        self._rel_fn = rel_fn
        self._hr_init = hr_init_fn
        self._add_fn = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, wintypes.HWND, wintypes.UINT, ctypes.POINTER(THUMBBUTTON)
        )(vt[15])
        self._upd_fn = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, wintypes.HWND, wintypes.UINT, ctypes.POINTER(THUMBBUTTON)
        )(vt[16])
        return True

    def _build_array(self, specs: list[tuple[int, str, str, bool]]):
        icons = self._ensure_icons()
        arr = (THUMBBUTTON * len(specs))()
        for i, (btn_id, icon_kind, tip, enabled) in enumerate(specs):
            arr[i].dwMask = THB_ICON | THB_TOOLTIP | THB_FLAGS
            arr[i].iId = btn_id
            arr[i].hIcon = icons.get(icon_kind, 0)
            arr[i].szTip = tip
            arr[i].dwFlags = THBF_ENABLED if enabled else THBF_DISABLED
        return arr

    @staticmethod
    def _is_live_window(hwnd: int) -> bool:
        if not hwnd:
            return False
        if sys.platform != "win32":
            return True
        return bool(ctypes.windll.user32.IsWindow(wintypes.HWND(hwnd)))

    def add_buttons(self, hwnd: int, specs: list[tuple[int, str, str, bool]]) -> bool:
        if not self._is_live_window(hwnd) or not self._ensure_com() or not self._ptr or self._add_fn is None:
            return False
        arr = self._build_array(specs)
        hr = self._add_fn(self._ptr, wintypes.HWND(hwnd), len(specs), arr)
        return hr >= 0

    def update_buttons(self, hwnd: int, specs: list[tuple[int, str, str, bool]]) -> bool:
        if not self._is_live_window(hwnd) or not self._ensure_com() or not self._ptr or self._upd_fn is None:
            return False
        arr = self._build_array(specs)
        hr = self._upd_fn(self._ptr, wintypes.HWND(hwnd), len(specs), arr)
        return hr >= 0

    def close(self) -> None:
        ptr, rel = self._ptr, self._rel_fn
        self._ptr = self._rel_fn = self._hr_init = self._add_fn = self._upd_fn = None
        if ptr is not None and rel is not None:
            try:
                rel(ptr)
            except (OSError, RuntimeError):
                pass
        if sys.platform == "win32":
            for hicon in self._icons.values():
                if hicon:
                    ctypes.windll.user32.DestroyIcon(wintypes.HICON(hicon))
        self._icons.clear()


class TaskbarMediaControls(QObject):
    """Контроллер кнопок панели миниатюры на панели задач (Previous, Play/Pause, Next, Mute)."""

    command = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        backend: _ComTaskbarBackend | None = None,
        skip_noun: str = "track",
    ):
        super().__init__(parent)
        self._backend = backend if backend is not None else _ComTaskbarBackend()
        self._skip_noun = skip_noun
        self._faults = 0
        self._hwnd = 0
        self._added_hwnd = 0
        self._state: tuple[bool, bool, bool, bool, bool] = (True, False, False, False, False)
        self._last_pushed: tuple[int, tuple[bool, bool, bool, bool, bool]] | None = None

    @staticmethod
    def button_specs(
        state: tuple[bool, bool, bool, bool] | tuple[bool, bool, bool, bool, bool],
        *,
        skip_noun: str = "track",
    ) -> list[tuple[int, str, str, bool]]:
        if len(state) == 4:
            paused, has_track, can_skip, muted = state
            can_prev = can_next = can_skip
        else:
            paused, has_track, can_prev, can_next, muted = state
        return [
            (BTN_PREVIOUS, "previous", f"Previous {skip_noun}", can_prev),
            (BTN_PLAY_PAUSE, "play" if paused else "pause", "Play" if paused else "Pause", has_track),
            (BTN_NEXT, "next", f"Next {skip_noun}", can_next),
            (BTN_MUTE, "mute" if muted else "volume", "Unmute" if muted else "Mute", True),
        ]

    def set_hwnd(self, hwnd: int) -> None:
        hwnd = int(hwnd or 0)
        if not hwnd:
            return
        if self._hwnd != hwnd:
            self._faults = 0
            self._hwnd = hwnd
            self._added_hwnd = 0
            self._last_pushed = None
            self._backend.allow_window_messages(hwnd)

    def _push(self, *, add: bool, fallback_update: bool = False) -> None:
        # A broken Shell interface must never interrupt playback commands.
        # Allow one fresh COM instance, then wait for a new taskbar or HWND.
        if self._faults >= 2:
            return
        hwnd, state = self._hwnd, self._state
        specs = self.button_specs(state, skip_noun=self._skip_noun)
        try:
            ok = add and self._backend.add_buttons(hwnd, specs)
            if not add or (not ok and fallback_update):
                ok = self._backend.update_buttons(hwnd, specs)
        except OSError:
            self._faults += 1
            self._last_pushed = None
            log.warning("Windows taskbar controls unavailable", exc_info=True)
            self._backend.close()
            return
        if ok and hwnd == self._hwnd:
            self._faults = 0
            self._added_hwnd = hwnd
            self._last_pushed = (hwnd, state)

    def _try_attach(self) -> None:
        if not self._hwnd or self._added_hwnd == self._hwnd:
            return
        self._push(add=True)

    def ensure_attached(self) -> None:
        self._try_attach()

    def update_state(
        self,
        *,
        paused: bool,
        has_track: bool,
        can_skip: bool,
        muted: bool,
        can_prev: bool | None = None,
        can_next: bool | None = None,
    ) -> None:
        prev_ok = bool(can_skip if can_prev is None else can_prev)
        next_ok = bool(can_skip if can_next is None else can_next)
        next_state = (bool(paused), bool(has_track), prev_ok, next_ok, bool(muted))
        self._state = next_state
        if not self._hwnd:
            return
        if self._added_hwnd != self._hwnd:
            self._try_attach()
            return
        key = (self._hwnd, next_state)
        if self._last_pushed == key:
            return
        self._push(add=False)

    def handle_native_event(self, event_type, message) -> tuple[bool, int]:
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            return False, 0
        if bytes(event_type) != b"windows_generic_MSG":
            return False, 0
        msg = wintypes.MSG.from_address(int(message))
        return self._dispatch_win_msg(int(msg.hWnd or 0), int(msg.message), int(msg.wParam))

    def _dispatch_win_msg(self, hwnd: int, msg_id: int, wparam: int) -> tuple[bool, int]:
        tbc = self._backend.taskbar_created_msg
        if tbc and msg_id == tbc:
            if hwnd:
                already_added = (self._hwnd == hwnd and self._added_hwnd == hwnd)
                self.set_hwnd(hwnd)
                self._faults = 0
                self._last_pushed = None
                self._push(add=True, fallback_update=already_added)
            return False, 0
        if msg_id == WM_COMMAND and ((wparam >> 16) & 0xFFFF) == THBN_CLICKED:
            cmd = _COMMAND_BY_ID.get(wparam & 0xFFFF)
            if cmd is not None:
                self.command.emit(cmd)
                return True, 0
        return False, 0

    def close(self) -> None:
        self._faults = 0
        self._hwnd = 0
        self._added_hwnd = 0
        self._last_pushed = None
        self._backend.close()
