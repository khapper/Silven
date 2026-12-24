"""Состояние активного выделения (SelectionState) и операции над выделенным фрагментом."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QTransform

from ..editor import OverlayLayer
from ..transform import TransformDrag, hit_test
from .ops import _mask, cut_selection


class SelectionState:
    """Хранит активное выделение, замкнутый контур вершин и состояние перетаскивания фрагмента."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.selection = QPainterPath()
        self.frame: OverlayLayer | None = None
        self.drag: TransformDrag | None = None
        self.background: QImage | None = None
        self.original_path: QPainterPath | None = None
        self.selection_committed: bool = False
        self.closed_outline: tuple[list[QPointF], list[QPainterPath], bool] | None = None
        self.previous_selection = QPainterPath()
        self.combine = Qt.NoModifier

    def is_empty(self) -> bool:
        return self.selection.isEmpty()

    def mark_committed(self) -> None:
        if not self.selection.isEmpty():
            self.selection_committed = True

    def clone_closed_outline(self) -> tuple[list[QPointF], list[QPainterPath], bool] | None:
        if self.closed_outline is None:
            return None
        anchors, segments, mag = self.closed_outline
        return ([QPointF(p) for p in anchors], [QPainterPath(s) for s in segments], mag)

    def save_closed_outline(
        self,
        stroke: list[QPointF] | None,
        segments: list[QPainterPath],
        magnetic_points: bool,
    ) -> None:
        if stroke and len(stroke) >= 3:
            anchors = [QPointF(p) for p in stroke]
            segs = [QPainterPath(s) for s in segments]
            if magnetic_points and len(segs) < len(anchors):
                for i in range(len(segs), len(anchors)):
                    seg = QPainterPath(anchors[i])
                    seg.lineTo(anchors[(i + 1) % len(anchors)])
                    segs.append(seg)
            self.closed_outline = (anchors, segs, bool(magnetic_points))
        else:
            self.closed_outline = None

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
        fr = frame if frame is not None else (self.frame.copy() if self.frame is not None else None)
        bg = background if background is not None else (
            QImage(self.background) if self.background is not None else None
        )
        orig = original_path if original_path is not None else (
            QPainterPath(self.original_path) if self.original_path is not None else None
        )
        committed = self.selection_committed if selection_committed is None else bool(selection_committed)
        closed = closed_outline if closed_outline is not None else self.clone_closed_outline()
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
        self.selection_committed = bool(state.get("selection_committed", False))
        closed = state.get("closed_outline")
        if closed is not None:
            anchors, segments, mag = closed
            self.closed_outline = (
                [QPointF(p) for p in anchors],
                [QPainterPath(s) for s in segments],
                bool(mag),
            )
        prev = state.get("previous_selection")
        self.previous_selection = QPainterPath(prev) if prev is not None else QPainterPath()
        self.combine = state.get("combine", Qt.NoModifier)

    def apply_path(self, path: QPainterPath) -> None:
        if self.combine & Qt.AltModifier:
            path = self.previous_selection.subtracted(path)
        elif self.combine & Qt.ShiftModifier:
            path = self.previous_selection.united(path)
        self.selection = path
        self.frame = None if path.isEmpty() else OverlayLayer(QImage(), path.boundingRect())

    def rebuild_from_closed_outline(self) -> bool:
        if self.closed_outline is None:
            return False
        anchors, segments, mag = self.closed_outline
        if len(anchors) < 3:
            return False
        path = QPainterPath()
        path.moveTo(anchors[0])
        if mag and len(segments) == len(anchors):
            for seg in segments:
                path.connectPath(seg)
        else:
            for anchor in anchors[1:]:
                path.lineTo(anchor)
        path.closeSubpath()
        self.apply_path(path)
        return True

    def hit(self, point: QPointF, scale: float) -> str | None:
        if not self.frame:
            return None
        hit = hit_test(self.frame, point, scale)
        if hit == "body" and not self.selection.contains(point):
            return None
        return hit

    @staticmethod
    def transform_for(rect: QRectF, angle: float, image_size: tuple[int, int]) -> QTransform:
        w, h = max(1, image_size[0]), max(1, image_size[1])
        xf = QTransform().translate(rect.center().x(), rect.center().y()).rotate(angle)
        xf.translate(-rect.width() / 2, -rect.height() / 2)
        return xf.scale(rect.width() / w, rect.height() / h)

    def fragment_transform(self) -> QTransform:
        img = self.frame.image
        return self.transform_for(self.frame.rect, self.frame.angle, (img.width(), img.height()))

    def begin_fragment_drag(self, source: QImage, point: QPointF, hit: str) -> bool:
        if self.background is None:
            background, pixels, origin = cut_selection(source, self.selection)
            if pixels.isNull():
                return False
            self.background = background
            self.frame.image = pixels
            self.frame.rect = QRectF(QPointF(origin), pixels.size().toSizeF())
            self.original_path = self.selection.translated(-origin.x(), -origin.y())
        self.drag = TransformDrag.begin(self.frame, point, hit)
        return True

    def finish_fragment_drag(self, paint_fragment_fn) -> tuple[QImage, dict] | None:
        drag, self.drag = self.drag, None
        if drag is None or (drag.rect == self.frame.rect and drag.angle == self.frame.angle):
            return None
        before_committed = self.selection_committed
        img = self.frame.image
        before_path = self.transform_for(
            drag.rect, drag.angle, (img.width(), img.height()),
        ).map(self.original_path)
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
            closed_outline=self.clone_closed_outline() if not before_committed else None,
        )
        result = QImage(self.background)
        with QPainter(result) as painter:
            paint_fragment_fn(painter, self.background, self.frame, self.fragment_transform())
        self.selection = self.fragment_transform().map(self.original_path)
        self.selection_committed = True
        return result, before_state

    def copy_image(self, source: QImage, paint_fragment_fn) -> QImage:
        if self.background is not None and self.frame is not None:
            bounds = self.selection.boundingRect().toAlignedRect().intersected(source.rect())
            image = QImage(bounds.size(), QImage.Format_ARGB32_Premultiplied)
            if not image.isNull():
                image.fill(Qt.transparent)
                with QPainter(image) as painter:
                    painter.translate(-bounds.topLeft())
                    paint_fragment_fn(painter, self.background, self.frame, self.fragment_transform())
            return image
        return cut_selection(source, self.selection)[1]

    def build_fill_result(
        self,
        source: QImage,
        paint_fragment_fn,
        color: QColor,
        opacity: float,
    ) -> tuple[QImage, dict] | None:
        if self.selection.isEmpty():
            return None
        col = QColor(color)
        op = max(0.0, min(1.0, float(opacity)))
        if not col.isValid() or op <= 0.0:
            return None
        before_state = self.snapshot_state()
        if self.background is not None and self.frame is not None:
            result = QImage(self.background)
            with QPainter(result) as painter:
                paint_fragment_fn(painter, self.background, self.frame, self.fragment_transform())
        else:
            result = QImage(source)
        if result.isNull():
            return None
        with QPainter(result) as painter:
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setOpacity(op)
            painter.fillPath(self.selection, col)
        # Выделение сохраняется; сбрасываем только кэш вырезанного фрагмента.
        self.background = None
        self.original_path = None
        if self.frame is not None:
            self.frame.image = QImage()
        self.selection_committed = True
        return result, before_state

    def build_delete_result(self, source: QImage, *, outside: bool = False) -> tuple[QImage, dict] | None:
        if self.selection.isEmpty():
            return None
        before_state = self.snapshot_state()
        if outside:
            result = _mask(self.selection, source.rect())
            if result.isNull():
                return None
            with QPainter(result) as painter:
                painter.setCompositionMode(QPainter.CompositionMode_SourceIn)
                painter.drawImage(result.rect(), source)
        else:
            result, _, _ = cut_selection(source, self.selection)
        self.clear()
        return result, before_state
