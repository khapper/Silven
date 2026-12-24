"""Камера холста PhotoView: масштаб, панорамирование, ограничения и преобразование координат."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QTimer

from .ports import PhotoCameraHost


class PhotoCamera:
    """Управляет положением, масштабом и переносом экранной геометрии картинки в PhotoView."""

    MIN_ZOOM = 0.02
    MAX_ZOOM = 32.0

    def __init__(self, host: PhotoCameraHost) -> None:
        self.host = host
        self.zoom = 1.0
        self.fit = True
        self.center = QPointF(0, 0)
        self.screen_fit: str | None = None
        self.transfer_placement: tuple[QPointF, float] | None = None

    def fit_zoom(self) -> float:
        h = self.host
        if h.image.isNull() or h.width() <= 0:
            return 1.0
        ratio = h.devicePixelRatioF()
        w, ih = h.image.width() / ratio, h.image.height() / ratio
        if self.screen_fit:
            scale = max if self.screen_fit == "fill" else min
            return scale(h.width() / w, h.height() / ih)
        return min(h.width() / w, h.height() / ih, 1.0)  # мелкие фото не растягиваем

    def fit_view(self) -> None:
        self.transfer_placement = None
        self.zoom = self.fit_zoom()
        self.center = QPointF(self.host.image.width() / 2, self.host.image.height() / 2)
        self.repaint_image()

    def reset_to_fit(self) -> None:
        self.fit = True
        self.fit_view()

    def shift_center(self, delta: QPointF) -> None:
        self.center += delta

    def pan_to(self, center: QPointF) -> None:
        self.transfer_placement = None
        self.center = QPointF(center)
        self.fit = False
        self.clamp()

    def scale(self) -> float:
        """Логических экранных пикселей на пиксель картинки."""
        return self.zoom / self.host.devicePixelRatioF()

    def to_image(self, p: QPointF) -> QPointF:
        s = self.scale()
        return QPointF(
            self.center.x() + (p.x() - self.host.width() / 2) / s,
            self.center.y() + (p.y() - self.host.height() / 2) / s,
        )

    def to_screen(self, p: QPointF) -> QPointF:
        s = self.scale()
        return QPointF(
            self.host.width() / 2 + (p.x() - self.center.x()) * s,
            self.host.height() / 2 + (p.y() - self.center.y()) * s,
        )

    def image_screen_rect(self) -> QRect:
        """Экранный прямоугольник картинки с небольшим запасом на сглаживание."""
        img = self.host.image
        if img.isNull():
            return QRect()
        s = self.scale()
        tl = self.to_screen(QPointF(0, 0))
        return QRectF(tl.x(), tl.y(), img.width() * s, img.height() * s).toAlignedRect().adjusted(-2, -2, 2, 2)

    def repaint_image(self) -> None:
        """В чистом режиме перерисовывать только старую+новую область картинки, а не весь экран."""
        h = self.host
        h.annotations.sync_overlay_widgets()
        if not h.is_pure_window():
            h.update()
            return
        curr = self.image_screen_rect()
        prev = h.last_drawn_rect()
        if prev.isEmpty() and curr.isEmpty():
            h.update(h.rect())
            return
        dirty = curr if prev.isEmpty() else (prev if curr.isEmpty() else prev.united(curr))
        dirty = dirty.intersected(h.rect())
        h.update(dirty if not dirty.isEmpty() else h.rect())

    def zoom_at(self, factor: float, anchor: QPointF | None = None) -> None:
        h = self.host
        if h.image.isNull():
            return
        self.transfer_placement = None
        raw_anchor = anchor
        anchor = anchor if anchor is not None else QPointF(h.width() / 2, h.height() / 2)
        before = self.to_image(anchor)
        self.zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, self.zoom * factor))
        self.fit = False
        after = self.to_image(anchor)  # точка под курсором остаётся под курсором
        self.center += before - after
        self.clamp()
        h.interaction.sync_pan_after_zoom(raw_anchor, QPointF(self.center))
        h.show_hint()
        h.emit_changed()

    def toggle_fit(self, anchor: QPointF | None = None) -> None:
        if self.fit:
            target = 2.0 if abs(self.fit_zoom() - 1.0) < 1e-3 else 1.0
            self.zoom_at(target / self.zoom, anchor)
        else:
            self.fit = True
            self.fit_view()
            self.host.show_hint()
            self.host.emit_changed()

    def reset_zoom(self) -> None:
        """Сбросить масштаб по клавише 0."""
        if self.screen_fit:
            self.screen_fit = "fit"
            self.fit = True
            self.fit_view()
            self.host.emit_changed()
        elif not self.fit:
            self.toggle_fit()

    def clamp(self) -> None:
        """Ограничить перемещение без скачка при пересечении границы области просмотра."""
        h = self.host
        scale = self.scale()
        bounds = QRectF(0, 0, h.image.width(), h.image.height())
        content = h.content_rect()
        if h.is_pure_window() and not content.isEmpty():
            bounds = content

        # Середину малого изображения можно довести до края окна, а у большого
        # изображения можно увидеть каждый край (плюс отступ от панелей снизу и краёв при редактировании).
        bottom_pad = top_pad = side_pad = 0.0
        if not h.is_pure_window():
            bottom_ui = h.bottom_ui_height()
            bottom_px = max(bottom_ui + 28.0, h.height() * 0.28)
            top_px = max(36.0, h.height() * 0.14)
            side_px = h.width() * 0.18
            bottom_pad = bottom_px / scale
            top_pad = top_px / scale
            side_pad = side_px / scale
        mid = bounds.center()
        half_w = h.width() / (2 * scale)
        half_h = h.height() / (2 * scale)
        lo_x = min(mid.x() - half_w, bounds.left() - side_pad + half_w)
        hi_x = max(mid.x() + half_w, bounds.right() + side_pad - half_w)
        lo_y = min(mid.y() - half_h, bounds.top() - top_pad + half_h)
        hi_y = max(mid.y() + half_h, bounds.bottom() + bottom_pad - half_h)
        self.center = QPointF(
            min(max(self.center.x(), lo_x), hi_x),
            min(max(self.center.y(), lo_y), hi_y),
        )
        self.repaint_image()

    def screen_placement(self) -> tuple[QPointF, float]:
        origin = QPointF(self.host.mapToGlobal(QPoint())) + self.to_screen(QPointF())
        return origin, self.scale()

    def apply_screen_placement(self, placement: tuple[QPointF, float]) -> None:
        h = self.host
        origin, scale = placement
        viewport = QPointF(h.mapToGlobal(QPoint()))
        midpoint = viewport + QPointF(h.width() / 2, h.height() / 2)
        self.fit = False
        self.zoom = scale * h.devicePixelRatioF()
        self.center = (midpoint - origin) / scale
        self.repaint_image()

    def finish_placement_transfer(self, placement: tuple[QPointF, float]) -> None:
        self.apply_screen_placement(placement)

        def finish():
            if self.transfer_placement is placement:
                self.apply_screen_placement(placement)
                self.transfer_placement = None

        # Qt может окончательно разместить дочерний виджет после показа окна.
        QTimer.singleShot(0, self.host.as_widget(), finish)

    def handle_resize(self) -> None:
        if self.transfer_placement is not None:
            self.apply_screen_placement(self.transfer_placement)
        elif self.fit:
            self.fit_view()
        else:
            self.clamp()
