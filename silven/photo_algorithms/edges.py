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


def _color_mask(rgba, seed, tolerance, contiguous, cancel, np, cv2, *, smooth):
    key = rgba[seed.y(), seed.x()].copy()
    if not key[3]:
        return None
    limit = round(255 * (max(0, min(100, tolerance)) / 100) ** 2)
    height, width = rgba.shape[:2]
    marks = np.empty((height, width), np.uint8)
    for y in range(0, height, 128):
        if cancel and cancel.is_set():
            return None
        marks[y:y + 128] = _matching_pixels(rgba[y:y + 128], key, limit, cv2)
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


def trace_edges(image, points, radius, *, cancel, closed=True):
    """Ищем плавный контур в узкой полосе вдоль нарисованной линии."""
    np, cv2 = _libraries()

    path = QPainterPath()
    if cancel.is_set() or len(points) < (3 if closed else 2):
        return path
    radius = max(1, min(32, int(radius)))
    rgba = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    pixels = np.frombuffer(rgba.constBits(), np.uint8).reshape(image.height(), -1, 4)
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
