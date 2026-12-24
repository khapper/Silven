"""Общая настройка окна, выбор рамки, фона и режима «поверх всех окон»."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from .. import APP_NAME
from .content import load_app_icon
from .controller import WindowTitleController
from .native import apply_custom_frame_margins, clear_native_caption_style, refresh_window_frame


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
        from ..winintegration import enable_backdrop as enable_fn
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
        from ..winintegration import set_on_top as set_fn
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
