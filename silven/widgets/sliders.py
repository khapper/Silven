"""Ползунки: тонкая дорожка в духе macOS, полоса перемотки с метками монтажа, ползунок скорости в меню."""
from __future__ import annotations

import math

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import (
    QColor,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMenu,
    QSlider,
    QWidget,
    QWidgetAction,
)

from .. import theme


# ==========================================================================
# Ползунки
# ==========================================================================
class AppleSlider(QSlider):
    """Тонкая скруглённая дорожка; при наведении утолщается и появляется ручка."""

    value_hovered = Signal(float, int)  # (x в координатах дорожки, значение); x < 0 — курсор ушёл

    def __init__(self, track: float = 4, fill: str = "#ffffff", parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover)
        self.setFixedHeight(22)
        self.setCursor(Qt.PointingHandCursor)
        self._track = track
        self._fill = QColor(fill)
        self._hover = False
        self._expansion: QVariantAnimation | None = None
        self.pad = 7  # отступ дорожки от краёв (подгоняется под значки панели)
        self.pad_right: int | None = None
        self.show_value_hover = False
        self._value_hover_x = -1.0

    # геометрия ----------------------------------------------------------------
    def _rail(self) -> QRectF:
        pad = self.pad
        pad_r = pad if self.pad_right is None else self.pad_right
        return QRectF(pad, self.height() / 2, max(self.width() - pad - pad_r, 1), 0)

    def _value_at(self, x: float) -> int:
        r = self._rail()
        ratio = min(max((x - r.left()) / r.width(), 0.0), 1.0)
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def _x_of(self, value: float) -> float:
        r = self._rail()
        span = max(self.maximum() - self.minimum(), 1)
        ratio = min(max((value - self.minimum()) / span, 0.0), 1.0)
        return r.left() + ratio * r.width()

    # мышь ---------------------------------------------------------------------
    def set_fill_color(self, color: QColor):
        self._fill = QColor(color)
        self.update()

    def set_hover_animation(self, enabled: bool):
        if enabled and self._expansion is None:
            self._expansion = QVariantAnimation(self)
            self._expansion.setDuration(160)
            self._expansion.setEasingCurve(QEasingCurve.OutCubic)
            self._expansion.valueChanged.connect(lambda _: self.update())
            self._sync_hover()
        elif not enabled and self._expansion is not None:
            self._expansion.stop()
            self._expansion.deleteLater()
            self._expansion = None
            self.update()

    def _sync_hover(self):
        anim = self._expansion
        if anim is not None:
            start = float(anim.currentValue() or 0.0)
            anim.stop()
            anim.setStartValue(start)
            anim.setEndValue(2.0 if self._hover or self.isSliderDown() else 0.0)
            anim.start()
        self.update()

    def _clear_value_hover(self):
        if self._value_hover_x >= 0:
            self._value_hover_x = -1.0
            if self.show_value_hover:
                self.value_hovered.emit(-1.0, self.value())
                self.update()

    def changeEvent(self, e):
        if e.type() == QEvent.EnabledChange:
            enabled = self.isEnabled()
            if not enabled:
                self._hover = False
                self._clear_value_hover()
                self.setSliderDown(False)
                if self._expansion is not None:
                    self._expansion.stop()
            self.setCursor(Qt.PointingHandCursor if enabled else Qt.ArrowCursor)
            self.update()
        super().changeEvent(e)

    def enterEvent(self, e):
        if not self.isEnabled():
            return
        self._hover = True
        self._sync_hover()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self._clear_value_hover()
        self._sync_hover()
        super().leaveEvent(e)

    def mousePressEvent(self, e: QMouseEvent):
        if not self.isEnabled() or e.button() != Qt.LeftButton or self.maximum() <= self.minimum():
            return
        self._clear_value_hover()
        v = self._value_at(e.position().x())
        if v != self.value():
            self.setValue(v)
        self.setSliderDown(True)
        self._sync_hover()

    def mouseMoveEvent(self, e: QMouseEvent):
        if not self.isEnabled():
            return
        if self.isSliderDown():
            self._drag_to(e.position().x())
        elif self.show_value_hover and self.maximum() > self.minimum():
            r = self._rail()
            x = min(max(e.position().x(), r.left()), r.right())
            if x != self._value_hover_x:
                self._value_hover_x = x
                self.update()
            self.value_hovered.emit(x, self._value_at(x))

    def mouseReleaseEvent(self, e: QMouseEvent):
        if not self.isEnabled():
            self.setSliderDown(False)
            return
        if self.isSliderDown():
            v = self._value_at(e.position().x())
            if v != self.value():
                self.setValue(v)
            self.setSliderDown(False)  # испускает sliderReleased
            self._sync_hover()

    def _drag_to(self, x: float):
        v = self._value_at(x)
        if v != self.value():
            self.setValue(v)
            self.sliderMoved.emit(v)

    def wheelEvent(self, e):
        e.ignore()

    # рисование ----------------------------------------------------------------
    def _track_height(self) -> float:
        if not self.isEnabled():
            return self._track
        if self._expansion is not None:
            return self._track + float(self._expansion.currentValue() or 0.0)
        return self._track + (2 if (self._hover or self.isSliderDown()) else 0)

    def paint_under(self, p: QPainter, rail: QRectF, h: float):
        """Для наследников: метки под ручкой."""

    def paint_over(self, p: QPainter, rail: QRectF, h: float):
        """Для наследников: метки поверх дорожки."""

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rail = self._rail()
        h = self._track_height()
        cy = rail.top()
        track = QRectF(rail.left(), cy - h / 2, rail.width(), h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 46 if self.isEnabled() else 24))
        p.drawRoundedRect(track, h / 2, h / 2)

        self.paint_under(p, rail, h)

        if self.maximum() > self.minimum():
            x = self._x_of(self.value())
            fill = QRectF(rail.left(), cy - h / 2, max(x - rail.left(), 0), h)
            color = QColor(self._fill)
            if not self.isEnabled():
                color.setAlpha(70)
            p.setBrush(color)
            p.drawRoundedRect(fill, h / 2, h / 2)

            self.paint_over(p, rail, h)

            if self.isEnabled() and self.show_value_hover and self._value_hover_x >= 0 and not self.isSliderDown():
                gx0, gx1 = min(x, self._value_hover_x), max(x, self._value_hover_x)
                if gx1 - gx0 > 1.0:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(255, 255, 255, 42))
                    p.drawRoundedRect(QRectF(gx0, cy - h / 2.0, gx1 - gx0, h), h / 2.0, h / 2.0)
                p.setPen(QPen(QColor(0, 0, 0, 120), 1.0))
                p.setBrush(QColor(255, 255, 255, 235))
                p.drawEllipse(QPointF(self._value_hover_x, cy), 3.0, 3.0)
                p.setPen(Qt.NoPen)

            if self.isEnabled() and (self._hover or self.isSliderDown()):
                p.setBrush(QColor(0, 0, 0, 70))
                p.drawEllipse(QPointF(x, cy + 0.6), 7.5, 7.5)
                p.setBrush(QColor("#ffffff"))
                p.drawEllipse(QPointF(x, cy), 6.5, 6.5)
        else:
            self.paint_over(p, rail, h)
        p.end()


class SeekSlider(AppleSlider):
    """Полоса перемотки: метки обрезки (жёлтая рамка), замедления и A–B."""

    def __init__(self, parent=None, *, precise=False):
        super().__init__(track=4, fill=theme.ACCENT if precise else "#ffffff", parent=parent)
        self.precise = precise
        self.factor = 1.0
        if precise:
            self.setFixedHeight(26)
        self.setObjectName("SeekSlider")
        self._units_per_second = 1000.0
        self.setRange(0, 0)
        self.ab: tuple[float | None, float | None] = (None, None)
        self.trim: tuple[float | None, float | None] = (None, None)
        self.slows: list[tuple[float, float, float]] = []   # (начало, конец, скорость)
        self.cuts: list[tuple[float, float]] = []
        self.inserts: list[float] = []   # точки вставок (Insert)
        self.chapters: list[tuple[float, str]] = []  # главы (секунды, название)
        self.pending_slow: float | None = None
        self.pending_cut: float | None = None
        self.show_hover_dot = True
        self._hover_x = -1.0

    hovered = Signal(float, float)  # (x в координатах полосы, секунды); x < 0 — мышь ушла

    def set_time_range(self, lo: float, hi: float) -> None:
        maximum = 2**31 - 1
        self._units_per_second = min(1000.0, maximum / max(hi, 1.0))
        self.setRange(int(lo * self._units_per_second), min(maximum, int(hi * self._units_per_second)))

    def seconds_at(self, value: int) -> float:
        return value / self._units_per_second

    def set_position(self, seconds: float) -> None:
        value = min(self.maximum(), max(self.minimum(), seconds * self._units_per_second))
        self.setValue(int(value))

    def _in_view(self, a: float, b: float) -> bool:
        """Пересекается ли отрезок (в секундах) с видимой частью полосы."""
        return b * self._units_per_second >= self.minimum() and a * self._units_per_second <= self.maximum()

    def mousePressEvent(self, e):
        if self._hover_x >= 0:
            self._hover_x = -1.0
        self._origin_y = e.position().y()
        self._last_x = e.position().x()
        super().mousePressEvent(e)
        self._cursor_x = self._x_of(self.value())

    def _fine_drag(self, pos):
        dy = self._origin_y - pos.y()
        self.factor = 0.05 if dy >= 150 else 0.2 if dy >= 100 else 0.5 if dy >= 50 else 1.0
        rail = self._rail()
        x = self._cursor_x + (pos.x() - self._last_x) * self.factor
        self._cursor_x = min(rail.right(), max(rail.left(), x))
        self._last_x = pos.x()
        self.setValue(self._value_at(self._cursor_x))
        self.hovered.emit(self._cursor_x, self.seconds_at(self.value()))

    def mouseReleaseEvent(self, e):
        if self.precise and self.isSliderDown():
            self._fine_drag(e.position())
            self.setSliderDown(False)
            self.factor = 1.0
            self.hovered.emit(-1, 0)
            return
        super().mouseReleaseEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent):
        if self.precise and self.isSliderDown():
            self._fine_drag(e.position())
            return
        if self.maximum() > 0:
            x = min(max(e.position().x(), self._rail().left()), self._rail().right())
            if self.show_hover_dot and x != self._hover_x:
                self._hover_x = x
                self.update()
            self.hovered.emit(x, self.seconds_at(self._value_at(x)))
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        if self._hover_x >= 0:
            self._hover_x = -1.0
            if self.show_hover_dot:
                self.update()
        self.hovered.emit(-1, 0)
        super().leaveEvent(e)

    # Метки на полосе — в одну высоту с дорожкой и со скруглёнными концами:
    # цветом подсвечен сам отрезок дорожки, а не рамки и штриховки поверх неё.
    def _seg(self, p: QPainter, cy: float, h: float, a: float, b: float, color: QColor,
             grow: float = 0.0):
        if not self._in_view(a, b):
            return
        xa, xb = self._x_of(a * self._units_per_second), self._x_of(b * self._units_per_second)
        hh = h + grow
        xa, xb = xa - grow * 2, xb + grow * 2  # накладка чуть шире, чтобы закрыть края
        w = max(xb - xa, hh)  # совсем короткий отрезок — хотя бы точка
        p.setBrush(color)
        p.drawRoundedRect(QRectF(xa, cy - hh / 2, w, hh), hh / 2, hh / 2)

    def _tick(self, p: QPainter, cy: float, h: float, t: float, color: str, width: float = 3):
        if t is None or not self._in_view(t, t):
            return
        x = self._x_of(t * self._units_per_second)
        hh = h + 10
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(x - width / 2, cy - hh / 2, width, hh), width / 2, width / 2)

    def _edit_marker_times(self) -> list[float]:
        """Позиции всех меток монтажа и A–B, рядом с которыми не рисуем засечки глав."""
        pts: list[float] = []
        for t in (*self.trim, *self.ab, self.pending_slow, self.pending_cut, *self.inserts):
            if t is not None:
                pts.append(float(t))
        return pts

    def _in_edit_segment(self, t: float) -> bool:
        for a, b, _sp in self.slows:
            if a <= t <= b:
                return True
        for a, b in self.cuts:
            if a <= t <= b:
                return True
        return False

    def paint_under(self, p: QPainter, rail: QRectF, h: float):
        if self.maximum() <= 0:
            return
        cy = rail.top()
        a, b = self.ab
        if a is not None and b is not None:
            loop = QColor(theme.LOOP)
            loop.setAlpha(120)
            self._seg(p, cy, h, a, b, loop)

        # Засечки глав — тонкие и приглушённые, под полосой прогресса и вне меток монтажа,
        # чтобы визуально не спорить с In/Out, вырезками, вставками и A–B.
        if self.chapters:
            lo, hi = self.seconds_at(self.minimum()), self.seconds_at(self.maximum())
            edit_xs = [self._x_of(t * self._units_per_second) for t in self._edit_marker_times()]
            tick_color = QColor(255, 255, 255, 95)
            p.setBrush(tick_color)
            hh = h + 2
            w = 1.5
            for t, _title in self.chapters:
                if t <= lo + 0.05 or t >= hi - 0.05 or not self._in_view(t, t):
                    continue
                if self._in_edit_segment(t):
                    continue
                x = self._x_of(t * self._units_per_second)
                if any(abs(x - ex) < 6.0 for ex in edit_xs):
                    continue
                p.drawRoundedRect(QRectF(x - w / 2, cy - hh / 2, w, hh), 0.75, 0.75)

    def paint_over(self, p: QPainter, rail: QRectF, h: float):
        if self.maximum() <= 0:
            return
        cy = rail.top()
        lo, hi = self.seconds_at(self.minimum()), self.seconds_at(self.maximum())

        # Обрезка: дорожка вне клипа приглушена (тёмная накладка той же формы)
        t_in, t_out = self.trim
        dim = theme.dim_rail()
        if t_in is not None and t_in > lo:
            self._seg(p, cy, h, lo, t_in, dim, grow=1.0)
        if t_out is not None and t_out < hi:
            self._seg(p, cy, h, t_out, hi, dim, grow=1.0)

        # Участки скорости и вырезанные куски — цветом прямо на дорожке
        if self.show_hover_dot and self._hover_x >= 0 and not self.isSliderDown():
            cur_x = self._x_of(self.value())
            gx0, gx1 = min(cur_x, self._hover_x), max(cur_x, self._hover_x)
            if gx1 - gx0 > 1.0:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(255, 255, 255, 42))
                p.drawRoundedRect(QRectF(gx0, cy - h / 2.0, gx1 - gx0, h), h / 2.0, h / 2.0)
            p.setPen(QPen(QColor(0, 0, 0, 120), 1.0))
            p.setBrush(QColor(255, 255, 255, 235))
            p.drawEllipse(QPointF(self._hover_x, cy), 3.0, 3.0)
            p.setPen(Qt.NoPen)

        for a, b, _sp in self.slows:  # замедление и ускорение — одним цветом
            c = QColor(theme.SLOW)
            c.setAlpha(210)
            self._seg(p, cy, h, a, b, c)
        for a, b in self.cuts:
            c = QColor(theme.DANGER)
            c.setAlpha(220)
            self._seg(p, cy, h, a, b, c)

        # Засечки: начало/конец клипа (жёлтые), A–B, начало размечаемого участка/выреза
        a, b = self.ab
        for t, color in ((a, theme.LOOP), (b, theme.LOOP), (self.pending_slow, theme.SLOW),
                         (self.pending_cut, theme.DANGER)):
            self._tick(p, cy, h, t, color, 2)
        for t in self.inserts:  # вставки — засечки акцентного цвета
            self._tick(p, cy, h, t, theme.ACCENT, 3)
        self._tick(p, cy, h, t_in, theme.TRIM)
        self._tick(p, cy, h, t_out, theme.TRIM)


class SpeedSlider(QWidget):
    """Вертикальный ползунок скорости (в процентах) — живёт внутри обычного меню
    (см. speed_menu), поэтому выглядит как остальные меню и не закрывает их.

    Плавный, без делений: низ — минимум, середина — 100 %, верх — максимум.
    Нижняя половина линейная (1…100 %), верхняя — линейная или логарифмическая
    (для больших диапазонов вроде 100…1000 %). Возле 100 % слегка «прилипает».
    Колесо — шаг, двойной клик — 100 %. Цифры на самом ползунке нет: значение видно
    на кнопке или пункте меню рядом, а вся высота отдана дорожке.
    changed — сразу при движении, released — когда отпустили (для истории правок)."""

    changed = Signal(float)
    released = Signal(float)
    TOP, BOTTOM = 12, 12          # поля над и под дорожкой (под ручку)

    def __init__(self, parent=None, minimum: float = 0.01, maximum: float = 2.0,
                 height: int = 150, log_upper: bool = False, width: int = 48):
        super().__init__(parent)
        self.MIN, self.MAX, self.log_upper = minimum, maximum, log_upper
        self.setFixedSize(width, height)
        self.setMouseTracking(True)
        self.value = 1.0
        self._dragging = False

    # --- значение <-> положение (0 — низ, 1 — верх) --------------------------
    def _pos_of(self, v: float) -> float:
        if v <= 1.0:
            return 0.5 * (v - self.MIN) / (1.0 - self.MIN)
        if self.log_upper:
            return 0.5 + 0.5 * math.log(v) / math.log(self.MAX)
        return 0.5 + 0.5 * (v - 1.0) / (self.MAX - 1.0)

    def _value_at(self, f: float) -> float:
        f = max(0.0, min(1.0, f))
        if abs(f - 0.5) < 0.02:  # «прилипание» к 100 %
            return 1.0
        if f < 0.5:
            v = self.MIN + (1.0 - self.MIN) * f / 0.5
        elif self.log_upper:
            v = math.exp(math.log(self.MAX) * (f - 0.5) / 0.5)
        else:
            v = 1.0 + (self.MAX - 1.0) * (f - 0.5) / 0.5
        return round(v, 2 if v < 2 else 1)

    def _span(self) -> float:
        return self.height() - self.TOP - self.BOTTOM

    def _y(self, v: float) -> float:
        return self.TOP + self._span() * (1 - self._pos_of(v))

    def set_value(self, v: float):
        self.value = max(self.MIN, min(self.MAX, v))
        self.update()

    def _set(self, v: float, final: bool = False):
        v = max(self.MIN, min(self.MAX, v))
        if abs(v - self.value) > 1e-9:
            self.value = v
            self.update()
            self.changed.emit(v)
        if final:
            self.released.emit(self.value)

    def _step(self, direction: int):
        """Шаг колесом: 5 % до 200 %, дальше — около 10 % от значения."""
        v = self.value
        step = 0.05 if (v < 2 or (v == 2 and direction < 0)) else max(0.1, round(v * 0.1, 1))
        self._set(round(v + direction * step, 2), final=True)

    # --- мышь ----------------------------------------------------------------
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._dragging = True
            self._drag_to(e.position().y())
        e.accept()  # иначе меню сочтёт это кликом по пункту и закроется

    def _drag_to(self, y: float):
        self._set(self._value_at(1 - (y - self.TOP) / self._span()))

    def mouseMoveEvent(self, e):
        if self._dragging:
            self._drag_to(e.position().y())
        e.accept()

    def mouseReleaseEvent(self, e):
        if self._dragging:
            self._dragging = False
            self.released.emit(self.value)
        e.accept()

    def mouseDoubleClickEvent(self, e):
        self._set(1.0, final=True)
        e.accept()

    def wheelEvent(self, e):
        self._step(1 if e.angleDelta().y() > 0 else -1)
        e.accept()

    # --- отрисовка (фон и скругление даёт меню) ------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        x = self.width() / 2
        y_top, y_bot, y_mid = self.TOP, self.TOP + self._span(), self._y(1.0)
        yc = self._y(self.value)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(QRectF(x - 2, y_top, 4, y_bot - y_top), 2, 2)
        p.setBrush(QColor(theme.ACCENT))  # отрезок от 100 % до текущего значения
        p.drawRoundedRect(QRectF(x - 2, min(y_mid, yc), 4, abs(y_mid - yc)), 2, 2)
        p.setBrush(QColor(255, 255, 255, 110))  # едва заметная отметка 100 %
        p.drawRoundedRect(QRectF(x - 7, y_mid - 0.75, 14, 1.5), 0.75, 0.75)
        p.setPen(QPen(QColor(0, 0, 0, 60), 1))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QPointF(x, yc), 6, 6)
        p.end()


def add_slider(menu: QMenu, slider: QWidget) -> QWidgetAction:
    """Кладёт виджет внутрь меню (как пункт), с отступами меню."""
    holder = QWidget(menu)
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(slider, 0, Qt.AlignCenter)
    act = QWidgetAction(menu)
    act.setDefaultWidget(holder)
    menu.addAction(act)
    return act
