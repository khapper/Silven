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


def erase_background(image, seed, tolerance, *, cancel=None, contiguous=True):
    np, cv2 = _libraries()

    if not image.rect().contains(seed) or (cancel and cancel.is_set()):
        return QImage()
    out = image.convertToFormat(QImage.Format_RGBA8888)
    rgba = _pixels(out, np)
    key = rgba[seed.y(), seed.x()].copy()
    if not key[3]:
        return QImage()
    # Считаем расстояние полосами, чтобы не держать несколько float-копий всего фото.
    # Ограничиваем отклонение каждого канала. Мелкий шаг у начала шкалы
    # позволяет убрать шум JPEG, сохранив светлые детали рядом с фоном.
    t = max(0, min(100, tolerance)) / 100
    limit = round(255 * t * t)
    feather = min(12, limit // 3)
    alpha = rgba[:, :, 3]
    mask = np.empty(alpha.shape, np.uint8)
    for y in range(0, out.height(), 256):
        if cancel and cancel.is_set():
            return QImage()
        pixels = rgba[y:y + 256]
        diff = pixels[:, :, :3].astype(np.float32) - key[:3]
        distance = np.max(np.abs(diff), axis=2)
        mask[y:y + 256] = (distance <= limit) & (pixels[:, :, 3] > 0)
    if contiguous:
        cv2.floodFill(mask, None, (seed.x(), seed.y()), 2, flags=4)
        mask = (mask == 2).astype(np.uint8)
    if cancel and cancel.is_set():
        return QImage()
    # На внешнем крае снимаем примесь цвета фона. Нулевой допуск остаётся точным.
    if feather and limit < 255:
        border = cv2.dilate(mask, np.ones((3, 3), np.uint8)) - mask
        for y in range(0, out.height(), 256):
            if cancel and cancel.is_set():
                return QImage()
            pixels = rgba[y:y + 256]
            edge = border[y:y + 256].astype(bool)
            if not edge.any():
                continue
            colors = pixels[edge].astype(np.float32)
            delta = colors[:, :3] - key[:3]
            span = np.maximum(1, np.where(delta > 0, 255 - key[:3], key[:3]))
            keep = np.max(np.abs(delta) / span, axis=1)
            distance = np.max(np.abs(delta), axis=1)
            keep = np.maximum(keep, np.clip((distance - limit) / feather, 0, 1))
            keep = np.maximum(.5, keep)
            colors[:, :3] = key[:3] + delta / keep[:, None]
            colors[:, 3] *= keep
            pixels[edge] = np.clip(colors, 0, 255).astype(np.uint8)
    rgba[mask != 0] = 0
    return out.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def trace_edges(image, points, radius, *, cancel):
    """Ищем плавный контур в узкой полосе вдоль нарисованной линии."""
    np, cv2 = _libraries()

    path = QPainterPath()
    if cancel.is_set() or len(points) < 3:
        return path
    rgba = image.convertToFormat(QImage.Format_RGBA8888)
    pixels = _pixels(rgba, np)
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
    samples = pixels[grid[:, :, 1].astype(int), grid[:, :, 0].astype(int)]
    gradient = cv2.Sobel(samples, cv2.CV_32F, 1, 0, ksize=3)
    score = np.max(np.abs(gradient), axis=2).clip(0, 600) / 8 - np.abs(offsets) * 12 / radius
    # Штраф за скачок на соседнюю границу, в том числе на текстуру внутри объекта.
    penalty = abs(offsets[:, None] - offsets) * 5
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
    for i, point in enumerate(line):
        (path.lineTo if i else path.moveTo)(QPointF(*point))
    path.closeSubpath()
    return path
