"""Загрузчик и C ABI обёртки нативной библиотеки silven_img.dll."""
from __future__ import annotations

import ctypes as ct
import sys
from functools import lru_cache

from ..paths import ASSETS_DIR

_STOP_CB_TYPE = ct.CFUNCTYPE(ct.c_int)


def _never_stop() -> int:
    return 0


_NEVER_STOP_CB = _STOP_CB_TYPE(_never_stop)


def make_stop_cb(cancel) -> ct._CFuncPtr:
    """Создать C-колбэк отмены, действительный на время одного синхронного вызова."""
    if cancel is None:
        return _NEVER_STOP_CB
    return _STOP_CB_TYPE(lambda: 1 if cancel.is_set() else 0)


class CAuroraParams(ct.Structure):
    """Параметры рендера светового поля silven_render_aurora."""

    _fields_ = [
        ("bg", ct.c_float * 3),
        ("c1", ct.c_float * 3),
        ("c2", ct.c_float * 3),
        ("c3", ct.c_float * 3),
        ("hi", ct.c_float * 3),
        ("motif", ct.c_int),
        ("field_kind", ct.c_int),
        ("flip_x", ct.c_int),
        ("flip_y", ct.c_int),
        ("phase", ct.c_float),
        ("cx0", ct.c_float),
        ("cy0", ct.c_float),
        ("ox", ct.c_float),
        ("oy", ct.c_float),
        ("sr", ct.c_float),
        ("light_ang", ct.c_float),
        ("tilt", ct.c_float),
        ("folds", ct.c_float),
        ("ang", ct.c_float),
        ("freq", ct.c_float),
        ("bands", ct.c_int),
        ("arms", ct.c_int),
        ("twist", ct.c_float),
        ("blobs", (ct.c_float * 4) * 4),
    ]


@lru_cache(maxsize=1)
def img_lib() -> ct.CDLL:
    """Загрузить silven_img.dll и настроить сигнатуры всех экспортов."""
    if sys.platform != "win32":
        raise OSError("silven_img.dll is supported only on Windows x64")
    lib = ct.CDLL(str(ASSETS_DIR / "silven_img.dll"))

    lib.silven_color_mask.argtypes = [
        ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_size_t,
        ct.c_int, ct.c_int, ct.c_double,
        ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_int,
        ct.c_int, ct.c_int, ct.c_int,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        _STOP_CB_TYPE,
    ]
    lib.silven_color_mask.restype = ct.c_int

    lib.silven_flood_fill.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_int, ct.c_int,
        ct.c_ubyte, ct.c_ubyte, ct.c_ubyte,
        ct.c_double, ct.c_float,
        ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_int,
        ct.c_void_p, ct.c_size_t,
        _STOP_CB_TYPE,
    ]
    lib.silven_flood_fill.restype = ct.c_int

    lib.silven_recolor_region.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_int, ct.c_int,
        ct.c_ubyte, ct.c_ubyte, ct.c_ubyte,
        ct.c_double, ct.c_float,
        ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_int,
        ct.c_void_p, ct.c_size_t,
        _STOP_CB_TYPE,
    ]
    lib.silven_recolor_region.restype = ct.c_int

    lib.silven_erase_background.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_int, ct.c_int,
        ct.c_double, ct.c_float,
        ct.c_int, ct.c_int, ct.c_int, ct.c_int, ct.c_int,
        _STOP_CB_TYPE,
    ]
    lib.silven_erase_background.restype = ct.c_int

    lib.silven_magic_erase.argtypes = [
        ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_size_t,
        ct.c_int, ct.c_int, ct.c_int, _STOP_CB_TYPE,
    ]
    lib.silven_magic_erase.restype = ct.c_int

    lib.silven_selection_outline.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
    ]
    lib.silven_selection_outline.restype = ct.c_int

    lib.silven_mask_to_runs.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_ubyte, ct.c_size_t,
        ct.c_void_p, ct.POINTER(ct.c_size_t),
        _STOP_CB_TYPE,
    ]
    lib.silven_mask_to_runs.restype = ct.c_int

    lib.silven_mask_trim_bbox.argtypes = [
        ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_size_t, ct.POINTER(ct.c_int),
    ]
    lib.silven_mask_trim_bbox.restype = ct.c_int

    lib.silven_mask_has_partial.argtypes = [
        ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_size_t,
    ]
    lib.silven_mask_has_partial.restype = ct.c_int

    lib.silven_mask_combine.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_int,
        ct.c_void_p, ct.c_size_t,
    ]
    lib.silven_mask_combine.restype = ct.c_int

    lib.silven_mask_to_premul_white.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
    ]
    lib.silven_mask_to_premul_white.restype = ct.c_int

    lib.silven_has_transparent.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_size_t, ct.c_size_t,
    ]
    lib.silven_has_transparent.restype = ct.c_int

    lib.silven_restore_blend_clip.argtypes = [
        ct.c_size_t, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
        ct.c_void_p, ct.c_size_t,
    ]
    lib.silven_restore_blend_clip.restype = ct.c_int

    lib.silven_trace_live_wire.argtypes = [
        ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_size_t,
        ct.c_double, ct.c_double, ct.c_double, ct.c_double, ct.c_double,
        ct.c_size_t, ct.POINTER(ct.c_double), ct.POINTER(ct.c_size_t),
        _STOP_CB_TYPE,
    ]
    lib.silven_trace_live_wire.restype = ct.c_int

    lib.silven_trace_loop.argtypes = [
        ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_size_t,
        ct.POINTER(ct.c_float), ct.c_size_t, ct.c_int, ct.c_int,
        ct.c_size_t, ct.POINTER(ct.c_float), ct.POINTER(ct.c_size_t),
        _STOP_CB_TYPE,
    ]
    lib.silven_trace_loop.restype = ct.c_int

    lib.silven_snap_to_edge.argtypes = [
        ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_size_t,
        ct.c_double, ct.c_double, ct.c_int,
        ct.POINTER(ct.c_double), ct.POINTER(ct.c_double),
    ]
    lib.silven_snap_to_edge.restype = ct.c_int

    lib.silven_render_aurora.argtypes = [
        ct.c_size_t, ct.POINTER(CAuroraParams), ct.c_void_p,
    ]
    lib.silven_render_aurora.restype = ct.c_int

    lib.silven_aurora_grain.argtypes = [
        ct.c_size_t, ct.c_size_t, ct.c_uint, ct.c_void_p,
    ]
    lib.silven_aurora_grain.restype = ct.c_int

    return lib


def qimage_const_ptr(image) -> tuple[int, int]:
    """Вернуть (адрес буфера, bytesPerLine) неизменяемых байтов QImage без копирования."""
    import shiboken6

    return int(shiboken6.VoidPtr(image.constBits())), image.bytesPerLine()


def qimage_mut_ptr(image) -> tuple[int, int]:
    """Вернуть (адрес буфера, bytesPerLine) изменяемых байтов QImage (после detach) без копирования."""
    import shiboken6

    return int(shiboken6.VoidPtr(image.bits())), image.bytesPerLine()
