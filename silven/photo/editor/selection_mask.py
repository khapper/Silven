"""Вспомогательная 8-битная маска покрытия выделения (0–255) для мягкого Magic Wand и операций с частичным покрытием."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath, QTransform


def _gray_array(img: QImage, np):
    """Вернуть view (h, w) uint8 на QImage.Format_Grayscale8 без учёта padding."""
    h, w = img.height(), img.width()
    return np.frombuffer(img.constBits(), np.uint8).reshape(h, img.bytesPerLine())[:, :w]


def _trim_gray(gray: QImage, origin: QPoint) -> SelectionMask | None:
    if gray.isNull() or gray.width() <= 0 or gray.height() <= 0:
        return None
    if gray.format() != QImage.Format_Grayscale8:
        gray = gray.convertToFormat(QImage.Format_Grayscale8)
    import numpy as np

    arr = _gray_array(gray, np)
    ys, xs = np.nonzero(arr)
    if len(xs) == 0:
        return None
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    if x0 == 0 and y0 == 0 and x1 == gray.width() and y1 == gray.height():
        out = gray.copy()
        out.setDevicePixelRatio(1.0)
        return SelectionMask(out, QPoint(origin))
    cropped = gray.copy(x0, y0, x1 - x0, y1 - y0)
    cropped.setDevicePixelRatio(1.0)
    return SelectionMask(cropped, QPoint(origin.x() + x0, origin.y() + y0))


@dataclass(frozen=True)
class SelectionMask:
    """Компактная 8-битная маска покрытия (0..255) в локальных координатах слоя."""

    image: QImage
    origin: QPoint

    def bounds(self) -> QRect:
        if self.image.isNull():
            return QRect()
        return QRect(self.origin, self.image.size())

    def is_empty(self) -> bool:
        return self.image.isNull() or self.image.width() <= 0 or self.image.height() <= 0

    def copy(self) -> SelectionMask:
        return SelectionMask(QImage(self.image), QPoint(self.origin))

    def translated(self, dx: int, dy: int) -> SelectionMask:
        return SelectionMask(self.image, QPoint(self.origin.x() + dx, self.origin.y() + dy))

    def at(self, x: int, y: int) -> int:
        lx = x - self.origin.x()
        ly = y - self.origin.y()
        if lx < 0 or ly < 0 or lx >= self.image.width() or ly >= self.image.height():
            return 0
        return int(self.image.pixelColor(lx, ly).red())

    def has_partial(self) -> bool:
        if self.is_empty():
            return False
        import numpy as np

        arr = _gray_array(self.image, np)
        return bool(np.any((arr > 0) & (arr < 255)))

    def alpha_image(self, target_rect: QRect) -> QImage:
        """Белый ARGB32_Premultiplied с альфа-каналом из маски покрытия (без повторного сглаживания)."""
        out = QImage(target_rect.size(), QImage.Format_ARGB32_Premultiplied)
        if out.isNull():
            return out
        out.setDevicePixelRatio(1.0)
        out.fill(Qt.transparent)
        inter = self.bounds().intersected(target_rect)
        if inter.isEmpty():
            return out
        import numpy as np

        src = _gray_array(self.image, np)
        sx0 = inter.x() - self.origin.x()
        sy0 = inter.y() - self.origin.y()
        dx0 = inter.x() - target_rect.x()
        dy0 = inter.y() - target_rect.y()
        h, w = inter.height(), inter.width()
        patch = src[sy0:sy0 + h, sx0:sx0 + w]
        dst = np.frombuffer(out.bits(), np.uint8).reshape(out.height(), out.bytesPerLine() // 4, 4)
        dst_view = dst[dy0:dy0 + h, dx0:dx0 + w]
        # Для premultiplied белого (255, 255, 255) при alpha=v все 4 байта равны v.
        dst_view[:, :, 0] = patch
        dst_view[:, :, 1] = patch
        dst_view[:, :, 2] = patch
        dst_view[:, :, 3] = patch
        return out

    def gray_array_for(self, target_rect: QRect, np):
        """Вернуть массив (h, w) uint8 покрытия, совмещённый с target_rect."""
        arr = np.zeros((target_rect.height(), target_rect.width()), dtype=np.uint8)
        inter = self.bounds().intersected(target_rect)
        if inter.isEmpty():
            return arr
        src = _gray_array(self.image, np)
        sx0 = inter.x() - self.origin.x()
        sy0 = inter.y() - self.origin.y()
        dx0 = inter.x() - target_rect.x()
        dy0 = inter.y() - target_rect.y()
        h, w = inter.height(), inter.width()
        arr[dy0:dy0 + h, dx0:dx0 + w] = src[sy0:sy0 + h, sx0:sx0 + w]
        return arr

    def to_path(self, threshold: int = 128) -> QPainterPath:
        """Построить QPainterPath по порогу покрытия (для контура marching ants и hit-testing)."""
        path = QPainterPath()
        if self.is_empty():
            return path
        import numpy as np

        arr = _gray_array(self.image, np)
        binary = arr >= threshold
        if not np.any(binary):
            if threshold > 1:
                binary = arr > 0
            if not np.any(binary):
                return path
        ox, oy = self.origin.x(), self.origin.y()
        top = 0
        h = len(binary)
        for y in range(1, h + 1):
            if y < h and np.array_equal(binary[top], binary[y]):
                continue
            row = binary[top]
            ends = np.flatnonzero(row[:-1] != row[1:]) + 1
            runs = ends.tolist()
            if row[0]:
                runs.insert(0, 0)
            if row[-1]:
                runs.append(len(row))
            for left, right in zip(runs[::2], runs[1::2]):
                path.addRect(ox + left, oy + top, right - left, y - top)
            top = y
        return path

    def transformed(self, transform: QTransform, clip_rect: QRect | None = None) -> SelectionMask | None:
        """Перенести, масштабировать или повернуть маску покрытия с сохранением мягких границ."""
        if self.is_empty():
            return None
        # Чистый целочисленный сдвиг не требует пересэмплирования (нулевое размытие).
        if (
            abs(transform.m11() - 1.0) < 1e-6
            and abs(transform.m22() - 1.0) < 1e-6
            and abs(transform.m12()) < 1e-6
            and abs(transform.m21()) < 1e-6
        ):
            dx, dy = transform.dx(), transform.dy()
            if abs(dx - round(dx)) < 1e-4 and abs(dy - round(dy)) < 1e-4:
                moved = self.translated(round(dx), round(dy))
                if clip_rect is None:
                    return moved
                inter = moved.bounds().intersected(clip_rect)
                if inter.isEmpty():
                    return None
                lx = inter.x() - moved.origin.x()
                ly = inter.y() - moved.origin.y()
                return _trim_gray(moved.image.copy(lx, ly, inter.width(), inter.height()), inter.topLeft())

        src_rect = QRectF(self.bounds())
        dst_rect = transform.mapRect(src_rect).toAlignedRect()
        if clip_rect is not None:
            dst_rect = dst_rect.intersected(clip_rect)
        if dst_rect.isEmpty():
            return None
        canvas = QImage(dst_rect.size(), QImage.Format_Grayscale8)
        if canvas.isNull():
            return None
        canvas.setDevicePixelRatio(1.0)
        canvas.fill(0)
        with QPainter(canvas) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.translate(-dst_rect.x(), -dst_rect.y())
            painter.setTransform(transform, True)
            painter.drawImage(self.origin, self.image)
        return _trim_gray(canvas, dst_rect.topLeft())

    @staticmethod
    def from_gray(gray: QImage, origin: QPoint | None = None) -> SelectionMask | None:
        return _trim_gray(gray, QPoint() if origin is None else origin)

    @staticmethod
    def from_path(
        path: QPainterPath,
        clip_rect: QRect | None = None,
        *,
        antialias: bool = True,
    ) -> SelectionMask | None:
        if path.isEmpty():
            return None
        bounds = path.boundingRect().toAlignedRect()
        if clip_rect is not None:
            bounds = bounds.intersected(clip_rect)
        if bounds.isEmpty():
            return None
        gray = QImage(bounds.size(), QImage.Format_Grayscale8)
        if gray.isNull():
            return None
        gray.setDevicePixelRatio(1.0)
        gray.fill(0)
        with QPainter(gray) as painter:
            painter.setRenderHint(QPainter.Antialiasing, antialias)
            painter.translate(-bounds.x(), -bounds.y())
            painter.fillPath(path, Qt.white)
        return _trim_gray(gray, bounds.topLeft())

    @staticmethod
    def combine(
        prev: SelectionMask | None,
        new: SelectionMask | None,
        mode: str = "replace",
    ) -> SelectionMask | None:
        """Объединение масок по правилам PhotoCraft (selection.rs): replace / add=max / subtract=a-b."""
        if mode == "replace":
            return None if new is None or new.is_empty() else new.copy()
        if mode == "add":
            if prev is None or prev.is_empty():
                return None if new is None or new.is_empty() else new.copy()
            if new is None or new.is_empty():
                return prev.copy()
            box = prev.bounds().united(new.bounds())
        elif mode == "subtract":
            if prev is None or prev.is_empty():
                return None
            if new is None or new.is_empty():
                return prev.copy()
            box = prev.bounds()
        elif mode == "intersect":
            if prev is None or prev.is_empty() or new is None or new.is_empty():
                return None
            box = prev.bounds().intersected(new.bounds())
            if box.isEmpty():
                return None
        else:
            return None if new is None or new.is_empty() else new.copy()

        import numpy as np

        a = prev.gray_array_for(box, np)
        b = new.gray_array_for(box, np)
        if mode == "add":
            res = np.maximum(a, b)
        elif mode == "subtract":
            res = np.maximum(a.astype(np.int16) - b.astype(np.int16), 0).astype(np.uint8)
        else:
            res = np.minimum(a, b)
        gray = QImage(box.size(), QImage.Format_Grayscale8)
        if gray.isNull():
            return None
        gray.setDevicePixelRatio(1.0)
        dst = np.frombuffer(gray.bits(), np.uint8).reshape(gray.height(), gray.bytesPerLine())[:, :gray.width()]
        dst[:] = res
        return _trim_gray(gray, box.topLeft())
