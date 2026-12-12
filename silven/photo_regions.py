"""Pixel operations and interaction state for the photo editor's region tools."""
from __future__ import annotations

import math
import weakref
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event
from typing import Protocol

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QTransform

from . import theme
from .photo_algorithms import LASSOS
from .photo_algorithms.edges import erase_background, trace_edges
from .photo_editor import OverlayLayer
from .photo_transform import TransformDrag, hit_test, hover_cursor

_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="photo-region")
_MASK_THRESHOLD = bytes([0] * 128 + [1] * 128)


class ColorEraseOperation(Protocol):
    def __call__(
        self, image: QImage, seed: QPoint, tolerance: int, *, cancel: Event | None = None,
    ) -> QImage: ...


@dataclass(frozen=True, eq=False)
class _RegionRequest:
    image_key: int
    tool: str
    layer: str


def _mask(path: QPainterPath, bounds) -> QImage:
    mask = QImage(bounds.size(), QImage.Format_ARGB32_Premultiplied)
    if mask.isNull():
        return mask
    mask.fill(Qt.transparent)
    painter = QPainter(mask)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.translate(-bounds.x(), -bounds.y())
    painter.fillPath(path, Qt.white)
    painter.end()
    return mask


def heal_region(image: QImage, path: QPainterPath, *, cancel: Event | None = None) -> QImage:
    """Fill a brush mask from the nearest known pixels, working inward."""
    bounds = path.boundingRect().toAlignedRect().adjusted(-2, -2, 2, 2).intersected(image.rect())
    if bounds.isEmpty():
        return QImage()
    mask = _mask(path, bounds).convertToFormat(QImage.Format_Alpha8)
    if mask.isNull():
        return QImage()
    patch = image.copy(bounds).convertToFormat(QImage.Format_RGBA8888)
    if patch.isNull():
        return QImage()
    pixels = patch.bits()
    weights = mask.constBits()
    width, height = patch.width(), patch.height()
    stride = patch.bytesPerLine()
    mask_stride = mask.bytesPerLine()
    missing = bytearray(width * height)
    for y in range(height):
        if cancel is not None and cancel.is_set():
            return QImage()
        start = y * mask_stride
        missing[y * width:(y + 1) * width] = bytes(weights[start:start + width]).translate(_MASK_THRESHOLD)

    def neighbors(x, y):
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < width and 0 <= ny < height:
                yield nx, ny

    front = deque()
    index = missing.find(b"\x01")
    while index != -1:
        if cancel is not None and cancel.is_set():
            return QImage()
        x, y = index % width, index // width
        if any(not missing[ny * width + nx] and pixels[ny * stride + nx * 4 + 3]
               for nx, ny in neighbors(x, y)):
            front.append((x, y))
            missing[index] = 2
        index = missing.find(b"\x01", index + 1)
    if not front:
        return QImage()
    while front:
        if cancel is not None and cancel.is_set():
            return QImage()
        updates = []
        for _ in range(len(front)):
            x, y = front.popleft()
            samples = [
                pixels[ny * stride + nx * 4:ny * stride + nx * 4 + 4]
                for ny in range(max(0, y - 2), min(height, y + 3))
                for nx in range(max(0, x - 2), min(width, x + 3))
                if not missing[ny * width + nx] and pixels[ny * stride + nx * 4 + 3]
            ]
            updates.append((x, y, bytes(sum(sample[c] for sample in samples) // len(samples)
                                        for c in range(4))))
        for x, y, color in updates:
            offset = y * stride + x * 4
            pixels[offset:offset + 4] = color
            missing[y * width + x] = 0
            for nx, ny in neighbors(x, y):
                index = ny * width + nx
                if missing[index] == 1:
                    missing[index] = 2
                    front.append((nx, ny))
    del pixels
    result = image.convertToFormat(QImage.Format_ARGB32_Premultiplied).copy()
    painter = QPainter(result)
    painter.setCompositionMode(QPainter.CompositionMode_Source)
    painter.drawImage(bounds.topLeft(), patch)
    painter.end()
    return result


def cut_selection(image: QImage, path: QPainterPath) -> tuple[QImage, QImage, QPoint]:
    """Return the cleared layer, selected fragment and original fragment origin."""
    bounds = path.boundingRect().toAlignedRect().intersected(image.rect())
    if bounds.isEmpty():
        return QImage(), QImage(), QPoint()
    mask = _mask(path, bounds)
    if mask.isNull():
        return QImage(), QImage(), QPoint()
    result = image.convertToFormat(QImage.Format_ARGB32_Premultiplied).copy()
    fragment = result.copy(bounds)
    if fragment.isNull():
        return QImage(), QImage(), QPoint()
    painter = QPainter(fragment)
    painter.setCompositionMode(QPainter.CompositionMode_DestinationIn)
    painter.drawImage(0, 0, mask)
    painter.end()
    painter = QPainter(result)
    painter.setCompositionMode(QPainter.CompositionMode_DestinationOut)
    painter.drawImage(bounds.topLeft(), mask)
    painter.end()
    return result, fragment, bounds.topLeft()


def snap_to_edge(image: QImage, point: QPointF, radius: int) -> QPointF:
    """Attract a lasso sample to a nearby contrast edge."""
    x, y = math.floor(point.x()), math.floor(point.y())
    step = max(1, radius // 7)

    def search(cx, cy, span, hop):
        best, threshold = None, 22.0
        for ny in range(max(hop, cy - span), min(image.height() - hop, cy + span + 1), hop):
            for nx in range(max(hop, cx - span), min(image.width() - hop, cx + span + 1), hop):
                distance = math.hypot(nx - x, ny - y)
                if distance > radius:
                    continue
                left, right = image.pixel(nx - hop, ny), image.pixel(nx + hop, ny)
                top, bottom = image.pixel(nx, ny - hop), image.pixel(nx, ny + hop)
                contrast = max(
                    abs((first >> shift & 255) - (second >> shift & 255))
                    for first, second in ((left, right), (top, bottom))
                    for shift in (0, 8, 16, 24)
                )
                score = contrast / (1 + 1.2 * distance / radius)
                if score > threshold:
                    best, threshold = (nx, ny), score
        return best

    coarse = search(x, y, radius, step)
    if coarse is None:
        return point
    edge = search(*coarse, step * 2, 1) if step > 1 else coarse
    return QPointF(edge[0] + 0.5, edge[1] + 0.5) if edge is not None else point


class RegionTools(QObject):
    _finished = Signal(object, object)

    def __init__(self, view, *, color_eraser: ColorEraseOperation = erase_background):
        super().__init__(view)
        self.view = view
        self._erase_color = color_eraser
        self.tolerance = 28
        self.contiguous = True
        self._job = None
        self._cancel = None
        self._color_timer = QTimer(self, singleShot=True, interval=65)
        self._color_timer.timeout.connect(self._preview_color)
        self._finished.connect(self._receive, Qt.QueuedConnection)
        self.clear()

    def clear(self):
        self._cancel_job()
        self._request = None
        self.preview = QImage()
        self.seed = None
        self.selection = QPainterPath()
        self.stroke = None
        self.live_outline = None
        self.frame = None
        self.drag = None
        self.background = None
        self.original_path = None
        self.polygon_tip = None
        self.previous_selection = QPainterPath()
        self.combine = Qt.NoModifier

    def _cancel_job(self):
        self._color_timer.stop()
        self._request = None
        if self._cancel is not None:
            self._cancel.set()
            self._cancel = None
        if self._job is not None:
            self._job.cancel()
        self._job = None

    @property
    def display_image(self) -> QImage:
        if self.drag and self.background is not None:
            return self.background
        return self.preview

    def source(self):
        editor = self.view.editor
        overlay = editor.overlay if editor.active_layer == "overlay" else None
        return overlay.image if overlay is not None else self.view.image

    def _point(self, base_point):
        editor = self.view.editor
        if editor.active_layer == "overlay" and editor.overlay is not None:
            point, _ = editor.overlay.map_to_layer(base_point)
            return point
        return base_point

    def _scale(self):
        return max(.001, self.view._scale() / self._layer_scale())

    def _hit(self, point):
        if not self.frame:
            return None
        hit = hit_test(self.frame, point, self._scale())
        if hit == "body" and not self.selection.contains(point):
            return None
        return hit

    def hover(self, base_point):
        point = self._point(base_point)
        if self.stroke and self.view.editor.tool == "polygon":
            self.polygon_tip = point
            self.view.update()
        hover_cursor(self.view, self._hit(point))

    def press(self, base_point, modifiers=Qt.NoModifier):
        point = self._point(base_point)
        source = self.source()
        tool = self.view.editor.tool
        if tool == "polygon" and self.stroke:
            d = point - self.stroke[0]
            if len(self.stroke) >= 3 and math.hypot(d.x(), d.y()) * self._scale() < 7:
                self.finish_polygon()
            elif point != self.stroke[-1]:
                self.stroke.append(point)
                self.polygon_tip = None
            self.view.update()
            return
        combine = modifiers & (Qt.ShiftModifier | Qt.AltModifier)
        hit = self._hit(point)
        if hit and not combine:
            if self.background is None:
                background, pixels, origin = cut_selection(source, self.selection)
                if pixels.isNull():
                    return
                self.background = background
                self.frame.image = pixels
                self.frame.rect = QRectF(QPointF(origin), pixels.size().toSizeF())
                self.original_path = self.selection.translated(-origin.x(), -origin.y())
            self.drag = TransformDrag.begin(self.frame, point, hit)
            return
        old = self.selection
        self.clear()
        if combine and tool in LASSOS:
            self.previous_selection = old
            self.combine = combine
        seed = QPoint(math.floor(point.x()), math.floor(point.y()))
        if not source.rect().contains(seed):
            self.view.changed.emit()
            return
        if tool == "magic_erase":
            self.seed = seed
            self._preview_color()
        else:
            self.stroke = [point]
            if tool == "magnetic_lasso":
                self.live_outline = QPainterPath(point)
            self.view.update()

    def _preview_color(self):
        from functools import partial
        operation = self._erase_color if self.contiguous else partial(erase_background, contiguous=False)
        self._submit(operation, self.seed, self.tolerance)

    def set_contiguous(self, value):
        self.contiguous = value
        self.set_tolerance(self.tolerance)

    def finish_polygon(self):
        if self.stroke and len(self.stroke) >= 3:
            self.polygon_tip = None
            path = self._outline()
            path.closeSubpath()
            self.stroke = None
            self._select(path)

    def select_all(self):
        self.clear()
        path = QPainterPath()
        path.addRect(QRectF(self.source().rect()))
        self._select(path)

    def copy_selection(self):
        # Копируем только фрагмент, без пикселей под полупрозрачными краями.
        if self.background is not None:
            bounds = self.selection.boundingRect().toAlignedRect().intersected(self.source().rect())
            image = QImage(bounds.size(), QImage.Format_ARGB32_Premultiplied)
            if not image.isNull():
                image.fill(Qt.transparent)
                painter = QPainter(image)
                painter.translate(-bounds.topLeft())
                self._paint_fragment(painter)
                painter.end()
            return image
        return cut_selection(self.source(), self.selection)[1]

    def _select(self, path):
        if self.combine & Qt.AltModifier:
            path = self.previous_selection.subtracted(path)
        elif self.combine & Qt.ShiftModifier:
            path = self.previous_selection.united(path)
        self.selection = path
        self.frame = None if path.isEmpty() else OverlayLayer(QImage(), path.boundingRect())
        self.view._show_hint("Drag inside to move • Corners resize • Outside corners rotate")
        self.view.changed.emit()
        self.view.update()

    def _layer_scale(self):
        editor = self.view.editor
        if editor.active_layer == "overlay" and editor.overlay is not None:
            _, scale = editor.overlay.map_to_layer(QPointF())
            return scale
        return 1.0

    def move(self, base_point, modifiers=Qt.NoModifier):
        point = self._point(base_point)
        if self.drag:
            self.drag.apply(self.frame, point, bool(modifiers & Qt.ShiftModifier))
            if self.drag.handle == "rotate":
                self.view._show_hint(f"{self.frame.angle:.1f}°")
        elif self.stroke:
            source = self.source()
            point = QPointF(min(source.width(), max(0.0, point.x())),
                            min(source.height(), max(0.0, point.y())))
            if self.view.editor.tool == "polygon":
                self.polygon_tip = point
            elif self.view.editor.tool in ("rectangle", "ellipse"):
                self.stroke[1:] = [point]
            elif point != self.stroke[-1]:
                if self.live_outline is not None:
                    d = point - self.stroke[-1]
                    if math.hypot(d.x(), d.y()) * self._scale() < 2:
                        return
                    radius = min(32, max(3, round(7 / self._scale())))
                    self.live_outline.lineTo(snap_to_edge(source, point, radius))
                self.stroke.append(point)
        self.view.update()

    def set_tolerance(self, value: int):
        self.tolerance = value
        if self.seed is not None:
            self._cancel_job()
            self._color_timer.start()
            if not self.preview.isNull():
                self.preview = QImage()
                self.view.changed.emit()
            self.view.update()

    def handle_key(self, name):
        if self.drag and name in ("ESC", "ENTER"):
            if name == "ESC":
                self.drag.restore(self.frame)
                self.drag = None
            else:
                self._finish_drag()
            self.view.update()
            return True
        if self.view.editor.tool == "polygon" and self.stroke:
            if name == "BS":
                self.stroke.pop()
                if not self.stroke:
                    self.clear()
                self.view.update()
                return True
            if name == "ENTER":
                self.finish_polygon()
                return True
        if name in ("ENTER", "Ctrl+d") and not self.selection.isEmpty():
            self.clear()
            self.view.changed.emit()
            self.view.update()
            return True
        if name == "ENTER" and self.view.editor.tool == "magic_erase":
            self.accept_preview()
            return True
        if name == "DEL":
            return self.delete_selection()
        if name == "Shift+DEL":
            return self.delete_selection(outside=True)
        if name == "ESC" and (self.seed is not None or not self.selection.isEmpty()
                              or self.stroke is not None or self._request is not None):
            self.clear()
            self.view.changed.emit()
            self.view.update()
            return True
        return False

    def _outline(self):
        if self.live_outline is not None:
            return self.live_outline
        path = QPainterPath()
        if self.stroke:
            if self.view.editor.tool in ("rectangle", "ellipse"):
                bounds = QRectF(self.stroke[0], self.stroke[-1]).normalized()
                (path.addRect if self.view.editor.tool == "rectangle" else path.addEllipse)(bounds)
                return path
            path.moveTo(self.stroke[0])
            for point in self.stroke[1:]:
                path.lineTo(point)
            if self.polygon_tip is not None:
                path.lineTo(self.polygon_tip)
        return path

    def _heal_path(self):
        from PySide6.QtGui import QPainterPathStroker

        pen = QPainterPathStroker()
        width = min(512.0, max(1.0, self.view.editor.brush_size * self._layer_scale()))
        pen.setWidth(width)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        if len(self.stroke) == 1:
            path = QPainterPath()
            path.addEllipse(self.stroke[0], width / 2, width / 2)
            return path
        return pen.createStroke(self._outline())

    def _transform(self):
        rect = self.frame.rect
        xf = QTransform().translate(rect.center().x(), rect.center().y()).rotate(self.frame.angle)
        xf.translate(-rect.width() / 2, -rect.height() / 2)
        return xf.scale(rect.width() / self.frame.image.width(), rect.height() / self.frame.image.height())

    def _paint_fragment(self, painter):
        painter.save()
        painter.setClipRect(self.background.rect())
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setTransform(self._transform(), True)
        painter.drawImage(0, 0, self.frame.image)
        painter.restore()

    def _finish_drag(self):
        drag, self.drag = self.drag, None
        if drag.rect != self.frame.rect or drag.angle != self.frame.angle:
            # На каждом шаге берём исходный фрагмент, без повторного ресемплинга.
            result = QImage(self.background)
            painter = QPainter(result)
            self._paint_fragment(painter)
            painter.end()
            self.selection = self._transform().map(self.original_path)
            self.view.apply_region_result(result)

    def release(self, base_point, modifiers=Qt.NoModifier):
        tool = self.view.editor.tool
        if self.drag:
            self.move(base_point, modifiers)
            self._finish_drag()
        elif self.stroke and tool != "polygon":
            self.move(base_point, modifiers)
            if tool == "heal":
                self._submit(heal_region, self._heal_path())
            elif tool == "magnetic_lasso" and len(self.stroke) >= 3:
                radius = min(32, max(3, round(7 / self._scale())))
                self._submit(trace_edges, self.stroke, radius)
            else:
                path = self._outline()
                path.closeSubpath()
                if not path.boundingRect().isEmpty():
                    self._select(path)
            self.stroke = None
        self.view.changed.emit()
        self.view.update()

    def delete_selection(self, *, outside=False):
        if self.selection.isEmpty():
            return False
        source = self.source()
        if outside:
            result = _mask(self.selection, source.rect())
            if result.isNull():
                return False
            painter = QPainter(result)
            painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
            painter.drawImage(result.rect(), source)
            painter.end()
        else:
            result, _, _ = cut_selection(source, self.selection)
        self.clear()
        self.view.apply_region_result(result)
        return True

    def _submit(self, operation, *args):
        self._cancel_job()
        source = self.source()
        editor = self.view.editor
        request = _RegionRequest(source.cacheKey(), editor.tool, editor.active_layer)
        self._request = request
        self.view._show_hint("Processing region…")
        self._cancel = Event()
        self._job = _WORKERS.submit(operation, QImage(source), *args, cancel=self._cancel)
        target = weakref.ref(self)

        def finish(future):
            if future.cancelled():
                return
            try:
                result = future.result()
            except Exception:
                import logging
                logging.getLogger(__name__).exception("Photo region operation failed")
                result = QImage()
            controller = target()
            if controller is not None:
                try:
                    controller._finished.emit(request, result)
                except RuntimeError:
                    pass

        self._job.add_done_callback(finish)

    def _receive(self, request: _RegionRequest, result: object) -> None:
        if request is not self._request:
            return
        self._request = None
        self._job = None
        self._cancel = None
        source = self.source()
        editor = self.view.editor
        if (request.image_key != source.cacheKey() or request.tool != editor.tool
                or request.layer != editor.active_layer):
            return
        if isinstance(result, QPainterPath) and editor.tool == "magnetic_lasso":
            self._select(result)
            return
        if not isinstance(result, QImage) or result.isNull() or result.size() != source.size():
            self.view._show_hint("No matching region or usable surrounding pixels")
        elif editor.tool == "magic_erase":
            self.preview = result
            self.view._show_hint("Enter to erase · Esc to cancel")
        else:
            self.view.apply_region_result(result)
        self.view.changed.emit()
        self.view.update()

    def accept_preview(self):
        if self.preview.isNull():
            return False
        result = self.preview
        self.clear()
        self.view.apply_region_result(result)
        return True

    def paint(self, painter, target: QRectF):
        if self.stroke is None and self.selection.isEmpty():
            return
        source = self.source()
        if source.isNull():
            return
        painter.save()
        painter.translate(target.topLeft())
        painter.scale(target.width() / source.width(), target.height() / source.height())
        painter.setRenderHint(QPainter.Antialiasing)
        if self.drag:
            self._paint_fragment(painter)
        if self.stroke is not None and self.view.editor.tool == "heal":
            color = QColor(theme.ACCENT)
            color.setAlpha(110)
            painter.fillPath(self._heal_path(), color)
        else:
            path = self._outline() if self.stroke is not None else self.selection
            if self.drag:
                path = self._transform().map(self.original_path)
            painter.setBrush(Qt.NoBrush)
            for color, width, style in ((Qt.black, 3, Qt.SolidLine), (Qt.white, 1.5, Qt.DashLine)):
                pen = QPen(color, width, style)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawPath(path)
            if self.frame:
                rect = self.frame.rect
                painter.translate(rect.center())
                painter.rotate(self.frame.angle)
                box = rect.translated(-rect.center())
                pen = QPen(QColor(theme.ACCENT), 1, Qt.DashLine)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawRect(box)
                painter.setBrush(QColor(theme.ACCENT))
                painter.setPen(QPen(Qt.white, 0))
                size = min(4 / self._scale(), min(box.width(), box.height()) / 5)
                for corner in (box.topLeft(), box.topRight(), box.bottomLeft(), box.bottomRight()):
                    painter.drawRect(QRectF(corner.x() - size, corner.y() - size, 2 * size, 2 * size))
        painter.restore()
