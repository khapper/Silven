"""Общий виджет однострочной бегущей строки и отрисовка текста с плавной прокруткой."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter
from PySide6.QtWidgets import QWidget

from . import theme

MARQUEE_INTERVAL_MS = 33
MARQUEE_SPEED_PX_S = 22.0
MARQUEE_CUR_PAUSE_S = 1.4
MARQUEE_HOVER_PAUSE_S = 0.45
MARQUEE_GAP = "     •     "


def draw_marquee_text(
    painter: QPainter,
    rect: QRect | QRectF,
    font: QFont,
    color: QColor,
    text: str,
    *,
    animate: bool,
    t0: float,
    pause_s: float,
    align_when_fit: Qt.AlignmentFlag = Qt.AlignLeft,
):
    """Отрисовать строку: статично, если влезает, либо плавной бегущей строкой."""
    rf = QRectF(rect)
    if not text or rf.width() <= 4.0:
        return
    fm = QFontMetricsF(font)
    painter.setRenderHint(QPainter.TextAntialiasing, True)
    painter.setFont(font)
    painter.setPen(color)
    painter.save()
    painter.setClipRect(rf)
    text_w = float(fm.horizontalAdvance(text))
    if text_w <= rf.width() + 0.5:
        painter.drawText(rf, Qt.AlignVCenter | align_when_fit, text)
    elif not animate:
        elided = fm.elidedText(text, Qt.ElideRight, rf.width())
        painter.drawText(rf, Qt.AlignVCenter | Qt.AlignLeft, elided)
    else:
        full = text + MARQUEE_GAP
        cycle_w = float(fm.horizontalAdvance(full))
        loop_s = pause_s + cycle_w / MARQUEE_SPEED_PX_S
        elapsed = max(0.0, time.monotonic() - t0) % loop_s
        dx = 0.0 if elapsed < pause_s else (elapsed - pause_s) * MARQUEE_SPEED_PX_S
        x1 = float(rf.left()) - dx
        y = float(rf.top())
        h = float(rf.height())
        painter.drawText(QRectF(x1, y, cycle_w + 16.0, h), Qt.AlignVCenter | Qt.AlignLeft, full)
        if x1 + cycle_w < float(rf.right()):
            painter.drawText(
                QRectF(x1 + cycle_w, y, text_w + 16.0, h),
                Qt.AlignVCenter | Qt.AlignLeft,
                text,
            )
    painter.restore()


class MarqueeLabel(QWidget):
    """Однострочный заголовок с плавной прокруткой, если название не помещается по ширине."""

    def __init__(
        self,
        text: str = "",
        *,
        align: Qt.AlignmentFlag = Qt.AlignLeft,
        font_px: int = 15,
        weight: QFont.Weight = theme.SEMIBOLD,
        color: str = theme.TEXT,
        hint_max_w: int = 16777215,
        pause_s: float = MARQUEE_CUR_PAUSE_S,
        parent=None,
    ):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._text = text
        self._align = align
        self._color = QColor(color)
        self._max_w = 16777215
        self._hint_max_w = max(40, int(hint_max_w))
        self._pause_s = float(pause_s)
        self._marquee_enabled = True
        self._t0 = time.monotonic()

        f = QFont(theme.UI_FAMILY)
        f.setPixelSize(font_px)
        f.setWeight(weight)
        f.setHintingPreference(QFont.PreferNoHinting)
        self.setFont(f)

        self._timer = QTimer(self, interval=MARQUEE_INTERVAL_MS)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self.setFixedHeight(max(math.ceil(QFontMetricsF(f).height()) + 2, 18))

    def text(self) -> str:
        return self._text

    def setText(self, text: str):
        val = str(text or "")
        if val != self._text:
            self._text = val
            self._t0 = time.monotonic()
            self.updateGeometry()
        self._sync_timer()
        self.update()

    def set_color(self, color: str | QColor) -> None:
        self._color = QColor(color)
        self.update()

    def set_max_text_width(self, max_w: int):
        w = max(80, int(max_w))
        if w != self._max_w:
            self._max_w = w
            self.setMaximumWidth(w)
            self.updateGeometry()
            self._sync_timer()
            self.update()

    def sizeHint(self) -> QSize:
        tw = math.ceil(QFontMetricsF(self.font()).horizontalAdvance(self._text)) + 2
        cap = min(self._max_w, self._hint_max_w)
        if cap < 16777215:
            tw = min(tw, cap)
        return QSize(max(tw, 24), self.height())

    def minimumSizeHint(self) -> QSize:
        min_w = self.minimumWidth() or 80
        return QSize(min(min_w, self._max_w), self.height())

    def _has_overflow(self) -> bool:
        if not self._text or self.width() <= 4:
            return False
        return float(QFontMetricsF(self.font()).horizontalAdvance(self._text)) > float(self.width()) + 0.5

    def set_marquee_enabled(self, enabled: bool) -> None:
        self._marquee_enabled = bool(enabled)
        self._sync_timer()
        self.update()

    def _tick(self):
        if self.window().isMinimized() or not self.isVisible():
            self._timer.stop()
        elif time.monotonic() - self._t0 >= self._pause_s:
            self.update()

    def _sync_timer(self):
        if self.isVisible() and not self.window().isMinimized() and self._marquee_enabled and self._has_overflow():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def showEvent(self, e):
        super().showEvent(e)
        self._sync_timer()
        # При восстановлении Qt может показать дочерний виджет до снятия WindowMinimized.
        if self.window().isMinimized():
            QTimer.singleShot(0, self, self._sync_timer)

    def hideEvent(self, e):
        super().hideEvent(e)
        self._timer.stop()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._sync_timer()

    def paintEvent(self, e):
        p = QPainter(self)
        draw_marquee_text(
            p,
            self.rect(),
            self.font(),
            self._color,
            self._text,
            animate=self._marquee_enabled and self._has_overflow(),
            t0=self._t0,
            pause_s=self._pause_s,
            align_when_fit=self._align,
        )
        p.end()
