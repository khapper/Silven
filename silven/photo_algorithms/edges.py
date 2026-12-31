"""Обработка масок и границ в рабочем потоке поверх нативной библиотеки silven_img.dll."""
from __future__ import annotations

import ctypes as ct
from dataclasses import dataclass
from enum import Enum
import math

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath

from ._native import img_lib, make_stop_cb, qimage_const_ptr, qimage_mut_ptr

DEFAULT_TOLERANCE = 32
FRINGE_LEVELS = 216
SAMPLE_SIZES = (1, 3, 5)
_MAX_WAND_RUNS = 50_000


@dataclass(frozen=True)
class WandSelection:
    """Результат Magic Wand с контуром QPainterPath и компактной 8-битной маской покрытия."""

    path: QPainterPath
    mask: QImage
    origin: QPoint

    def isEmpty(self) -> bool:
        return self.path.isEmpty() and self.mask.isNull()


def clear_distance_cache() -> None:
    """Заглушка совместимости: нативный Rust-путь работает без кэша карты расстояний."""


class ColorDistance(Enum):
    """Метрика цветового расстояния для 8-битного RGBA (по PhotoCraft selection.rs)."""

    LARGEST_CHANNEL = "largest_channel"
    SPREAD = "spread"
    HALVED_PAIRS = "halved_pairs"


class WandBound(Enum):
    """Правило включения граничного значения допуска (по PhotoCraft selection.rs)."""

    AT_MOST = "at_most"
    BELOW = "below"


class MatchRule(Enum):
    """Правило сравнения альфы и цвета для инструментов областей."""

    WAND = "wand"
    BUCKET_VISIBLE = "bucket_visible"
    BUCKET_BAND = "bucket_band"


_METRIC_CODE = {
    ColorDistance.LARGEST_CHANNEL: 0,
    ColorDistance.SPREAD: 1,
    ColorDistance.HALVED_PAIRS: 2,
}
_RULE_CODE = {
    MatchRule.WAND: 0,
    MatchRule.BUCKET_VISIBLE: 1,
    MatchRule.BUCKET_BAND: 2,
}
_BOUND_CODE = {
    WandBound.AT_MOST: 0,
    WandBound.BELOW: 1,
}


def wand_max_diff(tolerance: float | int, bound: WandBound = WandBound.AT_MOST) -> int:
    """Максимальная допустимая целочисленная разница каналов (0..255)."""
    tol = float(tolerance)
    if bound is WandBound.BELOW:
        if math.isnan(tol) or tol <= 1.0:
            return 0
        if tol >= 256.0:
            return 255
        return math.ceil(tol) - 1
    if math.isnan(tol) or tol <= 0.0:
        return 0
    return max(0, min(255, math.floor(tol + 1e-3)))


def fringe_coverage(over, alpha, _np=None):
    """Покрытие (0..255) однопиксельной каймы Anti-alias (PhotoCraft #11776)."""
    if _np is not None:
        safe_over = _np.maximum(over, 0).astype(_np.int32)
        safe_alpha = _np.clip(alpha, 0, 255).astype(_np.int32)
        return ((_np.maximum(FRINGE_LEVELS - safe_over, 0) * safe_alpha + FRINGE_LEVELS // 2) // FRINGE_LEVELS).astype(_np.uint8)
    so = max(0, int(over))
    sa = max(0, min(255, int(alpha)))
    return (max(FRINGE_LEVELS - so, 0) * sa + FRINGE_LEVELS // 2) // FRINGE_LEVELS


def _rgb_tuple(color) -> tuple[int, int, int]:
    if hasattr(color, "red"):
        return int(color.red()), int(color.green()), int(color.blue())
    return int(color[0]), int(color[1]), int(color[2])


def _rasterize_clip_mask(clip_path: QPainterPath | None, width: int, height: int) -> QImage | None:
    if clip_path is None or clip_path.isEmpty():
        return None
    mask_img = QImage(width, height, QImage.Format_Grayscale8)
    if mask_img.isNull():
        return None
    mask_img.fill(0)
    with QPainter(mask_img) as painter:
        painter.fillPath(clip_path, Qt.white)
    return mask_img


def _prepare_sample(sample_image: QImage | None, target_image: QImage) -> QImage:
    if sample_image is not None and not sample_image.isNull() and sample_image.size() == target_image.size():
        return sample_image.convertToFormat(QImage.Format_RGBA8888)
    return target_image


def flood_fill(
    image: QImage,
    seed: QPoint,
    color,
    tolerance,
    *,
    opacity: float = 1.0,
    contiguous: bool = True,
    anti_alias: bool = True,
    bound: WandBound = WandBound.AT_MOST,
    metric: ColorDistance = ColorDistance.HALVED_PAIRS,
    rule: MatchRule = MatchRule.BUCKET_VISIBLE,
    sample_image: QImage | None = None,
    clip_path: QPainterPath | None = None,
    cancel=None,
) -> QImage:
    """Заливка (Paint Bucket) по линейному допуску 0–255 с метрикой HalvedPairs и BucketAlpha::Visible."""
    if not image.rect().contains(seed) or (cancel and cancel.is_set()):
        return QImage()
    op = max(0.0, min(1.0, float(opacity)))
    if op <= 0.0:
        return QImage()
    out = image.convertToFormat(QImage.Format_RGBA8888)
    if out.isNull():
        return out
    sample = _prepare_sample(sample_image, out)
    clip = _rasterize_clip_mask(clip_path, out.width(), out.height())
    sr, sg, sb = _rgb_tuple(color)

    dst_ptr, dst_stride = qimage_mut_ptr(out)
    src_ptr, src_stride = (dst_ptr, dst_stride) if sample is out else qimage_const_ptr(sample)
    clip_ptr, clip_stride = qimage_const_ptr(clip) if clip is not None else (None, 0)
    ok = img_lib().silven_flood_fill(
        out.width(), out.height(),
        dst_ptr, dst_stride,
        src_ptr, src_stride,
        seed.x(), seed.y(),
        sr, sg, sb,
        float(tolerance), ct.c_float(op),
        int(bool(contiguous)), int(bool(anti_alias)),
        _METRIC_CODE[metric], _RULE_CODE[rule], _BOUND_CODE[bound],
        clip_ptr, clip_stride,
        make_stop_cb(cancel),
    )
    if not ok or (cancel and cancel.is_set()):
        return QImage()
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def recolor_region(
    image: QImage,
    seed: QPoint,
    color,
    tolerance,
    *,
    opacity: float = 1.0,
    contiguous: bool = True,
    anti_alias: bool = True,
    mode: str = "color",
    metric: ColorDistance = ColorDistance.SPREAD,
    bound: WandBound = WandBound.AT_MOST,
    sample_image: QImage | None = None,
    clip_path: QPainterPath | None = None,
    cancel=None,
) -> QImage:
    """Локальная магическая замена цвета: mode='color' (сохранение теней/бликов) или 'flat' (прямая замена)."""
    if not image.rect().contains(seed) or (cancel and cancel.is_set()):
        return QImage()
    op = max(0.0, min(1.0, float(opacity)))
    if op <= 0.0:
        return QImage()
    out = image.convertToFormat(QImage.Format_RGBA8888)
    if out.isNull():
        return out
    sample = _prepare_sample(sample_image, out)
    clip = _rasterize_clip_mask(clip_path, out.width(), out.height())
    sr, sg, sb = _rgb_tuple(color)

    dst_ptr, dst_stride = qimage_mut_ptr(out)
    src_ptr, src_stride = (dst_ptr, dst_stride) if sample is out else qimage_const_ptr(sample)
    clip_ptr, clip_stride = qimage_const_ptr(clip) if clip is not None else (None, 0)
    ok = img_lib().silven_recolor_region(
        out.width(), out.height(),
        dst_ptr, dst_stride,
        src_ptr, src_stride,
        seed.x(), seed.y(),
        sr, sg, sb,
        float(tolerance), ct.c_float(op),
        int(bool(contiguous)), int(bool(anti_alias)),
        int(mode == "flat"),
        _METRIC_CODE[metric], _RULE_CODE[MatchRule.WAND], _BOUND_CODE[bound],
        clip_ptr, clip_stride,
        make_stop_cb(cancel),
    )
    if not ok or (cancel and cancel.is_set()):
        return QImage()
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def erase_background(
    image: QImage,
    seed: QPoint,
    tolerance,
    *,
    cancel=None,
    contiguous: bool = True,
    anti_alias: bool = True,
    opacity: float = 1.0,
    metric: ColorDistance = ColorDistance.SPREAD,
    bound: WandBound = WandBound.AT_MOST,
    sample_image: QImage | None = None,
) -> QImage:
    """Magic Eraser (PhotoCraft #11995 / #18069): Spread для непрозрачных RGB8, линейный допуск 0–255."""
    if not image.rect().contains(seed) or (cancel and cancel.is_set()):
        return QImage()
    op = max(0.0, min(1.0, float(opacity)))
    if round(op * 255.0) <= 0:
        return QImage()
    out = image.convertToFormat(QImage.Format_RGBA8888)
    if out.isNull():
        return out
    sample = _prepare_sample(sample_image, out)

    dst_ptr, dst_stride = qimage_mut_ptr(out)
    src_ptr, src_stride = (dst_ptr, dst_stride) if sample is out else qimage_const_ptr(sample)
    ok = img_lib().silven_erase_background(
        out.width(), out.height(),
        dst_ptr, dst_stride,
        src_ptr, src_stride,
        seed.x(), seed.y(),
        float(tolerance), ct.c_float(op),
        int(bool(contiguous)), int(bool(anti_alias)),
        _METRIC_CODE[metric], _RULE_CODE[MatchRule.WAND], _BOUND_CODE[bound],
        make_stop_cb(cancel),
    )
    if not ok or (cancel and cancel.is_set()):
        return QImage()
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def selection_outline(path: QPainterPath, transform, width: int, height: int) -> QImage:
    """Visible selection border only. The original path remains pixel-exact."""
    out_w, out_h = width + 4, height + 4
    mask = QImage(out_w, out_h, QImage.Format_Grayscale8)
    if mask.isNull():
        return QImage()
    mask.fill(0)
    with QPainter(mask) as painter:
        painter.translate(2, 2)
        painter.setTransform(transform, True)
        painter.fillPath(path, Qt.white)
    result = QImage(out_w, out_h, QImage.Format_ARGB32_Premultiplied)
    if result.isNull():
        return result
    m_ptr, m_stride = qimage_const_ptr(mask)
    o_ptr, o_stride = qimage_mut_ptr(result)
    ok = img_lib().silven_selection_outline(out_w, out_h, m_ptr, m_stride, o_ptr, o_stride)
    return result if ok else QImage()


def _mask_to_path(mask: QImage, threshold: int, cancel) -> QPainterPath | str:
    w, h = mask.width(), mask.height()
    m_ptr, m_stride = qimage_const_ptr(mask)
    runs = (ct.c_int * (_MAX_WAND_RUNS * 4))()
    count = ct.c_size_t(0)
    status = img_lib().silven_mask_to_runs(
        w, h, m_ptr, m_stride, threshold, _MAX_WAND_RUNS, runs, ct.byref(count), make_stop_cb(cancel),
    )
    if status == 2:
        return "Too many color regions. Try Local or reduce the tolerance."
    path = QPainterPath()
    if status != 1 or count.value == 0:
        return path
    n = count.value
    add_rect = path.addRect
    for i in range(n):
        off = i * 4
        add_rect(runs[off], runs[off + 1], runs[off + 2], runs[off + 3])
    return path


def wand_selection(
    image: QImage,
    seed: QPoint,
    tolerance,
    *,
    cancel,
    contiguous: bool = True,
    anti_alias: bool = False,
    sample_size: int = 1,
    bound: WandBound = WandBound.AT_MOST,
    allow_transparent_seed: bool = True,
    sample_image: QImage | None = None,
    return_mask: bool = False,
):
    """Magic Wand (PhotoCraft wand_region): LargestChannel, линейный допуск 0–255, мягкая маска AA и Sample Size."""
    empty_path = QPainterPath()
    if not image.rect().contains(seed) or cancel.is_set():
        return WandSelection(empty_path, QImage(), QPoint()) if return_mask else empty_path
    sample_src = (
        sample_image
        if (sample_image is not None and not sample_image.isNull() and sample_image.size() == image.size())
        else image
    )
    # Red and blue are interchangeable for LARGEST_CHANNEL (never use premultiplied!).
    src = (
        sample_src
        if sample_src.format() in (QImage.Format_RGB32, QImage.Format_ARGB32, QImage.Format_RGBA8888)
        else sample_src.convertToFormat(QImage.Format_RGBA8888)
    )
    w, h = src.width(), src.height()
    mask = QImage(w, h, QImage.Format_Grayscale8)
    if mask.isNull():
        return WandSelection(empty_path, QImage(), QPoint()) if return_mask else empty_path
    mask.setDevicePixelRatio(1.0)
    src_ptr, src_stride = qimage_const_ptr(src)
    mask_ptr, mask_stride = qimage_mut_ptr(mask)
    ok = img_lib().silven_color_mask(
        w, h,
        src_ptr, src_stride,
        seed.x(), seed.y(),
        float(tolerance),
        int(bool(contiguous)),
        int(bool(anti_alias and return_mask)),
        _METRIC_CODE[ColorDistance.LARGEST_CHANNEL],
        _RULE_CODE[MatchRule.WAND],
        _BOUND_CODE[bound],
        int(bool(allow_transparent_seed)),
        1,
        int(sample_size),
        None, 0,
        mask_ptr, mask_stride,
        make_stop_cb(cancel),
    )
    if not ok or cancel.is_set():
        return WandSelection(empty_path, QImage(), QPoint()) if return_mask else empty_path

    path = _mask_to_path(mask, 128, cancel)
    if isinstance(path, str):
        return path
    if path.isEmpty():
        path = _mask_to_path(mask, 1, cancel)
        if isinstance(path, str):
            return path
        if path.isEmpty():
            return WandSelection(empty_path, QImage(), QPoint()) if return_mask else empty_path
    if not return_mask:
        return path

    bbox = (ct.c_int * 4)()
    m_ptr, m_stride = qimage_const_ptr(mask)
    if not img_lib().silven_mask_trim_bbox(w, h, m_ptr, m_stride, bbox):
        return WandSelection(empty_path, QImage(), QPoint())
    x0, y0, x1, y1 = bbox[0], bbox[1], bbox[2], bbox[3]
    gray = mask.copy(x0, y0, x1 - x0, y1 - y0)
    gray.setDevicePixelRatio(1.0)
    return WandSelection(path, gray, QPoint(x0, y0))


def trace_edges(image: QImage, points, radius, *, cancel, closed: bool = True) -> QPainterPath:
    """Плавный контур магнитного лассо: PhotoCraft 0.25.0 live-wire (closed=False) или DP-полоса."""
    path = QPainterPath()
    if cancel.is_set() or len(points) < (3 if closed else 2):
        return path
    w, h = image.width(), image.height()
    if not closed and len(points) == 2:
        rgba = image.convertToFormat(QImage.Format_RGBA8888)
        if rgba.isNull():
            return path
        src_ptr, src_stride = qimage_const_ptr(rgba)
        ax, ay = float(points[0].x()), float(points[0].y())
        bx, by = float(points[1].x()), float(points[1].y())
        max_pts = max(256, min(32_768, int(math.hypot(bx - ax, by - ay) * 4) + 64))
        out_xy = (ct.c_double * (max_pts * 2))()
        count = ct.c_size_t(0)
        ok = img_lib().silven_trace_live_wire(
            w, h, src_ptr, src_stride,
            ax, ay, bx, by, float(max(6, min(48, int(radius)))),
            max_pts, out_xy, ct.byref(count), make_stop_cb(cancel),
        )
        if not ok or count.value < 2:
            if not cancel.is_set():
                path.moveTo(points[0])
                path.lineTo(points[1])
            return path
        n = count.value
        path.moveTo(QPointF(out_xy[0], out_xy[1]))
        for i in range(1, n):
            path.lineTo(QPointF(out_xy[i * 2], out_xy[i * 2 + 1]))
        return path

    argb = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    if argb.isNull():
        return path
    src_ptr, src_stride = qimage_const_ptr(argb)
    n_in = len(points)
    in_xy = (ct.c_float * (n_in * 2))()
    for i, pt in enumerate(points):
        in_xy[i * 2] = float(pt.x())
        in_xy[i * 2 + 1] = float(pt.y())
    max_out = 12_000
    out_xy = (ct.c_float * (max_out * 2))()
    count = ct.c_size_t(0)
    ok = img_lib().silven_trace_loop(
        w, h, src_ptr, src_stride,
        in_xy, n_in, int(radius), int(bool(closed)),
        max_out, out_xy, ct.byref(count), make_stop_cb(cancel),
    )
    if not ok or count.value == 0:
        return path
    n = count.value
    path.moveTo(QPointF(out_xy[0], out_xy[1]))
    for i in range(1, n):
        path.lineTo(QPointF(out_xy[i * 2], out_xy[i * 2 + 1]))
    if closed:
        path.closeSubpath()
    return path
