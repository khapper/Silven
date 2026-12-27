"""Инструменты контурных выделений (Lasso, Polygon, Magnetic Lasso, Rect, Ellipse) и Heal-мазок."""
from __future__ import annotations

import math
from functools import partial
from typing import Callable

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainterPath, QPainterPathStroker

from ...photo_algorithms import LASSOS
from ...photo_algorithms.edges import trace_edges
from ..ports import RegionViewHost
from ..transform import hover_cursor
from .ops import heal_region, snap_to_edge
from .selection_state import SelectionState


class LassoSelectionTool:
    """Управляет построением контуров, якорными точками, перетаскиванием вершин и heal-мазком."""

    def __init__(
        self,
        host: RegionViewHost,
        state: SelectionState,
        *,
        submit_fn: Callable,
        cancel_fn: Callable[[], None],
        has_active_job_fn: Callable[[], bool],
        source_fn: Callable[[], QImage],
        region_scale_fn: Callable[[], float],
        layer_scale_fn: Callable[[], float],
        select_fn: Callable[[QPainterPath], None],
        clear_all_fn: Callable[[], None],
        clear_cache_fn: Callable[[], None],
        paint_fragment_fn: Callable,
    ) -> None:
        self.host = host
        self.state = state
        self._submit = submit_fn
        self._cancel_job = cancel_fn
        self._has_active_job = has_active_job_fn
        self._source = source_fn
        self._region_scale = region_scale_fn
        self._layer_scale = layer_scale_fn
        self._select = select_fn
        self._clear_all = clear_all_fn
        self._clear_cache = clear_cache_fn
        self._paint_fragment = paint_fragment_fn
        self._manual_straight = False
        self.clear()

    def clear(self) -> None:
        self.stroke: list[QPointF] | None = None
        self.live_outline: QPainterPath | None = None
        self.polygon_tip: QPointF | None = None
        self.magnetic_points: bool = False
        self.segments: list[QPainterPath] = []
        self.tip_path = QPainterPath()
        self._closing_path: bool = False
        self._had_straight_drag: bool = False
        self._suspended_draft: tuple[str, list[QPointF], list[QPainterPath], bool] | None = None
        self._vertex_drag: int | None = None
        self._vertex_drag_orig: tuple[list[QPointF], list[QPainterPath], bool] | None = None
        self.hovered_anchor: int | None = None
        self.closing_hover: bool = False
        self._retrace_edges: list[int] = []

    def has_pending(self) -> bool:
        return self._vertex_drag is not None or self.stroke is not None

    def has_draft_or_stroke(self) -> bool:
        return self.stroke is not None or self._suspended_draft is not None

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
                self.tip_path = QPainterPath()
            else:
                self.next_segment()
            self.host.update()

    def can_edit_vertices(self) -> bool:
        return (
            self.state.closed_outline is not None
            and self.state.background is None
            and not self.state.is_empty()
            and self.host.editor.tool in ("polygon", "magnetic_lasso")
        )

    def editable_anchors(self) -> list[QPointF]:
        return self.state.closed_outline[0] if self.state.closed_outline is not None else []

    def hit_anchor(self, point: QPointF) -> int | None:
        if not self.can_edit_vertices():
            return None
        anchors = self.state.closed_outline[0]
        scale = self._region_scale()
        best_idx: int | None = None
        best_dist = 8.0
        for i, anchor in enumerate(anchors):
            d = math.hypot(point.x() - anchor.x(), point.y() - anchor.y()) * scale
            if d <= best_dist:
                best_dist = d
                best_idx = i
        return best_idx

    def _adaptive_radius(self, start: QPointF, end: QPointF) -> int:
        seg_len = math.hypot(end.x() - start.x(), end.y() - start.y())
        return min(44, max(12, round(14 / self._region_scale()), round(seg_len * 0.22)))

    def close_stroke_immediate(self) -> None:
        if not self.stroke or len(self.stroke) < 3:
            return
        self._cancel_job()
        self.polygon_tip = None
        self.tip_path = QPainterPath()
        path = self.outline_path()
        path.closeSubpath()
        self.state.save_closed_outline(self.stroke, self.segments, self.magnetic_points)
        self.stroke = None
        self.magnetic_points = self._closing_path = False
        self.segments.clear()
        self.closing_hover = False
        self._select(path)

    def on_tool_changed(self, prev_tool: str, new_tool: str) -> None:
        self._vertex_drag = None
        self._vertex_drag_orig = None
        self.hovered_anchor = None
        self.closing_hover = False
        self._retrace_edges.clear()
        if (
            new_tool in LASSOS
            and new_tool != prev_tool
            and not ({prev_tool, new_tool} <= {"polygon", "magnetic_lasso"})
        ):
            self.state.frame = None
            self.state.background = None
            self.state.original_path = None
        if self.stroke is not None:
            if new_tool in ("polygon", "magnetic_lasso") and (prev_tool == "polygon" or self.magnetic_points):
                self.magnetic_points = new_tool == "magnetic_lasso"
            elif (prev_tool == "polygon" or self.magnetic_points) and len(self.stroke) >= 3 and new_tool != "view":
                self.close_stroke_immediate()
            elif prev_tool == "polygon" or self.magnetic_points:
                self._cancel_job()
                self._suspended_draft = (
                    prev_tool,
                    [QPointF(p) for p in self.stroke],
                    [QPainterPath(s) for s in self.segments],
                    bool(self.magnetic_points),
                )
                self.stroke = None
                self.segments = []
                self.polygon_tip = None
                self.tip_path = QPainterPath()
                self._closing_path = False
                self.magnetic_points = False
            else:
                self._cancel_job()
                self.stroke = None
                self.live_outline = None
                self._had_straight_drag = False
        elif (
            new_tool in ("polygon", "magnetic_lasso")
            and self._suspended_draft is not None
            and self.state.is_empty()
        ):
            _, anchors, segments, _mag = self._suspended_draft
            self._suspended_draft = None
            self.stroke = [QPointF(p) for p in anchors]
            self.segments = [QPainterPath(s) for s in segments]
            self.magnetic_points = new_tool == "magnetic_lasso"
            self.polygon_tip = None
            self.tip_path = QPainterPath()
            self._closing_path = False

    def next_segment(self) -> None:
        if self._has_active_job() or not self.magnetic_points or not self.stroke:
            return
        i = len(self.segments)
        if i >= len(self.stroke):
            return
        if self._manual_straight and i >= len(self.stroke) - 1:
            if self._closing_path:
                self.close_stroke_immediate()
            return
        if i < len(self.stroke) - 1:
            end = self.stroke[i + 1]
        elif self._closing_path:
            end = self.stroke[0]
        elif self.polygon_tip is not None and self.polygon_tip != self.stroke[i]:
            end = self.polygon_tip
        else:
            return
        pair = (self.stroke[i], end)
        self._submit(partial(trace_edges, closed=False), pair, self._adaptive_radius(pair[0], pair[1]), segment=pair)

    def retrace_next_edge(self) -> None:
        if not self._retrace_edges or self.state.closed_outline is None or self._has_active_job():
            return
        anchors, _segments, mag = self.state.closed_outline
        if not mag or len(anchors) < 3:
            self._retrace_edges.clear()
            return
        edge_idx = self._retrace_edges[0] % len(anchors)
        start = anchors[edge_idx]
        end = anchors[(edge_idx + 1) % len(anchors)]
        self._submit(
            partial(trace_edges, closed=False),
            (start, end),
            self._adaptive_radius(start, end),
            segment=("retrace", edge_idx),
        )

    def segment_ready(self, pair, path) -> None:
        if isinstance(pair, tuple) and len(pair) == 2 and pair[0] == "retrace":
            edge_idx = int(pair[1])
            if self._retrace_edges and self._retrace_edges[0] == edge_idx:
                self._retrace_edges.pop(0)
            if self.state.closed_outline is not None:
                anchors, segments, mag = self.state.closed_outline
                n = len(anchors)
                if mag and len(segments) == n:
                    if not isinstance(path, QPainterPath) or path.isEmpty():
                        path = QPainterPath(anchors[edge_idx])
                        path.lineTo(anchors[(edge_idx + 1) % n])
                    segments[edge_idx] = path
                    self._clear_cache()
                    self.state.rebuild_from_closed_outline()
            self.retrace_next_edge()
            self.host.update()
            return
        if not self.magnetic_points or not self.stroke:
            return
        start, end = pair
        if not isinstance(path, QPainterPath) or path.isEmpty():
            path = QPainterPath(start)
            path.lineTo(end)
        i = len(self.segments)
        if i + 1 < len(self.stroke) and end == self.stroke[i + 1]:
            self.segments.append(path)
        elif i + 1 == len(self.stroke) and self._closing_path and end == self.stroke[0]:
            self.segments.append(path)
            outline = self.outline_path()
            outline.closeSubpath()
            self.state.save_closed_outline(self.stroke, self.segments, self.magnetic_points)
            self.stroke = None
            self.magnetic_points = self._closing_path = False
            self.segments.clear()
            self.closing_hover = False
            self._select(outline)
            return
        elif i + 1 == len(self.stroke) and not self._closing_path:
            self.tip_path = path
            if end == self.polygon_tip:
                self.host.update()
                return
        self.next_segment()
        self.host.update()

    def hover(self, point: QPointF) -> None:
        tool = self.host.editor.tool
        if tool == "heal":
            self.closing_hover = False
            self.hovered_anchor = None
            self.host.as_widget().setCursor(Qt.BlankCursor)
            return
        if self.stroke and tool in ("polygon", "magnetic_lasso"):
            if self._closing_path:
                return
            self.polygon_tip = point
            d0 = point - self.stroke[0]
            self.closing_hover = len(self.stroke) >= 3 and math.hypot(d0.x(), d0.y()) * self._region_scale() < 7
            self.next_segment()
            self.host.update()
            hover_cursor(self.host.as_widget(), None)
            return
        self.closing_hover = False
        anchor_idx = self.hit_anchor(point)
        if anchor_idx != self.hovered_anchor:
            self.hovered_anchor = anchor_idx
            self.host.update()
        if anchor_idx is not None:
            self.host.as_widget().setCursor(Qt.SizeAllCursor)
            return
        hover_cursor(self.host.as_widget(), self.state.hit(point, self._region_scale()))

    def press(self, point: QPointF, source: QImage, modifiers=Qt.NoModifier) -> None:
        tool = self.host.editor.tool
        if (tool == "polygon" or self.magnetic_points) and self.stroke:
            if self._closing_path:
                return
            d = point - self.stroke[0]
            if len(self.stroke) >= 3 and math.hypot(d.x(), d.y()) * self._region_scale() < 7:
                self.finish_polygon()
            elif point != self.stroke[-1] and source.rect().contains(point.toPoint()):
                if self.magnetic_points and self._manual_straight:
                    self._cancel_job()
                    if len(self.segments) == len(self.stroke) - 1:
                        seg = QPainterPath(self.stroke[-1])
                        seg.lineTo(point)
                        self.segments.append(seg)
                elif (
                    self.magnetic_points
                    and not self._has_active_job()
                    and not self.tip_path.isEmpty()
                    and self.tip_path.currentPosition() == point
                ):
                    self.segments.append(self.tip_path)
                self.tip_path = QPainterPath()
                self.stroke.append(point)
                self.polygon_tip = None
                self.closing_hover = False
                self.next_segment()
            self.host.update()
            return

        combine = modifiers & (Qt.ShiftModifier | Qt.AltModifier)
        anchor_idx = self.hit_anchor(point) if not combine else None
        if anchor_idx is not None:
            self._cancel_job()
            self._retrace_edges.clear()
            self._vertex_drag = anchor_idx
            self._vertex_drag_orig = self.state.clone_closed_outline()
            self.hovered_anchor = anchor_idx
            self.host.as_widget().setCursor(Qt.SizeAllCursor)
            self.host.update()
            return

        hit = self.state.hit(point, self._region_scale())
        if hit and not combine and tool != "heal":
            self._cancel_job()
            self.state.begin_fragment_drag(source, point, hit)
            return

        old = self.state.selection
        self._clear_all()
        if combine and not old.isEmpty() and tool in LASSOS:
            self.state.previous_selection = old
            self.state.combine = combine
        seed = QPoint(math.floor(point.x()), math.floor(point.y()))
        if not source.rect().contains(seed):
            self.host.emit_changed()
            return
        self.stroke = [point]
        self._had_straight_drag = self._manual_straight
        if tool == "magnetic_lasso":
            self.live_outline = QPainterPath(point)
        self.host.update()

    def move(self, point: QPointF, source: QImage, modifiers=Qt.NoModifier) -> None:
        if self._vertex_drag is not None and self.state.closed_outline is not None:
            clamped = QPointF(
                min(source.width(), max(0.0, point.x())),
                min(source.height(), max(0.0, point.y())),
            )
            anchors, segments, mag = self.state.closed_outline
            idx = self._vertex_drag
            n = len(anchors)
            anchors[idx] = clamped
            if mag and len(segments) == n:
                prev_i = (idx - 1) % n
                next_i = (idx + 1) % n
                s1 = QPainterPath(anchors[prev_i])
                s1.lineTo(clamped)
                s2 = QPainterPath(clamped)
                s2.lineTo(anchors[next_i])
                segments[prev_i] = s1
                segments[idx] = s2
            self._clear_cache()
            self.state.rebuild_from_closed_outline()
            self.host.update()
            return

        if self.state.drag:
            self.state.drag.apply(self.state.frame, point, bool(modifiers & Qt.ShiftModifier))
            if self.state.drag.handle == "rotate":
                self.host.show_hint(f"{self.state.frame.angle:.1f}°")
        elif self.stroke:
            clamped = QPointF(
                min(source.width(), max(0.0, point.x())),
                min(source.height(), max(0.0, point.y())),
            )
            tool = self.host.editor.tool
            if tool == "polygon" or self.magnetic_points:
                if not self._closing_path:
                    self.polygon_tip = clamped
                    self.next_segment()
            elif tool in ("rectangle", "ellipse"):
                self.stroke[1:] = [clamped]
            elif clamped != self.stroke[-1]:
                if self.live_outline is not None:
                    d = clamped - self.stroke[-1]
                    if math.hypot(d.x(), d.y()) * self._region_scale() < (6 if len(self.stroke) == 1 else 2):
                        return
                    radius = min(32, max(3, round(7 / self._region_scale())))
                    if self._manual_straight:
                        self._had_straight_drag = True
                        self.live_outline.lineTo(clamped)
                    else:
                        self.live_outline.lineTo(snap_to_edge(source, clamped, radius))
                self.stroke.append(clamped)
        self.host.update()

    def release(self, point: QPointF, source: QImage, modifiers=Qt.NoModifier) -> None:
        tool = self.host.editor.tool
        if self._vertex_drag is not None:
            idx = self._vertex_drag
            self.move(point, source, modifiers)
            self._vertex_drag = None
            self._vertex_drag_orig = None
            if self.state.closed_outline is not None:
                anchors, _segments, mag = self.state.closed_outline
                if mag and len(anchors) >= 3 and not self._manual_straight:
                    n = len(anchors)
                    self._retrace_edges = [(idx - 1) % n, idx]
                    self.retrace_next_edge()
            self.host.emit_changed()
            self.host.update()
            return

        if self.state.drag:
            self.move(point, source, modifiers)
            res = self.state.finish_fragment_drag(self._paint_fragment)
            if res is not None:
                result, before_state = res
                self.host.apply_region_result(result, region_state=before_state)
        elif self.stroke and tool != "polygon" and not self.magnetic_points:
            self.move(point, source, modifiers)
            if tool == "magnetic_lasso" and len(self.stroke) == 1:
                self.magnetic_points = True
                self.live_outline = None
                self.host.emit_changed()
                self.host.show_hint(self.host.magnetic_lasso_hint())
                self.host.update()
                return
            if tool == "heal":
                self._submit(heal_region, self.heal_path())
            elif tool == "magnetic_lasso" and len(self.stroke) >= 3 and not self._had_straight_drag:
                radius = min(32, max(3, round(7 / self._region_scale())))
                self._submit(trace_edges, self.stroke, radius)
            else:
                path = self.outline_path()
                path.closeSubpath()
                if not path.boundingRect().isEmpty():
                    self._select(path)
            self.stroke = None
            self.live_outline = None
            self._had_straight_drag = False
        self.host.emit_changed()
        self.host.update()

    def finish_polygon(self) -> None:
        if self.stroke and len(self.stroke) >= 3:
            self.polygon_tip = None
            if self.magnetic_points and not self._manual_straight:
                self._closing_path = True
                self.tip_path = QPainterPath()
                self.next_segment()
                self.host.update()
                return
            self.close_stroke_immediate()

    def outline_path(self) -> QPainterPath:
        if self.live_outline is not None:
            return self.live_outline
        path = QPainterPath()
        if self.stroke:
            tool = self.host.editor.tool
            if tool in ("rectangle", "ellipse"):
                bounds = QRectF(self.stroke[0], self.stroke[-1]).normalized()
                (path.addRect if tool == "rectangle" else path.addEllipse)(bounds)
                return path
            if self.magnetic_points:
                path.moveTo(self.stroke[0])
                for edge in self.segments:
                    path.connectPath(edge)
                for anchor in self.stroke[len(self.segments) + 1 :]:
                    path.lineTo(anchor)
                if not self.tip_path.isEmpty():
                    path.connectPath(self.tip_path)
                elif self.polygon_tip is not None:
                    path.lineTo(self.polygon_tip)
                return path
            path.moveTo(self.stroke[0])
            for point in self.stroke[1:]:
                path.lineTo(point)
            if self.polygon_tip is not None:
                path.lineTo(self.polygon_tip)
        return path

    def heal_width(self) -> float:
        return min(512.0, max(1.0, self.host.editor.brush_size * self._layer_scale()))

    def heal_path(self) -> QPainterPath:
        pen = QPainterPathStroker()
        width = self.heal_width()
        pen.setWidth(width)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        if self.stroke and len(self.stroke) == 1:
            path = QPainterPath()
            path.addEllipse(self.stroke[0], width / 2, width / 2)
            return path
        return pen.createStroke(self.outline_path())

    def undo_pending(self) -> bool:
        if self._vertex_drag is not None:
            return self.handle_key("ESC")
        if self.state.drag:
            return self.handle_key("ESC")
        if self.stroke and (self.host.editor.tool == "polygon" or self.magnetic_points):
            return self.handle_key("BS")
        if (
            not self.state.selection_committed
            and self.state.closed_outline is not None
            and self.host.editor.tool in ("polygon", "magnetic_lasso")
        ):
            anchors, segments, mag = self.state.closed_outline
            self.state.closed_outline = None
            self._cancel_job()
            self.state.selection = QPainterPath()
            self.state.frame = None
            self.state.background = None
            self.state.original_path = None
            self.stroke = [QPointF(p) for p in anchors]
            self.segments = [QPainterPath(s) for s in segments[: max(0, len(anchors) - 1)]]
            self.magnetic_points = bool(mag)
            self._closing_path = False
            self.tip_path = QPainterPath()
            self.polygon_tip = None
            self.host.emit_changed()
            self.host.update()
            return True
        return False

    def handle_key(self, name: str) -> bool:
        if self._vertex_drag is not None and name in ("ESC", "ENTER"):
            if name == "ESC" and self._vertex_drag_orig is not None:
                self.state.closed_outline = self._vertex_drag_orig
                self._clear_cache()
                self.state.rebuild_from_closed_outline()
            self._vertex_drag = None
            self._vertex_drag_orig = None
            self.host.emit_changed()
            self.host.update()
            return True
        if self.state.drag and name in ("ESC", "ENTER"):
            if name == "ESC":
                self.state.drag.restore(self.state.frame)
                self.state.drag = None
            else:
                res = self.state.finish_fragment_drag(self._paint_fragment)
                if res is not None:
                    result, before_state = res
                    self.host.apply_region_result(result, region_state=before_state)
            self.host.emit_changed()
            self.host.update()
            return True
        if (self.host.editor.tool == "polygon" or self.magnetic_points) and self.stroke:
            if name == "BS":
                self._cancel_job()
                self._closing_path = False
                self.tip_path = QPainterPath()
                self.polygon_tip = None
                self.closing_hover = False
                self.stroke.pop()
                del self.segments[max(0, len(self.stroke) - 1) :]
                if not self.stroke:
                    return False
                self.host.emit_changed()
                self.host.update()
                return True
            if name == "ENTER":
                self.finish_polygon()
                return True
        return False
