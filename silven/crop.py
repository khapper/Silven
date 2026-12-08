"""Кадрирование: рамка поверх видео (как в Telegram) с пропорциями.

Поверх нативного окна mpv обычный виджет не нарисовать, поэтому рамка — отдельное
прозрачное окно-«накладка» над областью видео. Окно следует за плеером.

Координаты:
  * norm   — прямоугольник 0…1 относительно показанной картинки (переживает
             изменение размера окна);
  * pixels — (x, y, w, h) в пикселях исходника с учётом поворота
             (именно их получает ffmpeg: crop=w:h:x:y).
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from . import theme

# (подпись, пропорция ширина/высота как на экране; None — свободно; "orig" — как у видео)
RATIOS = [
    ("Free", None),
    ("Original", "orig"),
    ("1:1", 1.0),
    ("4:3", 4 / 3),
    ("3:4", 3 / 4),
    ("16:9", 16 / 9),
    ("9:16", 9 / 16),
    ("21:9", 21 / 9),
    ("3:2", 3 / 2),
    ("-", None),
    ("Shorts / Reels / TikTok — 9:16", 9 / 16),
    ("YouTube — 16:9", 16 / 9),
    ("Square — 1:1", 1.0),
]

HANDLE = 14      # зона захвата угла, px
EDGE = 9         # зона захвата стороны, px
MIN_SIZE = 32    # минимальный размер рамки на экране, px


def even(v: float) -> int:
    """x264 с yuv420p требует чётные размеры."""
    return max(2, int(v) // 2 * 2)


class CropOverlay(QWidget):
    changed = Signal()          # рамка сдвинулась/изменилась
    apply_requested = Signal()  # двойной клик внутри рамки

    def __init__(self, owner: QWidget):
        super().__init__(owner, Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.video_rect = QRectF()           # где на накладке показана картинка
        self.src_size = (1920, 1080)         # пиксели исходника (с учётом поворота)
        self.norm = QRectF(0, 0, 1, 1)
        self.ratio: float | None = None
        self._drag = None                    # (режим, точка нажатия, рамка при нажатии)
        self._active = False

    # --- геометрия ---------------------------------------------------------------
    def place(self, global_rect, video_rect: QRectF, src_size: tuple[int, int]):
        self.setGeometry(global_rect)
        self.video_rect = QRectF(video_rect)
        self.src_size = src_size
        self.update()

    def _sel(self) -> QRectF:
        v, n = self.video_rect, self.norm
        return QRectF(v.x() + n.x() * v.width(), v.y() + n.y() * v.height(),
                      n.width() * v.width(), n.height() * v.height())

    def _set_sel(self, r: QRectF):
        v = self.video_rect
        if v.width() <= 0 or v.height() <= 0:
            return
        r = r.normalized().intersected(v)
        self.norm = QRectF((r.x() - v.x()) / v.width(), (r.y() - v.y()) / v.height(),
                           r.width() / v.width(), r.height() / v.height())
        self.update()
        self.changed.emit()

    def display_ratio(self) -> float:
        v = self.video_rect
        return v.width() / v.height() if v.height() > 0 else 16 / 9

    # --- пропорции -----------------------------------------------------------------
    def set_ratio(self, ratio):
        if ratio == "orig":
            ratio = self.display_ratio()
        self.ratio = ratio
        if ratio:
            # самая большая рамка нужной пропорции по центру текущей
            v = self.video_rect
            cur = self._sel()
            w = min(v.width(), v.height() * ratio)
            h = w / ratio
            c = cur.center()
            r = QRectF(c.x() - w / 2, c.y() - h / 2, w, h)
            r.moveLeft(min(max(r.left(), v.left()), v.right() - w))
            r.moveTop(min(max(r.top(), v.top()), v.bottom() - h))
            self._set_sel(r)
        self.update()

    # --- пиксели исходника ---------------------------------------------------------
    def pixels(self) -> tuple[int, int, int, int]:
        sw, sh = self.src_size
        n = self.norm
        w, h = even(n.width() * sw), even(n.height() * sh)
        x = min(max(0, int(round(n.x() * sw))), max(0, sw - w))
        y = min(max(0, int(round(n.y() * sh))), max(0, sh - h))
        return x // 2 * 2, y // 2 * 2, w, h

    def set_pixels(self, crop: tuple[int, int, int, int] | None):
        sw, sh = self.src_size
        if not crop or sw <= 0 or sh <= 0:
            self.norm = QRectF(0, 0, 1, 1)
        else:
            x, y, w, h = crop
            self.norm = QRectF(x / sw, y / sh, w / sw, h / sh)
        self.update()

    def is_full(self) -> bool:
        n = self.norm
        return n.x() < 0.002 and n.y() < 0.002 and n.width() > 0.996 and n.height() > 0.996

    # --- мышь --------------------------------------------------------------------------
    def _hit(self, p: QPointF) -> str:
        r = self._sel()
        corners = {"tl": r.topLeft(), "tr": r.topRight(), "bl": r.bottomLeft(), "br": r.bottomRight()}
        for name, c in corners.items():
            if abs(p.x() - c.x()) <= HANDLE and abs(p.y() - c.y()) <= HANDLE:
                return name
        if self.ratio is None:
            inside_x = r.left() < p.x() < r.right()
            inside_y = r.top() < p.y() < r.bottom()
            if inside_x and abs(p.y() - r.top()) <= EDGE:
                return "t"
            if inside_x and abs(p.y() - r.bottom()) <= EDGE:
                return "b"
            if inside_y and abs(p.x() - r.left()) <= EDGE:
                return "l"
            if inside_y and abs(p.x() - r.right()) <= EDGE:
                return "r"
        if r.contains(p):
            return "move"
        return "new" if self.video_rect.contains(p) else ""

    _CURSORS = {
        "tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor,
        "tr": Qt.SizeBDiagCursor, "bl": Qt.SizeBDiagCursor,
        "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
        "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor,
        "move": Qt.SizeAllCursor, "new": Qt.CrossCursor, "": Qt.ArrowCursor,
    }

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        p = e.position()
        mode = self._hit(p)
        if not mode:
            return
        sel = self._sel()
        if mode == "new":
            sel = QRectF(p, p)
            mode = "br"
        self._drag = (mode, p, sel)
        self._active = True

    def mouseMoveEvent(self, e):
        p = e.position()
        if not self._drag:
            self.setCursor(self._CURSORS[self._hit(p)])
            return
        mode, start, sel = self._drag
        v = self.video_rect
        if mode == "move":
            r = QRectF(sel)
            r.translate(p - start)
            r.moveLeft(min(max(r.left(), v.left()), v.right() - r.width()))
            r.moveTop(min(max(r.top(), v.top()), v.bottom() - r.height()))
            self._set_sel(r)
            return
        if mode in ("tl", "tr", "bl", "br"):
            anchor = {"tl": sel.bottomRight(), "tr": sel.bottomLeft(),
                      "bl": sel.topRight(), "br": sel.topLeft()}[mode]
            if sel.width() < 1 and sel.height() < 1:  # новая рамка от точки нажатия
                anchor = start
            self._set_sel(self._corner_rect(anchor, p))
            return
        r = QRectF(sel)
        if mode == "t":
            r.setTop(min(max(p.y(), v.top()), r.bottom() - MIN_SIZE))
        elif mode == "b":
            r.setBottom(max(min(p.y(), v.bottom()), r.top() + MIN_SIZE))
        elif mode == "l":
            r.setLeft(min(max(p.x(), v.left()), r.right() - MIN_SIZE))
        elif mode == "r":
            r.setRight(max(min(p.x(), v.right()), r.left() + MIN_SIZE))
        self._set_sel(r)

    def _corner_rect(self, anchor: QPointF, p: QPointF) -> QRectF:
        v = self.video_rect
        px = min(max(p.x(), v.left()), v.right())
        py = min(max(p.y(), v.top()), v.bottom())
        dx, dy = px - anchor.x(), py - anchor.y()
        sx = (1 if dx > 0 else -1) if dx else (1 if (v.right() - anchor.x()) >= (anchor.x() - v.left()) else -1)
        sy = (1 if dy > 0 else -1) if dy else (1 if (v.bottom() - anchor.y()) >= (anchor.y() - v.top()) else -1)
        w, h = max(abs(dx), MIN_SIZE), max(abs(dy), MIN_SIZE)
        if self.ratio:
            if w / h > self.ratio:
                h = w / self.ratio
            else:
                w = h * self.ratio
            # не вылезать за картинку: уменьшаем, сохраняя пропорцию
            max_w = (v.right() - anchor.x()) if sx > 0 else (anchor.x() - v.left())
            max_h = (v.bottom() - anchor.y()) if sy > 0 else (anchor.y() - v.top())
            k = min(1.0, max_w / w if w else 1, max_h / h if h else 1)
            w, h = w * k, h * k
        x = anchor.x() if sx > 0 else anchor.x() - w
        y = anchor.y() if sy > 0 else anchor.y() - h
        return QRectF(x, y, w, h)

    def mouseReleaseEvent(self, e):
        self._drag = None
        self._active = False
        self.update()

    def mouseDoubleClickEvent(self, e):
        if self._sel().contains(e.position()):
            self.apply_requested.emit()

    # --- рисование ---------------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        sel = self._sel()

        # Затемнение вокруг рамки; внутри — почти прозрачная заливка, чтобы
        # прозрачное окно ловило мышь по всей площади (полностью прозрачные
        # пиксели Windows пропускает насквозь).
        outside = QPainterPath()
        outside.addRect(QRectF(self.rect()))
        inner = QPainterPath()
        inner.addRect(sel)
        p.fillPath(outside.subtracted(inner), QColor(0, 0, 0, 150))
        p.fillRect(sel, QColor(0, 0, 0, 1))

        # сетка третей
        p.setPen(QPen(QColor(255, 255, 255, 90 if self._active else 55), 1))
        for i in (1, 2):
            x = sel.left() + sel.width() * i / 3
            y = sel.top() + sel.height() * i / 3
            p.drawLine(QPointF(x, sel.top()), QPointF(x, sel.bottom()))
            p.drawLine(QPointF(sel.left(), y), QPointF(sel.right(), y))

        # рамка
        p.setPen(QPen(QColor(255, 255, 255, 230), 1.5))
        p.setBrush(Qt.NoBrush)
        p.drawRect(sel)

        # уголки (как в iOS / Telegram)
        p.setPen(QPen(QColor("#ffffff"), 4, Qt.SolidLine, Qt.SquareCap))
        L = min(22.0, sel.width() / 3, sel.height() / 3)
        for cx, cy, dx, dy in ((sel.left(), sel.top(), 1, 1), (sel.right(), sel.top(), -1, 1),
                               (sel.left(), sel.bottom(), 1, -1), (sel.right(), sel.bottom(), -1, -1)):
            p.drawLine(QPointF(cx, cy), QPointF(cx + dx * L, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * L))
        if self.ratio is None:  # середины сторон тянутся только в свободном режиме
            p.setPen(QPen(QColor("#ffffff"), 4, Qt.SolidLine, Qt.RoundCap))
            m = min(10.0, sel.width() / 6, sel.height() / 6)
            c = sel.center()
            p.drawLine(QPointF(c.x() - m, sel.top()), QPointF(c.x() + m, sel.top()))
            p.drawLine(QPointF(c.x() - m, sel.bottom()), QPointF(c.x() + m, sel.bottom()))
            p.drawLine(QPointF(sel.left(), c.y() - m), QPointF(sel.left(), c.y() + m))
            p.drawLine(QPointF(sel.right(), c.y() - m), QPointF(sel.right(), c.y() + m))

        # размер в пикселях
        x, y, w, h = self.pixels()
        label = f"{w} × {h}"
        f = QFont(theme.UI_FAMILY)
        f.setPointSizeF(9)
        f.setWeight(theme.SEMIBOLD)
        p.setFont(f)
        fm = p.fontMetrics()
        tw, th = fm.horizontalAdvance(label) + 14, fm.height() + 6
        box = QRectF(sel.left() + 8, sel.top() + 8, tw, th)
        if sel.width() > tw + 16 and sel.height() > th + 16:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            p.drawRoundedRect(box, 5, 5)
            p.setPen(QColor("#ffffff"))
            p.drawText(box, Qt.AlignCenter, label)

        hint = "Enter — apply   ·   Esc — cancel   ·   double-click — apply"
        p.setPen(QColor(255, 255, 255, 170))
        hb = QRectF(0, self.height() - 26, self.width(), 20)
        p.drawText(hb, Qt.AlignCenter, hint)
        p.end()
