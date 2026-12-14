"""Pixel operations and interaction state for the photo editor's region tools."""
from __future__ import annotations

import math
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from threading import Event
from typing import Protocol

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QTransform

from . import theme
from .photo_algorithms import LASSOS
from .photo_algorithms.edges import erase_background, trace_edges, wand_selection
from .photo_editor import OverlayLayer
from .photo_transform import TransformDrag, hit_test, hover_cursor

_WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="photo-region")


class ColorEraseOperation(Protocol):
    def __call__(
        self, image: QImage, seed: QPoint, tolerance: int, *, cancel: Event | None = None,
    ) -> QImage: ...


@dataclass(frozen=True, eq=False)
class _RegionRequest:
    image_key: int
    tool: str
    layer: str
    segment: tuple[QPointF, QPointF] | None = None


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


@lru_cache(maxsize=1)
def _heal_engine():
    import ctypes as ct
    import sys

    from .paths import ASSETS_DIR

    if sys.platform != "win32":
        return None
    try:
        fn = ct.CDLL(str(ASSETS_DIR / "silven_heal.dll")).silven_heal
    except (OSError, AttributeError):
        import logging
        logging.getLogger(__name__).warning("Native Heal unavailable, using OpenCV", exc_info=True)
        return None
    fn.argtypes = [ct.c_size_t, ct.c_size_t, ct.c_void_p, ct.c_void_p, ct.CFUNCTYPE(ct.c_int)]
    fn.restype = ct.c_int
    return fn


def heal_region(image: QImage, path: QPainterPath, *, cancel: Event | None = None) -> QImage:
    """PhotoCraft Remove, restricted to a sampling window around the stroke."""
    import ctypes as ct

    stop = cancel or Event()
    area = path.boundingRect().toAlignedRect().intersected(image.rect())
    if stop.is_set() or area.isEmpty():
        return QImage()
    margin = max(32, min(512, max(area.width(), area.height()) * 3 // 4))
    bounds = area.adjusted(-margin, -margin, margin, margin).intersected(image.rect())
    mask = _mask(path, bounds).convertToFormat(QImage.Format_Alpha8)
    patch = image.copy(bounds).convertToFormat(QImage.Format_RGBA8888)
    if mask.isNull() or patch.isNull() or stop.is_set():
        return QImage()
    w, h = patch.width(), patch.height()
    engine = _heal_engine()
    if engine is not None and w * h <= 4194304:
        # Alpha8 scanlines can contain padding. Rust expects tightly packed rows.
        rows = mask.bits()
        stride = mask.bytesPerLine()
        packed = rows if stride == w else bytearray().join(rows[y*stride:y*stride+w] for y in range(h))
        pixels = (ct.c_ubyte * (w*h*4)).from_buffer(patch.bits())
        weights = (ct.c_ubyte * (w*h)).from_buffer(packed)
        if not engine(w, h, pixels, weights, ct.CFUNCTYPE(ct.c_int)(stop.is_set)):
            return QImage()
    else:
        # Bound peak memory for oversized strokes or platforms without the DLL.
        from .photo_algorithms.edges import _libraries, _pixels
        np, cv2 = _libraries()
        rgba = _pixels(patch, np)
        hole = np.frombuffer(mask.constBits(), np.uint8).reshape(h, -1)[:, :w] >= 128
        if stop.is_set() or not np.any((~hole) & (rgba[:, :, 3] != 0)):
            return QImage()
        missing = hole.astype(np.uint8)
        rgba[:, :, :3] = cv2.inpaint(rgba[:, :, :3], missing, 3, cv2.INPAINT_NS)
        if stop.is_set():
            return QImage()
        if not np.all(rgba[:, :, 3] == 255):
            rgba[:, :, 3] = cv2.inpaint(rgba[:, :, 3], missing, 3, cv2.INPAINT_NS)
    if stop.is_set():
        return QImage()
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
                score = contrast / (1 + 2.0 * distance / radius)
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
        self.tolerance = 35
        self.contiguous = True
        self._job = None
        self._cancel = None
        self._color_timer = QTimer(self, singleShot=True, interval=65)
        self._color_timer.timeout.connect(self._preview_color)
        self._finished.connect(self._receive, Qt.QueuedConnection)
        self._manual_straight = False
        self._had_straight_drag = False
        self._closed_outline: tuple[list[QPointF], list[QPainterPath], bool] | None = None
        self.clear()

    def clear(self):
        self._outline_cache = None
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
        self._selection_committed = False
        self.original_path = None
        self.polygon_tip = None
        self.magnetic_points = False
        self._segments: list[QPainterPath] = []
        self._tip_path = QPainterPath()
        self._closing_path = False
        self._closed_outline = None
        self._had_straight_drag = False
        self.previous_selection = QPainterPath()
        self.combine = Qt.NoModifier

    def set_manual_straight(self, on: bool) -> None:
        on = bool(on)
        if on == self._manual_straight:
            return
        self._manual_straight = on
        if on and self.stroke is not None:
            self._had_straight_drag = True
        if self.magnetic_points and self.stroke and not self._closing_path:
            if on:
                self._cancel_job()
                self._tip_path = QPainterPath()
            else:
                self._next_segment()
            self.view.update()

    def _clone_closed_outline(self) -> tuple[list[QPointF], list[QPainterPath], bool] | None:
        if self._closed_outline is None:
            return None
        anchors, segments, mag = self._closed_outline
        return ([QPointF(p) for p in anchors], [QPainterPath(s) for s in segments], mag)

    def _save_closed_outline(self) -> None:
        if self.stroke and len(self.stroke) >= 3:
            self._closed_outline = (
                [QPointF(p) for p in self.stroke],
                [QPainterPath(s) for s in self._segments],
                bool(self.magnetic_points),
            )
        else:
            self._closed_outline = None

    def snapshot_state(
        self,
        *,
        selection: QPainterPath | None = None,
        frame: OverlayLayer | None = None,
        background: QImage | None = None,
        original_path: QPainterPath | None = None,
        selection_committed: bool | None = None,
        closed_outline: tuple[list[QPointF], list[QPainterPath], bool] | None = None,
    ) -> dict:
        sel = QPainterPath(self.selection if selection is None else selection)
        fr = frame if frame is not None else (
            self.frame.copy() if self.frame is not None else None
        )
        bg = background if background is not None else (
            QImage(self.background) if self.background is not None else None
        )
        orig = original_path if original_path is not None else (
            QPainterPath(self.original_path) if self.original_path is not None else None
        )
        committed = self._selection_committed if selection_committed is None else bool(selection_committed)
        closed = closed_outline if closed_outline is not None else self._clone_closed_outline()
        return {
            "selection": sel,
            "frame": fr,
            "background": bg,
            "original_path": orig,
            "selection_committed": committed,
            "closed_outline": closed,
            "previous_selection": QPainterPath(self.previous_selection),
            "combine": self.combine,
        }

    def restore_state(self, state: dict) -> None:
        self.clear()
        self.selection = QPainterPath(state["selection"])
        fr = state.get("frame")
        self.frame = fr.copy() if fr is not None else None
        bg = state.get("background")
        self.background = QImage(bg) if bg is not None else None
        orig = state.get("original_path")
        self.original_path = QPainterPath(orig) if orig is not None else None
        self._selection_committed = bool(state.get("selection_committed", False))
        closed = state.get("closed_outline")
        if closed is not None:
            anchors, segments, mag = closed
            self._closed_outline = (
                [QPointF(p) for p in anchors],
                [QPainterPath(s) for s in segments],
                bool(mag),
            )
        prev = state.get("previous_selection")
        self.previous_selection = QPainterPath(prev) if prev is not None else QPainterPath()
        self.combine = state.get("combine", Qt.NoModifier)
        self.view.changed.emit()
        self.view.update()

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
        if overlay is not None:
            return overlay.image
        base = self.view.editor.base_image
        return base if base is not None else self.view.image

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

    def _next_segment(self):
        # Only one worker at a time. Pinned edges take priority over pointer
        # updates, which coalesce to the latest position while a job runs.
        if self._request or not self.magnetic_points or not self.stroke:
            return
        i = len(self._segments)
        if self._manual_straight and i >= len(self.stroke) - 1:
            if self._closing_path:
                outline = self._outline()
                outline.closeSubpath()
                self._save_closed_outline()
                self.stroke = None
                self.magnetic_points = self._closing_path = False
                self._segments.clear()
                self._select(outline)
            return
        if i < len(self.stroke) - 1:
            end = self.stroke[i + 1]
        elif self._closing_path:
            end = self.stroke[0]
        elif self.polygon_tip is not None and self.polygon_tip != self.stroke[i]:
            end = self.polygon_tip
        else:
            return
        from functools import partial
        pair = (self.stroke[i], end)
        radius = min(32, max(3, round(10 / self._scale())))
        self._submit(partial(trace_edges, closed=False), pair, radius, segment=pair)

    def _segment_ready(self, pair, path):
        if not self.magnetic_points or not self.stroke:
            return
        start, end = pair
        if not isinstance(path, QPainterPath) or path.isEmpty():
            path = QPainterPath(start)
            path.lineTo(end)
        i = len(self._segments)
        if i + 1 < len(self.stroke) and end == self.stroke[i + 1]:
            self._segments.append(path)
        elif i + 1 == len(self.stroke) and self._closing_path and end == self.stroke[0]:
            outline = self._outline()
            outline.connectPath(path)
            outline.closeSubpath()
            self._save_closed_outline()
            self.stroke = None
            self.magnetic_points = self._closing_path = False
            self._segments.clear()
            self._select(outline)
            return
        elif i + 1 == len(self.stroke) and not self._closing_path:
            self._tip_path = path
            if end == self.polygon_tip:
                self.view.update()
                return
        self._next_segment()
        self.view.update()

    def hover(self, base_point, modifiers=Qt.NoModifier):
        point = self._point(base_point)
        if self.stroke and (self.view.editor.tool == "polygon" or self.magnetic_points):
            if self._closing_path:
                return
            self.polygon_tip = point
            self._next_segment()
            self.view.update()
        hover_cursor(self.view, self._hit(point))

    def press(self, base_point, modifiers=Qt.NoModifier):
        point = self._point(base_point)
        source = self.source()
        tool = self.view.editor.tool
        if (tool == "polygon" or self.magnetic_points) and self.stroke:
            if self._closing_path:
                return
            d = point - self.stroke[0]
            if len(self.stroke) >= 3 and math.hypot(d.x(), d.y()) * self._scale() < 7:
                self.finish_polygon()
            elif point != self.stroke[-1] and source.rect().contains(point.toPoint()):
                if self.magnetic_points and self._manual_straight:
                    self._cancel_job()
                    if len(self._segments) == len(self.stroke) - 1:
                        seg = QPainterPath(self.stroke[-1])
                        seg.lineTo(point)
                        self._segments.append(seg)
                elif (self.magnetic_points and self._request is None and not self._tip_path.isEmpty()
                        and self._tip_path.currentPosition() == point):
                    self._segments.append(self._tip_path)
                self._tip_path = QPainterPath()
                self.stroke.append(point)
                self.polygon_tip = None
                self._next_segment()
            self.view.update()
            return
        combine = modifiers & (Qt.ShiftModifier | Qt.AltModifier)
        hit = self._hit(point)
        if hit and not combine:
            self.seed = None
            self._cancel_job()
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
        if combine and not old.isEmpty() and (tool in LASSOS or tool == "magic_wand"):
            self.previous_selection = old
            self.combine = combine
        seed = QPoint(math.floor(point.x()), math.floor(point.y()))
        if not source.rect().contains(seed):
            self.view.changed.emit()
            return
        if tool in ("magic_erase", "magic_wand"):
            self.seed = seed
            self._preview_color()
        else:
            self.stroke = [point]
            self._had_straight_drag = self._manual_straight
            if tool == "magnetic_lasso":
                self.live_outline = QPainterPath(point)
            self.view.update()

    def _preview_color(self):
        from functools import partial
        if self.view.editor.tool == "magic_wand":
            self._submit(partial(wand_selection, contiguous=self.contiguous), self.seed, self.tolerance)
            return
        operation = self._erase_color if self.contiguous else partial(erase_background, contiguous=False)
        self._submit(operation, self.seed, self.tolerance)

    def set_contiguous(self, value):
        self.contiguous = value
        self.set_tolerance(self.tolerance)

    def finish_polygon(self):
        if self.stroke and len(self.stroke) >= 3:
            self.polygon_tip = None
            if self.magnetic_points and not self._manual_straight:
                self._closing_path = True
                self._tip_path = QPainterPath()
                self._next_segment()
                self.view.update()
                return
            path = self._outline()
            path.closeSubpath()
            self._save_closed_outline()
            self.stroke = None
            self.magnetic_points = self._closing_path = False
            self._segments.clear()
            self._tip_path = QPainterPath()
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
            if self.view.editor.tool == "polygon" or self.magnetic_points:
                if not self._closing_path:
                    self.polygon_tip = point
                    self._next_segment()
            elif self.view.editor.tool in ("rectangle", "ellipse"):
                self.stroke[1:] = [point]
            elif point != self.stroke[-1]:
                if self.live_outline is not None:
                    d = point - self.stroke[-1]
                    if math.hypot(d.x(), d.y()) * self._scale() < (6 if len(self.stroke) == 1 else 2):
                        return
                    radius = min(32, max(3, round(7 / self._scale())))
                    if self._manual_straight:
                        self._had_straight_drag = True
                        self.live_outline.lineTo(point)
                    else:
                        self.live_outline.lineTo(snap_to_edge(source, point, radius))
                self.stroke.append(point)
        self.view.update()

    def set_tolerance(self, value: int):
        self.tolerance = value
        if self.seed is not None:
            self._cancel_job()
            self._color_timer.start()
            if self.view.editor.tool == "magic_wand":
                self.selection = QPainterPath()
                self.frame = None
                self.view.changed.emit()
            if not self.preview.isNull():
                self.preview = QImage()
                self.view.changed.emit()
            self.view.update()

    def has_pending_edit(self):
        return (self.drag is not None or self.stroke is not None or self.seed is not None
                or self._request is not None or not self.preview.isNull()
                or (not self._selection_committed and not self.selection.isEmpty()))

    def undo_pending(self):
        if self.drag:
            return self.handle_key("ESC")
        if self.stroke and (self.view.editor.tool == "polygon" or self.magnetic_points):
            return self.handle_key("BS")
        if not self._selection_committed and self._closed_outline is not None:
            anchors, segments, mag = self._closed_outline
            self._closed_outline = None
            self._cancel_job()
            self.selection = QPainterPath()
            self.frame = None
            self.background = None
            self.original_path = None
            self.stroke = [QPointF(p) for p in anchors]
            self._segments = [QPainterPath(s) for s in segments]
            self.magnetic_points = bool(mag)
            self._closing_path = False
            self._tip_path = QPainterPath()
            self.polygon_tip = None
            self.view.changed.emit()
            self.view.update()
            return True
        previous = self.previous_selection
        self.clear()
        if not previous.isEmpty():
            self._select(previous)
        else:
            self.view._show_hint("Cancelled")
            self.view.changed.emit()
            self.view.update()
        return True

    def handle_key(self, name):
        if self.drag and name in ("ESC", "ENTER"):
            if name == "ESC":
                self.drag.restore(self.frame)
                self.drag = None
            else:
                self._finish_drag()
            self.view.changed.emit()
            self.view.update()
            return True
        if (self.view.editor.tool == "polygon" or self.magnetic_points) and self.stroke:
            if name == "BS":
                self._cancel_job()
                self._closing_path = False
                self._tip_path = QPainterPath()
                self.polygon_tip = None
                self.stroke.pop()
                del self._segments[max(0, len(self.stroke) - 1):]
                if not self.stroke:
                    return self.undo_pending()
                self.view.changed.emit()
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
            if self.magnetic_points:
                path.moveTo(self.stroke[0])
                for edge in self._segments:
                    path.connectPath(edge)
                for anchor in self.stroke[len(self._segments) + 1:]:
                    path.lineTo(anchor)
                if not self._tip_path.isEmpty():
                    path.connectPath(self._tip_path)
                elif self.polygon_tip is not None:
                    path.lineTo(self.polygon_tip)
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

    @staticmethod
    def _transform_for(rect: QRectF, angle: float, image_size: tuple[int, int]) -> QTransform:
        w, h = max(1, image_size[0]), max(1, image_size[1])
        xf = QTransform().translate(rect.center().x(), rect.center().y()).rotate(angle)
        xf.translate(-rect.width() / 2, -rect.height() / 2)
        return xf.scale(rect.width() / w, rect.height() / h)

    def _transform(self):
        img = self.frame.image
        return self._transform_for(self.frame.rect, self.frame.angle, (img.width(), img.height()))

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
            before_committed = self._selection_committed
            img = self.frame.image
            before_path = self._transform_for(drag.rect, drag.angle, (img.width(), img.height())).map(self.original_path)
            before_frame = OverlayLayer(
                QImage(img) if before_committed else QImage(),
                QRectF(drag.rect),
                drag.angle,
            )
            before_state = self.snapshot_state(
                selection=before_path,
                frame=before_frame,
                background=QImage(self.background) if before_committed else None,
                original_path=QPainterPath(self.original_path) if before_committed else None,
                selection_committed=before_committed,
                closed_outline=self._clone_closed_outline() if not before_committed else None,
            )
            # На каждом шаге берём исходный фрагмент, без повторного ресемплинга.
            result = QImage(self.background)
            painter = QPainter(result)
            self._paint_fragment(painter)
            painter.end()
            self.selection = self._transform().map(self.original_path)
            self._selection_committed = True
            self.view.apply_region_result(result, region_state=before_state)

    def release(self, base_point, modifiers=Qt.NoModifier):
        tool = self.view.editor.tool
        if self.drag:
            self.move(base_point, modifiers)
            self._finish_drag()
        elif self.stroke and tool != "polygon" and not self.magnetic_points:
            self.move(base_point, modifiers)
            if tool == "magnetic_lasso" and len(self.stroke) == 1:
                self.magnetic_points = True
                self.live_outline = None
                self.view.changed.emit()
                hint_fn = getattr(self.view, "_magnetic_lasso_hint", None)
                self.view._show_hint(
                    hint_fn() if hint_fn is not None else "Click anchors · Alt — straight line · Backspace to undo · Enter to close"
                )
                self.view.update()
                return
            if tool == "heal":
                self._submit(heal_region, self._heal_path())
            elif tool == "magnetic_lasso" and len(self.stroke) >= 3 and not self._had_straight_drag:
                radius = min(32, max(3, round(7 / self._scale())))
                self._submit(trace_edges, self.stroke, radius)
            else:
                path = self._outline()
                path.closeSubpath()
                if not path.boundingRect().isEmpty():
                    self._select(path)
            self.stroke = None
            self.live_outline = None
            self._had_straight_drag = False
        self.view.changed.emit()
        self.view.update()

    def delete_selection(self, *, outside=False):
        if self.selection.isEmpty():
            return False
        source = self.source()
        before_state = self.snapshot_state()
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
        self.view.apply_region_result(result, region_state=before_state)
        return True

    def _submit(self, operation, *args, segment=None):
        self._cancel_job()
        source = self.source()
        editor = self.view.editor
        request = _RegionRequest(source.cacheKey(), editor.tool, editor.active_layer, segment)
        self._request = request
        if segment is None:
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
        if segment is None:
            self.view.changed.emit()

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
        if request.segment is not None:
            self._segment_ready(request.segment, result)
            return
        if isinstance(result, str) and editor.tool == "magic_wand":
            self.view._show_hint(result)
            self.view.changed.emit()
            return
        if isinstance(result, QPainterPath) and editor.tool in ("magnetic_lasso", "magic_wand"):
            if result.isEmpty():
                self.view._show_hint("No matching region")
                self.view.changed.emit()
                return
            self._select(result)
            return
        if not isinstance(result, QImage) or result.isNull() or result.size() != source.size():
            self.view._show_hint("No matching region or usable surrounding pixels")
        elif editor.tool == "magic_erase":
            self.preview = result
            self.view._show_hint("Enter to erase · Undo or Esc to cancel")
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

    def _paint_cached_outline(self, painter, path):
        # Rasterize the fill at screen resolution. Stroking the thousands of
        # scan-line rectangles separately draws internal seams and stalls Qt.
        device = painter.device()
        ratio = device.devicePixelRatioF()
        transform = painter.combinedTransform() * QTransform.fromScale(ratio, ratio)
        width = round(device.width() * ratio) if device is self.view else device.width()
        height = round(device.height() * ratio) if device is self.view else device.height()
        key = (transform, width, height)
        cached = self._outline_cache
        if cached is None or cached[0] != key or cached[1] != path:
            from .photo_algorithms.edges import selection_outline
            try:
                outline = selection_outline(path, transform, width, height)
            except (ImportError, OSError):
                # Freehand selections also work in builds without OpenCV.
                outline = QImage()
            if outline.isNull():
                painter.save()
                painter.setRenderHint(QPainter.Antialiasing, False)
                painter.setPen(QPen(Qt.white, 0))
                painter.drawPath(path)
                painter.restore()
                return
            outline.setDevicePixelRatio(ratio)
            self._outline_cache = (key, QPainterPath(path), outline)
        else:
            outline = cached[2]
        painter.save()
        painter.resetTransform()
        painter.drawImage(QPointF(-2 / ratio, -2 / ratio), outline)
        painter.restore()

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
            if self.stroke is None and (path.elementCount() > 256 or self.view.editor.tool == "magic_wand"):
                self._paint_cached_outline(painter, path)
            else:
                for color, width, style in ((Qt.black, 3, Qt.SolidLine), (Qt.white, 1.5, Qt.DashLine)):
                    pen = QPen(color, width, style)
                    pen.setCosmetic(True)
                    painter.setPen(pen)
                    painter.drawPath(path)
            if self.magnetic_points and self.stroke:
                painter.setBrush(QColor(theme.ACCENT))
                painter.setPen(QPen(Qt.white, 0))
                size = 3.5 / self._scale()
                for i, point in enumerate(self.stroke):
                    radius = size if i else size * 1.5
                    painter.drawEllipse(point, radius, radius)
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
