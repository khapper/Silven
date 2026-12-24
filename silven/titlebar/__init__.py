"""Настраиваемый заголовок окна: компактная тёмная полоса, компактный мини-режим (PiP)
или стандартный системный заголовок Windows.

На Windows в безрамочных режимах (compact / pip) перехватывает WM_NCCALCSIZE и
WM_NCHITTEST: убирает нативную белую/прозрачную полосу заголовка, сохраняя тень DWM,
скруглённые углы Windows 11, ресайз за все края и прилипание окон (Aero Snap).
"""

from .aspect import (
    apply_media_aspect_sizing_msg,
    fit_window_aspect_preserving_size,
    _monitor_work_size_px as _monitor_work_size_px,
    _window_invisible_frame_px as _window_invisible_frame_px,
    _window_nc_overhead as _window_nc_overhead,
)
from .chrome import (
    apply_backdrop,
    apply_on_top,
    attach_window_chrome,
    resolve_glass_frame,
    setup_window_chrome,
    sync_titlebar_on_show,
    window_frame_options,
)
from .constants import (
    HIDE_DELAY_MS,
    MODE_COMPACT,
    MODE_PIP,
    RESIZE_BORDER,
    TITLEBAR_HEIGHT,
    TRIGGER_HEIGHT,
    VALID_MODES,
    _HTBOTTOM as _HTBOTTOM,
    _HTBOTTOMLEFT as _HTBOTTOMLEFT,
    _HTBOTTOMRIGHT as _HTBOTTOMRIGHT,
    _HTCAPTION as _HTCAPTION,
    _HTLEFT as _HTLEFT,
    _HTRIGHT as _HTRIGHT,
    _HTTOP as _HTTOP,
    _HTTOPLEFT as _HTTOPLEFT,
    _HTTOPRIGHT as _HTTOPRIGHT,
    _WM_DWMCOMPOSITIONCHANGED as _WM_DWMCOMPOSITIONCHANGED,
    _WM_ENTERSIZEMOVE as _WM_ENTERSIZEMOVE,
    _WM_EXITSIZEMOVE as _WM_EXITSIZEMOVE,
    _WM_LBUTTONUP as _WM_LBUTTONUP,
    _WM_NCACTIVATE as _WM_NCACTIVATE,
    _WM_NCCALCSIZE as _WM_NCCALCSIZE,
    _WM_NCHITTEST as _WM_NCHITTEST,
    _WM_NCLBUTTONDOWN as _WM_NCLBUTTONDOWN,
    _WM_NCPAINT as _WM_NCPAINT,
    _WM_NCUAHDRAWCAPTION as _WM_NCUAHDRAWCAPTION,
    _WM_NCUAHDRAWFRAME as _WM_NCUAHDRAWFRAME,
    _WM_SIZING as _WM_SIZING,
    _WM_STYLECHANGING as _WM_STYLECHANGING,
    _WM_THEMECHANGED as _WM_THEMECHANGED,
    _WM_WINDOWPOSCHANGED as _WM_WINDOWPOSCHANGED,
)
from .content import (
    TitleBarContent,
    load_app_icon,
    _PipCloseButton as _PipCloseButton,
    _PipMiniButton as _PipMiniButton,
)
from .controller import WindowTitleController
from .drag import (
    install_body_drag,
    start_system_drag,
    _BodyDragFilter as _BodyDragFilter,
    _queue_system_mouse_release as _queue_system_mouse_release,
    _restore_system_mouse_release as _restore_system_mouse_release,
)
from .geometry import (
    calc_aspect_window_size,
    calc_hit_test,
    calc_maximized_client_rect,
    snap_aspect_sizing_rect,
    _signed_short as _signed_short,
)
from .native import (
    apply_custom_frame_margins,
    clear_native_caption_style,
    handle_frameless_nc_message,
    handle_glass_nc_activate,
    handle_glass_nc_calcsize,
    refresh_window_frame,
    set_dwm_transitions_disabled,
    set_win32_normal_rect,
    sync_maximized_margins,
    _strip_caption_on_stylechanging as _strip_caption_on_stylechanging,
)
from .overlay import TitleOverlay
from .positioning import (
    clamp_window_to_screen,
    fit_window_to_content,
    flush_overlay_resize,
    place_tool_overlay,
    snap_compact_window,
)

__all__ = [
    "HIDE_DELAY_MS",
    "MODE_COMPACT",
    "MODE_PIP",
    "RESIZE_BORDER",
    "TITLEBAR_HEIGHT",
    "TRIGGER_HEIGHT",
    "TitleBarContent",
    "TitleOverlay",
    "VALID_MODES",
    "WindowTitleController",
    "apply_backdrop",
    "apply_custom_frame_margins",
    "apply_media_aspect_sizing_msg",
    "apply_on_top",
    "attach_window_chrome",
    "calc_aspect_window_size",
    "calc_hit_test",
    "calc_maximized_client_rect",
    "clamp_window_to_screen",
    "clear_native_caption_style",
    "fit_window_aspect_preserving_size",
    "fit_window_to_content",
    "flush_overlay_resize",
    "handle_frameless_nc_message",
    "handle_glass_nc_activate",
    "handle_glass_nc_calcsize",
    "install_body_drag",
    "load_app_icon",
    "place_tool_overlay",
    "refresh_window_frame",
    "resolve_glass_frame",
    "set_dwm_transitions_disabled",
    "set_win32_normal_rect",
    "setup_window_chrome",
    "snap_aspect_sizing_rect",
    "snap_compact_window",
    "start_system_drag",
    "sync_maximized_margins",
    "sync_titlebar_on_show",
    "window_frame_options",
]
