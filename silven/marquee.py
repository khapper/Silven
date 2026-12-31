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
MARQUEE_SPEED_CHOICES = (("Slow", 18), ("Normal", 24), ("Fast", 32))
_SHORT_OVERFLOW = 10.0
MARQUEE_CUR_PAUSE_S = 1.4
MARQUEE_HOVER_PAUSE_S = 0.35
MARQUEE_GAP = "     •     "
_EDGE_FADE_PX = 10.0
_STRIP_CACHE_MAX = 32
_STRIP_BUDGET = 30 * 1024 * 1024
_BUFFER_BUDGET = 2 * 1024 * 1024
_MAX_STRIP_BYTES = 8 * 1024 * 1024
_MAX_TEXT_LENGTH = 2048
_buffers: OrderedDict[tuple, QPixmap] = OrderedDict()
_TEXT_WIDTH_CACHE_MAX = 512
_strip_cache: OrderedDict[tuple, QPixmap] = OrderedDict()
_text_width_cache: OrderedDict[tuple, float] = OrderedDict()
_marquee_fps = 0
_speed = MARQUEE_SPEED_PX_S
_frame_now: float = 0.0


def measure_text_width(text: str, font: QFont) -> float:
    """Кэшированный horizontalAdvance(), чтобы не создавать QFontMetricsF на каждом кадре."""
    if not text:
        return 0.0
    if len(text) > _MAX_TEXT_LENGTH + len(MARQUEE_GAP):
        text = text[:_MAX_TEXT_LENGTH] + "…"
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
    """Ноль означает автоматический выбор частоты по скорости и масштабу."""
    global _marquee_fps
    try:
        value = int(fps)
    except (TypeError, ValueError):
        value = MARQUEE_DEFAULT_FPS
    _marquee_fps = max(20, min(60, value)) if value else 0
    return _marquee_fps


def set_marquee_speed(speed: int) -> None:
    global _speed
    _speed = next((float(n) for _, n in MARQUEE_SPEED_CHOICES if speed == n), MARQUEE_SPEED_PX_S)


def get_marquee_fps() -> int:
    return _marquee_fps


def _auto_fps(refresh_rate: float) -> int:
    # Частота экрана задаёт ритм кадров. Совпадающие позиции пропускаем уже
    # при отрисовке, чтобы не терять плавность из-за округления времени.
    return min(60, max(24, round(refresh_rate))) if refresh_rate > 0 else 60


def _now_for_marquee() -> float:
    return _frame_now if _frame_now > 0.0 else time.monotonic()


class _MarqueeClock(QObject):
    """Единый таймер для всех активных бегущих строк: синхронизирует перерисовки в одном тике."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._handles: list[MarqueeTickHandle] = []
        self._deadline = 0.0
        self._timer = QTimer(self, singleShot=True)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._dispatch)

    def add(self, handle: MarqueeTickHandle) -> None:
        if handle not in self._handles:
            self._handles.append(handle)
        if len(self._handles) == 1:
            self._deadline = time.monotonic()
            self._schedule()

    def _schedule(self):
        if not self._handles:
            return
        fps = _marquee_fps
        if not fps:
            for handle in self._handles:
                screen = handle.surface.screen()
                fps = max(fps, _auto_fps(screen.refreshRate() if screen else 60))
                if fps == 60:
                    break
        # Считаем сроки от предыдущего кадра, не накапливая округление 16,67 до 16 мс.
        now = time.monotonic()
        period = 1.0 / fps
        self._deadline += period
        if self._deadline <= now:
            self._deadline += (1 + math.floor((now - self._deadline) / period)) * period
        self._timer.start(max(1, round((self._deadline - now) * 1000)))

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
            self._schedule()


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

    def __init__(self, owner: QObject, callback, *, surface: QWidget) -> None:
        self.surface = surface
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


def _bytes(pm: QPixmap) -> int:
    return pm.width() * pm.height() * pm.depth() // 8


def _cycle_px(text: str, font: QFont, dpr: float) -> int:
    return round(measure_text_width(text + MARQUEE_GAP, font) * dpr)


def _can_scroll(text: str, font: QFont, text_w: float, dpr: float, height: int) -> bool:
    # Не создаём гигантские растры для повреждённых или аномально длинных тегов.
    if len(text) > _MAX_TEXT_LENGTH:
        return False
    width_px = _cycle_px(text, font, dpr) + math.ceil((text_w + 16) * dpr)
    return width_px <= 32000 and width_px * math.ceil(height * dpr) * 4 <= _MAX_STRIP_BYTES


def _cached_marquee_strip(
    text: str,
    font: QFont,
    color: QColor,
    dpr: float,
    height_px: int,
) -> QPixmap:
    """Растеризуем две копии текста только при первом запросе полосы."""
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

    full = text + MARQUEE_GAP
    cycle_w = _cycle_px(text, font, dpr) / dpr
    text_w = measure_text_width(text, font)
    logical_w = cycle_w + text_w + 16.0
    pm = QPixmap(max(1, int(round(logical_w * dpr))), max(1, int(round(height_px * dpr))))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    sp = QPainter(pm)
    sp.setRenderHint(QPainter.TextAntialiasing, True)
    sp.setFont(font)
    sp.setPen(color)
    # Обе копии имеют одинаковую раскладку и начинаются на целом физическом
    # пикселе. На стыке нет смещения из-за дробной ширины или кернинга.
    bounds = QRectF(0.0, 0.0, logical_w, float(height_px))
    sp.drawText(bounds, Qt.AlignVCenter | Qt.AlignLeft, full)
    sp.translate(cycle_w, 0.0)
    sp.drawText(bounds, Qt.AlignVCenter | Qt.AlignLeft, full)
    sp.end()

    used = sum(_bytes(entry) for entry in _strip_cache.values()) + _bytes(pm)
    while _strip_cache and (len(_strip_cache) >= _STRIP_CACHE_MAX or used > _STRIP_BUDGET):
        _, old = _strip_cache.popitem(last=False)
        used -= _bytes(old)
    if not pm.isNull() and used <= _STRIP_BUDGET:
        _strip_cache[key] = pm
    return pm


def _motion(distance: float, elapsed: float, pause: float, *, bounce: bool) -> float:
    """Длинный текст идёт непрерывно. Короткий задерживается у обоих краёв."""
    if distance <= 0:
        return 0.0
    elapsed = max(0.0, elapsed)
    if not bounce:
        return (max(0.0, elapsed - pause) * _speed) % distance
    leg = pause + distance / _speed
    phase = elapsed % (2 * leg)
    returning = phase >= leg
    t = phase - (leg if returning else 0.0)
    x = max(0.0, t - pause) * _speed
    return distance - x if returning else x


def marquee_position(text: str, font: QFont, width: float, height: int, dpr: float,
                      t0: float, pause: float) -> int | None:
    """Общая позиция для проверки кадра и рисования, в физических пикселях."""
    text_w = measure_text_width(text, font)
    overflow = text_w - width
    if width <= 4 or overflow <= 0.5 or not _can_scroll(text, font, text_w, dpr, height):
        return None
    bounce = overflow <= _SHORT_OVERFLOW
    span = round(overflow * dpr) if bounce else _cycle_px(text, font, dpr)
    pos = round(_motion(span / dpr, _now_for_marquee() - t0, pause, bounce=bounce) * dpr)
    return pos if bounce or pos < span else 0


def _slice_buffer(w: int, h: int, dpr: float) -> QPixmap:
    # Вызовы paint идут последовательно в GUI-потоке. Буфер очищается перед каждым использованием.
    key = (w, h, dpr)
    if key in _buffers:
        _buffers.move_to_end(key)
        return _buffers[key]
    buf = QPixmap(w, h)
    buf.setDevicePixelRatio(dpr)
    if _bytes(buf) <= _BUFFER_BUDGET:
        used = sum(_bytes(pm) for pm in _buffers.values()) + _bytes(buf)
        while _buffers and (len(_buffers) >= 16 or used > _BUFFER_BUDGET):
            used -= _bytes(_buffers.popitem(last=False)[1])
        _buffers[key] = buf
    return buf


def _draw_faded_slice(painter: QPainter, rf: QRectF, pm: QPixmap, src_x: float, dpr: float, fade_left: float, fade_right: float) -> None:
    """Отрисовать видимый срез бегущей строки с мягким затуханием по краям (работает на любом фоне)."""
    w_px = max(1, int(round(rf.width() * dpr)))
    h_px = max(1, int(round(rf.height() * dpr)))
    buf = _slice_buffer(w_px, h_px, dpr)
    buf.fill(Qt.transparent)
    bp = QPainter(buf)
    src = QRectF(src_x, 0.0, rf.width() * dpr, rf.height() * dpr)
    bp.drawPixmap(QRectF(0.0, 0.0, rf.width(), rf.height()), pm, src)
    fade_w = min(_EDGE_FADE_PX, rf.width() * 0.25)
    if fade_w >= 2.0:
        grad = QLinearGradient(0.0, 0.0, rf.width(), 0.0)
        frac = fade_w / rf.width()
        grad.setColorAt(0.0, QColor(0, 0, 0, round(255 * (1 - fade_left))))
        grad.setColorAt(frac, QColor(0, 0, 0, 255))
        grad.setColorAt(1.0 - frac, QColor(0, 0, 0, 255))
        grad.setColorAt(1.0, QColor(0, 0, 0, round(255 * (1 - fade_right))))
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
    frame_x: int | None = None,
):
    """Отрисовать строку: статично, если влезает, либо плавной бегущей строкой из QPixmap-кэша."""
    rf = QRectF(rect)
    if not text or rf.width() <= 4.0:
        return
    painter.save()
    painter.setClipRect(rf)
    if len(text) > _MAX_TEXT_LENGTH:
        text = text[:_MAX_TEXT_LENGTH] + "…"
        animate = False
    dpr = max(1.0, painter.device().devicePixelRatioF())
    height_px = max(1, int(round(rf.height())))
    text_w = measure_text_width(text, font)
    if text_w <= rf.width() + 0.5:
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setFont(font)
        painter.setPen(color)
        painter.drawText(rf, Qt.AlignVCenter | align_when_fit, text)
    elif not animate or not _can_scroll(text, font, text_w, dpr, height_px):
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setFont(font)
        painter.setPen(color)
        elided = QFontMetricsF(font).elidedText(text, Qt.ElideRight, rf.width())
        painter.drawText(rf, Qt.AlignVCenter | Qt.AlignLeft, elided)
    else:
        pm = _cached_marquee_strip(text, font, color, dpr, height_px)
        src_x = frame_x
        if src_x is None:
            src_x = marquee_position(text, font, rf.width(), height_px, dpr, t0, pause_s) or 0
        # Привязка к физическому пикселю сохраняет чёткость тонких штрихов.
        overflow = text_w - rf.width()
        # Убираем затухание постепенно, без вспышки первой буквы на стыке.
        edge = _EDGE_FADE_PX * dpr
        if overflow <= _SHORT_OVERFLOW:
            left = src_x
            right = max(0, round(overflow * dpr) - src_x)
        else:
            left = min(src_x, max(0, _cycle_px(text, font, dpr) - src_x))
            right = edge
        _draw_faded_slice(painter, rf, pm, src_x, dpr, min(1.0, left / edge), min(1.0, right / edge))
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
        self._last_src_x: int | None = None

        f = QFont(theme.UI_FAMILY)
        f.setPixelSize(font_px)
        f.setWeight(weight)
        f.setHintingPreference(QFont.PreferNoHinting)
        self.setFont(f)

        self._timer = MarqueeTickHandle(self, self._tick, surface=self)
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

    def restart_scroll(self) -> None:
        self._t0 = time.monotonic()
        self._last_src_x = None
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
        width = measure_text_width(self._text, self.font())
        return width > self.width() + 0.5 and _can_scroll(self._text, self.font(), width, self.devicePixelRatioF(), self.height())

    def set_marquee_enabled(self, enabled: bool) -> None:
        self._marquee_enabled = bool(enabled)
        self._last_src_x = None
        self._sync_timer()
        self.update()

    def _tick(self):
        if self.window().isMinimized() or not self.isVisible():
            self._timer.stop()
            return
        src_x = marquee_position(self._text, self.font(), self.width(), self.height(),
                                  self.devicePixelRatioF(), self._t0, self._pause_s)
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
            frame_x=self._last_src_x,
        )
        p.end()
