"""Общий виджет однострочной бегущей строки и отрисовка текста с плавной прокруткой."""
from __future__ import annotations

from collections import OrderedDict
import math
import time

from PySide6.QtCore import QObject, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from . import theme

MARQUEE_FPS_CHOICES = (24, 30, 40, 60)
MARQUEE_DEFAULT_FPS = 40
MARQUEE_INTERVAL_MS = 1000 // MARQUEE_DEFAULT_FPS
MARQUEE_SPEED_PX_S = 24.0
MARQUEE_CUR_PAUSE_S = 1.4
MARQUEE_HOVER_PAUSE_S = 0.45
MARQUEE_GAP = "     •     "
_EDGE_FADE_PX = 10.0
_STRIP_CACHE_MAX = 32
_TEXT_WIDTH_CACHE_MAX = 512
_strip_cache: OrderedDict[tuple, tuple[QPixmap, float, float]] = OrderedDict()
_text_width_cache: OrderedDict[tuple, float] = OrderedDict()
_marquee_fps: int = MARQUEE_DEFAULT_FPS
_frame_now: float = 0.0


def measure_text_width(text: str, font: QFont) -> float:
    """Кэшированный horizontalAdvance(), чтобы не создавать QFontMetricsF на каждом кадре."""
    if not text:
        return 0.0
    key = (text, font.family(), font.pixelSize(), round(float(font.pointSizeF()), 2), int(font.weight()))
    hit = _text_width_cache.get(key)
    if hit is not None:
        _text_width_cache.move_to_end(key)
        return hit
    width = float(QFontMetricsF(font).horizontalAdvance(text))
    _text_width_cache[key] = width
    while len(_text_width_cache) > _TEXT_WIDTH_CACHE_MAX:
        _text_width_cache.popitem(last=False)
    return width


def set_marquee_fps(fps: int) -> int:
    """Установить частоту обновления всех бегущих строк (20–60 fps) на лету."""
    global _marquee_fps
    try:
        clamped = max(20, min(60, int(fps)))
    except (TypeError, ValueError):
        clamped = MARQUEE_DEFAULT_FPS
    _marquee_fps = clamped
    interval = max(10, 1000 // clamped)
    if _shared_clock is not None:
        try:
            _shared_clock._timer.setInterval(interval)
        except RuntimeError:
            pass
    return clamped


def get_marquee_fps() -> int:
    return _marquee_fps


def _now_for_marquee() -> float:
    return _frame_now if _frame_now > 0.0 else time.monotonic()


class _MarqueeClock(QObject):
    """Единый таймер для всех активных бегущих строк: синхронизирует перерисовки в одном тике."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._handles: list[MarqueeTickHandle] = []
        self._timer = QTimer(self, interval=max(10, 1000 // _marquee_fps))
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._dispatch)

    def add(self, handle: MarqueeTickHandle) -> None:
        if handle not in self._handles:
            self._handles.append(handle)
        if not self._timer.isActive():
            self._timer.start()

    def remove(self, handle: MarqueeTickHandle) -> None:
        try:
            self._handles.remove(handle)
        except ValueError:
            return
        if not self._handles:
            self._timer.stop()

    def _dispatch(self) -> None:
        global _frame_now
        _frame_now = time.monotonic()
        try:
            for handle in list(self._handles):
                if not handle._active:
                    self.remove(handle)
                    continue
                try:
                    handle._callback()
                except RuntimeError:
                    handle.stop()
        finally:
            _frame_now = 0.0


_shared_clock: _MarqueeClock | None = None


def _get_marquee_clock() -> _MarqueeClock:
    global _shared_clock
    app = QApplication.instance()
    if _shared_clock is not None:
        try:
            if _shared_clock.parent() is app:
                return _shared_clock
        except RuntimeError:
            _shared_clock = None
    _shared_clock = _MarqueeClock(app)
    return _shared_clock


class MarqueeTickHandle:
    """Лёгкая обёртка над общим таймером бегущей строки с интерфейсом start/stop/isActive."""

    def __init__(self, owner: QObject, callback) -> None:
        self._callback = callback
        self._active = False
        owner.destroyed.connect(self.stop)

    def isActive(self) -> bool:
        return self._active

    def start(self) -> None:
        if not self._active:
            self._active = True
            _get_marquee_clock().add(self)

    def stop(self) -> None:
        if self._active:
            self._active = False
            if _shared_clock is not None:
                try:
                    _shared_clock.remove(self)
                except RuntimeError:
                    pass


def _cached_marquee_strip(
    text: str,
    font: QFont,
    color: QColor,
    dpr: float,
    height_px: int,
) -> tuple[QPixmap, float, float]:
    """Вернуть закэшированную DPR-полоску (QPixmap, cycle_w, text_w) для плавной прокрутки без перерастеризации."""
    key = (
        text,
        font.family(),
        font.pixelSize(),
        round(float(font.pointSizeF()), 2),
        int(font.weight()),
        color.rgba(),
        round(dpr, 3),
        height_px,
    )
    hit = _strip_cache.get(key)
    if hit is not None:
        _strip_cache.move_to_end(key)
        return hit

    fm = QFontMetricsF(font)
    full = text + MARQUEE_GAP
    cycle_w = float(fm.horizontalAdvance(full))
    text_w = float(fm.horizontalAdvance(text))
    logical_w = cycle_w + text_w + 16.0
    pm = QPixmap(max(1, int(round(logical_w * dpr))), max(1, int(round(height_px * dpr))))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    sp = QPainter(pm)
    sp.setRenderHint(QPainter.TextAntialiasing, True)
    sp.setFont(font)
    sp.setPen(color)
    sp.drawText(QRectF(0.0, 0.0, logical_w, float(height_px)), Qt.AlignVCenter | Qt.AlignLeft, full + text)
    sp.end()

    val = (pm, cycle_w, text_w)
    _strip_cache[key] = val
    while len(_strip_cache) > _STRIP_CACHE_MAX:
        _strip_cache.popitem(last=False)
    return val


def _marquee_offset_px(cycle_w: float, t0: float, pause_s: float) -> float:
    """Текущее смещение бегущей строки в логических пикселях с учётом паузы в начале цикла."""
    if cycle_w <= 0.0:
        return 0.0
    loop_s = pause_s + cycle_w / MARQUEE_SPEED_PX_S
    elapsed = max(0.0, _now_for_marquee() - t0) % loop_s
    return 0.0 if elapsed < pause_s else (elapsed - pause_s) * MARQUEE_SPEED_PX_S


def _draw_faded_slice(painter: QPainter, rf: QRectF, pm: QPixmap, src_x: float, dpr: float, fade_left: bool) -> None:
    """Отрисовать видимый срез бегущей строки с мягким затуханием по краям (работает на любом фоне)."""
    w_px = max(1, int(round(rf.width() * dpr)))
    h_px = max(1, int(round(rf.height() * dpr)))
    buf = QPixmap(w_px, h_px)
    buf.setDevicePixelRatio(dpr)
    buf.fill(Qt.transparent)
    bp = QPainter(buf)
    src = QRectF(src_x, 0.0, rf.width() * dpr, rf.height() * dpr)
    bp.drawPixmap(QRectF(0.0, 0.0, rf.width(), rf.height()), pm, src)
    fade_w = min(_EDGE_FADE_PX, rf.width() * 0.25)
    if fade_w >= 2.0:
        grad = QLinearGradient(0.0, 0.0, rf.width(), 0.0)
        frac = fade_w / rf.width()
        if fade_left:
            grad.setColorAt(0.0, QColor(0, 0, 0, 0))
            grad.setColorAt(frac, QColor(0, 0, 0, 255))
        else:
            grad.setColorAt(0.0, QColor(0, 0, 0, 255))
        grad.setColorAt(max(frac, 1.0 - frac), QColor(0, 0, 0, 255))
        grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        bp.setCompositionMode(QPainter.CompositionMode_DestinationIn)
        bp.fillRect(QRectF(0.0, 0.0, rf.width(), rf.height()), grad)
    bp.end()
    painter.drawPixmap(rf.topLeft(), buf)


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
    """Отрисовать строку: статично, если влезает, либо плавной бегущей строкой из QPixmap-кэша."""
    rf = QRectF(rect)
    if not text or rf.width() <= 4.0:
        return
    painter.save()
    painter.setClipRect(rf)
    text_w = measure_text_width(text, font)
    if text_w <= rf.width() + 0.5:
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setFont(font)
        painter.setPen(color)
        painter.drawText(rf, Qt.AlignVCenter | align_when_fit, text)
    elif not animate:
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setFont(font)
        painter.setPen(color)
        elided = QFontMetricsF(font).elidedText(text, Qt.ElideRight, rf.width())
        painter.drawText(rf, Qt.AlignVCenter | Qt.AlignLeft, elided)
    else:
        dev = painter.device()
        dpr = max(1.0, float(dev.devicePixelRatioF())) if dev is not None else 1.0
        height_px = max(1, int(round(rf.height())))
        pm, cycle_w, _ = _cached_marquee_strip(text, font, color, dpr, height_px)
        dx = _marquee_offset_px(cycle_w, t0, pause_s)
        # Привязка к физическому пикселю DPR убирает чередование «резко/мыльно» на медленной прокрутке.
        src_x = float(round(dx * dpr))
        _draw_faded_slice(painter, rf, pm, src_x, dpr, fade_left=dx > 0.5)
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
        self._last_src_x: float | None = None

        f = QFont(theme.UI_FAMILY)
        f.setPixelSize(font_px)
        f.setWeight(weight)
        f.setHintingPreference(QFont.PreferNoHinting)
        self.setFont(f)

        self._timer = MarqueeTickHandle(self, self._tick)
        self.setFixedHeight(max(math.ceil(QFontMetricsF(f).height()) + 2, 18))

    def text(self) -> str:
        return self._text

    def setText(self, text: str):
        val = str(text or "")
        if val != self._text:
            self._text = val
            self._t0 = time.monotonic()
            self._last_src_x = None
            self.updateGeometry()
        self._sync_timer()
        self.update()

    def set_color(self, color: str | QColor) -> None:
        self._color = QColor(color)
        self._last_src_x = None
        self.update()

    def set_max_text_width(self, max_w: int):
        w = max(80, int(max_w))
        if w != self._max_w:
            self._max_w = w
            self._last_src_x = None
            self.setMaximumWidth(w)
            self.updateGeometry()
            self._sync_timer()
            self.update()

    def sizeHint(self) -> QSize:
        tw = math.ceil(measure_text_width(self._text, self.font())) + 2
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
        return measure_text_width(self._text, self.font()) > float(self.width()) + 0.5

    def set_marquee_enabled(self, enabled: bool) -> None:
        self._marquee_enabled = bool(enabled)
        self._last_src_x = None
        self._sync_timer()
        self.update()

    def _tick(self):
        if self.window().isMinimized() or not self.isVisible():
            self._timer.stop()
            return
        cycle_w = measure_text_width(self._text + MARQUEE_GAP, self.font())
        dx = _marquee_offset_px(cycle_w, self._t0, self._pause_s)
        dpr = max(1.0, float(self.devicePixelRatioF()))
        src_x = float(round(dx * dpr))
        if src_x != self._last_src_x:
            self._last_src_x = src_x
            self.update()

    def _sync_timer(self):
        if self.isVisible() and not self.window().isMinimized() and self._marquee_enabled and self._has_overflow():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def showEvent(self, e):
        super().showEvent(e)
        self._last_src_x = None
        self._sync_timer()
        # При восстановлении Qt может показать дочерний виджет до снятия WindowMinimized.
        if self.window().isMinimized():
            QTimer.singleShot(0, self, self._sync_timer)

    def hideEvent(self, e):
        super().hideEvent(e)
        self._timer.stop()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._last_src_x = None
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
