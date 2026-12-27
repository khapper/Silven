"""Превью над временем таймлайна, в том числе поверх нативного окна mpv."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QWidget

from ..preview import SeekStoryboard, storyboard_step


class SeekPreview(QWidget):
    requested = Signal(float)

    def __init__(self, bar: QWidget):
        super().__init__(bar, Qt.ToolTip | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._bar = bar
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._request)
        self._worker: SeekStoryboard | None = None
        self._path = ""
        self._duration = 0.0
        self._view_span: float | None = None
        self._seconds: float | None = None
        self._shown_ts: float | None = None
        self._anchor = QPoint()
        self._image = QImage()

    def set_view_span(self, span: float | None):
        self._view_span = span if (span is not None and span > 0) else None

    def clear_source(self):
        self.reset()
        self._path = ""
        self._duration = 0.0

    def reset(self):
        self._timer.stop()
        self._seconds = None
        self._shown_ts = None
        self._image = QImage()
        self.hide()

    def follow(self, anchor: QPoint, seconds: float):
        self._anchor = anchor
        self._seconds = seconds
        if self.isVisible():
            self._place()

        # Если лента/кэш уже знают кадр поблизости — показываем мгновенно, без скрытия окна.
        if self._worker is not None and self._path:
            hit = self._worker.nearest(self._path, seconds)
            if hit is not None:
                hit_ts, hit_img = hit
                if (self._shown_ts is None or self._image.isNull()
                        or abs(hit_ts - seconds) < abs(self._shown_ts - seconds) - 1e-4):
                    self._show_frame(hit_ts, hit_img)
                if abs(hit_ts - seconds) <= self._tolerance():
                    self._timer.stop()
                    self._worker.ensure_storyboard(self._path, self._duration)
                    return

        # Не блокируемся в ожидании старого запроса: таймер всегда перенацеливает hover.
        if not self._timer.isActive():
            self._timer.start(45 if self._image.isNull() else 25)

    def _tolerance(self) -> float:
        step = storyboard_step(self._duration) if self._duration > 0 else 1.0
        tol = max(1.0, step * 0.75)
        if self._view_span is not None:
            tol = min(tol, max(0.35, self._view_span / 24.0))
        return tol

    def _request(self):
        if self._seconds is not None and self._bar.isVisible():
            self.requested.emit(self._seconds)

    def load(self, worker: SeekStoryboard, path: str, seconds: float, *, duration: float = 0.0):
        if self._worker is not worker:
            if self._worker is not None:
                for sig, slot in (
                    (self._worker.frame_ready, self._on_frame_ready),
                    (self._worker.storyboard_frame, self._on_storyboard_frame),
                ):
                    try:
                        sig.disconnect(slot)
                    except (RuntimeError, TypeError):
                        pass
            self._worker = worker
            worker.frame_ready.connect(self._on_frame_ready)
            worker.storyboard_frame.connect(self._on_storyboard_frame)
        if self._path != path:
            self._path = path
            self._shown_ts = None
            self._image = QImage()
        if duration > 0:
            self._duration = duration
        worker.request_hover(path, seconds, self._duration)

    @Slot(str, float, QImage)
    def _on_frame_ready(self, path: str, seconds: float, image: QImage):
        if self._seconds is None or path != self._path or not self._bar.isVisible():
            return
        if image.isNull():
            if self._image.isNull():
                self.hide()
            return
        if (self._shown_ts is None or self._image.isNull()
                or abs(seconds - self._seconds) <= abs(self._shown_ts - self._seconds) + 1e-3):
            self._show_frame(seconds, image)

    @Slot(str, float)
    def _on_storyboard_frame(self, path: str, ts: float):
        if (self._seconds is None or path != self._path
                or not self._bar.isVisible() or self._worker is None):
            return
        if (self._shown_ts is None or self._image.isNull()
                or abs(ts - self._seconds) < abs(self._shown_ts - self._seconds) - 1e-4):
            hit = self._worker.nearest(path, self._seconds)
            if hit is not None:
                self._show_frame(*hit)

    def _show_frame(self, ts: float, image: QImage):
        if image.isNull() or not self._bar.isVisible():
            return
        self._shown_ts = ts
        self._image = image
        self.resize(image.size().scaled(QSize(192, 132), Qt.KeepAspectRatio))
        self._place()
        self.show()
        self.update()

    def _place(self):
        pt = self._bar.mapToGlobal(self._anchor)
        screen = self._bar.screen().geometry()
        left = max(screen.left(), self._bar.mapToGlobal(QPoint()).x())
        right = min(screen.right() + 1, self._bar.mapToGlobal(QPoint(self._bar.width(), 0)).x())
        x = max(left, min(pt.x() - self.width() // 2, right - self.width()))
        self.move(x, max(screen.top(), pt.y() - self.height() - 4))

    def paintEvent(self, event):
        if self._image.isNull():
            return
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 7, 7)
        p.setClipPath(outline)
        p.drawImage(self.rect(), self._image)
        p.setClipping(False)
        p.setPen(QColor(255, 255, 255, 105))
        p.drawPath(outline)
        p.end()
