"""Процедурная обложка Aurora для треков без рисунка. Не записывается в теги.

Сочетает атмосферные световые поля в линейном свете (палитры в перцептивном OKLCH
с глубокой тёмной базой без пересветов) и чёткие силуэты / астральную геометрию
в духе стартовых магических кругов Silven. Полностью потокобезопасна для фоновых воркеров.
"""
from __future__ import annotations

import logging
import math
import random
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Callable
from unicodedata import normalize
from zlib import crc32

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)

from ..audiotags import AudioTags

TAU = math.tau


def cover_seed(path: Path, tags: AudioTags) -> int:
    """Общий рисунок у альбома, в том числе у сборников с разными исполнителями."""
    if tags.album.strip():
        parts = ("album", tags.album_artist.strip() or tags.artist, tags.album)
    else:
        parts = ("track", tags.artist, tags.title.strip() or path.stem)
    key = "\0".join(" ".join(normalize("NFC", part).casefold().split()) for part in parts)
    return crc32(key.encode("utf-8", "replace"))


# --------------------------------------------------------------------------
# Перцептивный цвет OKLCH -> Linear sRGB -> sRGB (без серой мути и пересветов)
# --------------------------------------------------------------------------
def _oklch_raw_linear(lit: float, chroma: float, hue_rad: float) -> tuple[float, float, float]:
    a = chroma * math.cos(hue_rad)
    b = chroma * math.sin(hue_rad)
    l_ = lit + 0.3963377774 * a + 0.2158037573 * b
    m_ = lit - 0.1055613458 * a - 0.0638541728 * b
    s_ = lit - 0.0894841775 * a - 1.2914855480 * b
    l3, m3, s3 = l_ * l_ * l_, m_ * m_ * m_, s_ * s_ * s_
    r = +4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
    g = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
    bl = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3
    return r, g, bl


def _oklch_to_linear(lit: float, chroma: float, hue_rad: float) -> tuple[float, float, float]:
    """Перевод OKLCH в линейный sRGB [0, 1] с сохранением тона и светлоты на границе гамута."""
    lit = min(max(lit, 0.0), 1.0)
    r, g, b = _oklch_raw_linear(lit, chroma, hue_rad)
    if 0.0 <= r <= 1.0 and 0.0 <= g <= 1.0 and 0.0 <= b <= 1.0:
        return r, g, b
    lo, hi = 0.0, chroma
    for _ in range(7):
        mid = 0.5 * (lo + hi)
        rm, gm, bm = _oklch_raw_linear(lit, mid, hue_rad)
        if 0.0 <= rm <= 1.0 and 0.0 <= gm <= 1.0 and 0.0 <= bm <= 1.0:
            lo = mid
        else:
            hi = mid
    r, g, b = _oklch_raw_linear(lit, lo, hue_rad)
    return min(max(r, 0.0), 1.0), min(max(g, 0.0), 1.0), min(max(b, 0.0), 1.0)


def _lin_channel_to_srgb8(v: float) -> int:
    v = min(max(v, 0.0), 1.0)
    s = 12.92 * v if v <= 0.0031308 else 1.055 * (v ** (1.0 / 2.4)) - 0.055
    return int(round(min(max(s, 0.0), 1.0) * 255.0))


def _lin_to_qcolor(rgb: tuple[float, float, float], alpha: float = 1.0) -> QColor:
    c = QColor(_lin_channel_to_srgb8(rgb[0]), _lin_channel_to_srgb8(rgb[1]), _lin_channel_to_srgb8(rgb[2]))
    c.setAlphaF(min(max(alpha, 0.0), 1.0))
    return c


def _avoid_muddy_olive(h: float) -> float:
    """Мягко уводит базовый тон из тёмно-оливковой зоны OKLCH (~1.65..2.30 рад) к янтарю или изумруду."""
    w = h % TAU
    center, half = 1.98, 0.36
    d = w - center
    if abs(d) < half:
        push = (half - abs(d)) * (0.88 if d >= 0 else -0.88)
        return w + push
    return w


def _build_palette(py_rng: random.Random):
    """Сгенерировать гармоничную тёмную палитру в OKLCH (bg, c1, c2, c3, hi)."""
    h0 = _avoid_muddy_olive(py_rng.random() * TAU)
    scheme = py_rng.randrange(4)
    sign = 1.0 if py_rng.random() < 0.5 else -1.0
    if scheme == 0:  # аналоговая глубокая дуга
        d1 = sign * py_rng.uniform(0.32, 0.55)
        d2 = sign * py_rng.uniform(0.68, 0.96)
        d3 = sign * py_rng.uniform(1.05, 1.35)
        dh = sign * py_rng.uniform(0.85, 1.25)
    elif scheme == 1:  # комплементарный контраст с тёплым/холодным акцентом
        d1 = sign * py_rng.uniform(0.22, 0.45)
        d2 = math.pi + sign * py_rng.uniform(-0.55, 0.55)
        d3 = d2 + sign * py_rng.uniform(0.18, 0.40)
        dh = d2
    elif scheme == 2:  # триада полутонов
        d1 = sign * py_rng.uniform(0.35, 0.65)
        d2 = sign * py_rng.uniform(1.85, 2.25)
        d3 = -sign * py_rng.uniform(1.75, 2.15)
        dh = d3
    else:  # благородный дуотон (обсидиан + металл/лёд/янтарь)
        d1 = sign * py_rng.uniform(0.08, 0.22)
        d2 = sign * py_rng.uniform(0.18, 0.36)
        d3 = sign * py_rng.uniform(0.28, 0.48)
        dh = d2

    bg = _oklch_to_linear(py_rng.uniform(0.135, 0.172), py_rng.uniform(0.026, 0.048), _avoid_muddy_olive(h0))
    c1 = _oklch_to_linear(py_rng.uniform(0.39, 0.48), py_rng.uniform(0.125, 0.175), _avoid_muddy_olive(h0 + d1))
    c2 = _oklch_to_linear(py_rng.uniform(0.48, 0.58), py_rng.uniform(0.135, 0.185), _avoid_muddy_olive(h0 + d2))
    c3 = _oklch_to_linear(py_rng.uniform(0.57, 0.66), py_rng.uniform(0.115, 0.165), _avoid_muddy_olive(h0 + d3))
    hi = _oklch_to_linear(py_rng.uniform(0.81, 0.89), py_rng.uniform(0.055, 0.115), _avoid_muddy_olive(h0 + dh))
    return bg, c1, c2, c3, hi


# --------------------------------------------------------------------------
# Векторные примитивы астральной геометрии (в духе silven/widgets/magic.py)
# --------------------------------------------------------------------------
def _polar(cx: float, cy: float, r: float, angle: float) -> QPointF:
    return QPointF(cx + r * math.sin(angle), cy - r * math.cos(angle))


class _AstralLayer:
    """Двухслойный набор векторных контуров, дуг, созвездий и сфер с вырезами."""

    def __init__(self) -> None:
        self.layers: dict[bool, tuple[list[tuple[QPainterPath, float]], list[tuple[QPointF, float]]]] = {
            False: ([], []),
            True: ([], []),
        }
        self.holes: list[tuple[QPointF, float]] = []
        self.top = False

    @property
    def lines(self) -> list[tuple[QPainterPath, float]]:
        return self.layers[self.top][0]

    @property
    def dots(self) -> list[tuple[QPointF, float]]:
        return self.layers[self.top][1]

    def circle(self, c: QPointF, r: float, w: float) -> None:
        if r <= 0.2:
            return
        path = QPainterPath()
        path.addEllipse(c, r, r)
        self.lines.append((path, w))

    def ellipse(self, c: QPointF, rx: float, ry: float, angle_deg: float, w: float,
                *, start_deg: float = 0.0, span_deg: float = 360.0) -> None:
        if rx <= 0.2 or ry <= 0.2:
            return
        raw = QPainterPath()
        rect = QRectF(-rx, -ry, 2 * rx, 2 * ry)
        if abs(span_deg) >= 359.9:
            raw.addEllipse(rect)
        else:
            raw.arcMoveTo(rect, start_deg)
            raw.arcTo(rect, start_deg, span_deg)
        rad = math.radians(angle_deg)
        ca, sa = math.cos(rad), math.sin(rad)
        from PySide6.QtGui import QTransform

        tr = QTransform(ca, sa, -sa, ca, c.x(), c.y())
        self.lines.append((tr.map(raw), w))

    def poly(self, pts: list[QPointF], w: float, *, closed: bool = True) -> None:
        if len(pts) < 2:
            return
        path = QPainterPath(pts[0])
        for p in pts[1:]:
            path.lineTo(p)
        if closed:
            path.closeSubpath()
        self.lines.append((path, w))

    def arc(self, c: QPointF, r: float, a0: float, span: float, w: float) -> None:
        if r <= 0.2:
            return
        path = QPainterPath()
        rect = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
        start = 90.0 - math.degrees(a0)
        path.arcMoveTo(rect, start)
        path.arcTo(rect, start, -math.degrees(span))
        self.lines.append((path, w))

    def ticks(self, c: QPointF, r: float, length: float, count: int, w: float,
              *, a0: float = 0.0, span: float = TAU) -> None:
        path = QPainterPath()
        full = abs(span - TAU) < 1e-3
        steps = count if full else count + 1
        for i in range(steps):
            a = a0 + span * i / max(1, count)
            ln = length if i % 5 == 0 else length * 0.46
            path.moveTo(_polar(c.x(), c.y(), r, a))
            path.lineTo(_polar(c.x(), c.y(), r - ln, a))
        self.lines.append((path, w * 0.72))

    def dot_or_rune_band(self, rng: random.Random, c: QPointF, r_out: float, r_in: float,
                         w: float, *, runes: bool = False) -> None:
        mid = 0.5 * (r_out + r_in)
        band_h = (r_out - r_in) * 0.62
        if mid <= 1.0 or band_h <= 0.4:
            return
        if not runes:
            sz = max(0.55, (r_out - r_in) * 0.22)
            cnt = max(12, min(72, int(TAU * mid / max(sz * 3.4, 2.0))))
            seg_path = QPainterPath()
            has_seg = False
            for i in range(cnt):
                a = TAU * i / cnt
                if rng.random() < 0.72:
                    self.dots.append((_polar(c.x(), c.y(), mid, a), sz * rng.uniform(0.55, 1.0)))
                else:
                    seg_path.moveTo(_polar(c.x(), c.y(), mid - sz * 1.35, a))
                    seg_path.lineTo(_polar(c.x(), c.y(), mid + sz * 1.35, a))
                    has_seg = True
            if has_seg:
                self.lines.append((seg_path, w * 0.85))
            return

        cnt = max(14, min(44, int(TAU * mid / max(band_h * 1.05, 3.0))))
        gap = rng.random() < 0.55
        grid = [(gx, gy) for gx in (-1, 0, 1) for gy in (-1, 0, 1)]
        path = QPainterPath()
        for i in range(cnt):
            if gap and i < cnt // 9:
                continue
            a = TAU * i / cnt
            tx, ty = math.cos(a), math.sin(a)
            nx, ny = -math.sin(a), math.cos(a)
            ctr = _polar(c.x(), c.y(), mid, a)

            def at(gx: float, gy: float) -> QPointF:
                return QPointF(
                    ctr.x() + tx * (gx * band_h * 0.30) + nx * (gy * band_h * 0.46),
                    ctr.y() + ty * (gx * band_h * 0.30) + ny * (gy * band_h * 0.46),
                )

            for _ in range(rng.randint(2, 3)):
                kind = rng.random()
                if kind < 0.65:
                    (x0, y0), (x1, y1) = rng.sample(grid, 2)
                    path.moveTo(at(x0, y0))
                    path.lineTo(at(x1, y1))
                else:
                    x0, y0 = rng.choice(grid)
                    p0 = at(x0, y0)
                    p1 = at(x0 + rng.choice((-1, 1)), y0)
                    ctrl = at(x0, y0 + rng.choice((-1.3, 1.3)))
                    path.moveTo(p0)
                    path.quadTo(ctrl, p1)
        self.lines.append((path, w * 0.76))

    def star_poly(self, c: QPointF, n: int, k: int, r: float, rot: float, w: float) -> None:
        g = math.gcd(n, k)
        for s in range(g):
            pts: list[QPointF] = []
            idx = s
            for _ in range(n // g):
                pts.append(_polar(c.x(), c.y(), r, rot + TAU * idx / n))
                idx += k
            self.poly(pts, w)

    def spark4(self, c: QPointF, r: float, w: float, *, filled_dot: bool = False) -> None:
        if r <= 0.3:
            return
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
        self.lines.append((path, w))
        if filled_dot:
            self.dots.append((c, max(0.7, r * 0.16)))

    def orb(self, rng: random.Random, c: QPointF, r: float, w: float, toward: float) -> None:
        if r <= 0.8:
            return
        self.holes.append((c, r * 1.14))
        prev = self.top
        self.top = True
        self.circle(c, r, w)
        kind = rng.randrange(4)
        if kind == 0:
            self.spark4(c, r * 0.68, w * 0.82)
        elif kind == 1:
            self.arc(c, r * 0.62, toward + 0.6, TAU - 1.2, w * 0.82)
            off = _polar(c.x(), c.y(), r * 0.18, toward)
            self.arc(off, r * 0.50, toward + 1.1, TAU - 2.2, w * 0.65)
        elif kind == 2:
            self.circle(c, r * 0.58, w * 0.72)
            self.dots.append((c, r * 0.26))
        else:
            self.star_poly(c, 5, 2, r * 0.66, toward, w * 0.72)
        self.top = prev

    def rosette(self, rng: random.Random, c: QPointF, r: float, w: float) -> None:
        if r <= 1.0:
            return
        kind = rng.randrange(3)
        if kind == 0:
            m = rng.choice((6, 8))
            rc = r * 0.5
            for j in range(m):
                self.circle(_polar(c.x(), c.y(), rc, TAU * j / m), rc, w * 0.72)
            self.circle(c, r, w * 0.95)
        elif kind == 1:
            k = rng.choice((3, 4, 5))
            path = QPainterPath()
            steps = 180
            span = math.pi if k % 2 else TAU
            for s in range(steps + 1):
                th = span * s / steps
                rr = r * math.cos(k * th)
                pt = _polar(c.x(), c.y(), rr, th)
                if s == 0:
                    path.moveTo(pt)
                else:
                    path.lineTo(pt)
            self.lines.append((path, w * 0.8))
            self.circle(c, r * 1.05, w * 0.82)
        else:
            n = rng.choice((3, 4, 6))
            for j in range(3):
                rr = r * (1.0 - j * 0.28)
                pts = [_polar(c.x(), c.y(), rr, (j % 2) * math.pi / n + TAU * i / n) for i in range(n)]
                self.poly(pts, w * 0.8)
            self.circle(c, r, w * 0.95)
        self.dots.append((c, max(0.8, r * 0.09)))


def _merge_paths(lines: list[tuple[QPainterPath, float]]) -> list[tuple[QPainterPath, float]]:
    grouped: dict[float, QPainterPath] = {}
    for path, w in lines:
        key = round(w, 2)
        bucket = grouped.get(key)
        if bucket is None:
            bucket = QPainterPath()
            grouped[key] = bucket
        bucket.addPath(path)
    return [(path, w) for w, path in grouped.items()]


def _composite_astral(target: QImage, fig: _AstralLayer, glow_col: QColor, core_col: QColor) -> None:
    """Отрисовать трёхпроходное свечение астральных контуров с вырезами под сферы на QImage."""
    if not fig.layers[False][0] and not fig.layers[False][1] and not fig.layers[True][0] and not fig.layers[True][1]:
        return
    side = target.width()
    layer_img = QImage(side, side, QImage.Format_ARGB32_Premultiplied)
    layer_img.fill(0)
    lp = QPainter(layer_img)
    lp.setRenderHint(QPainter.Antialiasing)

    merged = {
        False: (_merge_paths(fig.layers[False][0]), fig.layers[False][1]),
        True: (_merge_paths(fig.layers[True][0]), fig.layers[True][1]),
    }
    mid_col = QColor(
        (glow_col.red() + core_col.red()) // 2,
        (glow_col.green() + core_col.green()) // 2,
        (glow_col.blue() + core_col.blue()) // 2,
    )

    def draw_pass(top: bool, col: QColor, w_scale: float, alpha: float) -> None:
        lines, dots = merged[top]
        c = QColor(col)
        c.setAlphaF(alpha)
        lp.setBrush(Qt.NoBrush)
        for path, w in lines:
            lp.setPen(QPen(c, max(0.75, w * w_scale), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            lp.drawPath(path)
        if dots:
            lp.setPen(Qt.NoPen)
            lp.setBrush(c)
            grow = 1.0 + (w_scale - 1.0) * 0.16
            for pt, r in dots:
                lp.drawEllipse(pt, r * grow, r * grow)

    def draw_three(top: bool) -> None:
        draw_pass(top, glow_col, 5.2, 0.085)
        draw_pass(top, mid_col, 2.25, 0.22)
        draw_pass(top, core_col, 1.0, 0.92)

    draw_three(False)
    if fig.holes:
        lp.setCompositionMode(QPainter.CompositionMode_Clear)
        lp.setPen(Qt.NoPen)
        lp.setBrush(Qt.black)
        for pt, r in fig.holes:
            lp.drawEllipse(pt, r, r)
        lp.setCompositionMode(QPainter.CompositionMode_SourceOver)
        draw_three(True)
    lp.end()

    tp = QPainter(target)
    tp.setRenderHint(QPainter.Antialiasing)
    tp.drawImage(0, 0, layer_img)
    tp.end()


def _build_magic_wheel(fig: _AstralLayer, rng: random.Random, c: QPointF, radius: float,
                       w: float, *, detailed: bool = True) -> None:
    """Собрать магический круг/астролябию радиуса radius с центром в точке c."""
    fig.circle(c, radius, w * 1.45)
    fig.circle(c, radius * 0.952, w * 0.78)
    band_in = radius * rng.uniform(0.82, 0.86)
    fig.dot_or_rune_band(rng, c, radius * 0.938, band_in, w, runes=detailed and rng.random() < 0.65)
    fig.circle(c, band_in, w * 0.95)
    r_cur = band_in * 0.965
    if detailed and rng.random() < 0.6:
        fig.ticks(c, r_cur, radius * 0.052, rng.choice((48, 60, 72)), w)
        r_cur -= radius * 0.066
        fig.circle(c, r_cur, w * 0.65)

    n = rng.choice((5, 6, 6, 7, 8, 9, 12))
    ks = [k for k in range(2, (n + 1) // 2) if n / k > 2.0] or [2]
    k = rng.choice(ks)
    rs = r_cur * 0.93
    rot = rng.uniform(0.0, TAU)
    fig.star_poly(c, n, k, rs, rot, w * 1.18)
    if rng.random() < 0.55:
        fig.poly([_polar(c.x(), c.y(), rs, rot + TAU * i / n) for i in range(n)], w * 0.7)
    r_in = rs * math.cos(math.pi * k / n) / max(0.25, math.cos(math.pi * (k - 1) / n))
    r_in = max(radius * 0.24, min(r_in, rs * 0.78))
    fig.circle(c, r_in, w * 0.95)

    for _ in range(rng.randint(1, 2)):
        rr = rng.uniform(0.52, 0.84) * r_in
        parts = rng.choice((2, 3, 4, 6))
        span = TAU / parts * rng.uniform(0.55, 0.82)
        a0 = rng.random() * TAU
        for j in range(parts):
            fig.arc(c, rr, a0 + TAU * j / parts, span, w * 0.72)

    center_r = r_in * rng.uniform(0.32, 0.44)
    if rng.random() < 0.65:
        spokes = QPainterPath()
        for i in range(n):
            a = rot + TAU * i / n + math.pi / n
            spokes.moveTo(_polar(c.x(), c.y(), center_r, a))
            spokes.lineTo(_polar(c.x(), c.y(), r_in, a))
        fig.lines.append((spokes, w * 0.68))
    fig.rosette(rng, c, center_r, w)

    if rng.random() < 0.68:
        ro = min(radius * 0.085, rs * math.sin(math.pi / n) * 0.42)
        step = 2 if (not detailed and n >= 8) else 1
        for i in range(0, n, step):
            a = rot + TAU * i / n
            fig.orb(rng, _polar(c.x(), c.y(), rs, a), ro, w, a)


# --------------------------------------------------------------------------
# Рисование чётких силуэтов и композиционных архетипов поверх неба
# --------------------------------------------------------------------------
def _paint_dark_planet(p: QPainter, c: QPointF, r: float, bg_col: QColor,
                       rim_col: QColor, light_angle: float) -> None:
    """Чёткий тёмный диск затмения с плавным атмосферным серпом света по краю."""
    disc_path = QPainterPath()
    disc_path.addEllipse(c, r, r)
    deep = QColor(max(3, bg_col.red() // 2), max(3, bg_col.green() // 2), max(5, bg_col.blue() // 2), 255)
    p.save()
    p.setClipPath(disc_path)
    p.setPen(Qt.NoPen)
    p.setBrush(deep)
    p.drawPath(disc_path)

    # Плавное атмосферное свечение у освещённого лимба (без жёсткой ступеньки)
    rim_origin = QPointF(c.x() - math.sin(light_angle) * r * 0.22, c.y() + math.cos(light_angle) * r * 0.22)
    atmos = QRadialGradient(rim_origin, r * 1.24)
    atmos.setColorAt(0.0, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 0))
    atmos.setColorAt(0.74, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 0))
    atmos.setColorAt(0.92, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 75))
    atmos.setColorAt(1.0, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 220))
    p.setBrush(atmos)
    p.drawPath(disc_path)
    p.restore()

    # Тонкая острая кромка серпа строго по освещённой дуге
    rim_arc = QPainterPath()
    rect = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
    center_deg = 90.0 - math.degrees(light_angle)
    rim_arc.arcMoveTo(rect, center_deg - 68.0)
    rim_arc.arcTo(rect, center_deg - 68.0, 136.0)
    rim_grad = QLinearGradient(
        _polar(c.x(), c.y(), r, light_angle),
        _polar(c.x(), c.y(), r, light_angle + math.pi * 0.65),
    )
    rim_grad.setColorAt(0.0, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 235))
    rim_grad.setColorAt(1.0, QColor(rim_col.red(), rim_col.green(), rim_col.blue(), 0))
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(rim_grad, max(1.0, r * 0.026), Qt.SolidLine, Qt.RoundCap))
    p.drawPath(rim_arc)


def _draw_foreground_motif(
    img: QImage,
    motif: int,
    py_rng: random.Random,
    bg_col: QColor,
    glow_col: QColor,
    alt_col: QColor,
    core_col: QColor,
    meta: dict[str, float],
) -> None:
    side = float(img.width())
    detailed = side >= 160.0
    w = max(0.85, side / 340.0)
    fig = _AstralLayer()

    if motif == 0:
        # 1. Центральный магический круг Silven (с приглушённой подложкой для контраста линий)
        c = QPointF(side * 0.5, side * 0.5)
        radius = side * py_rng.uniform(0.33, 0.38)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        disc = QRadialGradient(c, radius * 1.06)
        d0 = QColor(bg_col.red(), bg_col.green(), bg_col.blue(), 125)
        d1 = QColor(bg_col.red(), bg_col.green(), bg_col.blue(), 0)
        disc.setColorAt(0.0, d0)
        disc.setColorAt(0.82, QColor(bg_col.red(), bg_col.green(), bg_col.blue(), 95))
        disc.setColorAt(1.0, d1)
        p.setPen(Qt.NoPen)
        p.setBrush(disc)
        p.drawEllipse(c, radius * 1.06, radius * 1.06)
        p.end()
        _build_magic_wheel(fig, py_rng, c, radius, w, detailed=detailed)
        # Четыре тонких угловых искры-ориентира
        if py_rng.random() < 0.65:
            corner_off = side * 0.12
            for sx, sy in ((corner_off, corner_off), (side - corner_off, side - corner_off)):
                fig.spark4(QPointF(sx, sy), side * 0.024, w * 0.75)

    elif motif == 1:
        # 2. Асимметричное угловое колесо астролябии + звезда-спутник в противоположном квадранте
        qx = py_rng.choice((0.14, 0.86))
        qy = py_rng.choice((0.16, 0.84))
        c = QPointF(side * qx, side * qy)
        radius = side * py_rng.uniform(0.50, 0.58)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        disc = QRadialGradient(c, radius * 1.02)
        disc.setColorAt(0.0, QColor(bg_col.red(), bg_col.green(), bg_col.blue(), 135))
        disc.setColorAt(0.86, QColor(bg_col.red(), bg_col.green(), bg_col.blue(), 75))
        disc.setColorAt(1.0, QColor(bg_col.red(), bg_col.green(), bg_col.blue(), 0))
        p.setPen(Qt.NoPen)
        p.setBrush(disc)
        p.drawEllipse(c, radius * 1.02, radius * 1.02)
        p.end()
        _build_magic_wheel(fig, py_rng, c, radius, w * 1.08, detailed=detailed)
        opp = QPointF(side * (1.0 - qx * 0.78 - 0.11), side * (1.0 - qy * 0.78 - 0.11))
        fig.spark4(opp, side * 0.046, w * 1.05, filled_dot=True)
        fig.arc(opp, side * 0.082, py_rng.random() * TAU, TAU * 0.68, w * 0.8)

    elif motif == 2:
        # 3. Затмение с чётким тёмным диском планеты и наклонными орбитами спереди и сзади
        ox = side * meta.get("ox", 0.5)
        oy = side * meta.get("oy", 0.5)
        c = QPointF(ox, oy)
        pr = side * py_rng.uniform(0.20, 0.245)
        tilt_deg = py_rng.uniform(-38.0, 38.0)
        light_ang = meta.get("light_ang", 0.6)
        rx1, ry1 = pr * py_rng.uniform(1.55, 1.78), pr * py_rng.uniform(0.42, 0.58)
        rx2, ry2 = rx1 * 1.18, ry1 * 1.18

        # Задняя половина орбит (до рисования планеты)
        back_fig = _AstralLayer()
        back_fig.ellipse(c, rx1, ry1, tilt_deg, w * 1.15, start_deg=0.0, span_deg=180.0)
        back_fig.ellipse(c, rx2, ry2, tilt_deg, w * 0.72, start_deg=12.0, span_deg=156.0)
        _composite_astral(img, back_fig, glow_col, core_col)

        # Чёткий тёмный силуэт самой планеты
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        _paint_dark_planet(p, c, pr, bg_col, core_col, light_ang)
        p.end()

        # Передняя дуга орбит поверх тёмного диска + спутник-искра
        fig.ellipse(c, rx1, ry1, tilt_deg, w * 1.2, start_deg=180.0, span_deg=180.0)
        fig.ellipse(c, rx2, ry2, tilt_deg, w * 0.75, start_deg=195.0, span_deg=150.0)
        rad_t = math.radians(tilt_deg)
        sat_ang = py_rng.uniform(3.45, 5.95)
        lx, ly = rx1 * math.cos(sat_ang), -ry1 * math.sin(sat_ang)
        sx = c.x() + lx * math.cos(rad_t) - ly * math.sin(rad_t)
        sy = c.y() + lx * math.sin(rad_t) + ly * math.cos(rad_t)
        fig.orb(py_rng, QPointF(sx, sy), max(2.2, pr * 0.14), w * 0.9, light_ang)

    elif motif == 3:
        # 4. Ночные горные хребты в контровом сиянии + небесная дуга и полумесяц/звезда
        moon_x = side * py_rng.uniform(0.30, 0.70)
        moon_y = side * py_rng.uniform(0.24, 0.36)
        mc = QPointF(moon_x, moon_y)
        mr = side * py_rng.uniform(0.075, 0.105)
        fig.arc(mc, mr * 1.65, py_rng.uniform(-1.1, 1.1), TAU * 0.62, w * 0.85)
        if detailed:
            fig.ticks(mc, mr * 1.92, mr * 0.18, 36, w * 0.75, a0=-1.6, span=3.2)
        fig.spark4(_polar(mc.x(), mc.y(), mr * 2.35, py_rng.uniform(-1.2, 1.2)), mr * 0.34, w * 0.9)
        _composite_astral(img, fig, glow_col, core_col)
        fig = _AstralLayer()

        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        _paint_dark_planet(p, mc, mr, bg_col, core_col, py_rng.uniform(-0.8, 0.8))

        # Три эшелона хребтов с атмосферной дымкой между планами
        steps = 72
        for layer_idx, (base_y, amp, alpha_top, darken) in enumerate((
            (0.60, 0.075, 165, 1.35),
            (0.70, 0.065, 220, 0.92),
            (0.80, 0.052, 255, 0.58),
        )):
            ph1 = py_rng.uniform(0.0, TAU)
            ph2 = py_rng.uniform(0.0, TAU)
            ph3 = py_rng.uniform(0.0, TAU)
            f1 = py_rng.uniform(3.2, 5.4)
            f2 = f1 * py_rng.uniform(1.8, 2.3)
            peak_x = py_rng.uniform(0.22, 0.78)
            ridge = QPainterPath()
            crest = QPainterPath()
            for i in range(steps + 1):
                t = i / steps
                env = 0.55 + 0.65 * math.exp(-((t - peak_x) / 0.34) ** 2)
                ridge_h = (
                    math.sin(t * f1 + ph1) * 0.56
                    + math.sin(t * f2 + ph2) * 0.28
                    + abs(math.cos(t * f1 * 1.4 + ph3)) * 0.22
                ) * amp * env
                px = t * side
                py = (base_y - ridge_h) * side
                if i == 0:
                    ridge.moveTo(0.0, side + 2.0)
                    ridge.lineTo(px, py)
                    crest.moveTo(px, py)
                else:
                    ridge.lineTo(px, py)
                    crest.lineTo(px, py)
            ridge.lineTo(side, side + 2.0)
            ridge.closeSubpath()

            r_col = QColor(
                min(255, max(2, int(bg_col.red() * darken))),
                min(255, max(2, int(bg_col.green() * darken))),
                min(255, max(4, int(bg_col.blue() * darken))),
                alpha_top,
            )
            g_ridge = QLinearGradient(0.0, (base_y - amp) * side, 0.0, side)
            g_ridge.setColorAt(0.0, r_col)
            g_ridge.setColorAt(1.0, QColor(max(2, bg_col.red() // 2), max(2, bg_col.green() // 2), max(3, bg_col.blue() // 2), 255))
            p.setPen(Qt.NoPen)
            p.setBrush(g_ridge)
            p.drawPath(ridge)

            if layer_idx < 2:
                rim_pen = QColor(alt_col if layer_idx == 0 else core_col)
                rim_pen.setAlphaF(0.28 if layer_idx == 0 else 0.42)
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(rim_pen, max(0.8, w * 0.9), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.drawPath(crest)
        p.end()
        return

    elif motif == 4:
        # 5. Сакральная призма / монолит (тёмная стеклянная грань + двойной светящийся контур)
        c = QPointF(side * 0.5, side * 0.5)
        radius = side * py_rng.uniform(0.30, 0.35)
        sides_n = py_rng.choice((3, 4, 6))
        rot = py_rng.choice((0.0, math.pi / sides_n))
        pts = [_polar(c.x(), c.y(), radius, rot + TAU * i / sides_n) for i in range(sides_n)]

        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        facet = QPainterPath(pts[0])
        for pt in pts[1:]:
            facet.lineTo(pt)
        facet.closeSubpath()
        fg = QLinearGradient(pts[0], pts[sides_n // 2])
        fg.setColorAt(0.0, QColor(bg_col.red(), bg_col.green(), bg_col.blue(), 195))
        fg.setColorAt(1.0, QColor(alt_col.red() // 3, alt_col.green() // 3, alt_col.blue() // 3, 155))
        p.setPen(Qt.NoPen)
        p.setBrush(fg)
        p.drawPath(facet)
        p.end()

        fig.circle(c, radius * 1.12, w * 0.72)
        if detailed:
            fig.ticks(c, radius * 1.12, radius * 0.06, 60, w * 0.7)
        fig.poly(pts, w * 1.45)
        inner_pts = [_polar(c.x(), c.y(), radius * 0.76, rot + math.pi / sides_n + TAU * i / sides_n) for i in range(sides_n)]
        fig.poly(inner_pts, w * 0.9)
        fig.circle(c, radius * 0.50, w * 0.95)
        fig.spark4(c, radius * 0.28, w * 1.05, filled_dot=True)
        for pt in pts:
            fig.dots.append((pt, max(1.1, w * 2.1)))

    elif motif == 5:
        # 6. Преломляющая стеклянная сфера (линза уже преломила поле в Rust) + тонкий меридиан
        ox = side * meta.get("ox", 0.5)
        oy = side * meta.get("oy", 0.5)
        sr = side * meta.get("sr", 0.26)
        c = QPointF(ox, oy)

        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        # Тонкое внутреннее затемнение Френеля и стеклянный блик-дуга по краю линзы
        fresnel = QRadialGradient(c.x() - sr * 0.25, c.y() - sr * 0.25, sr * 1.25)
        fresnel.setColorAt(0.0, QColor(255, 255, 255, 14))
        fresnel.setColorAt(0.72, QColor(0, 0, 0, 0))
        fresnel.setColorAt(1.0, QColor(bg_col.red(), bg_col.green(), bg_col.blue(), 145))
        p.setPen(Qt.NoPen)
        p.setBrush(fresnel)
        p.drawEllipse(c, sr, sr)
        p.end()

        ang = py_rng.uniform(0.0, TAU)
        fig.circle(c, sr, w * 1.15)
        fig.arc(c, sr * 0.92, ang - 0.85, 1.35, w * 1.35)
        fig.arc(c, sr * 1.22, ang + 0.4, TAU * 0.42, w * 0.8)
        fig.arc(c, sr * 1.22, ang + 0.4 + math.pi, TAU * 0.42, w * 0.8)
        if detailed:
            fig.ticks(c, sr * 1.22, sr * 0.075, 48, w * 0.72)
        fig.spark4(_polar(c.x(), c.y(), sr * 1.22, ang + 0.2), sr * 0.14, w * 0.95)
        fig.spark4(_polar(c.x(), c.y(), sr * 1.22, ang + 0.2 + math.pi), sr * 0.14, w * 0.95)

    elif motif == 6:
        # 7. Двойные луны на диагональной оси (сизигия) + пересекающиеся орбиты
        axis_ang = py_rng.uniform(0.45, 1.15) * (1.0 if py_rng.random() < 0.5 else -1.0)
        mid = QPointF(side * 0.5, side * 0.5)
        c1 = _polar(mid.x(), mid.y(), side * 0.135, axis_ang + math.pi)
        c2 = _polar(mid.x(), mid.y(), side * 0.215, axis_ang)
        r1 = side * py_rng.uniform(0.165, 0.195)
        r2 = side * py_rng.uniform(0.075, 0.095)

        orbit = _AstralLayer()
        orbit.circle(mid, side * 0.34, w * 0.75)
        orbit.arc(c1, r1 * 1.42, axis_ang - 1.1, 2.2, w * 0.85)
        orbit.poly([_polar(mid.x(), mid.y(), side * 0.40, axis_ang + math.pi),
                    _polar(mid.x(), mid.y(), side * 0.40, axis_ang)], w * 0.65, closed=False)
        _composite_astral(img, orbit, glow_col, core_col)

        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        _paint_dark_planet(p, c1, r1, bg_col, core_col, axis_ang)
        _paint_dark_planet(p, c2, r2, bg_col, alt_col, axis_ang + math.pi)
        p.end()

        perp1 = _polar(mid.x(), mid.y(), side * 0.25, axis_ang + math.pi * 0.5)
        perp2 = _polar(mid.x(), mid.y(), side * 0.25, axis_ang - math.pi * 0.5)
        fig.spark4(perp1, side * 0.032, w * 0.9, filled_dot=True)
        fig.spark4(perp2, side * 0.032, w * 0.9, filled_dot=True)

    else:
        # 8. Звёздная карта / созвездие поверх полярных занавесов Aurora
        c = QPointF(side * 0.5, side * 0.5)
        fig.arc(c, side * 0.42, py_rng.uniform(0.0, TAU), TAU * 0.34, w * 0.75)
        fig.arc(c, side * 0.42, py_rng.uniform(0.0, TAU) + math.pi, TAU * 0.28, w * 0.75)
        if detailed:
            fig.ticks(c, side * 0.42, side * 0.022, 60, w * 0.68)

        n_stars = py_rng.randint(5, 7)
        base_a = py_rng.random() * TAU
        nodes: list[QPointF] = []
        for i in range(n_stars):
            ang = base_a + TAU * i / n_stars + py_rng.uniform(-0.28, 0.28)
            rad = side * py_rng.uniform(0.11, 0.34)
            nodes.append(_polar(c.x(), c.y(), rad, ang))
        # Основная ломаная созвездия + одна поперечная хорда
        fig.poly(nodes, w * 0.92, closed=False)
        if len(nodes) >= 5:
            fig.poly([nodes[0], nodes[len(nodes) // 2]], w * 0.68, closed=False)
        anchor_idx = py_rng.randrange(len(nodes))
        for idx, pt in enumerate(nodes):
            if idx == anchor_idx:
                fig.orb(py_rng, pt, side * 0.048, w * 0.95, base_a)
            elif idx == (anchor_idx + 2) % len(nodes):
                fig.spark4(pt, side * 0.036, w * 0.95, filled_dot=True)
            else:
                fig.holes.append((pt, side * 0.020))
                fig.top = True
                fig.circle(pt, side * 0.014, w * 0.8)
                fig.dots.append((pt, max(1.0, side * 0.006)))
                fig.top = False

    _composite_astral(img, fig, glow_col, core_col)


# --------------------------------------------------------------------------
# Основной рендер светового поля (Rust linear RGB) + векторного слоя
# --------------------------------------------------------------------------
def _render(seed: int, side: int) -> QImage:
    import ctypes as ct

    from ..photo_algorithms._native import CAuroraParams, img_lib

    u32 = int(seed) & 0xFFFFFFFF
    py_rng = random.Random(u32)
    rng = random.Random(u32 ^ 0xA5A5_5A5A)

    bg_t, c1_t, c2_t, c3_t, hi_t = _build_palette(py_rng)
    motif = rng.randrange(8)
    field_kind = rng.randrange(4)
    n = min(side, 192)
    flip_x = bool(rng.randrange(2))
    flip_y = bool(rng.randrange(2))
    phase = rng.uniform(-math.pi, math.pi)

    meta: dict[str, float] = {}
    ox = oy = sr = light_ang = tilt = folds = ang = freq = twist = 0.0
    bands = 2
    arms = 2
    blobs = ((ct.c_float * 4) * 4)()

    if motif == 5:
        ox = rng.uniform(0.38, 0.62)
        oy = rng.uniform(0.38, 0.62)
        sr = rng.uniform(0.24, 0.285)
        meta["ox"], meta["oy"], meta["sr"] = ox, oy, sr

    cx0 = rng.uniform(0.30, 0.70)
    cy0 = rng.uniform(0.30, 0.70)

    if motif == 2:
        ox = rng.uniform(0.38, 0.62)
        oy = rng.uniform(0.38, 0.62)
        light_ang = rng.uniform(0.0, TAU)
        meta["ox"], meta["oy"], meta["light_ang"] = ox, oy, light_ang
    elif motif == 3:
        tilt = rng.uniform(-0.28, 0.28)
        folds = rng.uniform(4.5, 7.5)
    elif field_kind == 0:
        ang = rng.uniform(-0.85, 0.85)
        freq = rng.uniform(3.8, 5.8)
        bands = rng.randrange(2, 4)
    elif field_kind == 1:
        for i, spread in enumerate((0.36, 0.30, 0.26, 0.20)):
            blobs[i][0] = rng.uniform(0.16, 0.84)
            blobs[i][1] = rng.uniform(0.16, 0.84)
            blobs[i][2] = spread * rng.uniform(0.85, 1.30)
            blobs[i][3] = spread * rng.uniform(0.85, 1.30)
    elif field_kind == 2:
        tilt = rng.uniform(-0.35, 0.35)
        folds = rng.uniform(4.8, 7.8)
    else:
        arms = rng.randrange(2, 4)
        twist = rng.uniform(4.0, 6.2) * (1.0 if flip_x else -1.0)

    params = CAuroraParams(
        bg=(ct.c_float * 3)(*bg_t),
        c1=(ct.c_float * 3)(*c1_t),
        c2=(ct.c_float * 3)(*c2_t),
        c3=(ct.c_float * 3)(*c3_t),
        hi=(ct.c_float * 3)(*hi_t),
        motif=motif,
        field_kind=field_kind,
        flip_x=int(flip_x),
        flip_y=int(flip_y),
        phase=phase,
        cx0=cx0,
        cy0=cy0,
        ox=ox,
        oy=oy,
        sr=sr,
        light_ang=light_ang,
        tilt=tilt,
        folds=folds,
        ang=ang,
        freq=freq,
        bands=bands,
        arms=arms,
        twist=twist,
        blobs=blobs,
    )

    base_img = QImage(n, n, QImage.Format_RGB32)
    base_buf = (ct.c_ubyte * base_img.sizeInBytes()).from_buffer(base_img.bits())
    lib = img_lib()
    lib.silven_render_aurora(n, ct.byref(params), base_buf)
    del base_buf

    if n != side:
        image = base_img.scaled(side, side, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        if image.format() != QImage.Format_RGB32:
            image = image.convertToFormat(QImage.Format_RGB32)
    else:
        image = base_img

    if side > 128:
        img_buf = (ct.c_ubyte * image.sizeInBytes()).from_buffer(image.bits())
        lib.silven_aurora_grain(side, image.bytesPerLine(), u32, img_buf)
        del img_buf

    # Чёткий векторный силуэт и светящаяся астральная графика в целевом разрешении
    bg_q = _lin_to_qcolor(bg_t)
    glow_q = _lin_to_qcolor(c2_t)
    alt_q = _lin_to_qcolor(c3_t)
    core_q = _lin_to_qcolor(hi_t)
    _draw_foreground_motif(image, motif, py_rng, bg_q, glow_q, alt_q, core_q, meta)
    return image


# --------------------------------------------------------------------------
# Потокобезопасный single-flight LRU-кэш QImage для фоновых воркеров
# --------------------------------------------------------------------------
class _ImageLruCache:
    """Потокобезопасный LRU-кэш QImage с дедупликацией параллельного рендера одного ключа."""

    def __init__(self, maxsize: int) -> None:
        self._maxsize = max(1, int(maxsize))
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple[int, int], QImage] = OrderedDict()
        self._inflight: dict[tuple[int, int], threading.Event] = {}

    def get_or_create(self, key: tuple[int, int], factory: Callable[[], QImage]) -> QImage:
        while True:
            with self._lock:
                hit = self._items.get(key)
                if hit is not None:
                    self._items.move_to_end(key)
                    return QImage(hit)
                wait_ev = self._inflight.get(key)
                if wait_ev is None:
                    my_ev = threading.Event()
                    self._inflight[key] = my_ev
                    break
            wait_ev.wait(timeout=5.0)

        try:
            created = factory()
        except Exception:
            with self._lock:
                ev = self._inflight.pop(key, None)
                if ev is not None:
                    ev.set()
            raise

        with self._lock:
            self._items[key] = created
            self._items.move_to_end(key)
            while len(self._items) > self._maxsize:
                self._items.popitem(last=False)
            ev = self._inflight.pop(key, None)
            if ev is not None:
                ev.set()
            return QImage(created)


_FULL_CACHE = _ImageLruCache(maxsize=12)
_SMALL_CACHE = _ImageLruCache(maxsize=256)
_THUMB_CACHE = _ImageLruCache(maxsize=512)


def aurora_cover(seed: int, *, small: bool = False) -> QImage:
    try:
        u32 = int(seed) & 0xFFFFFFFF
        if small:
            return _SMALL_CACHE.get_or_create((u32, 96), lambda: _render(u32, 96))
        return _FULL_CACHE.get_or_create((u32, 640), lambda: _render(u32, 640))
    except Exception:
        # Ошибка рисунка не должна скрывать теги и остальные обложки в пакете.
        logging.getLogger(__name__).exception("Failed to render Aurora cover")
        return QImage()


def aurora_thumb(seed: int, px: int = 64) -> QImage:
    """Потокобезопасная квадратная миниатюра px×px с кэшем на 512 треков для больших очередей."""
    try:
        u32 = int(seed) & 0xFFFFFFFF
        side = max(1, int(px))

        def _make() -> QImage:
            src = aurora_cover(u32, small=True)
            if src.isNull():
                return QImage()
            if src.width() != side or src.height() != side:
                scaled = src.scaled(side, side, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                x = max((scaled.width() - side) // 2, 0)
                y = max((scaled.height() - side) // 2, 0)
                out = scaled.copy(x, y, side, side)
            else:
                out = src
            if out.format() != QImage.Format_ARGB32_Premultiplied:
                out = out.convertToFormat(QImage.Format_ARGB32_Premultiplied)
            return out

        return _THUMB_CACHE.get_or_create((u32, side), _make)
    except Exception:
        logging.getLogger(__name__).exception("Failed to render Aurora thumbnail")
        return QImage()
