"""Обработка масок и границ в рабочем потоке. Зависимости нужны только инструментам."""
from __future__ import annotations

from PySide6.QtCore import QPointF
from PySide6.QtGui import QImage, QPainterPath


def _libraries():
    # Попиксельным операциям не нужен пул потоков BLAS. Настройку пользователя сохраняем.
    import os
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    import numpy as np
    import cv2
    return np, cv2


def _pixels(image, np):
    return np.frombuffer(image.bits(), np.uint8).reshape(image.height(), image.width(), 4)


# Adapted from PhotoCraft 0.24.6, crates/algo/src/{selection,erase,magnetic}.rs.
# Copyright (c) 2026 ArtCraft Team and the PhotoCraft contributors.
# MIT license: silven/assets/PhotoCraft-LICENSE.txt.
def _distance(pixels, key, np):
    r, g, b = (np.subtract(pixels[..., c], key[c], dtype=np.int16) for c in range(3))
    hi = np.maximum(np.maximum(r, g), np.maximum(b, 0))
    lo = np.minimum(np.minimum(r, g), np.minimum(b, 0))
    opaque = (pixels[..., 3] == 255) & (key[3] == 255)
    return np.where(opaque, hi - lo, np.maximum(hi, -lo))


def _matching_pixels(pixels, key, limit, cv2):
    # The channel bounds are sufficient for translucent pixels. For opaque
    # pairs also bound the spread between the largest and smallest RGB deltas.
    if limit == 255:
        return cv2.inRange(pixels, (0, 0, 0, 1), (255, 255, 255, 255))
    low = tuple(max(int(value) - limit, int(i == 3)) for i, value in enumerate(key))
    high = tuple(min(int(value) + limit, 255) for value in key)
    matches = cv2.inRange(pixels, low, high)
    if not limit or key[3] != 255 or all(value == 255 for value in key[:3]) or not any(key[:3]):
        return matches
    red, green, blue, alpha = cv2.split(pixels)
    r = cv2.subtract(red, int(key[0]), dtype=cv2.CV_16S)
    g = cv2.subtract(green, int(key[1]), dtype=cv2.CV_16S)
    b = cv2.subtract(blue, int(key[2]), dtype=cv2.CV_16S)
    spread = cv2.max(cv2.max(r, g), b) - cv2.min(cv2.min(r, g), b)
    matches[(alpha == 255) & (spread > limit)] = 0
    return matches


def _rasterize_clip_mask(clip_path, width, height, np):
    if clip_path is None or clip_path.isEmpty():
        return None
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter

    mask_img = QImage(width, height, QImage.Format_Grayscale8)
    if mask_img.isNull():
        return None
    mask_img.fill(0)
    with QPainter(mask_img) as painter:
        painter.fillPath(clip_path, Qt.white)
    arr = np.frombuffer(mask_img.constBits(), np.uint8).reshape(height, mask_img.bytesPerLine())[:, :width]
    return arr.copy()


def _color_mask(
    rgba,
    seed,
    tolerance,
    contiguous,
    cancel,
    np,
    cv2,
    *,
    smooth,
    allow_transparent_seed=False,
    clip_mask=None,
):
    if clip_mask is not None and not clip_mask[seed.y(), seed.x()]:
        return None
    key = rgba[seed.y(), seed.x()].copy()
    limit = round(255 * (max(0, min(100, tolerance)) / 100) ** 2)
    height, width = rgba.shape[:2]

    if not key[3]:
        if not allow_transparent_seed:
            return None
        marks = np.empty((height, width), np.uint8)
        for y in range(0, height, 128):
            if cancel and cancel.is_set():
                return None
            marks[y:y + 128] = np.where(rgba[y:y + 128, :, 3] <= limit, 255, 0).astype(np.uint8)
        if clip_mask is not None:
            marks &= np.where(clip_mask > 0, 255, 0).astype(np.uint8)
        if cancel and cancel.is_set():
            return None
        if contiguous:
            cv2.floodFill(marks, None, (seed.x(), seed.y()), 2, flags=4)
            marks = cv2.inRange(marks, 2, 2)
        if cancel and cancel.is_set():
            return None
        if smooth:
            # Приём PhotoCraft (paint.rs): 8-соседняя полупрозрачная кайма получает покрытие 1 - α.
            ring = cv2.subtract(cv2.dilate(marks, np.ones((3, 3), np.uint8)), marks)
            if clip_mask is not None:
                ring &= np.where(clip_mask > 0, 255, 0).astype(np.uint8)
            yy, xx = np.nonzero(ring)
            if len(xx):
                edge_a = rgba[yy, xx, 3]
                marks[yy, xx] = (255 - edge_a).astype(np.uint8)
        return marks

    marks = np.empty((height, width), np.uint8)
    for y in range(0, height, 128):
        if cancel and cancel.is_set():
            return None
        marks[y:y + 128] = _matching_pixels(rgba[y:y + 128], key, limit, cv2)
    if clip_mask is not None:
        marks &= np.where(clip_mask > 0, 255, 0).astype(np.uint8)
    if cancel and cancel.is_set():
        return None
    if contiguous:
        cv2.floodFill(marks, None, (seed.x(), seed.y()), 2, flags=4)
        marks = cv2.inRange(marks, 2, 2)
    if cancel and cancel.is_set():
        return None
    if not smooth or not limit or limit == 255:
        return marks

    # Only the outer ring gets partial coverage. Never propagate the fringe.
    ring = cv2.subtract(cv2.dilate(marks, np.ones((3, 3), np.uint8)), marks)
    if clip_mask is not None:
        ring &= np.where(clip_mask > 0, 255, 0).astype(np.uint8)
    for y in range(0, height, 128):
        if cancel and cancel.is_set():
            return None
        yy, xx = np.nonzero(ring[y:y + 128])
        if not len(xx):
            continue
        yy += y
        edge = rgba[yy, xx]
        over = np.maximum(_distance(edge, key, np) - limit, 0)
        alpha = np.minimum(edge[:, 3], key[3]).astype(np.int32)
        coverage = ((np.maximum(216 - over, 0) * alpha + 108) // 216).astype(np.uint8)
        # Preserve isolated one-pixel strokes between two background samples.
        for dx, dy in ((1, 0), (0, 1)):
            a = rgba[np.maximum(yy - dy, 0), np.maximum(xx - dx, 0)]
            b = rgba[np.minimum(yy + dy, height - 1), np.minimum(xx + dx, width - 1)]
            thin = ((_distance(a, key, np) <= limit) & (_distance(b, key, np) <= limit)
                    & (a[:, 3] == key[3]) & (b[:, 3] == key[3]) & (over > 32))
            coverage[thin] = 0
        marks[yy, xx] = coverage
    return marks


def _rgb_tuple(color) -> tuple[int, int, int]:
    if hasattr(color, "red"):
        return int(color.red()), int(color.green()), int(color.blue())
    return int(color[0]), int(color[1]), int(color[2])


def _set_lum_clip(tr: float, tg: float, tb: float, lum_dst, np):
    """Формула BlendMode::Color (ISO 32000-1 / PhotoCraft paint.rs): SetLum(cs, Lum(cb)) + ClipColor."""
    lum_t = 0.30 * tr + 0.59 * tg + 0.11 * tb
    d = lum_dst - lum_t
    r = tr + d
    g = tg + d
    b = tb + d
    lo = np.minimum(np.minimum(r, g), b)
    hi = np.maximum(np.maximum(r, g), b)

    low_mask = lo < 0.0
    if np.any(low_mask):
        denom = np.where(low_mask, np.maximum(lum_dst - lo, 1e-6), 1.0)
        scale = np.where(low_mask, lum_dst / denom, 1.0)
        r = np.where(low_mask, lum_dst + (r - lum_dst) * scale, r)
        g = np.where(low_mask, lum_dst + (g - lum_dst) * scale, g)
        b = np.where(low_mask, lum_dst + (b - lum_dst) * scale, b)

    hi_mask = hi > 1.0
    if np.any(hi_mask):
        denom = np.where(hi_mask, np.maximum(hi - lum_dst, 1e-6), 1.0)
        scale = np.where(hi_mask, (1.0 - lum_dst) / denom, 1.0)
        r = np.where(hi_mask, lum_dst + (r - lum_dst) * scale, r)
        g = np.where(hi_mask, lum_dst + (g - lum_dst) * scale, g)
        b = np.where(hi_mask, lum_dst + (b - lum_dst) * scale, b)

    return np.clip(r, 0.0, 1.0), np.clip(g, 0.0, 1.0), np.clip(b, 0.0, 1.0)


def flood_fill(
    image,
    seed,
    color,
    tolerance,
    *,
    opacity=1.0,
    contiguous=True,
    clip_path=None,
    cancel=None,
):
    """Заливка (Paint Bucket) по допуску с поддержкой прозрачного seed и клипинга по выделению."""
    if not image.rect().contains(seed) or (cancel and cancel.is_set()):
        return QImage()
    np, cv2 = _libraries()
    out = image.convertToFormat(QImage.Format_RGBA8888)
    rgba = _pixels(out, np)
    clip_mask = _rasterize_clip_mask(clip_path, out.width(), out.height(), np)
    mask = _color_mask(
        rgba, seed, tolerance, contiguous, cancel, np, cv2,
        smooth=True, allow_transparent_seed=True, clip_mask=clip_mask,
    )
    if mask is None:
        return QImage()
    sr, sg, sb = _rgb_tuple(color)
    op = max(0.0, min(1.0, float(opacity)))
    if op <= 0.0:
        return QImage()
    for y in range(0, out.height(), 128):
        if cancel and cancel.is_set():
            return QImage()
        chunk = rgba[y:y + 128]
        m = mask[y:y + 128]
        if not np.any(m):
            continue
        a_s = (m.astype(np.float32) * (op / 255.0))
        ab = chunk[:, :, 3].astype(np.float32) * (1.0 / 255.0)
        inv_as = 1.0 - a_s
        ao = a_s + ab * inv_as
        safe_ao = np.where(ao > 1e-6, ao, 1.0)
        w_b = (ab * inv_as) / safe_ao
        w_s = a_s / safe_ao
        for c, sc in enumerate((sr, sg, sb)):
            blended = chunk[:, :, c].astype(np.float32) * w_b + sc * w_s
            chunk[:, :, c] = np.where(ao > 1e-6, np.clip(np.rint(blended), 0, 255), 0).astype(np.uint8)
        chunk[:, :, 3] = np.clip(np.rint(ao * 255.0), 0, 255).astype(np.uint8)
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def recolor_region(
    image,
    seed,
    color,
    tolerance,
    *,
    opacity=1.0,
    contiguous=True,
    mode="color",
    clip_path=None,
    cancel=None,
):
    """Локальная магическая замена цвета: mode='color' (сохранение теней/бликов) или 'flat' (прямая замена)."""
    if not image.rect().contains(seed) or (cancel and cancel.is_set()):
        return QImage()
    np, cv2 = _libraries()
    out = image.convertToFormat(QImage.Format_RGBA8888)
    rgba = _pixels(out, np)
    clip_mask = _rasterize_clip_mask(clip_path, out.width(), out.height(), np)
    mask = _color_mask(
        rgba, seed, tolerance, contiguous, cancel, np, cv2,
        smooth=True, allow_transparent_seed=False, clip_mask=clip_mask,
    )
    if mask is None:
        return QImage()
    sr, sg, sb = _rgb_tuple(color)
    tr, tg, tb = sr / 255.0, sg / 255.0, sb / 255.0
    op = max(0.0, min(1.0, float(opacity)))
    if op <= 0.0:
        return QImage()
    for y in range(0, out.height(), 128):
        if cancel and cancel.is_set():
            return QImage()
        chunk = rgba[y:y + 128]
        m = mask[y:y + 128]
        active = (m > 0) & (chunk[:, :, 3] > 0)
        if not np.any(active):
            continue
        k = (m[active].astype(np.float32) * (op / 255.0))
        px = chunk[active]
        r0 = px[:, 0].astype(np.float32) * (1.0 / 255.0)
        g0 = px[:, 1].astype(np.float32) * (1.0 / 255.0)
        b0 = px[:, 2].astype(np.float32) * (1.0 / 255.0)
        if mode == "flat":
            nr, ng, nb = tr, tg, tb
        else:
            lum_dst = 0.30 * r0 + 0.59 * g0 + 0.11 * b0
            nr, ng, nb = _set_lum_clip(tr, tg, tb, lum_dst, np)
        inv_k = 1.0 - k
        px[:, 0] = np.clip(np.rint((r0 * inv_k + nr * k) * 255.0), 0, 255).astype(np.uint8)
        px[:, 1] = np.clip(np.rint((g0 * inv_k + ng * k) * 255.0), 0, 255).astype(np.uint8)
        px[:, 2] = np.clip(np.rint((b0 * inv_k + nb * k) * 255.0), 0, 255).astype(np.uint8)
        chunk[active] = px
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def erase_background(image, seed, tolerance, *, cancel=None, contiguous=True):
    if not image.rect().contains(seed) or (cancel and cancel.is_set()):
        return QImage()
    np, cv2 = _libraries()
    out = image.convertToFormat(QImage.Format_RGBA8888)
    rgba = _pixels(out, np)
    mask = _color_mask(rgba, seed, tolerance, contiguous, cancel, np, cv2, smooth=True)
    if mask is None:
        return QImage()
    for y in range(0, out.height(), 128):
        if cancel and cancel.is_set():
            return QImage()
        pixels = rgba[y:y + 128]
        alpha = pixels[:, :, 3]
        keep = 255 - mask[y:y + 128]
        alpha[:] = (alpha.astype(np.uint16) * keep + 127) // 255
        # Conversion to premultiplied ARGB clears RGB where alpha is zero.
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def selection_outline(path, transform, width, height):
    """Visible selection border only. The original path remains pixel-exact."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter

    np, cv2 = _libraries()
    mask = QImage(width + 4, height + 4, QImage.Format_Grayscale8)
    if mask.isNull():
        return QImage()
    mask.fill(0)
    with QPainter(mask) as painter:
        painter.translate(2, 2)
        painter.setTransform(transform, True)
        painter.fillPath(path, Qt.white)
    pixels = np.frombuffer(mask.constBits(), np.uint8).reshape(mask.height(), mask.bytesPerLine())[:, :mask.width()]
    border = cv2.morphologyEx(pixels, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    result = QImage(mask.size(), QImage.Format_ARGB32_Premultiplied)
    if result.isNull():
        return result
    result.fill(0)
    out = np.frombuffer(result.bits(), np.uint32).reshape(mask.height(), mask.width())
    y, x = np.nonzero(cv2.dilate(border, np.ones((2, 2), np.uint8)))
    out[y, x] = 0xff000000
    y, x = np.nonzero(border)
    light = ((x + y) % 8) < 4
    out[y[light], x[light]] = 0xffffffff
    return result


def wand_selection(image, seed, tolerance, *, cancel, contiguous=True):
    path = QPainterPath()
    if not image.rect().contains(seed) or cancel.is_set():
        return path
    np, cv2 = _libraries()
    # Red and blue are interchangeable for the distance metric.
    src = image if image.format() in (QImage.Format_RGB32, QImage.Format_ARGB32, QImage.Format_RGBA8888) else image.convertToFormat(QImage.Format_RGBA8888)
    pixels = np.ndarray((src.height(), src.width(), 4), np.uint8, buffer=src.constBits(),
                        strides=(src.bytesPerLine(), 4, 1))
    mask = _color_mask(pixels, seed, tolerance, contiguous, cancel, np, cv2, smooth=False)
    if mask is None:
        return path
    # Merge identical scan lines; preserve holes and disconnected islands.
    # Non-overlapping horizontal spans need no repeated QRegion unions.
    top = count = 0
    for y in range(1, len(mask) + 1):
        if cancel.is_set():
            return QPainterPath()
        if y < len(mask) and np.array_equal(mask[top], mask[y]):
            continue
        row = mask[top]
        ends = np.flatnonzero(row[:-1] != row[1:]) + 1
        runs = ends.tolist()
        if row[0]:
            runs.insert(0, 0)
        if row[-1]:
            runs.append(len(row))
        count += len(runs) // 2
        if count > 50000:
            return "Too many color regions. Try Local or reduce the tolerance."
        for left, right in zip(runs[::2], runs[1::2]):
            path.addRect(left, top, right - left, y - top)
        top = y
    return path


def _simplify_rdp(pts, eps: float = 0.4, max_span: float = 12.0):
    """Упрощение ломаной Ramer–Douglas–Peucker с ограничением длины звена."""
    if len(pts) <= 2:
        return pts
    eps2 = eps * eps
    max_span2 = max_span * max_span
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a <= 1:
            continue
        ax, ay = pts[a]
        bx, by = pts[b]
        vx, vy = bx - ax, by - ay
        vlen2 = vx * vx + vy * vy
        best_i = -1
        best_d2 = eps2
        for i in range(a + 1, b):
            px, py = pts[i]
            if vlen2 > 1e-9:
                t = ((px - ax) * vx + (py - ay) * vy) / vlen2
                if t < 0.0:
                    t = 0.0
                elif t > 1.0:
                    t = 1.0
                dx = px - (ax + t * vx)
                dy = py - (ay + t * vy)
            else:
                dx = px - ax
                dy = py - ay
            d2 = dx * dx + dy * dy
            if d2 > best_d2:
                best_d2 = d2
                best_i = i
        if best_i >= 0:
            keep[best_i] = True
            stack.append((a, best_i))
            stack.append((best_i, b))
        elif vlen2 > max_span2:
            mid = (a + b) // 2
            keep[mid] = True
            stack.append((a, mid))
            stack.append((mid, b))
    return [p for p, k in zip(pts, keep) if k]


def _trace_live_wire(pixels, start_pt, end_pt, radius: int, cancel, np, cv2) -> QPainterPath:
    """2D live-wire (Mortensen & Barrett / PhotoCraft magnetic.rs): 8-связный A* по полю градиентов."""
    import heapq
    import math

    path = QPainterPath()
    ih, iw = pixels.shape[:2]
    ax, ay = float(start_pt.x()), float(start_pt.y())
    bx, by = float(end_pt.x()), float(end_pt.y())
    seg_len = math.hypot(bx - ax, by - ay)
    if seg_len < 1.5:
        path.moveTo(start_pt)
        path.lineTo(end_pt)
        return path

    rad = float(max(6, min(48, radius)))
    x0 = max(0, int(math.floor(min(ax, bx) - rad)) - 2)
    y0 = max(0, int(math.floor(min(ay, by) - rad)) - 2)
    x1 = min(iw, int(math.ceil(max(ax, bx) + rad)) + 3)
    y1 = min(ih, int(math.ceil(max(ay, by) + rad)) + 3)
    roi = pixels[y0:y1, x0:x1]
    rh, rw = roi.shape[:2]
    if rh < 2 or rw < 2:
        path.moveTo(start_pt)
        path.lineTo(end_pt)
        return path

    # Для очень больших сегментов (> 280 px) уменьшаем ROI, чтобы поиск всегда укладывался в ~15 мс.
    ds = 1.0
    max_side = max(rw, rh)
    if max_side > 280:
        ds = max_side / 280.0
        nw = max(4, int(round(rw / ds)))
        nh = max(4, int(round(rh / ds)))
        work = cv2.resize(roi, (nw, nh), interpolation=cv2.INTER_AREA)
    else:
        work = roi
    h, w = work.shape[:2]

    gx = cv2.Sobel(work, cv2.CV_32F, 1, 0, scale=1 / 1020)
    gy = cv2.Sobel(work, cv2.CV_32F, 0, 1, scale=1 / 1020)
    strength = np.minimum(np.sqrt(gx * gx + gy * gy), 1.0)
    field = strength.max(axis=2)
    ch = strength.argmax(axis=2)
    yy_idx, xx_idx = np.indices((h, w))
    sx = gx[yy_idx, xx_idx, ch]
    sy = gy[yy_idx, xx_idx, ch]
    grad_mag = np.hypot(sx, sy)

    # Non-maximum suppression (ridge) + субпиксельный сдвиг по параболе
    dx_q = (np.sign(sx) * (np.abs(sx) >= 0.4142 * np.abs(sy))).astype(np.int32)
    dy_q = (np.sign(sy) * (np.abs(sy) >= 0.4142 * np.abs(sx))).astype(np.int32)
    before = field[(yy_idx - dy_q).clip(0, h - 1), (xx_idx - dx_q).clip(0, w - 1)]
    after = field[(yy_idx + dy_q).clip(0, h - 1), (xx_idx + dx_q).clip(0, w - 1)]
    ridge = (field >= 0.1) & (field >= before) & (field >= after)
    denom = before - 2.0 * field + after
    shift = np.divide(
        0.5 * (before - after), denom, out=np.zeros_like(field), where=ridge & (denom < -1e-6),
    ).clip(-0.5, 0.5)
    off_x = np.where(ridge, shift * dx_q, 0.0)
    off_y = np.where(ridge, shift * dy_q, 0.0)

    # Касательная вдоль края (единичный вектор, перпендикулярный градиенту)
    has_dir = (field >= 0.05) & (grad_mag > 1e-6)
    safe_mag = np.where(has_dir, grad_mag, 1.0)
    tx_arr = np.where(has_dir, sy / safe_mag, 0.0)
    ty_arr = np.where(has_dir, -sx / safe_mag, 0.0)

    # Бонус внешнему силуэту объекта (гладкий фон с одной стороны или граница альфы)
    smooth_f = cv2.boxFilter(field, -1, (5, 5))
    side_a = smooth_f[(yy_idx - 3 * dy_q).clip(0, h - 1), (xx_idx - 3 * dx_q).clip(0, w - 1)]
    side_b = smooth_f[(yy_idx + 3 * dy_q).clip(0, h - 1), (xx_idx + 3 * dx_q).clip(0, w - 1)]
    one_side_flat = ((np.minimum(side_a, side_b) <= 0.08) & (field >= 0.1)).astype(np.float32)

    alpha = work[:, :, 3]
    if int(alpha.min()) < 220:
        k3 = np.ones((3, 3), np.uint8)
        a_min = cv2.erode(alpha, k3)
        a_max = cv2.dilate(alpha, k3)
        alpha_edge = ((a_min < 48) & (a_max > 80)).astype(np.float32)
    else:
        alpha_edge = 0.0

    # Коридор расстояний до прямой хорды (start -> end) в координатах work
    sax = (ax - x0) / ds
    say = (ay - y0) / ds
    sbx = (bx - x0) / ds
    sby = (by - y0) / ds
    rad_w = rad / ds + 1.5
    vx, vy = sbx - sax, sby - say
    vlen2 = max(1e-6, vx * vx + vy * vy)
    px_c = xx_idx.astype(np.float32) + 0.5
    py_c = yy_idx.astype(np.float32) + 0.5
    t_proj = (((px_c - sax) * vx + (py_c - say) * vy) / vlen2).clip(0.0, 1.0)
    dist_guide = np.hypot(px_c - (sax + t_proj * vx), py_c - (say + t_proj * vy))

    good = ((field - 0.1) / 0.1).clip(0.0, 1.0) * (0.6 + 0.4 * field)
    centre = np.where(ridge, 0.0, 1.0).astype(np.float32)
    pull = np.minimum(1.0, dist_guide / max(1.0, rad_w))
    raw_cost = (
        0.43 * centre
        + 0.43 * (1.0 - good)
        + 0.02
        + 0.24 * pull
        - 0.18 * one_side_flat
        - 0.22 * alpha_edge
    )
    node = np.where(dist_guide <= rad_w, np.maximum(0.02, raw_cost), np.inf).astype(np.float32)

    sx_i = max(0, min(w - 1, int(math.floor(sax))))
    sy_i = max(0, min(h - 1, int(math.floor(say))))
    gx_i = max(0, min(w - 1, int(math.floor(sbx))))
    gy_i = max(0, min(h - 1, int(math.floor(sby))))
    start_idx = sy_i * w + sx_i
    goal_idx = gy_i * w + gx_i
    node[sy_i, sx_i] = 0.02
    node[gy_i, gx_i] = 0.02

    node_flat = node.ravel().tolist()
    tx_flat = tx_arr.ravel().tolist()
    ty_flat = ty_arr.ravel().tolist()

    n_cells = w * h
    inf = float("inf")
    g_dist = [inf] * n_cells
    parent = [-1] * n_cells
    g_dist[start_idx] = 0.0

    # 8 соседей: (dx, dy, step_len, lx, ly)
    sq2 = 1.41421356
    inv_sq2 = 0.70710678
    dirs = (
        (1, 0, 1.0, 1.0, 0.0),
        (1, 1, sq2, inv_sq2, inv_sq2),
        (0, 1, 1.0, 0.0, 1.0),
        (-1, 1, sq2, -inv_sq2, inv_sq2),
        (-1, 0, 1.0, -1.0, 0.0),
        (-1, -1, sq2, -inv_sq2, -inv_sq2),
        (0, -1, 1.0, 0.0, -1.0),
        (1, -1, sq2, inv_sq2, -inv_sq2),
    )

    heap = [(0.02 * math.hypot(gx_i - sx_i, gy_i - sy_i), 0.0, start_idx)]
    steps_done = 0
    while heap:
        if (steps_done & 255) == 0 and cancel and cancel.is_set():
            return QPainterPath()
        steps_done += 1
        _f, d, cur = heapq.heappop(heap)
        if d > g_dist[cur]:
            continue
        if cur == goal_idx:
            break
        cx = cur % w
        cy = cur // w
        tpx = tx_flat[cur]
        tpy = ty_flat[cur]
        tp_has = (tpx != 0.0) or (tpy != 0.0)
        for ddx, ddy, slen, lx, ly in dirs:
            nx = cx + ddx
            ny = cy + ddy
            if nx < 0 or ny < 0 or nx >= w or ny >= h:
                continue
            nxt = ny * w + nx
            ncost = node_flat[nxt]
            if ncost == inf:
                continue
            tqx = tx_flat[nxt]
            tqy = ty_flat[nxt]
            if tp_has and (tqx != 0.0 or tqy != 0.0):
                dp = abs(tpx * lx + tpy * ly)
                dq = abs(tqx * lx + tqy * ly)
                dir_c = 1.0 - 0.5 * (dp + dq)
            else:
                dir_c = 0.6667
            nd = d + ncost * slen + 0.14 * dir_c
            if nd < g_dist[nxt]:
                g_dist[nxt] = nd
                parent[nxt] = cur
                h_est = 0.02 * math.hypot(gx_i - nx, gy_i - ny)
                heapq.heappush(heap, (nd + h_est, nd, nxt))

    if parent[goal_idx] == -1 and goal_idx != start_idx:
        path.moveTo(start_pt)
        path.lineTo(end_pt)
        return path

    cells = []
    cur = goal_idx
    while cur != -1 and len(cells) <= n_cells:
        cells.append(cur)
        if cur == start_idx:
            break
        cur = parent[cur]
    cells.reverse()

    ox_flat = off_x.ravel().tolist()
    oy_flat = off_y.ravel().tolist()
    pts = [
        (x0 + ((c % w) + 0.5 + ox_flat[c]) * ds, y0 + ((c // w) + 0.5 + oy_flat[c]) * ds)
        for c in cells
    ]
    pts[0] = (ax, ay)
    pts[-1] = (bx, by)
    pts = _simplify_rdp(pts, eps=0.5)
    for i, (px, py) in enumerate(pts):
        (path.lineTo if i else path.moveTo)(QPointF(px, py))
    return path


def trace_edges(image, points, radius, *, cancel, closed=True):
    """Ищем плавный контур: 2D live-wire для якорных сегментов (closed=False) и полоса DP для петли."""
    np, cv2 = _libraries()

    path = QPainterPath()
    if cancel.is_set() or len(points) < (3 if closed else 2):
        return path
    rgba = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    pixels = np.frombuffer(rgba.constBits(), np.uint8).reshape(image.height(), -1, 4)
    if not closed and len(points) == 2:
        return _trace_live_wire(pixels, points[0], points[1], int(radius), cancel, np, cv2)
    radius = max(1, min(32, int(radius)))
    xy = np.array([(p.x(), p.y()) for p in points], np.float32)
    lengths = np.r_[0., np.cumsum(np.linalg.norm(np.diff(xy, axis=0), axis=1))]
    if lengths[-1] < 2:
        return path
    steps = np.linspace(0, lengths[-1], min(12000, max(3, int(lengths[-1] / max(1, radius / 5)))))
    line = np.column_stack([np.interp(steps, lengths, c) for c in xy.T]).astype(np.float32)
    tangent = np.gradient(line, axis=0)
    normal = tangent[:, ::-1] * np.array([-1, 1], np.float32)
    normal /= np.maximum(.001, np.linalg.norm(normal, axis=1, keepdims=True))
    offsets = np.arange(-radius, radius + 1, dtype=np.float32)
    grid = line[:, None, :] + normal[:, None, :] * offsets[None, :, None]
    # Выборка полосы вместо градиентов по всему изображению.
    grid[:, :, 0] = grid[:, :, 0].clip(0, image.width() - 1)
    grid[:, :, 1] = grid[:, :, 1].clip(0, image.height() - 1)
    # Sample the original Sobel field in small tiles along the guide. Computing
    # gradients after straightening the strip would distort diagonal edges.
    score = np.empty(grid.shape[:2], np.float32)
    batch = max(8, int(192 / max(1, steps[1])))
    for start in range(0, len(grid), batch):
        if cancel.is_set():
            return path
        band = grid[start:start + batch]
        x, y = band.astype(np.int32).transpose(2, 0, 1)
        x0, y0 = max(0, int(x.min()) - 3), max(0, int(y.min()) - 3)
        tile = pixels[y0:int(y.max()) + 4, x0:int(x.max()) + 4]
        x -= x0
        y -= y0
        gx = cv2.Sobel(tile, cv2.CV_32F, 1, 0, scale=1 / 1020)
        gy = cv2.Sobel(tile, cv2.CV_32F, 0, 1, scale=1 / 1020)
        strength = np.minimum(np.sqrt(gx * gx + gy * gy), 1)
        field = strength.max(axis=2)
        th, tw = tile.shape[:2]
        smooth_f = cv2.boxFilter(field, -1, (5, 5))
        channel = strength[y, x].argmax(axis=2)
        sx, sy = gx[y, x, channel], gy[y, x, channel]
        dx = (np.sign(sx) * (abs(sx) >= .4142 * abs(sy))).astype(np.int32)
        dy = (np.sign(sy) * (abs(sy) >= .4142 * abs(sx))).astype(np.int32)
        mag = field[y, x]
        before = field[(y - dy).clip(0, th - 1), (x - dx).clip(0, tw - 1)]
        after = field[(y + dy).clip(0, th - 1), (x + dx).clip(0, tw - 1)]
        ridge = (mag >= .1) & (mag >= before) & (mag >= after)
        denom = before - 2 * mag + after
        shift = np.divide(.5 * (before - after), denom, out=np.zeros_like(mag),
                          where=ridge & (denom < -1e-6)).clip(-.5, .5)
        nx, ny = normal[start:start + batch].T
        align = abs(sx * nx[:, None] + sy * ny[:, None]) / np.maximum(np.hypot(sx, sy), 1e-6)
        direction = np.where(mag >= .05, np.arccos(align.clip(0, 1)) * (4 / (3 * np.pi)), 2 / 3)
        good = ((mag - .1) / .1).clip(0, 1) * (.6 + .4 * mag)
        # Приоритет внешнему силуэту объекта (где хотя бы одна сторона края гладкая или прозрачная),
        # чтобы магнитное лассо не соскакивало на внутренние контрастные узоры и пустоту.
        side_a = smooth_f[(y - 4 * dy).clip(0, th - 1), (x - 4 * dx).clip(0, tw - 1)]
        side_b = smooth_f[(y + 4 * dy).clip(0, th - 1), (x + 4 * dx).clip(0, tw - 1)]
        one_side_flat = ((np.minimum(side_a, side_b) <= .08) & (mag >= .1)).astype(np.float32)
        alpha = tile[:, :, 3]
        if int(alpha.min()) < 220:
            k3 = np.ones((3, 3), np.uint8)
            a_min = cv2.erode(alpha, k3)
            a_max = cv2.dilate(alpha, k3)
            alpha_edge = ((a_min[y, x] < 48) & (a_max[y, x] > 80)).astype(np.float32)
            empty_void = (a_max[y, x] < 24).astype(np.float32)
        else:
            alpha_edge = 0.0
            empty_void = 0.0
        score[start:start + batch] = (
            .43 * ridge + .43 * good + .32 * one_side_flat + .45 * alpha_edge
            - .35 * empty_void - .14 * direction - .22 * abs(offsets) / (radius + 1.5)
        )
        band[:, :, 0] = np.where(ridge, x + x0 + .5 + shift * dx, band[:, :, 0])
        band[:, :, 1] = np.where(ridge, y + y0 + .5 + shift * dy, band[:, :, 1])
    # Dynamic programming along the stroke keeps the route in pointer order.
    jump = abs(offsets[:, None] - offsets)
    penalty = np.where(jump <= max(2, np.ceil(steps[1])), jump * .16, np.inf)
    parent = np.empty(score.shape, np.int16)
    for i in range(1, len(line)):
        if cancel.is_set():
            return path
        costs = score[i - 1] - penalty
        parent[i] = costs.argmax(axis=1)
        score[i] += costs.max(axis=1)
    j = int(score[-1].argmax())
    for i in range(len(line) - 1, -1, -1):
        line[i] = grid[i, j]
        if i:
            j = parent[i, j]
    if not closed:
        line[0], line[-1] = xy[0], xy[-1]
    for i, point in enumerate(line):
        (path.lineTo if i else path.moveTo)(QPointF(*point))
    if closed:
        path.closeSubpath()
    return path
