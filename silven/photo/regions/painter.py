"""Отрисовка оверлея выделений, контуров, якорных точек полигона/магнитного лассо и кэшированной границы."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QTransform

from ... import theme
from ...photo_algorithms import LASSOS


class RegionOverlayPainter:
    """Рисует активный контур выделения, якорные точки, перемещаемый фрагмент, heal-мазок и рамку."""

    def __init__(self) -> None:
        self.outline_cache = None

    def clear_cache(self) -> None:
        self.outline_cache = None

    def paint_fragment(self, painter: QPainter, background: QImage, frame, transform: QTransform) -> None:
        painter.save()
        painter.setClipRect(background.rect())
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setTransform(transform, True)
        painter.drawImage(0, 0, frame.image)
        painter.restore()

    def paint_cached_outline(self, painter: QPainter, view, path: QPainterPath) -> None:
        # Rasterize the fill at screen resolution. Stroking the thousands of
        # scan-line rectangles separately draws internal seams and stalls Qt.
        device = painter.device()
        ratio = device.devicePixelRatioF()
        transform = painter.combinedTransform() * QTransform.fromScale(ratio, ratio)
        width = round(device.width() * ratio) if device is view else device.width()
        height = round(device.height() * ratio) if device is view else device.height()
        key = (transform, width, height)
        cached = self.outline_cache
        if cached is None or cached[0] != key or cached[1] != path:
            from ...photo_algorithms.edges import selection_outline

            try:
                outline = selection_outline(path, transform, width, height)
            except (ImportError, OSError):
                # Freehand selections fall back to simple vector stroke if native lib fails.
                outline = QImage()
            if outline.isNull():
                painter.save()
                painter.setRenderHint(QPainter.Antialiasing, False)
                painter.setPen(QPen(Qt.white, 0))
                painter.drawPath(path)
                painter.restore()
                return
            outline.setDevicePixelRatio(ratio)
            self.outline_cache = (key, QPainterPath(path), outline)
        else:
            outline = cached[2]
        painter.save()
        painter.resetTransform()
        painter.drawImage(QPointF(-2 / ratio, -2 / ratio), outline)
        painter.restore()

    def _paint_anchors(
        self,
        painter: QPainter,
        anchors: list[QPointF],
        scale: float,
        *,
        highlight_first: bool = False,
        hovered_index: int | None = None,
        closing_hover: bool = False,
    ) -> None:
        size = 3.5 / scale
        white_pen = QPen(Qt.white, 1.3)
        white_pen.setCosmetic(True)
        for i, point in enumerate(anchors):
            is_hovered = hovered_index == i
            is_first = highlight_first and i == 0
            radius = size * (1.65 if is_hovered else (1.5 if is_first else 1.0))
            if is_first and closing_hover:
                ring_pen = QPen(Qt.white, 1.6)
                ring_pen.setCosmetic(True)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(ring_pen)
                painter.drawEllipse(point, radius * 1.45, radius * 1.45)
            painter.setBrush(QColor("#ffffff") if is_hovered else QColor(theme.ACCENT))
            painter.setPen(QPen(QColor(theme.ACCENT), 1.6) if is_hovered else white_pen)
            if is_hovered:
                pen = painter.pen()
                pen.setCosmetic(True)
                painter.setPen(pen)
            painter.drawEllipse(point, radius, radius)

    def paint(self, controller, painter: QPainter, target: QRectF) -> None:
        if controller.stroke is None and controller.selection.isEmpty():
            return
        source = controller.source()
        if source.isNull():
            return
        tool = controller.host.editor.tool
        show_selection_handles = tool in (*LASSOS, "magic_wand")
        painter.save()
        painter.translate(target.topLeft())
        painter.scale(target.width() / source.width(), target.height() / source.height())
        painter.setRenderHint(QPainter.Antialiasing)
        if controller.drag and controller.background is not None and controller.frame is not None:
            self.paint_fragment(painter, controller.background, controller.frame, controller.fragment_transform())
        if controller.stroke is not None and tool == "heal":
            color = QColor(theme.ACCENT)
            color.setAlpha(110)
            painter.fillPath(controller.heal_path(), color)
        else:
            path = controller.outline_path() if controller.stroke is not None else controller.selection
            if controller.drag and controller.original_path is not None:
                path = controller.fragment_transform().map(controller.original_path)
            painter.setBrush(Qt.NoBrush)
            if controller.stroke is None and (path.elementCount() > 256 or tool == "magic_wand"):
                self.paint_cached_outline(painter, controller.host.as_widget(), path)
            else:
                for color, width, style in ((Qt.black, 3, Qt.SolidLine), (Qt.white, 1.5, Qt.DashLine)):
                    pen = QPen(color, width, style)
                    pen.setCosmetic(True)
                    painter.setPen(pen)
                    painter.drawPath(path)

            # Единые якорные точки для polygon и magnetic_lasso при построении контура
            if controller.stroke and (controller.magnetic_points or tool == "polygon"):
                self._paint_anchors(
                    painter,
                    controller.stroke,
                    controller.region_scale(),
                    highlight_first=True,
                    closing_hover=controller.closing_hover,
                )

            # Рамка трансформации — только для инструментов выделения (не мешает кисти/заливке)
            if controller.frame and show_selection_handles:
                rect = controller.frame.rect
                painter.save()
                painter.translate(rect.center())
                painter.rotate(controller.frame.angle)
                box = rect.translated(-rect.center())
                pen = QPen(QColor(theme.ACCENT), 1, Qt.DashLine)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawRect(box)
                painter.setBrush(QColor(theme.ACCENT))
                painter.setPen(QPen(Qt.white, 0))
                size = min(4 / controller.region_scale(), min(box.width(), box.height()) / 5)
                for corner in (box.topLeft(), box.topRight(), box.bottomLeft(), box.bottomRight()):
                    painter.drawRect(QRectF(corner.x() - size, corner.y() - size, 2 * size, 2 * size))
                painter.restore()

            # Редактируемые якорные точки после замыкания (polygon / magnetic_lasso, пока фрагмент не сдвинут)
            if controller.stroke is None and controller.can_edit_vertices():
                anchors = controller.editable_anchors()
                if anchors:
                    self._paint_anchors(
                        painter,
                        anchors,
                        controller.region_scale(),
                        highlight_first=False,
                        hovered_index=controller.hovered_anchor,
                    )
        painter.restore()
