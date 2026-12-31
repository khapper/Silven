"""Движок экспорта копии фото: ресайз, выбор формата (JPEG/WebP/PNG), подбор под целевой вес и EXIF."""
from __future__ import annotations

import math
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QColor, QImage, QPainter

from ..photo_meta import inject_exif_jpeg, inject_exif_webp

PHOTO_EXPORT_FORMATS = ("jpeg", "webp", "png")
FORMAT_EXTS: dict[str, str] = {
    "jpeg": ".jpg",
    "webp": ".webp",
    "png": ".png",
}
FORMAT_QT_NAMES: dict[str, str] = {
    "jpeg": "JPEG",
    "webp": "WEBP",
    "png": "PNG",
}
FORMAT_LABELS: dict[str, str] = {
    "jpeg": "JPEG",
    "webp": "WebP",
    "png": "PNG",
}

MIN_AUTO_QUALITY = 25
MAX_AUTO_QUALITY = 95
MIN_DOWNSCALE_SIDE = 64
MIN_TARGET_BYTES = 8 * 1024


class ExportCancelled(Exception):
    """Отмена устаревшей фоновой оценки экспорта."""


@dataclass(frozen=True)
class PhotoExportOptions:
    fmt: str = "jpeg"
    width: int = 0
    height: int = 0
    mode: str = "quality"  # "quality" | "target_size"
    quality: int = 90
    target_bytes: int = 0
    strip_metadata: bool = True


@dataclass(frozen=True)
class PhotoExportResult:
    data: bytes
    fmt: str
    width: int
    height: int
    quality: int | None
    size_bytes: int
    downscaled: bool = False
    fits_target: bool = True
    exif_preserved: bool = False
    warning: str = ""
    max_bytes: int = 0


def _check_cancel(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise ExportCancelled()


def _flatten_alpha_for_jpeg(image: QImage) -> QImage:
    """Свести изображение с прозрачностью на белый фон перед сохранением в JPEG."""
    rgb = QImage(image.size(), QImage.Format_RGB32)
    rgb.fill(QColor("#ffffff"))
    p = QPainter(rgb)
    p.drawImage(0, 0, image)
    p.end()
    return rgb


def _encode_once(
    image: QImage,
    fmt: str,
    quality: int | None,
    *,
    source_exif: bytes | None,
    strip_metadata: bool,
    cancel: threading.Event | None = None,
) -> tuple[bytes, bool]:
    _check_cancel(cancel)
    qt_fmt = FORMAT_QT_NAMES[fmt]
    q = -1 if (fmt == "png" or quality is None) else max(1, min(100, int(quality)))
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    ok = image.save(buf, qt_fmt, q)
    raw = bytes(buf.data()) if ok else b""
    buf.close()
    _check_cancel(cancel)
    if not raw:
        raise ValueError(f"Failed to encode image as {qt_fmt}")

    exif_preserved = False
    if not strip_metadata and source_exif:
        if fmt == "jpeg":
            injected = inject_exif_jpeg(raw, source_exif, normalize_orientation=True)
            exif_preserved = injected != raw
            raw = injected
        elif fmt == "webp":
            injected = inject_exif_webp(raw, source_exif, normalize_orientation=True)
            exif_preserved = injected != raw
            raw = injected
    return raw, exif_preserved


def _scale_image(image: QImage, width: int, height: int, cancel: threading.Event | None = None) -> QImage:
    _check_cancel(cancel)
    tw = max(1, int(width))
    th = max(1, int(height))
    if tw == image.width() and th == image.height():
        return image
    return image.scaled(tw, th, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)


def _binary_search_quality(
    image: QImage,
    fmt: str,
    target_bytes: int,
    *,
    lo: int,
    hi: int,
    source_exif: bytes | None,
    strip_metadata: bool,
    cancel: threading.Event | None = None,
) -> tuple[bytes, int, bool] | None:
    """Найти максимальное quality в [lo, hi], при котором размер <= target_bytes."""
    best: tuple[bytes, int, bool] | None = None
    low, high = lo, hi
    while low <= high:
        _check_cancel(cancel)
        mid = (low + high) // 2
        data, exif_ok = _encode_once(
            image, fmt, mid, source_exif=source_exif, strip_metadata=strip_metadata, cancel=cancel
        )
        if len(data) <= target_bytes:
            best = (data, mid, exif_ok)
            low = mid + 1
        else:
            high = mid - 1
    return best


def encode_photo(
    image: QImage,
    options: PhotoExportOptions,
    *,
    source_exif: bytes | None = None,
    has_alpha: bool = False,
    cancel: threading.Event | None = None,
    precomputed_top: tuple[bytes, bool] | None = None,
) -> PhotoExportResult:
    """Закодировать изображение согласно параметрам ресайза, формата, целевого веса и EXIF."""
    _check_cancel(cancel)
    if image.isNull():
        raise ValueError("Cannot export an empty image.")
    fmt = options.fmt.lower()
    if fmt not in PHOTO_EXPORT_FORMATS:
        fmt = "jpeg"

    tw = max(1, options.width or image.width())
    th = max(1, options.height or image.height())
    work = _scale_image(image, tw, th, cancel=cancel)

    warnings: list[str] = []
    if fmt == "jpeg" and has_alpha:
        work = _flatten_alpha_for_jpeg(work)
        warnings.append("JPEG does not support transparency; transparent pixels are filled with white.")

    exif_arg = source_exif if (not options.strip_metadata and fmt in ("jpeg", "webp")) else None
    strip = options.strip_metadata or exif_arg is None

    # --- Режим явного качества ---------------------------------------------------
    if options.mode != "target_size" or options.target_bytes <= 0:
        q = None if fmt == "png" else max(10, min(100, int(options.quality)))
        data, exif_ok = _encode_once(work, fmt, q, source_exif=exif_arg, strip_metadata=strip, cancel=cancel)
        ceiling = len(data) if (fmt == "png" or (q is not None and q >= MAX_AUTO_QUALITY)) else 0
        return PhotoExportResult(
            data=data,
            fmt=fmt,
            width=work.width(),
            height=work.height(),
            quality=q,
            size_bytes=len(data),
            downscaled=False,
            fits_target=True,
            exif_preserved=exif_ok,
            warning=" ".join(warnings),
            max_bytes=ceiling,
        )

    # --- Режим целевого веса (Target size) ---------------------------------------
    target = max(MIN_TARGET_BYTES, int(options.target_bytes))

    if fmt in ("jpeg", "webp"):
        if precomputed_top is not None:
            top_data, top_exif = precomputed_top
        else:
            top_data, top_exif = _encode_once(
                work, fmt, MAX_AUTO_QUALITY, source_exif=exif_arg, strip_metadata=strip, cancel=cancel
            )
        ceiling = len(top_data)
        if len(top_data) <= target:
            return PhotoExportResult(
                data=top_data,
                fmt=fmt,
                width=work.width(),
                height=work.height(),
                quality=MAX_AUTO_QUALITY,
                size_bytes=len(top_data),
                downscaled=False,
                fits_target=True,
                exif_preserved=top_exif,
                warning=" ".join(warnings),
                max_bytes=ceiling,
            )

        min_data, min_exif = _encode_once(
            work, fmt, MIN_AUTO_QUALITY, source_exif=exif_arg, strip_metadata=strip, cancel=cancel
        )
        if len(min_data) <= target:
            found = _binary_search_quality(
                work,
                fmt,
                target,
                lo=MIN_AUTO_QUALITY,
                hi=MAX_AUTO_QUALITY - 1,
                source_exif=exif_arg,
                strip_metadata=strip,
                cancel=cancel,
            )
            best_data, best_q, best_exif = found if found is not None else (min_data, MIN_AUTO_QUALITY, min_exif)
            return PhotoExportResult(
                data=best_data,
                fmt=fmt,
                width=work.width(),
                height=work.height(),
                quality=best_q,
                size_bytes=len(best_data),
                downscaled=False,
                fits_target=True,
                exif_preserved=best_exif,
                warning=" ".join(warnings),
                max_bytes=ceiling,
            )

        # Даже на минимальном разумном качестве не влезаем -> уменьшаем разрешение
        cur_w, cur_h = work.width(), work.height()
        cur_img = work
        cur_data, cur_exif = min_data, min_exif
        for _ in range(8):
            _check_cancel(cancel)
            ratio = math.sqrt(target / max(1, len(cur_data))) * 0.90
            ratio = min(0.85, max(0.35, ratio))
            next_w = max(MIN_DOWNSCALE_SIDE, round(cur_w * ratio))
            next_h = max(MIN_DOWNSCALE_SIDE, round(cur_h * ratio))
            if next_w == cur_w and next_h == cur_h:
                break
            cur_w, cur_h = next_w, next_h
            cur_img = _scale_image(work, cur_w, cur_h, cancel=cancel)
            cur_data, cur_exif = _encode_once(
                cur_img, fmt, MIN_AUTO_QUALITY, source_exif=exif_arg, strip_metadata=strip, cancel=cancel
            )
            if len(cur_data) <= target:
                found = _binary_search_quality(
                    cur_img,
                    fmt,
                    target,
                    lo=MIN_AUTO_QUALITY,
                    hi=88,
                    source_exif=exif_arg,
                    strip_metadata=strip,
                    cancel=cancel,
                )
                best_data, best_q, best_exif = found if found is not None else (cur_data, MIN_AUTO_QUALITY, cur_exif)
                warnings.append(f"Resolution reduced to {cur_w} × {cur_h} to fit the target size.")
                return PhotoExportResult(
                    data=best_data,
                    fmt=fmt,
                    width=cur_img.width(),
                    height=cur_img.height(),
                    quality=best_q,
                    size_bytes=len(best_data),
                    downscaled=True,
                    fits_target=True,
                    exif_preserved=best_exif,
                    warning=" ".join(warnings),
                    max_bytes=ceiling,
                )

        warnings.append("Could not fit the target size even at minimum quality and size.")
        return PhotoExportResult(
            data=cur_data,
            fmt=fmt,
            width=cur_img.width(),
            height=cur_img.height(),
            quality=MIN_AUTO_QUALITY,
            size_bytes=len(cur_data),
            downscaled=cur_img.size() != work.size(),
            fits_target=False,
            exif_preserved=cur_exif,
            warning=" ".join(warnings),
            max_bytes=ceiling,
        )

    # --- Target size для PNG (lossless) ------------------------------------------
    if precomputed_top is not None:
        png_data = precomputed_top[0]
    else:
        png_data, _ = _encode_once(work, "png", None, source_exif=None, strip_metadata=True, cancel=cancel)
    ceiling = len(png_data)
    if len(png_data) <= target:
        return PhotoExportResult(
            data=png_data,
            fmt="png",
            width=work.width(),
            height=work.height(),
            quality=None,
            size_bytes=len(png_data),
            downscaled=False,
            fits_target=True,
            exif_preserved=False,
            warning=" ".join(warnings),
            max_bytes=ceiling,
        )

    cur_w, cur_h = work.width(), work.height()
    cur_img = work
    cur_data = png_data
    for _ in range(8):
        _check_cancel(cancel)
        ratio = math.sqrt(target / max(1, len(cur_data))) * 0.88
        ratio = min(0.85, max(0.35, ratio))
        next_w = max(MIN_DOWNSCALE_SIDE, round(cur_w * ratio))
        next_h = max(MIN_DOWNSCALE_SIDE, round(cur_h * ratio))
        if next_w == cur_w and next_h == cur_h:
            break
        cur_w, cur_h = next_w, next_h
        cur_img = _scale_image(work, cur_w, cur_h, cancel=cancel)
        cur_data, _ = _encode_once(cur_img, "png", None, source_exif=None, strip_metadata=True, cancel=cancel)
        if len(cur_data) <= target:
            warnings.append(
                f"PNG is lossless — resized to {cur_w} × {cur_h}. Switch to WebP or JPEG to keep full resolution."
            )
            return PhotoExportResult(
                data=cur_data,
                fmt="png",
                width=cur_img.width(),
                height=cur_img.height(),
                quality=None,
                size_bytes=len(cur_data),
                downscaled=True,
                fits_target=True,
                exif_preserved=False,
                warning=" ".join(warnings),
                max_bytes=ceiling,
            )

    warnings.append("PNG could not fit the target size. Switch to WebP or JPEG for smaller files.")
    return PhotoExportResult(
        data=cur_data,
        fmt="png",
        width=cur_img.width(),
        height=cur_img.height(),
        quality=None,
        size_bytes=len(cur_data),
        downscaled=cur_img.size() != work.size(),
        fits_target=False,
        exif_preserved=False,
        warning=" ".join(warnings),
        max_bytes=ceiling,
    )


def measure_format_ceiling(
    image: QImage,
    fmt: str,
    width: int,
    height: int,
    *,
    source_exif: bytes | None = None,
    strip_metadata: bool = True,
    has_alpha: bool = False,
    cancel: threading.Event | None = None,
) -> tuple[bytes, bool]:
    """Посчитать максимальный реальный размер файла для (fmt, width, height) (q=95 или lossless PNG)."""
    work = _scale_image(image, width, height, cancel=cancel)
    if fmt == "jpeg" and has_alpha:
        work = _flatten_alpha_for_jpeg(work)
    exif_arg = source_exif if (not strip_metadata and fmt in ("jpeg", "webp")) else None
    strip = strip_metadata or exif_arg is None
    q = None if fmt == "png" else MAX_AUTO_QUALITY
    return _encode_once(work, fmt, q, source_exif=exif_arg, strip_metadata=strip, cancel=cancel)


def suggest_export_path(src: Path, fmt: str, *, suffix: str = "_export") -> Path:
    """Подобрать свободное имя копии рядом с исходным файлом."""
    ext = FORMAT_EXTS.get(fmt.lower(), ".jpg")
    stem = f"{src.stem}{suffix}"
    n = 1
    while True:
        name = stem if n == 1 else f"{stem} {n}"
        candidate = src.with_name(f"{name}{ext}")
        if not candidate.exists():
            return candidate
        n += 1


def write_export_bytes(dst: Path, data: bytes) -> None:
    """Атомарно записать байты экспорта в целевой файл."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".silven-export-", suffix=".tmp", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        os.close(fd)
        tmp_path.write_bytes(data)
        os.replace(tmp_path, dst)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
