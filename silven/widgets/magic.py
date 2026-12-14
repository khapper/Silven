"""Магические круги для стартового экрана — чистая геометрия, без картинок.

Каждый круг собирается из случайного набора правильных фигур: кольца, звёздный
многоугольник {n/k}, «руны» по кругу (короткие штрихи по простой грамматике),
шкала-циферблат, сферы в вершинах звезды, розетка в центре. Рисуется один раз
в прозрачную картинку (с мягким свечением), дальше только медленно вращается.
При каждом запуске круги новые.
"""
from __future__ import annotations

import math
import random
from typing import Callable

from PySide6.QtCore import QElapsedTimer, QEvent, QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap

TAU = math.tau


def _pt(r: float, a: float) -> QPointF:
    """Точка на окружности радиуса r, угол a (0 — вверх, по часовой)."""
    return QPointF(r * math.sin(a), -r * math.cos(a))


class _Figure:
    """Набор контуров одного круга (в пикселях, центр в 0,0)."""

    def __init__(self):
        # два слоя: основной и «сверху» (сферы — под ними основной слой стирается)
        self.layers = {False: ([], []), True: ([], [])}  # слой -> (контуры, точки)
        self.holes: list[tuple[QPointF, float]] = []
        self.top = False

    @property
    def lines(self) -> list[tuple[QPainterPath, float]]:
        return self.layers[self.top][0]

    @property
    def dots(self) -> list[tuple[QPointF, float]]:
        return self.layers[self.top][1]

    def ring(self, r: float, w: float):
        path = QPainterPath()
        path.addEllipse(QPointF(0, 0), r, r)
        self.lines.append((path, w))

    def circle(self, c: QPointF, r: float, w: float):
        path = QPainterPath()
        path.addEllipse(c, r, r)
        self.lines.append((path, w))

    def poly(self, pts: list[QPointF], w: float, closed: bool = True):
        path = QPainterPath(pts[0])
        for p in pts[1:]:
            path.lineTo(p)
        if closed:
            path.closeSubpath()
        self.lines.append((path, w))

    def arc(self, r: float, a0: float, span: float, w: float, c: QPointF = QPointF(0, 0)):
        """Дуга по часовой от угла a0 (0 — вверх) длиной span (радианы)."""
        path = QPainterPath()
        rect = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
        # у Qt углы в градусах, 0 — вправо, против часовой
        start = 90 - math.degrees(a0)
        path.arcMoveTo(rect, start)
        path.arcTo(rect, start, -math.degrees(span))
        self.lines.append((path, w))


# --------------------------------------------------------------------------
# Части круга
# --------------------------------------------------------------------------
def _rune_band(f: _Figure, rng: random.Random, r_out: float, r_in: float, w: float):
    """Кольцо «надписи»: глифы из 2–4 штрихов на сетке 3×3, повёрнутые по кругу."""
    mid, h = (r_out + r_in) / 2, (r_out - r_in) * 0.62
    count = int(TAU * mid / (h * 0.95))
    gap = rng.random() < 0.6  # разрыв в надписи, как в старых кругах
    for i in range(count):
        if gap and i < count // 10:
            continue
        a = TAU * i / count
        t = QPointF(math.cos(a), math.sin(a))     # вдоль круга
        n = QPointF(-math.sin(a), math.cos(a))    # к центру — «вниз» по глифу
        c = _pt(mid, a)

        def at(x, y):  # x, y в [-1, 1] клетки глифа
            return c + t * (x * h * 0.32) + n * (y * h * 0.5)

        grid = [(x, y) for x in (-1, 0, 1) for y in (-1, 0, 1)]
        path = QPainterPath()
        for _ in range(rng.randint(2, 4)):
            kind = rng.random()
            if kind < 0.6:  # отрезок между узлами сетки
                (x0, y0), (x1, y1) = rng.sample(grid, 2)
                path.moveTo(at(x0, y0))
                path.lineTo(at(x1, y1))
            elif kind < 0.85:  # маленькая дуга-«крючок»
                x0, y0 = rng.choice(grid)
                p0, p1 = at(x0, y0), at(x0 + rng.choice((-1, 1)), y0)
                ctrl = at(x0, y0 + rng.choice((-1.4, 1.4)))
                path.moveTo(p0)
                path.quadTo(ctrl, p1)
            else:  # кружок
                x0, y0 = rng.choice(grid)
                path.addEllipse(at(x0, y0), h * 0.09, h * 0.09)
        f.lines.append((path, w * 0.8))


def _dot_band(f: _Figure, rng: random.Random, r_out: float, r_in: float, w: float):
    """Кольцо из точек и черточек вперемешку."""
    mid = (r_out + r_in) / 2
    size = (r_out - r_in) * 0.22
    count = int(TAU * mid / (size * 3.2))
    for i in range(count):
        a = TAU * i / count
        if rng.random() < 0.7:
            f.dots.append((_pt(mid, a), size * rng.uniform(0.5, 1.0)))
        else:
            f.poly([_pt(mid - size * 1.4, a), _pt(mid + size * 1.4, a)], w * 0.9, closed=False)


def _ticks(f: _Figure, r: float, length: float, n: int, w: float):
    """Шкала, как на циферблате: каждая пятая черта длиннее."""
    path = QPainterPath()
    for i in range(n):
        a = TAU * i / n
        ln = length if i % 5 == 0 else length * 0.45
        path.moveTo(_pt(r, a))
        path.lineTo(_pt(r - ln, a))
    f.lines.append((path, w * 0.7))


def _star(f: _Figure, n: int, k: int, r: float, rot: float, w: float):
    """Звёздный многоугольник {n/k}; если n и k не взаимно просты — несколько фигур
    (гексаграмма {6/2} — два треугольника)."""
    g = math.gcd(n, k)
    for s in range(g):
        pts, i = [], s
        for _ in range(n // g):
            pts.append(_pt(r, rot + TAU * i / n))
            i += k
        f.poly(pts, w)


def _spark4(f: _Figure, c: QPointF, r: float, w: float):
    """Изящная 4-лучевая эльфийская звёздочка (перекликается с иконкой Silven)."""
    path = QPainterPath()
    inner = r * 0.24
    tips = [
        QPointF(c.x(), c.y() - r),
        QPointF(c.x() + r, c.y()),
        QPointF(c.x(), c.y() + r),
        QPointF(c.x() - r, c.y()),
    ]
    ctrls = [
        QPointF(c.x() + inner, c.y() - inner),
        QPointF(c.x() + inner, c.y() + inner),
        QPointF(c.x() - inner, c.y() + inner),
        QPointF(c.x() - inner, c.y() - inner),
    ]
    path.moveTo(tips[0])
    for i in range(4):
        path.quadTo(ctrls[i], tips[(i + 1) % 4])
    path.closeSubpath()
    f.lines.append((path, w))


def _orb(f: _Figure, rng: random.Random, c: QPointF, r: float, w: float, toward: float):
    """Сфера в вершине: круг с символом внутри (линии под ней стираются)."""
    f.holes.append((c, r * 1.12))
    f.top = True
    f.circle(c, r, w)
    kind = rng.randrange(5)
    if kind == 0:    # 4-лучевая эльфийская звезда
        _spark4(f, c, r * 0.68, w * 0.8)
    elif kind == 1:  # полумесяц: две дуги
        f.arc(r * 0.62, toward + 0.6, TAU - 1.2, w * 0.8, c)
        f.arc(r * 0.5, toward + 1.1, TAU - 2.2, w * 0.6, c + _pt(r * 0.18, toward))
    elif kind == 2:  # точка в кольце
        f.circle(c, r * 0.6, w * 0.7)
        f.dots.append((c, r * 0.28))
    elif kind == 3:  # «глаз»: две дуги и зрачок
        f.arc(r * 0.75, toward - 1.0, 2.0, w * 0.7, c + _pt(r * 0.45, toward + math.pi))
        f.arc(r * 0.75, toward + math.pi - 1.0, 2.0, w * 0.7, c + _pt(r * 0.45, toward))
        f.dots.append((c, r * 0.18))
    else:            # маленькая звезда
        _star(f, 5, 2, r * 0.66, toward, w * 0.7)
    f.top = False


def _rosette(f: _Figure, rng: random.Random, r: float, w: float):
    """Центр: «цветок жизни», роза r = cos(kθ) или вложенные многоугольники."""
    kind = rng.randrange(3)
    if kind == 0:
        m = rng.choice((6, 8, 12))
        rc = r * 0.5
        for j in range(m):
            f.circle(_pt(rc, TAU * j / m), rc, w * 0.7)
        f.ring(r, w)
    elif kind == 1:
        k = rng.choice((3, 4, 5, 7))
        path = QPainterPath()
        steps = 360
        for s in range(steps + 1):
            th = (math.pi if k % 2 else TAU) * s / steps  # у нечётного k период — π
            rr = r * math.cos(k * th)
            p = _pt(rr, th)
            path.moveTo(p) if s == 0 else path.lineTo(p)
        f.lines.append((path, w * 0.8))
        f.ring(r * 1.05, w * 0.8)
    else:
        n = rng.choice((3, 4, 6))
        for j in range(3):
            rr = r * (1 - j * 0.28)
            f.poly([_pt(rr, (j % 2) * math.pi / n + TAU * i / n) for i in range(n)], w * 0.8)
        f.ring(r, w)
    f.dots.append((QPointF(0, 0), r * 0.09))


def build(rng: random.Random, R: float) -> _Figure:
    """Один магический круг радиуса R."""
    f = _Figure()
    w = max(1.0, R / 170)

    # внешние кольца и надпись между ними
    f.ring(R, w * 1.6)
    f.ring(R * 0.955, w * 0.8)
    band_in = R * rng.uniform(0.82, 0.86)
    (_rune_band if rng.random() < 0.7 else _dot_band)(f, rng, R * 0.94, band_in, w)
    f.ring(band_in, w)
    r = band_in * 0.97
    if rng.random() < 0.55:
        _ticks(f, r, R * 0.05, rng.choice((60, 72, 90)), w)
        r -= R * 0.065
        f.ring(r, w * 0.6)

    # звезда и всё, что к ней привязано
    n = rng.choice((5, 6, 6, 7, 8, 9, 12))
    k = rng.choice([k for k in range(2, (n + 1) // 2) if n / k > 2] or [2])
    rs = r * 0.93
    rot = rng.choice((0.0, math.pi / n))
    _star(f, n, k, rs, rot, w * 1.2)
    if rng.random() < 0.6:  # вписанный многоугольник
        f.poly([_pt(rs, rot + TAU * i / n) for i in range(n)], w * 0.7)
    r_in = rs * math.cos(math.pi * k / n) / math.cos(math.pi * (k - 1) / n)
    f.ring(r_in, w)

    # дуги с разрывами между звездой и центром
    for _ in range(rng.randint(1, 3)):
        rr = rng.uniform(0.45, 0.85) * r_in
        parts = rng.choice((2, 3, 4, 6))
        span = TAU / parts * rng.uniform(0.55, 0.85)
        a0 = rng.random() * TAU
        for j in range(parts):
            f.arc(rr, a0 + TAU * j / parts, span, w * 0.7)

    # спицы от розетки к внутреннему кольцу
    center_r = r_in * rng.uniform(0.3, 0.42)
    if rng.random() < 0.7:
        path = QPainterPath()
        for i in range(n):
            a = rot + TAU * i / n + math.pi / n
            path.moveTo(_pt(center_r, a))
            path.lineTo(_pt(r_in, a))
        f.lines.append((path, w * 0.7))
    _rosette(f, rng, center_r, w)

    # сферы в вершинах (в половине кругов)
    if rng.random() < 0.6:
        ro = min(R * 0.085, rs * math.sin(math.pi / n) * 0.42)
        for i in range(n):
            a = rot + TAU * i / n
            _orb(f, rng, _pt(rs, a), ro, w, a)
    return f


def _merge_paths_by_width(lines: list[tuple[QPainterPath, float]]) -> list[tuple[QPainterPath, float]]:
    """Объединить контуры одинаковой толщины в один QPainterPath для быстрого рендера."""
    grouped: dict[float, QPainterPath] = {}
    for path, w in lines:
        key = round(w, 2)
        bucket = grouped.get(key)
        if bucket is None:
            bucket = QPainterPath()
            grouped[key] = bucket
        bucket.addPath(path)
    return [(path, w) for w, path in grouped.items()]


def render(f: _Figure, R: float, color: QColor, ratio: float) -> QPixmap:
    """Круг в прозрачную картинку: мягкое акцентное свечение + серебристые чёткие линии."""
    side = math.ceil((R * 1.1) * 2 * ratio)
    pm = QPixmap(side, side)
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(side / ratio / 2, side / ratio / 2)

    merged_layers = {
        False: (_merge_paths_by_width(f.layers[False][0]), f.layers[False][1]),
        True: (_merge_paths_by_width(f.layers[True][0]), f.layers[True][1]),
    }
    mid_color = QColor(color).lighter(115)
    core_color = QColor(color).lighter(140)

    def layer(top: bool, base_color: QColor, width_scale: float, alpha: float):
        lines, dots = merged_layers[top]
        c = QColor(base_color)
        c.setAlphaF(alpha)
        p.setBrush(Qt.NoBrush)
        for path, w in lines:
            p.setPen(QPen(c, w * width_scale, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawPath(path)
        if dots:
            p.setPen(Qt.NoPen)
            p.setBrush(c)
            grow = 1 + (width_scale - 1) * 0.15
            for c0, r in dots:
                p.drawEllipse(c0, r * grow, r * grow)

    def both(top: bool):
        layer(top, color, 5.4, 0.065)       # мягкое внешнее свечение
        layer(top, mid_color, 2.3, 0.16)    # среднее сияние
        layer(top, core_color, 1.0, 0.95)   # серебристые чёткие линии

    both(False)
    if f.holes:  # под сферами стираем всё, что прошло под ними
        p.setCompositionMode(QPainter.CompositionMode_Clear)
        p.setPen(Qt.NoPen)
        p.setBrush(Qt.black)
        for c0, r in f.holes:
            p.drawEllipse(c0, r, r)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        both(True)
    p.end()
    return pm


# --------------------------------------------------------------------------
# Фон стартового экрана
# --------------------------------------------------------------------------
class MagicBackdrop(QObject):
    """Несколько кругов: большой бледный за содержимым и пара ярче по краям.
    owner — виджет, которому нужно перерисовываться (вращение)."""

    BASE_SIZE = 760

    # (x, y доли окна, радиус в долях меньшей стороны, непрозрачность, °/с)
    LAYOUT = [
        (0.50, 0.48, 0.46, 0.21, 1.0),
        (0.08, 0.86, 0.32, 0.42, -1.8),
        (0.93, 0.14, 0.26, 0.36, 2.3),
        (0.88, 0.88, 0.12, 0.32, -3.4),
    ]

    def __init__(
        self,
        owner,
        seed: int | None = None,
        animations: Callable[[], bool] | None = None,
    ):
        super().__init__(owner)
        self.owner = owner
        self.seed = random.randrange(1 << 30) if seed is None else seed
        self._animations = animations
        self._want_running = False
        self._watched_win = None
        self._cache: tuple | None = None   # (ratio, цвет) -> картинки
        self._pixmaps: list[QPixmap] = []
        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(owner, interval=33, timerType=Qt.CoarseTimer)  # ~30 к/с
        self._timer.timeout.connect(self._tick)
        owner.installEventFilter(self)

    def _attach_window(self) -> None:
        win = self.owner.window() if hasattr(self.owner, "window") else None
        if win is not None and win is not self.owner and win is not self._watched_win:
            if self._watched_win is not None:
                try:
                    self._watched_win.removeEventFilter(self)
                except RuntimeError:
                    pass
            self._watched_win = win
            win.installEventFilter(self)

    def _animations_enabled(self) -> bool:
        return True if self._animations is None else bool(self._animations())

    def _can_animate(self) -> bool:
        if not self._animations_enabled() or not self.owner.isVisible():
            return False
        win = self.owner.window() if hasattr(self.owner, "window") else None
        if win is not None and (not win.isVisible() or win.isMinimized()):
            return False
        return True

    def sync(self) -> None:
        if self._want_running and self._can_animate():
            if not self._timer.isActive():
                self._timer.start()
        elif self._timer.isActive():
            self._timer.stop()

    def start(self):
        self._want_running = True
        self._attach_window()
        self.sync()

    def stop(self):
        self._want_running = False
        self._timer.stop()

    def eventFilter(self, obj, event):
        t = event.type()
        if t in (QEvent.Show, QEvent.Hide, QEvent.WindowStateChange):
            if obj is self.owner and t == QEvent.Show:
                self._attach_window()
            self.sync()
        return False

    def _tick(self):
        if self._can_animate():
            self.owner.update()
        else:
            self._timer.stop()

    def _ensure(self, w: int, h: int, ratio: float, color: QColor):
        key = (round(ratio * 100), color.rgba())
        if self._cache == key:
            return
        self._cache = key
        base = self.BASE_SIZE  # Один растр на круг; размер окна меняет только масштаб отрисовки.
        self._pixmaps = []
        for i, (_, _, rel, _, _) in enumerate(self.LAYOUT):
            R = base * rel
            rng = random.Random(self.seed * 31 + i)
            self._pixmaps.append(render(build(rng, R), R, color, ratio))

    def paint(self, p: QPainter, w: int, h: int, ratio: float, color: QColor):
        if w < 10 or h < 10:
            return
        self._ensure(w, h, ratio, color)
        t = (self._clock.elapsed() / 1000) if self._animations_enabled() else 0.0
        scale = min(w, h) / self.BASE_SIZE
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        for pm, (x, y, _, alpha, speed) in zip(self._pixmaps, self.LAYOUT):
            size = pm.width() / pm.devicePixelRatio()
            p.save()
            p.translate(w * x, h * y)
            p.scale(scale, scale)
            p.rotate(t * speed)
            p.setOpacity(alpha)
            p.drawPixmap(QPointF(-size / 2, -size / 2), pm)
            p.restore()
        p.restore()
