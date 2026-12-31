"""Превью над временем таймлайна с прямым GPU-рендером libmpv поверх нативного окна."""
from __future__ import annotations

from typing import Protocol

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from ..preview import PREVIEW_MAX_SIZE, SEEK_THROTTLE_MS, ZOOM_EXACT_DELAY_MS


class _PreviewEngine(Protocol):
    frame_ready: Signal
    video_size_ready: Signal

    def seek_preview(self, path: str, seconds: float, *, exact: bool = False) -> None: ...
    def schedule_idle_unload(self, delay_ms: int | None = None) -> None: ...
    def cancel_idle_unload(self) -> None: ...
    def unload(self, *, wait_idle: bool = False) -> None: ...


class _PreviewSurface(QWidget):
    """Нативный child-виджет, в HWND которого напрямую рендерит libmpv."""

    wid_changed = Signal(int)

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_NativeWindow)
        self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(self.backgroundRole(), QColor("#101116"))
        self.setPalette(pal)

    def event(self, event):
        if event.type() == QEvent.WinIdChange:
            try:
                self.wid_changed.emit(int(self.winId()))
            except RuntimeError:
                pass
        return super().event(event)


class SeekPreview(QWidget):
    """Плавающее окно превью кадра над полосой перемотки."""

    # (секунды, нужен ли точный кадр вместо keyframe)
    requested = Signal(float, bool)

    def __init__(self, bar: QWidget):
        # parent=None: переезд ControlBar в HudWindow/ClickOverlay (полный экран / PiP)
        # не пересоздаёт HWND окна превью и не ломает привязанный wid libmpv.
        super().__init__(
            None,
            Qt.ToolTip | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
            | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput
            | Qt.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._bar = bar
        bar.destroyed.connect(self.close)

        self._surface = _PreviewSurface(self)
        self._surface.setGeometry(1, 1, 190, 106)

        self._seek_timer = QTimer(self, singleShot=True)
        self._seek_timer.setInterval(SEEK_THROTTLE_MS)
        self._seek_timer.timeout.connect(self._emit_keyframe_request)

        self._exact_timer = QTimer(self, singleShot=True)
        self._exact_timer.setInterval(ZOOM_EXACT_DELAY_MS)
        self._exact_timer.timeout.connect(self._emit_exact_request)

        self._engine: _PreviewEngine | None = None
        self._path = ""
        self._duration = 0.0
        self._dims: tuple[int, int] | None = None
        self._view_span: float | None = None
        self._seconds: float | None = None
        self._shown_ts: float | None = None
        self._exact_requested_for: float | None = None
        self._anchor = QPoint()
        self.resize(192, 108)

    def surface_wid(self) -> int:
        return int(self._surface.winId())

    def set_view_span(self, span: float | None) -> None:
        self._view_span = span if (span is not None and span > 0) else None

    def clear_source(self) -> None:
        self.reset()
        self._path = ""
        self._duration = 0.0
        self._dims = None
        self._shown_ts = None
        self._exact_requested_for = None
        if self._engine is not None:
            self._engine.unload()

    def reset(self) -> None:
        self._seek_timer.stop()
        self._exact_timer.stop()
        self._seconds = None
        self._exact_requested_for = None
        self.hide()
        if self._engine is not None:
            self._engine.schedule_idle_unload()

    def follow(self, anchor: QPoint, seconds: float) -> None:
        self._anchor = anchor
        self._seconds = seconds
        self._exact_requested_for = None
        if self._engine is not None:
            self._engine.cancel_idle_unload()
        if self.isVisible():
            self._place()

        # В режиме зума при остановке мыши дотягиваем точный кадр через 150 мс.
        if self._view_span is not None:
            self._exact_timer.start(ZOOM_EXACT_DELAY_MS)
        else:
            self._exact_timer.stop()

        if not self._seek_timer.isActive():
            self._seek_timer.start(SEEK_THROTTLE_MS)

    def _emit_keyframe_request(self) -> None:
        if self._seconds is not None and self._bar.isVisible():
            self.requested.emit(self._seconds, False)

    def _emit_exact_request(self) -> None:
        if self._seconds is not None and self._bar.isVisible():
            self._exact_requested_for = self._seconds
            self.requested.emit(self._seconds, True)

    def load(
        self,
        engine: _PreviewEngine,
        path: str,
        seconds: float,
        *,
        duration: float = 0.0,
        exact: bool = False,
        dims: tuple[int, int] | None = None,
    ) -> None:
        if self._engine is not engine:
            if self._engine is not None:
                for sig, slot in (
                    (self._engine.frame_ready, self._on_frame_ready),
                    (self._engine.video_size_ready, self._on_video_size_ready),
                ):
                    try:
                        sig.disconnect(slot)
                    except (RuntimeError, TypeError):
                        pass
            self._engine = engine
            engine.frame_ready.connect(self._on_frame_ready)
            engine.video_size_ready.connect(self._on_video_size_ready)

        if self._path != path:
            self._path = path
            self._shown_ts = None
            self._dims = None
            self.hide()
        if duration > 0:
            self._duration = duration
        if dims is not None and dims[0] > 0 and dims[1] > 0:
            self._apply_dims(*dims)
        engine.seek_preview(path, seconds, exact=exact)

    def _apply_dims(self, w: int, h: int) -> None:
        if w <= 0 or h <= 0:
            return
        self._dims = (w, h)
        max_w, max_h = PREVIEW_MAX_SIZE
        target = QSize(w, h).scaled(QSize(max_w, max_h), Qt.KeepAspectRatio)
        target = QSize(max(48, target.width()), max(36, target.height()))
        if self.size() != target:
            self.resize(target)
        if self._seconds is not None:
            self._place()

    @Slot(str, int, int)
    def _on_video_size_ready(self, path: str, w: int, h: int) -> None:
        if path == self._path:
            self._apply_dims(w, h)

    @Slot(str, float)
    def _on_frame_ready(self, path: str, pos: float) -> None:
        if self._seconds is None or path != self._path or not self._bar.isVisible():
            return
        self._shown_ts = pos
        self._place()
        if not self.isVisible():
            self.show()
        self.update()
        # На коротких клипах с одним keyframe: если пауза и keyframe сильно мимо — дотягиваем.
        if (
            self._view_span is None
            and 0 < self._duration <= 15.0
            and abs(pos - self._seconds) > 1.5
            and self._exact_requested_for != self._seconds
            and not self._exact_timer.isActive()
        ):
            self._exact_timer.start(ZOOM_EXACT_DELAY_MS)

    def _place(self) -> None:
        pt = self._bar.mapToGlobal(self._anchor)
        scr = self._bar.screen()
        if scr is None:
            return
        screen = scr.geometry()
        left = max(screen.left(), self._bar.mapToGlobal(QPoint()).x())
        right = min(screen.right() + 1, self._bar.mapToGlobal(QPoint(self._bar.width(), 0)).x())
        x = max(left, min(pt.x() - self.width() // 2, right - self.width()))
        self.move(x, max(screen.top(), pt.y() - self.height() - 4))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        inner = self.rect().adjusted(1, 1, -1, -1)
        if inner.width() > 0 and inner.height() > 0:
            self._surface.setGeometry(inner)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(16, 17, 22))
        p.setPen(QColor(255, 255, 255, 95))
        p.drawRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))
        p.end()
