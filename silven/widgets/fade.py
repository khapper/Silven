"""«Шторка» для плавных переходов поверх видео.

Окно видео принадлежит mpv (нативное окно), и средствами Qt его не сделать
полупрозрачным. Поэтому поверх него кладём своё окно — со снимком стартового экрана
или чёрной заливкой — и плавно меняем прозрачность всего этого окна.
Следующий шаг перехода запускается по окончании анимации, а не по таймеру.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEasingCurve, QRect, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QWidget


class FadeOverlay(QWidget):
    def __init__(self, owner: QWidget):
        super().__init__(owner, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
                         | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setObjectName("FadeOverlay")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._pixmap: QPixmap | None = None
        self._done: Callable | None = None
        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.InOutQuad)
        self._anim.valueChanged.connect(lambda v: self.setWindowOpacity(float(v)))
        self._anim.finished.connect(self._finished)

    @property
    def running(self) -> bool:
        return self._anim.state() == QVariantAnimation.Running

    def run(self, rect: QRect, start: float, end: float, ms: int,
            pixmap: QPixmap | None = None, done: Callable | None = None):
        """Показать шторку над rect (экранные координаты) и сменить её прозрачность
        start → end за ms. done — что сделать по окончании. Новый запуск отменяет
        предыдущий вместе с его done: переход, который уже не нужен, не доделывается."""
        self._anim.stop()
        self._done = done
        self._pixmap = pixmap
        self.setGeometry(rect)
        self.setWindowOpacity(start)
        self.show()
        self.raise_()
        self.update()
        self._anim.setStartValue(float(start))
        self._anim.setEndValue(float(end))
        self._anim.setDuration(ms)
        self._anim.start()

    def cancel(self):
        self._anim.stop()
        self._done = None
        self.hide()

    def _finished(self):
        done, self._done = self._done, None
        if float(self._anim.endValue()) <= 0.0:
            self.hide()
            self._pixmap = None
        if done is not None:
            done()

    def paintEvent(self, e):
        p = QPainter(self)
        if self._pixmap is not None and not self._pixmap.isNull():
            p.drawPixmap(self.rect(), self._pixmap)
        else:
            p.fillRect(self.rect(), QColor(0, 0, 0))
        p.end()
