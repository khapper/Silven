"""Превью над временем таймлайна, в том числе поверх нативного окна mpv."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath
from PySide6.QtWidgets import QWidget

from ..thumbs import Thumbnailer


class SeekPreview(QWidget):
    requested = Signal(float)
    _MAX_LAG_PX = 48

    def __init__(self, bar: QWidget):
        super().__init__(bar, Qt.ToolTip | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._bar = bar
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._request)
        self._worker: Thumbnailer | None = None
        self._pending: tuple[str, float] | None = None
        self._seconds: float | None = None
        self._anchor = QPoint()
        self._frame_x = 0
        self._image = QImage()

    def reset(self):
        self._timer.stop()
        self._pending = None
        self._seconds = None
        self._image = QImage()
        self.hide()

    def follow(self, anchor: QPoint, seconds: float):
        self._anchor = anchor
        if self.isVisible():
            if abs(anchor.x() - self._frame_x) > self._MAX_LAG_PX:
                self.hide()
            else:
                self._place()
        if self._seconds == seconds:
            return
        # Не перезапускаем таймер на каждом пикселе, иначе при движении кадров не будет.
        if self._pending is None and not self._timer.isActive():
            self._timer.start(90 if self._seconds is None else 35)
        self._seconds = seconds

    def _request(self):
        if self._seconds is not None and self._bar.isVisible():
            self.requested.emit(self._seconds)

    def load(self, worker: Thumbnailer, path: str, seconds: float):
        if self._worker is None:
            self._worker = worker
            worker.preview_ready.connect(self._ready)
        self._pending = (path, round(seconds, 3))
        self._requested_at = self._seconds
        self._requested_x = self._anchor.x()
        worker.request("hover", *self._pending)

    @Slot(str, float, QImage)
    def _ready(self, path: str, seconds: float, image: QImage):
        if self._pending != (path, seconds):
            return
        self._pending = None
        if self._seconds != self._requested_at:
            self._timer.start(0)
            # После скачка курсора не показываем кадр из другой части ролика.
            if abs(self._anchor.x() - self._requested_x) > self._MAX_LAG_PX:
                return
        if image.isNull() or not self._bar.isVisible():
            self.hide()
            return
        self._image = image
        self._frame_x = self._requested_x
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
