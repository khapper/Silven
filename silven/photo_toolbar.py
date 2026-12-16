"""Двухъярусная панель инструментов фото-редактора, палитра и поповер настроек текста."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QBoxLayout,
    QColorDialog,
    QFontDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .photo_draw import (
    CURATED_FONTS,
    DRAW_TOOL_LABELS,
    DRAW_TOOLS,
    SHAPE_MODE_LABELS,
    SHAPE_MODES,
    SHAPE_TOOL_LABELS,
    SHAPE_TOOLS,
    TEXT_BG_LABELS,
    TEXT_BG_MODES,
    TextStyle,
    make_draw_icon,
)



BRUSH_PALETTE = (
    "#ffffff",
    "#1c1c1e",
    "#ff453a",
    "#ff9f0a",
    "#ffd60a",
    "#30d158",
    "#64d2ff",
    "#0a84ff",
    "#6e7bf2",
    "#bf5af2",
    "#ff375f",
)

ERASER_TOOLS = ("eraser", "magic_erase", "heal")
ERASER_TOOL_LABELS = {
    "eraser": "Eraser",
    "magic_erase": "Magic Eraser",
    "heal": "Heal",
}
SELECT_TOOLS = ("rectangle", "ellipse", "lasso", "polygon", "magnetic_lasso", "magic_wand")


def brush_slider_to_px(pos: int) -> int:
    """Нелинейный маппинг 0..100 -> 1..180 px: точный шаг 1 px в диапазоне 1..31 px."""
    v = max(0, min(100, int(pos)))
    if v <= 50:
        return 1 + round(v * 30 / 50)
    t = (v - 50) / 50.0
    return min(180, 31 + round(149 * (t * t)))


def px_to_brush_slider(px: int) -> int:
    """Обратный маппинг 1..180 px -> 0..100."""
    v = max(1, min(180, int(px)))
    if v <= 31:
        return round((v - 1) * 50 / 30)
    t = math.sqrt((v - 31) / 149.0)
    return min(100, 50 + round(t * 50))


def _make_tool_icon(kind: str, color: str = theme.TEXT) -> QIcon:
    """Чёткие векторные 16×16 иконки в едином стиле вместо неоднозначных глифов шрифта."""
    if kind in ("highlighter", "soft_brush", "blur", "pixelate", "text", *SHAPE_TOOLS) or kind.startswith("align_"):
        return make_draw_icon(kind, color)
    pm = QPixmap(32, 32)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    col = QColor(color)
    pen = QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if kind in ("undo", "redo"):
        if kind == "redo":
            p.translate(16, 0)
            p.scale(-1, 1)
        p.drawLine(2, 6, 6, 2)
        p.drawLine(2, 6, 6, 10)
        path = QPainterPath(QPointF(2, 6))
        path.lineTo(9, 6)
        path.quadTo(14, 6, 14, 11)
        path.lineTo(14, 13)
        p.drawPath(path)
    elif kind == "crop":
        p.drawLine(4, 1, 4, 12)
        p.drawLine(4, 12, 15, 12)
        p.drawLine(1, 4, 12, 4)
        p.drawLine(12, 4, 12, 15)
    elif kind == "close":
        p.drawLine(3, 3, 13, 13)
        p.drawLine(3, 13, 13, 3)
    elif kind == "save":
        p.drawRoundedRect(QRectF(2, 2, 12, 12), 1.5, 1.5)
        p.drawRect(QRectF(5, 2, 6, 4))
        p.drawRect(QRectF(5, 9, 6, 5))
    elif kind == "pan":
        # Стильная ладошка / рука для панорамирования холста
        path = QPainterPath()
        path.moveTo(4.0, 9.5)
        path.lineTo(4.0, 5.2)
        path.moveTo(6.5, 8.2)
        path.lineTo(6.5, 3.0)
        path.moveTo(9.0, 8.2)
        path.lineTo(9.0, 2.5)
        path.moveTo(11.5, 8.8)
        path.lineTo(11.5, 4.2)
        p.drawPath(path)
        palm = QPainterPath()
        palm.moveTo(3.8, 9.0)
        palm.lineTo(2.4, 7.6)
        palm.quadTo(1.7, 8.4, 2.7, 9.8)
        palm.lineTo(5.0, 13.0)
        palm.quadTo(6.2, 14.2, 8.5, 14.2)
        palm.quadTo(11.8, 14.2, 12.2, 10.6)
        palm.lineTo(12.2, 8.5)
        p.drawPath(palm)
    elif kind == "move":
        # 4-сторонняя стрелка перемещения слоя
        p.drawLine(QPointF(8.0, 2.2), QPointF(8.0, 13.8))
        p.drawLine(QPointF(2.2, 8.0), QPointF(13.8, 8.0))
        for pts in (
            ((6.1, 4.1), (8.0, 2.0), (9.9, 4.1)),
            ((6.1, 11.9), (8.0, 14.0), (9.9, 11.9)),
            ((4.1, 6.1), (2.0, 8.0), (4.1, 9.9)),
            ((11.9, 6.1), (14.0, 8.0), (11.9, 9.9)),
        ):
            path = QPainterPath()
            path.moveTo(*pts[0])
            path.lineTo(*pts[1])
            path.lineTo(*pts[2])
            p.drawPath(path)
    elif kind == "brush":
        # Диагональная кисточка
        p.drawLine(QPointF(5.5, 10.5), QPointF(13.0, 3.0))
        p.drawLine(QPointF(6.8, 11.8), QPointF(14.0, 4.6))
        tip = QPainterPath()
        tip.moveTo(5.4, 10.4)
        tip.quadTo(3.4, 10.8, 2.4, 13.4)
        tip.quadTo(5.2, 13.2, 6.8, 11.8)
        tip.closeSubpath()
        p.setBrush(col)
        p.drawPath(tip)
    elif kind in ("text_background", "text_outline", "text_shadow"):
        if kind == "text_background":
            p.setBrush(col)
            p.drawRoundedRect(QRectF(1, 2, 14, 12), 3, 3)
            p.setPen(QPen(QColor(theme.BG), 1.4))
            p.drawLine(QPointF(5, 11), QPointF(8, 5))
            p.drawLine(QPointF(8, 5), QPointF(11, 11))
            p.drawLine(QPointF(6, 9), QPointF(10, 9))
        elif kind == "text_shadow":
            sh = QColor(col)
            sh.setAlpha(105)
            p.setPen(QPen(sh, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(QPointF(6.6, 12.6), QPointF(9.6, 6.6))
            p.drawLine(QPointF(9.6, 6.6), QPointF(12.6, 12.6))
            p.drawLine(QPointF(7.6, 10.6), QPointF(11.6, 10.6))
            p.setPen(QPen(col, 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(QPointF(4.2, 10.6), QPointF(7.2, 4.6))
            p.drawLine(QPointF(7.2, 4.6), QPointF(10.2, 10.6))
            p.drawLine(QPointF(5.2, 8.6), QPointF(9.2, 8.6))
        else:
            p.setPen(QPen(col, 1.1))
            p.drawLine(QPointF(5, 11), QPointF(8, 5))
            p.drawLine(QPointF(8, 5), QPointF(11, 11))
            p.drawLine(QPointF(6, 9), QPointF(10, 9))
    elif kind == "eraser":
        # Широкий двухсекционный брусок-ластик (резко отличается от кисти и пипетки)
        p.save()
        p.translate(8.0, 8.2)
        p.rotate(-35.0)
        top_half = QRectF(-3.6, -5.2, 7.2, 5.2)
        bot_half = QRectF(-3.6, 0.0, 7.2, 4.6)
        p.setBrush(col)
        p.drawRoundedRect(top_half, 1.2, 1.2)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(bot_half, 1.2, 1.2)
        p.restore()
        p.drawLine(QPointF(2.5, 13.6), QPointF(13.5, 13.6))
    elif kind == "restore":
        # Восстанавливающий ластик: брусок + акцентный плюсик возврата
        p.save()
        p.translate(6.8, 8.6)
        p.rotate(-35.0)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(-3.0, -4.4, 6.0, 4.4), 1.0, 1.0)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(-3.0, 0.0, 6.0, 3.8), 1.0, 1.0)
        p.restore()
        p.setPen(QPen(QColor("#30d158"), 1.8, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(12.2, 2.2), QPointF(12.2, 6.2))
        p.drawLine(QPointF(10.2, 4.2), QPointF(14.2, 4.2))
    elif kind == "magic_erase":
        p.drawLine(QPointF(2.5, 13.5), QPointF(10.5, 5.5))
        p.drawLine(QPointF(5.2, 10.8), QPointF(6.7, 12.3))
        for x, y, radius in ((11.6, 3.6, 2.2), (12.8, 10.5, 1.4), (5.1, 4.5, 1.1)):
            p.drawLine(QPointF(x - radius, y), QPointF(x + radius, y))
            p.drawLine(QPointF(x, y - radius), QPointF(x, y + radius))
    elif kind == "heal":
        p.translate(8, 8)
        p.rotate(-45)
        p.drawRoundedRect(QRectF(-7, -3.2, 14, 6.4), 3.0, 3.0)
        p.drawRect(QRectF(-2.2, -2.0, 4.4, 4.0))
        p.drawPoint(QPointF(-4.7, 0))
        p.drawPoint(QPointF(4.7, 0))
    elif kind in ("lasso", "magnetic_lasso"):
        loop = QPainterPath(QPointF(5.5, 10.5))
        loop.cubicTo(-2, 9.5, 2.5, 1.0, 9.2, 2.7)
        loop.cubicTo(16.0, 4.0, 13.3, 11.6, 5.5, 10.5)
        loop.cubicTo(2.0, 10.5, 3.0, 15.0, 7.7, 13.6)
        p.drawPath(loop)
        if kind == "magnetic_lasso":
            p.fillRect(QRectF(8.0, 1.0, 3.2, 3.2), col)
            p.fillRect(QRectF(10.4, 7.3, 3.2, 3.2), col)
    elif kind == "confirm":
        p.drawLine(QPointF(2.5, 8.3), QPointF(6.2, 12.0))
        p.drawLine(QPointF(6.2, 12.0), QPointF(13.7, 3.8))
    elif kind == "erase_outside":
        p.setPen(QPen(col, 1.1))
        p.drawRect(QRectF(1.5, 1.5, 13, 13))
        p.setBrush(col)
        p.drawEllipse(QRectF(5, 5, 6, 6))
    elif kind in ("delete_selection", "deselect"):
        p.setPen(QPen(col, 1.1, Qt.DashLine))
        p.drawRoundedRect(QRectF(2, 2, 11, 10), 2, 2)
        p.setPen(QPen(col, 1.8, Qt.SolidLine, Qt.RoundCap))
        if kind == "delete_selection":
            p.drawLine(QPointF(7.5, 13), QPointF(14, 13))
        else:
            p.drawLine(QPointF(2, 14), QPointF(14, 2))
    elif kind == "eyedropper":
        # Пипетка
        p.drawLine(QPointF(3.2, 12.8), QPointF(9.4, 6.6))
        p.drawLine(QPointF(4.8, 13.2), QPointF(10.6, 7.4))
        p.drawLine(QPointF(2.6, 13.4), QPointF(3.6, 12.4))
        p.drawLine(QPointF(8.4, 5.2), QPointF(11.0, 7.8))
        bulb = QPainterPath()
        bulb.moveTo(9.4, 6.2)
        bulb.lineTo(11.6, 3.8)
        bulb.quadTo(13.2, 2.2, 14.0, 3.2)
        bulb.quadTo(14.8, 4.2, 13.2, 5.8)
        bulb.lineTo(10.8, 7.6)
        p.setBrush(col)
        p.drawPath(bulb)
    elif kind == "trash":
        # Корзина удаления слоя 2 — чёткий векторный значок ведра
        p.drawLine(QPointF(3.2, 4.4), QPointF(12.8, 4.4))
        p.drawLine(QPointF(6.2, 2.4), QPointF(9.8, 2.4))
        p.drawLine(QPointF(6.2, 2.4), QPointF(5.8, 4.4))
        p.drawLine(QPointF(9.8, 2.4), QPointF(10.2, 4.4))
        body = QPainterPath()
        body.moveTo(4.3, 4.6)
        body.lineTo(5.1, 13.4)
        body.lineTo(10.9, 13.4)
        body.lineTo(11.7, 4.6)
        p.drawPath(body)
        p.drawLine(QPointF(6.8, 6.8), QPointF(6.9, 11.2))
        p.drawLine(QPointF(9.2, 6.8), QPointF(9.1, 11.2))
    elif kind == "shape_mode_outline":
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(2.8, 3.8, 10.4, 8.4), 1.8, 1.8)
    elif kind == "shape_mode_fill":
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(2.8, 3.8, 10.4, 8.4), 2.0, 2.0)
    elif kind == "shape_mode_both":
        fill = QColor(col)
        fill.setAlpha(115)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(2.8, 3.8, 10.4, 8.4), 1.8, 1.8)
    elif kind == "swap_colors":
        # Две стрелки обмена цветов (X)
        p.drawLine(QPointF(3.0, 5.2), QPointF(12.2, 5.2))
        p.drawLine(QPointF(9.8, 3.0), QPointF(12.2, 5.2))
        p.drawLine(QPointF(9.8, 7.4), QPointF(12.2, 5.2))
        p.drawLine(QPointF(13.0, 10.8), QPointF(3.8, 10.8))
        p.drawLine(QPointF(6.2, 8.6), QPointF(3.8, 10.8))
        p.drawLine(QPointF(6.2, 13.0), QPointF(3.8, 10.8))

    p.end()
    return QIcon(pm)

class _RoundedPopup(QFrame):
    """Прозрачное всплывающее окно со сглаженным скруглённым фоном без квадратных углов на Windows."""

    closed = Signal()

    def __init__(self, parent=None, *, radius: int = 14):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self._radius = radius
        self.setObjectName("TextOptionsPopup")
        self.setAttribute(Qt.WA_TranslucentBackground)

    def hideEvent(self, e):
        super().hideEvent(e)
        self.closed.emit()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        bg = QColor(theme.PANEL)
        bg.setAlphaF(min(0.96, theme.PANEL_ALPHA + 0.06))
        p.setBrush(bg)
        p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self._radius, self._radius)
        p.end()


class _MenuAction(QAction):
    """QAction с методом click() для совместимости с тестами и кнопками."""

    def click(self) -> None:
        self.trigger()


class _SplitToolButton(QToolButton):
    """Кнопка группы инструментов: 1-й клик включает последний инструмент, клик по ▾ или повторный открывает меню."""

    primary_clicked = Signal()
    menu_requested = Signal()

    def __init__(self, text: str, tip: str, parent=None):
        super().__init__(parent)
        self.setObjectName("PhotoSplitButton")
        self.setText(text)
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self._press_in_arrow = False

    def sizeHint(self) -> QSize:
        return super().sizeHint()

    def minimumSizeHint(self) -> QSize:
        return super().minimumSizeHint()

    def _in_arrow_zone(self, pos: QPoint) -> bool:
        return pos.x() >= self.width() - 16

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self.menu_requested.emit()
            e.accept()
            return
        self._press_in_arrow = (e.button() == Qt.LeftButton and self._in_arrow_zone(e.position().toPoint()))
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        inside = self.rect().contains(e.position().toPoint())
        was_checked = self.isChecked()
        in_arrow = self._press_in_arrow or self._in_arrow_zone(e.position().toPoint())
        self._press_in_arrow = False
        super().mouseReleaseEvent(e)
        if e.button() == Qt.LeftButton and inside:
            if was_checked or in_arrow:
                self.setChecked(was_checked)
                self.menu_requested.emit()
            else:
                self.primary_clicked.emit()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        col = QColor("#ffffff" if self.isChecked() else theme.TEXT)
        if not self.isEnabled():
            col = QColor("#48484a")
        else:
            col.setAlpha(240 if self.isChecked() else 190)
        pen = QPen(col, 1.55, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 9.0
        cy = self.height() * 0.5 + 0.5
        p.drawLine(QPointF(cx - 3.4, cy - 1.7), QPointF(cx, cy + 1.9))
        p.drawLine(QPointF(cx, cy + 1.9), QPointF(cx + 3.4, cy - 1.7))
        p.end()


class _ClickableValueLabel(QLabel):
    """Числовая подпись рядом со слайдером: поддерживает колесо мыши и клик для ручного ввода."""

    value_entered = Signal(int)
    wheel_step = Signal(int)

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setObjectName("PhotoCounter")
        self.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.setCursor(Qt.PointingHandCursor)
        self._low = 1
        self._high = 180
        self._value = 24
        self._suffix = " px"
        self._popup: QFrame | None = None

    def set_bounds(self, low: int, high: int, value: int, *, suffix: str = " px") -> None:
        self._low = int(low)
        self._high = int(high)
        self._value = int(value)
        self._suffix = suffix

    def wheelEvent(self, e):
        dy = e.angleDelta().y()
        if dy:
            self.wheel_step.emit(1 if dy > 0 else -1)
            e.accept()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._open_inline_spin()
            e.accept()
            return
        super().mousePressEvent(e)

    def _open_inline_spin(self) -> None:
        if self._popup is not None:
            self._popup.close()
        pop = _RoundedPopup(self, radius=10)
        lay = QHBoxLayout(pop)
        lay.setContentsMargins(6, 4, 6, 4)
        spin = QSpinBox(pop)
        spin.setRange(self._low, self._high)
        spin.setValue(self._value)
        spin.setSuffix(self._suffix)
        spin.setFixedWidth(74)
        spin.setStyleSheet(
            "QSpinBox { background: rgba(255,255,255,0.10); color: white; border: 1px solid rgba(255,255,255,0.16); "
            "border-radius: 6px; padding: 3px 6px; }"
        )
        lay.addWidget(spin)

        def _commit():
            val = spin.value()
            pop.close()
            self.value_entered.emit(val)

        spin.editingFinished.connect(_commit)
        pop.adjustSize()
        pos = self.mapToGlobal(QPoint(self.width() - pop.width(), -pop.height() - 6))
        pop.move(pos)
        self._popup = pop
        pop.show()
        spin.setFocus()
        spin.selectAll()


class _ResetSlider(QSlider):
    """Слайдер, сбрасывающий значение к дефолту по двойному клику."""

    def __init__(self, default_val: int, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._default_val = default_val
        self.setFocusPolicy(Qt.NoFocus)

    def mouseDoubleClickEvent(self, e):
        self.setValue(self._default_val)
        e.accept()


class _ColorSwatchButton(QToolButton):
    """Круглая кнопка-индикатор цвета кисти с точкой второго цвета (X) и индикацией прозрачности."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._color = QColor("#ff453a")
        self._prev_color = QColor("#ffffff")
        self._opacity = 1.0
        self.setFixedSize(26, 26)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Color & opacity · Alt+click to pick · X to swap")

    def set_brush(self, color: QColor, opacity: float, prev_color: QColor | None = None) -> None:
        self._color = QColor(color)
        self._opacity = float(opacity)
        if prev_color is not None and prev_color.isValid():
            self._prev_color = QColor(prev_color)
        pct = round(self._opacity * 100)
        self.setToolTip(f"Color {self._color.name().upper()} ({pct}%) · Alt+click to pick · X to swap")
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        cx, cy = self.width() * 0.5 - 1.5, self.height() * 0.5 - 1.0
        r = 7.2
        # Вторичный цвет (для обмена по X) — крошечный кружок в правом нижнем углу
        if self._prev_color.isValid():
            p.setPen(QPen(QColor(255, 255, 255, 160), 1.1))
            p.setBrush(self._prev_color)
            p.drawEllipse(QPointF(cx + 6.5, cy + 5.8), 3.6, 3.6)
        c = QColor(self._color)
        c.setAlphaF(max(0.18, self._opacity))
        border_pen = QPen(QColor(255, 255, 255, 210), 1.5)
        if self._opacity < 0.99:
            border_pen.setStyle(Qt.DashLine)
        p.setPen(border_pen)
        p.setBrush(c)
        p.drawEllipse(QPointF(cx, cy), r, r)
        p.end()


class BrushPalettePopup(_RoundedPopup):
    """Компактная всплывающая палитра цветов с историей Recent, обменом цветов, пипеткой и прозрачностью."""

    color_picked = Signal(QColor)
    opacity_changed = Signal(float)
    eyedropper_requested = Signal()
    swap_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, radius=14)
        self._color = QColor("#ff453a")
        self._recent_colors: list[QColor] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Ряд последних использованных цветов (скрывается, пока пуст)
        self._recent_wrap = QWidget(self)
        recent_v = QVBoxLayout(self._recent_wrap)
        recent_v.setContentsMargins(0, 0, 0, 0)
        recent_v.setSpacing(4)
        recent_lbl = QLabel("Recent", objectName="PhotoCounter")
        recent_lbl.setStyleSheet("font-size: 10px;")
        recent_v.addWidget(recent_lbl)
        self._recent_row = QHBoxLayout()
        self._recent_row.setContentsMargins(0, 0, 0, 0)
        self._recent_row.setSpacing(5)
        self._recent_btns: list[QToolButton] = []
        for idx in range(7):
            b = QToolButton()
            b.setFixedSize(20, 20)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, i=idx: self._select_recent(i))
            b.hide()
            self._recent_row.addWidget(b)
            self._recent_btns.append(b)
        self._recent_row.addStretch(1)
        recent_v.addLayout(self._recent_row)
        self._recent_sep = QFrame(objectName="PhotoRowSep")
        self._recent_sep.setFixedHeight(1)
        recent_v.addWidget(self._recent_sep)
        self._recent_wrap.hide()
        root.addWidget(self._recent_wrap)

        grid = QGridLayout()
        grid.setSpacing(5)
        self._swatches: list[tuple[QColor, QToolButton]] = []
        for idx, hex_col in enumerate(BRUSH_PALETTE):
            col = QColor(hex_col)
            b = QToolButton()
            b.setFixedSize(20, 20)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, c=col: self._select(c))
            grid.addWidget(b, idx // 6, idx % 6)
            self._swatches.append((col, b))

        more = QToolButton()
        more.setFixedSize(20, 20)
        more.setText("…")
        more.setToolTip("Custom color…")
        more.setCursor(Qt.PointingHandCursor)
        more.setFocusPolicy(Qt.NoFocus)
        more.clicked.connect(self._open_dialog)
        grid.addWidget(more, len(BRUSH_PALETTE) // 6, len(BRUSH_PALETTE) % 6)
        root.addLayout(grid)

        row = QHBoxLayout()
        row.setSpacing(5)
        eye = QToolButton()
        eye.setIcon(_make_tool_icon("eyedropper"))
        eye.setIconSize(QSize(14, 14))
        eye.setToolTip("Pick color from image (I / Alt+click)")
        eye.setCursor(Qt.PointingHandCursor)
        eye.setFocusPolicy(Qt.NoFocus)
        eye.clicked.connect(self._pick_eyedropper)
        row.addWidget(eye)

        swap = QToolButton()
        swap.setIcon(_make_tool_icon("swap_colors"))
        swap.setIconSize(QSize(14, 14))
        swap.setToolTip("Swap last two colors (X)")
        swap.setCursor(Qt.PointingHandCursor)
        swap.setFocusPolicy(Qt.NoFocus)
        swap.clicked.connect(self.swap_requested)
        row.addWidget(swap)

        self.op_slider = QSlider(Qt.Horizontal)
        self.op_slider.setRange(5, 100)
        self.op_slider.setValue(100)
        self.op_slider.setFixedWidth(92)
        self.op_slider.setFocusPolicy(Qt.NoFocus)
        self.op_slider.setToolTip("Opacity")
        self.op_lbl = QLabel("100%", objectName="PhotoCounter")
        self.op_lbl.setFixedWidth(36)
        self.op_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.op_slider.valueChanged.connect(self._on_op)
        row.addWidget(self.op_slider, 1)
        row.addWidget(self.op_lbl)
        root.addLayout(row)
        self._refresh_swatch_styles()

    @staticmethod
    def _swatch_qss(hex_col: str, active: bool) -> str:
        border = "2px solid #ffffff" if active else "1px solid rgba(255,255,255,0.28)"
        return (
            f"QToolButton {{ background: {hex_col}; border-radius: 10px; border: {border}; }}"
            f"QToolButton:hover {{ border: 2px solid #ffffff; }}"
        )

    def _refresh_swatch_styles(self) -> None:
        cur = self._color.name().lower()
        for col, btn in self._swatches:
            btn.setStyleSheet(self._swatch_qss(col.name(), col.name().lower() == cur))
        for i, btn in enumerate(self._recent_btns):
            if i < len(self._recent_colors):
                c = self._recent_colors[i]
                btn.setStyleSheet(self._swatch_qss(c.name(), c.name().lower() == cur))

    def sync(self, color: QColor, opacity: float, recent: list[QColor] | None = None) -> None:
        self._color = QColor(color)
        pct = max(5, min(100, round(opacity * 100)))
        self.op_slider.blockSignals(True)
        self.op_slider.setValue(pct)
        self.op_slider.blockSignals(False)
        self.op_lbl.setText(f"{pct}%")
        if recent is not None:
            self._recent_colors = [QColor(c) for c in recent[:7] if c.isValid()]
            self._recent_wrap.setVisible(bool(self._recent_colors))
            for i, btn in enumerate(self._recent_btns):
                if i < len(self._recent_colors):
                    c = self._recent_colors[i]
                    btn.setToolTip(c.name().upper())
                    btn.show()
                else:
                    btn.hide()
        self._refresh_swatch_styles()

    def _select_recent(self, idx: int) -> None:
        if 0 <= idx < len(self._recent_colors):
            self._select(QColor(self._recent_colors[idx]))

    def _select(self, color: QColor) -> None:
        self._color = QColor(color)
        self._refresh_swatch_styles()
        self.color_picked.emit(QColor(color))

    def _open_dialog(self) -> None:
        c = QColorDialog.getColor(self._color, self, "Brush color")
        if c.isValid():
            self._select(c)

    def _pick_eyedropper(self) -> None:
        self.hide()
        self.eyedropper_requested.emit()

    def _on_op(self, val: int) -> None:
        self.op_lbl.setText(f"{val}%")
        self.opacity_changed.emit(val / 100.0)


class _TextPresetTile(QToolButton):
    """Мини-карточка пресета текста (Caption / Meme / Title) с визуальным превью стиля."""

    def __init__(self, kind: str, title: str, parent=None):
        super().__init__(parent)
        self._kind = kind
        self._title = title
        self.setObjectName("TextPresetBtn")
        self.setFixedSize(74, 48)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip(f"Apply {title} preset")

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        top_rect = QRectF(8, 6, self.width() - 16, 22)
        if self._kind == "caption":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(22, 22, 26, 215))
            p.drawRoundedRect(top_rect, 5, 5)
            f = QFont("Segoe UI", 10, QFont.DemiBold)
            p.setFont(f)
            p.setPen(QColor("#ffffff"))
            p.drawText(top_rect, Qt.AlignCenter, "Aa")
        elif self._kind == "meme":
            f = QFont("Impact", 11, QFont.Bold)
            p.setFont(f)
            path = QPainterPath()
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance("Aa")
            path.addText(top_rect.center().x() - tw * 0.5, top_rect.bottom() - 4, f, "Aa")
            p.setPen(QPen(QColor("#111113"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#ffffff"))
            p.drawPath(path)
        else:
            f = QFont("Segoe UI", 10, QFont.Bold)
            p.setFont(f)
            p.setPen(QColor(0, 0, 0, 180))
            p.drawText(top_rect.translated(1.5, 1.5), Qt.AlignCenter, "Aa")
            p.setPen(QColor("#ffffff"))
            p.drawText(top_rect, Qt.AlignCenter, "Aa")

        lbl_f = QFont("Segoe UI", 8)
        p.setFont(lbl_f)
        p.setPen(QColor(theme.SECONDARY))
        p.drawText(QRectF(0, 30, self.width(), 14), Qt.AlignCenter, self._title)
        p.end()


class TextOptionsPopup(_RoundedPopup):
    """Стеклянный поповер расширенных настроек текста: визуальные пресеты и слайдеры."""

    preset_selected = Signal(object)
    option_changed = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent, radius=14)
        self._style = TextStyle()

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(10)

        # 1. Визуальные пресеты в 1 ряд
        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        self.preset_buttons: dict[str, _TextPresetTile] = {}
        for kind, label in (("caption", "Caption"), ("meme", "Meme"), ("title", "Title")):
            tile = _TextPresetTile(kind, label, self)
            tile.clicked.connect(lambda _=False, k=kind: self._apply_preset(k))
            preset_row.addWidget(tile)
            self.preset_buttons[kind] = tile
        root.addLayout(preset_row)

        sep1 = QFrame(objectName="PhotoRowSep")
        sep1.setFixedHeight(1)
        root.addWidget(sep1)

        # 2. Компактный ряд дополнительных кнопок (показывается только в узком окне, когда они скрыты на панели)
        self._extras_wrap = QWidget(self)
        extras_row = QHBoxLayout(self._extras_wrap)
        extras_row.setContentsMargins(0, 0, 0, 0)
        extras_row.setSpacing(4)

        self.shadow_btn = QToolButton()
        self.shadow_btn.setIcon(_make_tool_icon("text_shadow"))
        self.shadow_btn.setIconSize(QSize(14, 14))
        self.shadow_btn.setToolTip("Drop shadow")
        self.shadow_btn.setCheckable(True)
        self.shadow_btn.setFocusPolicy(Qt.NoFocus)
        self.shadow_btn.setCursor(Qt.PointingHandCursor)
        self.shadow_btn.toggled.connect(lambda v: self.option_changed.emit("shadow", v))
        extras_row.addWidget(self.shadow_btn)

        self.italic_extra = QToolButton()
        self.italic_extra.setText("I")
        f_it = self.italic_extra.font()
        f_it.setItalic(True)
        self.italic_extra.setFont(f_it)
        self.italic_extra.setCheckable(True)
        self.italic_extra.setFocusPolicy(Qt.NoFocus)
        self.italic_extra.setCursor(Qt.PointingHandCursor)
        self.italic_extra.toggled.connect(lambda v: self.option_changed.emit("italic", v))
        extras_row.addWidget(self.italic_extra)

        self.underline_extra = QToolButton()
        self.underline_extra.setText("U")
        f_ul = self.underline_extra.font()
        f_ul.setUnderline(True)
        self.underline_extra.setFont(f_ul)
        self.underline_extra.setCheckable(True)
        self.underline_extra.setFocusPolicy(Qt.NoFocus)
        self.underline_extra.setCursor(Qt.PointingHandCursor)
        self.underline_extra.toggled.connect(lambda v: self.option_changed.emit("underline", v))
        extras_row.addWidget(self.underline_extra)

        self.align_extra: dict[str, QToolButton] = {}
        for mode in ("left", "center", "right"):
            ab = QToolButton()
            ab.setIcon(_make_tool_icon(f"align_{mode}"))
            ab.setIconSize(QSize(14, 14))
            ab.setCheckable(True)
            ab.setFocusPolicy(Qt.NoFocus)
            ab.setCursor(Qt.PointingHandCursor)
            ab.clicked.connect(lambda _=False, m=mode: self.option_changed.emit("align", m))
            extras_row.addWidget(ab)
            self.align_extra[mode] = ab
        extras_row.addStretch(1)
        self._extras_wrap.hide()
        root.addWidget(self._extras_wrap)

        self._sep2 = QFrame(objectName="PhotoRowSep")
        self._sep2.setFixedHeight(1)
        self._sep2.hide()
        root.addWidget(self._sep2)

        # 3. Три ровных слайдера параметров в единой сетке
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self._sliders: dict[str, tuple[_ResetSlider, QLabel]] = {}
        rows = (
            ("Outline", "outline_percent", 0, 40, 18),
            ("Bg opacity", "background_opacity", 0, 100, 64),
            ("Line height", "spacing", 100, 250, 115),
        )
        for r_idx, (title, field, low, high, default_val) in enumerate(rows):
            lbl = QLabel(title, objectName="PhotoCounter")
            lbl.setMinimumWidth(68)
            sl = _ResetSlider(default_val, self)
            sl.setRange(low, high)
            sl.setFixedWidth(116)
            sl.setToolTip(f"{title} (double-click to reset)")
            val_lbl = QLabel("0%", objectName="PhotoCounter")
            val_lbl.setFixedWidth(36)
            val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            sl.valueChanged.connect(lambda v, k=field, vl=val_lbl: self._on_slider(k, v, vl))
            grid.addWidget(lbl, r_idx, 0)
            grid.addWidget(sl, r_idx, 1)
            grid.addWidget(val_lbl, r_idx, 2)
            self._sliders[field] = (sl, val_lbl)
        root.addLayout(grid)

    def _on_slider(self, field: str, value: int, val_lbl: QLabel) -> None:
        val_lbl.setText(f"{value}%")
        self.option_changed.emit(field, value)

    def _apply_preset(self, kind: str) -> None:
        if kind == "caption":
            preset = TextStyle(bg_mode="dark", align="center")
        elif kind == "meme":
            preset = TextStyle(font_family="Impact", bold=True, align="center", outline=True, outline_percent=18)
        else:
            preset = TextStyle(bold=True, shadow=True, align="center")
        preset.font_size = self._style.font_size
        self.preset_selected.emit(preset)
        self.hide()

    def sync(
        self,
        style: TextStyle,
        *,
        show_shadow: bool = False,
        show_italic: bool = False,
        show_underline: bool = False,
        show_align: bool = False,
    ) -> None:
        self._style = style.copy()
        for btn, val in (
            (self.shadow_btn, style.shadow),
            (self.italic_extra, style.italic),
            (self.underline_extra, style.underline),
        ):
            btn.blockSignals(True)
            btn.setChecked(bool(val))
            btn.blockSignals(False)
        has_extras = show_shadow or show_italic or show_underline or show_align
        self._extras_wrap.setVisible(has_extras)
        self._sep2.setVisible(has_extras)
        self.shadow_btn.setVisible(show_shadow)
        self.italic_extra.setVisible(show_italic)
        self.underline_extra.setVisible(show_underline)
        for mode, btn in self.align_extra.items():
            btn.setVisible(show_align)
            btn.blockSignals(True)
            btn.setChecked(style.align == mode)
            btn.blockSignals(False)
        outline_val = style.outline_percent if style.outline else 0
        for field, cur in (
            ("outline_percent", outline_val),
            ("background_opacity", style.background_opacity),
            ("spacing", style.spacing),
        ):
            sl, vl = self._sliders[field]
            sl.blockSignals(True)
            sl.setValue(int(cur))
            sl.blockSignals(False)
            vl.setText(f"{int(cur)}%")


def _make_pill(parent: QWidget, *widgets: QWidget, spacing: int = 2) -> tuple[QFrame, QHBoxLayout]:
    frame = QFrame(parent)
    frame.setObjectName("PhotoPillGroup")
    frame.setAttribute(Qt.WA_StyledBackground)
    frame.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
    lay = QHBoxLayout(frame)
    lay.setContentsMargins(3, 2, 3, 2)
    lay.setSpacing(spacing)
    for w in widgets:
        lay.addWidget(w)
    return frame, lay


class PhotoEditBar(QFrame):
    """Двухъярусная панель редактора фото: верхний контекстный ярус с капсулами + стабильный нижний ярус инструментов."""

    tool_selected = Signal(str)
    layer_selected = Signal(str)
    brush_changed = Signal(int)
    shape_width_changed = Signal(int)
    shape_mode_changed = Signal(str)
    text_style_changed = Signal(object)
    tolerance_changed = Signal(int)
    apply_preview_clicked = Signal()
    delete_selection_clicked = Signal()
    erase_outside_clicked = Signal()
    deselect_clicked = Signal()
    brush_color_changed = Signal(QColor)
    brush_opacity_changed = Signal(float)
    swap_colors_clicked = Signal()
    add_layer_clicked = Signal()
    remove_layer_clicked = Signal()
    undo_clicked = Signal()
    redo_clicked = Signal()
    copy_clicked = Signal()
    cut_clicked = Signal()
    contiguous_changed = Signal(bool)
    save_clicked = Signal()
    close_clicked = Signal()
    layout_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PhotoEditBar")
        self.setAttribute(Qt.WA_StyledBackground)
        self._color_mode = False
        self._compact = False
        self._size_mode = "brush"
        self._cur_tool = "view"
        self._last_draw_tool = "brush"
        self._last_shape_tool = "shape_arrow"
        self._last_eraser_tool = "eraser"
        self._last_select_tool = "lasso"
        self._cur_shape_mode = "outline"
        self._text_style = TextStyle()
        self._has_selection = False
        self._has_preview = False
        self._has_overlay = False
        self._closed_menu_anchor: QWidget | None = None
        self._closed_menu_at: float = 0.0

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(8, 5, 8, 5)
        self._root.setSpacing(5)

        # --- Верхний контекстный ярус ---
        self._context_wrap = QWidget(self)
        self._context_box = QBoxLayout(QBoxLayout.LeftToRight, self._context_wrap)
        self._context_box.setContentsMargins(0, 0, 0, 0)
        self._context_box.setSpacing(6)
        self._context_box.setAlignment(Qt.AlignHCenter)
        self._context_opts = QHBoxLayout()
        self._context_opts.setContentsMargins(0, 0, 0, 0)
        self._context_opts.setSpacing(6)
        self._context_opts.setAlignment(Qt.AlignHCenter)
        self._context_sel = QHBoxLayout()
        self._context_sel.setContentsMargins(0, 0, 0, 0)
        self._context_sel.setSpacing(5)
        self._context_sel.setAlignment(Qt.AlignHCenter)
        self._context_box.addLayout(self._context_opts)
        self._context_box.addLayout(self._context_sel)
        self._root.addWidget(self._context_wrap, 0, Qt.AlignHCenter)

        self._row_sep = QFrame(self, objectName="PhotoRowSep")
        self._row_sep.setFixedHeight(1)
        self._root.addWidget(self._row_sep)

        # --- Нижний стабильный ярус (инструменты + слои + история) ---
        self._main_wrap = QWidget(self)
        self._main_box = QBoxLayout(QBoxLayout.LeftToRight, self._main_wrap)
        self._main_box.setContentsMargins(0, 0, 0, 0)
        self._main_box.setSpacing(6)
        self._tools = QHBoxLayout()
        self._tools.setContentsMargins(0, 0, 0, 0)
        self._tools.setSpacing(3)
        self._actions = QHBoxLayout()
        self._actions.setContentsMargins(0, 0, 0, 0)
        self._actions.setSpacing(3)

        def divider() -> QFrame:
            line = QFrame(objectName="PhotoSep")
            line.setFixedSize(1, 18)
            return line

        self._action_divider = divider()
        self._main_box.addLayout(self._tools)
        self._main_box.addWidget(self._action_divider)
        self._main_box.addLayout(self._actions)
        self._main_box.setAlignment(self._tools, Qt.AlignHCenter)
        self._main_box.setAlignment(self._actions, Qt.AlignHCenter)
        self._root.addWidget(self._main_wrap)

        def icon_btn(
            icon_name: str,
            tip: str,
            *,
            checkable: bool = False,
            vector: bool = False,
            pill_option: bool = False,
            target_lay=None,
        ) -> QToolButton:
            b = QToolButton()
            b.setObjectName("PhotoEditButton")
            if pill_option:
                b.setProperty("pillOption", True)
            if vector:
                b.setIcon(_make_tool_icon(icon_name))
                b.setIconSize(QSize(15, 15))
            else:
                f = theme.icon_font(11)
                if f is not None:
                    b.setFont(f)
                b.setText(theme.icon(icon_name))
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setCheckable(checkable)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            if target_lay is not None:
                target_lay.addWidget(b)
            return b

        def label_btn(text: str, tip: str, *, checkable: bool = True, pill_option: bool = False, target_lay=None) -> QToolButton:
            b = QToolButton()
            b.setObjectName("PhotoEditLabel")
            if pill_option:
                b.setProperty("pillOption", True)
            b.setText(text)
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.setCheckable(checkable)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            if target_lay is not None:
                target_lay.addWidget(b)
            return b

        self._tool_seps: list[QFrame] = []

        def add_tool_sep() -> QFrame:
            s = divider()
            self._tools.addSpacing(3)
            self._tools.addWidget(s)
            self._tools.addSpacing(3)
            self._tool_seps.append(s)
            return s

        # ================= НИЖНИЙ ЯРУС: ИНСТРУМЕНТЫ =================
        # 1. Навигация
        self.pan_btn = icon_btn("pan", "Pan (Esc / Space) · drag corner to rotate", checkable=True, vector=True, target_lay=self._tools)
        self.move_btn = icon_btn("move", "Move object · drag corner to resize · outside to rotate", checkable=True, vector=True, target_lay=self._tools)
        add_tool_sep()

        # 2. Рисование: Brush ▾ · Shapes ▾ · Text
        self.brush_btn = _SplitToolButton("Brush", "Drawing tools: Brush, Marker, Soft Brush, Blur, Pixelate (D)", self)
        self.brush_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.brush_btn.setIcon(_make_tool_icon("brush"))
        self.brush_btn.setIconSize(QSize(14, 14))
        self.draw_actions: dict[str, _MenuAction] = {}
        for key in DRAW_TOOLS:
            act = _MenuAction(_make_tool_icon(key), DRAW_TOOL_LABELS[key], self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.draw_actions[key] = act
        self.brush_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_draw_tool))
        self.brush_btn.menu_requested.connect(self._draw_menu)
        self._tools.addWidget(self.brush_btn)

        self.shape_btn = _SplitToolButton("Shapes", "Shapes: Arrow, Line, Rectangle, Ellipse", self)
        self.shape_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.shape_btn.setIcon(_make_tool_icon("shape_arrow"))
        self.shape_btn.setIconSize(QSize(14, 14))
        self.shape_actions: dict[str, _MenuAction] = {}
        for key in SHAPE_TOOLS:
            act = _MenuAction(_make_tool_icon(key), SHAPE_TOOL_LABELS[key], self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.shape_actions[key] = act
        self.shape_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_shape_tool))
        self.shape_btn.menu_requested.connect(self._shape_menu)
        self._tools.addWidget(self.shape_btn)

        self.text_btn = icon_btn("text", "Text tool", checkable=True, vector=True, target_lay=self._tools)
        self.text_btn.clicked.connect(lambda: self.tool_selected.emit("text"))
        add_tool_sep()

        # 3. Ретушь: Eraser ▾ (3-в-1: Eraser / Magic Eraser / Heal) + Restore erased рядом
        self.region_buttons: dict[str, object] = {}
        self.eraser_btn = _SplitToolButton("Eraser", "Eraser (B), Magic Eraser, Heal", self)
        self.eraser_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.eraser_btn.setIcon(_make_tool_icon("eraser"))
        self.eraser_btn.setIconSize(QSize(14, 14))
        self.eraser_actions: dict[str, _MenuAction] = {}
        for key in ERASER_TOOLS:
            act = _MenuAction(_make_tool_icon(key), ERASER_TOOL_LABELS[key], self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.eraser_actions[key] = act
        self.region_buttons["magic_erase"] = self.eraser_actions["magic_erase"]
        self.region_buttons["heal"] = self.eraser_actions["heal"]
        self.heal_btn = self.eraser_actions["heal"]
        self.eraser_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_eraser_tool))
        self.eraser_btn.menu_requested.connect(self._eraser_menu)
        self._tools.addWidget(self.eraser_btn)

        self.restore_btn = icon_btn("restore", "Restore erased pixels (U)", checkable=True, vector=True, target_lay=self._tools)
        self.restore_btn.clicked.connect(lambda: self.tool_selected.emit("restore"))
        add_tool_sep()

        # 4. Выделение и кроп: Select ▾ + Crop
        self.select_btn = _SplitToolButton("Select", "Selection tools: Rectangle, Ellipse, Lasso, Polygon, Magnetic, Magic Wand", self)
        self.select_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.select_btn.setIcon(_make_tool_icon("lasso"))
        self.select_btn.setIconSize(QSize(14, 14))
        self.selection_names = {
            "rectangle": "Rectangle",
            "ellipse": "Ellipse",
            "lasso": "Lasso",
            "polygon": "Polygon",
            "magnetic_lasso": "Magnetic",
            "magic_wand": "Magic Wand",
        }
        sel_icons = {
            "rectangle": "shape_rect",
            "ellipse": "shape_ellipse",
            "lasso": "lasso",
            "polygon": "lasso",
            "magnetic_lasso": "magnetic_lasso",
            "magic_wand": "magic_erase",
        }
        for key in SELECT_TOOLS:
            title = "Magnetic Lasso (anchors)" if key == "magnetic_lasso" else self.selection_names[key]
            act = _MenuAction(_make_tool_icon(sel_icons[key]), title, self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.region_buttons[key] = act
        self.select_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_select_tool))
        self.select_btn.menu_requested.connect(self._selection_menu)
        self._tools.addWidget(self.select_btn)

        self.crop_btn = icon_btn("crop", "Crop active layer or canvas (C)", checkable=True, vector=True, target_lay=self._tools)

        # 5. Слои (капсула Base | Object в блоке actions — рядом с Add/Del, при узком окне переносится с ними)
        self.base_layer_btn = label_btn("Base", "Edit the background")
        self.top_layer_btn = label_btn("Object", "Edit the inserted object")
        self.base_layer_btn.setProperty("layerTab", True)
        self.top_layer_btn.setProperty("layerTab", True)
        self.base_layer_btn.clicked.connect(lambda: self.layer_selected.emit("base"))
        self.top_layer_btn.clicked.connect(lambda: self.layer_selected.emit("overlay"))
        self._layer_pill, _ = _make_pill(self, self.base_layer_btn, self.top_layer_btn, spacing=2)
        self._actions.addWidget(self._layer_pill)

        self.pan_btn.clicked.connect(lambda: self.tool_selected.emit("view"))
        self.move_btn.clicked.connect(lambda: self.tool_selected.emit("move"))
        self.crop_btn.clicked.connect(lambda: self.tool_selected.emit("crop"))

        # 6. Действия/история справа в нижнем ряду
        self.add_btn = icon_btn("add", "Overlay another image on top", target_lay=self._actions)
        self.del_layer_btn = icon_btn("trash", "Remove Layer 2", vector=True, target_lay=self._actions)
        self._hist_sep = divider()
        self._actions.addWidget(self._hist_sep)
        self.undo_btn = icon_btn("undo", "Undo (Ctrl+Z)", vector=True, target_lay=self._actions)
        self.redo_btn = icon_btn("redo", "Redo (Ctrl+Y)", vector=True, target_lay=self._actions)
        self._save_sep = divider()
        self._actions.addSpacing(2)
        self._actions.addWidget(self._save_sep)
        self._actions.addSpacing(2)
        self.save_btn = icon_btn("save", "Save composite copy (Ctrl+S)", vector=True, target_lay=self._actions)
        self.close_btn = icon_btn("close", "Hide edit bar", vector=True, target_lay=self._actions)

        self.add_btn.clicked.connect(self.add_layer_clicked)
        self.del_layer_btn.clicked.connect(self.remove_layer_clicked)
        self.undo_btn.clicked.connect(self.undo_clicked)
        self.redo_btn.clicked.connect(self.redo_clicked)
        self.save_btn.clicked.connect(self.save_clicked)
        self.close_btn.clicked.connect(self.close_clicked)

        def inner_sep() -> QFrame:
            line = QFrame(objectName="PhotoInnerSep")
            line.setFixedSize(1, 14)
            return line

        # ================= ВЕРХНИЙ ЯРУС: КОНТЕКСТНЫЕ КАПСУЛЫ =================
        # Капсула цвета: [swatch | eyedropper · opacity%]
        self.swatch_btn = _ColorSwatchButton(self)
        self.swatch_btn.clicked.connect(self._toggle_palette)
        self._color_sep = inner_sep()
        self.eyedropper_btn = icon_btn("eyedropper", "Eyedropper: pick color (I / hold Alt)", checkable=True, vector=True, pill_option=True)
        self.eyedropper_btn.clicked.connect(lambda: self.tool_selected.emit("eyedropper"))
        self._opacity_badge = label_btn("100%", "Opacity (click to adjust)", checkable=False)
        self._opacity_badge.setStyleSheet("font-size: 11px; padding: 2px 4px; color: #c7c7cc;")
        self._opacity_badge.clicked.connect(self._toggle_palette)
        self._opacity_badge.hide()
        self._color_pill, _ = _make_pill(self, self.swatch_btn, self._color_sep, self.eyedropper_btn, self._opacity_badge, spacing=3)
        self._context_opts.addWidget(self._color_pill)

        # Капсула стиля фигуры: [□ | ■ | ▣] (в 1 клик)
        self.shape_mode_buttons: dict[str, QToolButton] = {}
        mode_icons = {"outline": "shape_mode_outline", "fill": "shape_mode_fill", "both": "shape_mode_both"}
        for mode in SHAPE_MODES:
            mb = icon_btn(mode_icons[mode], SHAPE_MODE_LABELS[mode], checkable=True, vector=True, pill_option=True)
            mb.clicked.connect(lambda _=False, m=mode: self._set_shape_mode(m))
            self.shape_mode_buttons[mode] = mb
        self._shape_mode_pill, _ = _make_pill(self, *[self.shape_mode_buttons[m] for m in SHAPE_MODES], spacing=2)
        self._context_opts.addWidget(self._shape_mode_pill)

        # Капсула области (Local | All) в 1 клик
        self.local_scope_btn = label_btn("Local", "Match pixels connected to the clicked area", checkable=True, pill_option=True)
        self.all_scope_btn = label_btn("All", "Match colors across the entire layer", checkable=True, pill_option=True)
        self.local_scope_btn.setChecked(True)
        self.local_scope_btn.clicked.connect(lambda: self._set_scope(True))
        self.all_scope_btn.clicked.connect(lambda: self._set_scope(False))
        self.connected_btn = self.local_scope_btn
        self._scope_pill, _ = _make_pill(self, self.local_scope_btn, self.all_scope_btn, spacing=2)
        self._context_opts.addWidget(self._scope_pill)

        # Капсулы текста: [Font | Size], [B | I | U], [≡L | ≡C | ≡R], [Bg ▾ | Outline], [•••]
        self.font_btn = label_btn("Segoe UI", "Font family", checkable=False)
        self.font_btn.setMaximumWidth(96)
        self.font_btn.clicked.connect(self._font_menu)
        self.font_size = QSpinBox()
        self.font_size.setRange(6, 999)
        self.font_size.setSuffix(" px")
        self.font_size.setAlignment(Qt.AlignCenter)
        self.font_size.setFixedWidth(56)
        self.font_size.setToolTip("Font size · type a value or scroll")
        self.font_size.setKeyboardTracking(False)
        self.font_size.setStyleSheet("QSpinBox { background: rgba(255,255,255,0.08); color: white; border: 0; border-radius: 6px; padding: 3px 4px; }")
        self.font_size.valueChanged.connect(self._on_font_size)
        self._font_pill, _ = _make_pill(self, self.font_btn, self.font_size, spacing=4)
        self._context_opts.addWidget(self._font_pill)

        self.bold_btn = label_btn("B", "Bold", pill_option=True)
        bf = self.bold_btn.font()
        bf.setBold(True)
        self.bold_btn.setFont(bf)
        self.bold_btn.toggled.connect(self._on_text_toggle)
        self._bi_sep = inner_sep()
        self.italic_btn = label_btn("I", "Italic", pill_option=True)
        itf = self.italic_btn.font()
        itf.setItalic(True)
        self.italic_btn.setFont(itf)
        self.italic_btn.toggled.connect(self._on_text_toggle)
        self._iu_sep = inner_sep()
        self.underline_btn = label_btn("U", "Underline", pill_option=True)
        ulf = self.underline_btn.font()
        ulf.setUnderline(True)
        self.underline_btn.setFont(ulf)
        self.underline_btn.toggled.connect(self._on_text_toggle)
        self._style_pill, _ = _make_pill(self, self.bold_btn, self._bi_sep, self.italic_btn, self._iu_sep, self.underline_btn, spacing=2)
        self._context_opts.addWidget(self._style_pill)

        self.align_buttons: dict[str, QToolButton] = {}
        for mode, tip in (("left", "Align left"), ("center", "Align center"), ("right", "Align right")):
            ab = icon_btn(f"align_{mode}", tip, checkable=True, vector=True, pill_option=True)
            ab.clicked.connect(lambda _=False, m=mode: self._set_text_align(m))
            self.align_buttons[mode] = ab
        self.text_align_btn = self.align_buttons["left"]
        self._align_pill, _ = _make_pill(self, *[self.align_buttons[m] for m in ("left", "center", "right")], spacing=1)
        self._context_opts.addWidget(self._align_pill)

        self.text_bg_btn = icon_btn("text_background", "Text background", checkable=True, vector=True, pill_option=True)
        self.text_bg_btn.clicked.connect(self._text_bg_menu)
        self.text_outline_btn = icon_btn("text_outline", "Contrast outline", checkable=True, vector=True, pill_option=True)
        self.text_outline_btn.toggled.connect(self._on_text_toggle)
        self.text_shadow_btn = icon_btn("text_shadow", "Drop shadow", checkable=True, vector=True, pill_option=True)
        self.text_shadow_btn.toggled.connect(self._on_text_toggle)
        self._decor_pill, _ = _make_pill(self, self.text_bg_btn, self.text_outline_btn, self.text_shadow_btn, spacing=2)
        self._context_opts.addWidget(self._decor_pill)

        self.more_text_btn = label_btn("•••", "Presets, shadow, outline width, opacity & spacing", checkable=False)
        self.more_text_btn.clicked.connect(self._toggle_text_options)
        self._context_opts.addWidget(self.more_text_btn)

        # Капсула размера / порога: [slider · clickable value]
        self.size_slider = QSlider(Qt.Horizontal)
        self.size_slider.setRange(0, 100)
        self.size_slider.setValue(38)
        self.size_slider.setFixedWidth(92)
        self.size_slider.setFocusPolicy(Qt.NoFocus)
        self.size_slider.setToolTip("Brush / eraser width in px ([ / ])")
        self.size_lbl = _ClickableValueLabel("24 px", self)
        self.size_lbl.setFixedWidth(44)
        self.size_slider.valueChanged.connect(self._on_size_slider)
        self.size_lbl.value_entered.connect(self._on_size_entered)
        self.size_lbl.wheel_step.connect(self._on_size_wheel)
        self._size_pill, _ = _make_pill(self, self.size_slider, self.size_lbl, spacing=6)
        self._size_pill.layout().setContentsMargins(8, 2, 7, 2)
        self._context_opts.addWidget(self._size_pill)

        # Капсулы действий выделения и превью (в верхнем ряду, как согласовано)
        self._apply_preview = icon_btn("confirm", "Apply color erase (Enter)", vector=True)
        self.copy_btn = label_btn("Copy", "Copy selection (Ctrl+C)", checkable=False)
        self.cut_btn = label_btn("Cut", "Cut selection (Ctrl+X)", checkable=False)
        self._delete_selection = icon_btn("delete_selection", "Erase selected pixels (Delete)", vector=True)
        self._erase_outside = icon_btn("erase_outside", "Erase everything outside selection (Shift+Delete)", vector=True)
        self._deselect = icon_btn("deselect", "Cancel preview or clear selection (Esc)", vector=True)

        self._apply_preview.clicked.connect(self.apply_preview_clicked)
        self.copy_btn.clicked.connect(self.copy_clicked)
        self.cut_btn.clicked.connect(self.cut_clicked)
        self._delete_selection.clicked.connect(self.delete_selection_clicked)
        self._erase_outside.clicked.connect(self.erase_outside_clicked)
        self._deselect.clicked.connect(self.deselect_clicked)

        self._sel_clip_pill, _ = _make_pill(self, self.copy_btn, self.cut_btn, spacing=2)
        self._sel_ops_pill, _ = _make_pill(self, self._apply_preview, self._delete_selection, self._erase_outside, self._deselect, spacing=2)
        self._context_sel.addWidget(self._sel_clip_pill)
        self._context_sel.addWidget(self._sel_ops_pill)

        # Поповеры
        self.palette_popup = BrushPalettePopup(self)
        self.palette_popup.color_picked.connect(self._on_palette_color)
        self.palette_popup.opacity_changed.connect(self.brush_opacity_changed)
        self.palette_popup.eyedropper_requested.connect(lambda: self.tool_selected.emit("eyedropper"))
        self.palette_popup.swap_requested.connect(self.swap_colors_clicked)
        self.palette_popup.closed.connect(lambda: self._mark_closed(self.swatch_btn))

        self.text_options_popup = TextOptionsPopup(self)
        self.text_options_popup.preset_selected.connect(self.text_style_changed)
        self.text_options_popup.option_changed.connect(self._set_text_option)
        self.text_options_popup.closed.connect(lambda: self._mark_closed(self.more_text_btn))

    def measure_for_width(self, available_width: int) -> QSize:
        compact = available_width < 580
        tight = available_width < 460
        self._compact = compact
        changed = False

        def _set_spacing(lay, val: int) -> None:
            nonlocal changed
            if lay.spacing() != val:
                lay.setSpacing(val)
                changed = True

        def _set_vis(w: QWidget, want: bool) -> None:
            nonlocal changed
            if w.isHidden() == want:
                w.setVisible(want)
                changed = True

        def _set_text(btn: QToolButton, txt: str) -> None:
            nonlocal changed
            if btn.text() != txt:
                btn.setText(txt)
                changed = True

        spacing = 1 if compact else 3
        _set_spacing(self._tools, spacing)
        _set_spacing(self._actions, spacing)
        _set_spacing(self._context_opts, 3 if compact else 6)
        _set_spacing(self._context_sel, 3 if compact else 5)
        _set_spacing(self._context_box, 4 if compact else 6)

        style = Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon
        for btn in (self.brush_btn, self.shape_btn, self.eraser_btn, self.select_btn):
            if btn.toolButtonStyle() != style:
                btn.setToolButtonStyle(style)
                changed = True
        for sep in self._tool_seps:
            _set_vis(sep, not tight)

        _set_text(self.base_layer_btn, "L1" if compact else "Base")
        _set_text(self.top_layer_btn, "L2" if compact else "Object")

        slider_w = 52 if tight else (70 if compact else 92)
        if self.size_slider.minimumWidth() != slider_w or self.size_slider.maximumWidth() != slider_w:
            self.size_slider.setFixedWidth(slider_w)
            changed = True

        is_text = self._cur_tool == "text"
        if is_text:
            font_max = 60 if tight else (76 if compact else 96)
            if self.font_btn.maximumWidth() != font_max:
                self.font_btn.setMaximumWidth(font_max)
                changed = True
            fs_w = 50 if tight else 56
            if self.font_size.minimumWidth() != fs_w or self.font_size.maximumWidth() != fs_w:
                self.font_size.setFixedWidth(fs_w)
                changed = True
            show_it = available_width >= 490
            show_ul = available_width >= 520
            _set_vis(self.italic_btn, show_it)
            _set_vis(self._bi_sep, show_it)
            _set_vis(self.underline_btn, show_ul)
            _set_vis(self._iu_sep, show_ul)
            _set_vis(self.text_shadow_btn, available_width >= 510)
            _set_vis(self._align_pill, available_width >= 460)
        color_tool = self._cur_tool in ("brush", "highlighter", "soft_brush", "eyedropper", "text", *SHAPE_TOOLS)
        show_eye = self._cur_tool in ("text", "eyedropper") or (color_tool and not tight)
        _set_vis(self.eyedropper_btn, show_eye)
        _set_vis(self._color_sep, show_eye)

        margins = self._root.contentsMargins()
        frame = self.contentsMargins()
        inner_width = max(120, available_width - margins.left() - margins.right() - frame.left() - frame.right())

        main_w = self._tools.sizeHint().width() + self._actions.sizeHint().width() + self._action_divider.width() + 2 * self._main_box.spacing()
        wrap_main = inner_width < main_w
        main_dir = QBoxLayout.TopToBottom if wrap_main else QBoxLayout.LeftToRight
        if self._main_box.direction() != main_dir:
            self._main_box.setDirection(main_dir)
            changed = True
        _set_vis(self._action_divider, not wrap_main)

        if not self._context_wrap.isHidden():
            ctx_w = self._context_opts.sizeHint().width() + self._context_sel.sizeHint().width() + self._context_box.spacing()
            wrap_ctx = (self._has_selection or self._has_preview) and inner_width < ctx_w
            ctx_dir = QBoxLayout.TopToBottom if wrap_ctx else QBoxLayout.LeftToRight
            if self._context_box.direction() != ctx_dir:
                self._context_box.setDirection(ctx_dir)
                changed = True

        if changed:
            self._root.activate()
        return self.sizeHint()

    def event(self, e) -> bool:
        handled = super().event(e)
        if e.type() == QEvent.LayoutRequest and self.isVisible():
            self.layout_changed.emit()
        return handled

    def _mark_closed(self, anchor: QWidget) -> None:
        self._closed_menu_anchor = anchor
        self._closed_menu_at = time.monotonic()

    def _just_closed(self, anchor: QWidget) -> bool:
        if anchor is self._closed_menu_anchor and (time.monotonic() - self._closed_menu_at) < 0.25:
            self._closed_menu_anchor = None
            return True
        return False

    def _exec_bar_menu(self, anchor: QToolButton, actions) -> None:
        if self._just_closed(anchor):
            return
        menu = self.window()._photo_menu(parent=self)
        for act in actions:
            menu.addAction(act)
        pos = anchor.mapToGlobal(anchor.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()
        if anchor.rect().contains(anchor.mapFromGlobal(QCursor.pos())):
            self._mark_closed(anchor)

    def _draw_menu(self) -> None:
        self._exec_bar_menu(self.brush_btn, [self.draw_actions[k] for k in DRAW_TOOLS])
        self.brush_btn.setChecked(self._cur_tool in DRAW_TOOLS)

    def _shape_menu(self) -> None:
        self._exec_bar_menu(self.shape_btn, [self.shape_actions[k] for k in SHAPE_TOOLS])
        self.shape_btn.setChecked(self._cur_tool in SHAPE_TOOLS)

    def _eraser_menu(self) -> None:
        self._exec_bar_menu(self.eraser_btn, [self.eraser_actions[k] for k in ERASER_TOOLS])
        self.eraser_btn.setChecked(self._cur_tool in ERASER_TOOLS)

    def _selection_menu(self) -> None:
        self._exec_bar_menu(self.select_btn, [self.region_buttons[k] for k in SELECT_TOOLS])
        self.select_btn.setChecked(self._cur_tool in SELECT_TOOLS)

    def _set_shape_mode(self, mode: str) -> None:
        if mode not in SHAPE_MODES:
            return
        self._cur_shape_mode = mode
        for m, btn in self.shape_mode_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(m == mode)
            btn.blockSignals(False)
        self.shape_mode_changed.emit(mode)

    def _set_scope(self, local: bool) -> None:
        self.local_scope_btn.blockSignals(True)
        self.all_scope_btn.blockSignals(True)
        self.local_scope_btn.setChecked(local)
        self.all_scope_btn.setChecked(not local)
        self.local_scope_btn.blockSignals(False)
        self.all_scope_btn.blockSignals(False)
        self.contiguous_changed.emit(local)

    def _emit_text_style(self) -> None:
        self.text_style_changed.emit(self._text_style.copy())

    def _font_menu(self) -> None:
        if self._just_closed(self.font_btn):
            return
        menu = self.window()._photo_menu(parent=self)
        for family in CURATED_FONTS:
            act = QAction(family, menu)
            act.setCheckable(True)
            act.setChecked(self._text_style.font_family == family)
            preview = act.font()
            preview.setFamily(family)
            act.setFont(preview)
            act.triggered.connect(lambda _=False, f=family: self._set_font_family(f))
            menu.addAction(act)
        menu.addSeparator()
        more = QAction("More fonts…", menu)
        more.triggered.connect(self._choose_custom_font)
        menu.addAction(more)
        pos = self.font_btn.mapToGlobal(self.font_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()
        if self.font_btn.rect().contains(self.font_btn.mapFromGlobal(QCursor.pos())):
            self._mark_closed(self.font_btn)

    def _set_font_family(self, family: str) -> None:
        self._text_style.font_family = family
        self._emit_text_style()

    def _choose_custom_font(self) -> None:
        ok, font = QFontDialog.getFont(self._text_style.make_font(), self, "Choose font")
        if ok:
            self._set_font_family(font.family())

    def _on_font_size(self, val: int) -> None:
        self._text_style.font_size = int(val)
        self._emit_text_style()

    def _on_text_toggle(self) -> None:
        self._text_style.bold = self.bold_btn.isChecked()
        self._text_style.italic = self.italic_btn.isChecked()
        self._text_style.underline = self.underline_btn.isChecked()
        self._text_style.outline = self.text_outline_btn.isChecked()
        self._text_style.shadow = self.text_shadow_btn.isChecked()
        self._emit_text_style()

    def _set_text_align(self, mode: str) -> None:
        self._text_style.align = mode
        for m, btn in self.align_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(m == mode)
            btn.blockSignals(False)
        self._emit_text_style()

    def _toggle_text_options(self) -> None:
        if self.text_options_popup.isVisible():
            self.text_options_popup.hide()
            return
        if self._just_closed(self.more_text_btn):
            return
        self.text_options_popup.sync(
            self._text_style,
            show_shadow=not self.text_shadow_btn.isVisible(),
            show_italic=not self.italic_btn.isVisible(),
            show_underline=not self.underline_btn.isVisible(),
            show_align=not self._align_pill.isVisible(),
        )
        self.text_options_popup.adjustSize()
        pos = self.more_text_btn.mapToGlobal(self.more_text_btn.rect().topRight())
        self.text_options_popup.move(pos.x() - self.text_options_popup.width(), pos.y() - self.text_options_popup.height() - 8)
        self.text_options_popup.show()

    def _set_text_option(self, field: str, value) -> None:
        if field == "outline_percent":
            iv = int(value)
            self._text_style.outline = iv > 0
            if iv > 0:
                self._text_style.outline_percent = iv
        else:
            setattr(self._text_style, field, value)
            if field == "background_opacity" and self._text_style.bg_mode == "none" and int(value) > 0:
                self._text_style.bg_mode = "dark"
        self._emit_text_style()

    def _text_bg_menu(self) -> None:
        if self._just_closed(self.text_bg_btn):
            return
        menu = self.window()._photo_menu(parent=self)
        for mode in TEXT_BG_MODES:
            act = QAction(TEXT_BG_LABELS[mode], menu)
            act.setCheckable(True)
            act.setChecked(self._text_style.bg_mode == mode)
            act.triggered.connect(lambda _=False, m=mode: self._set_text_bg(m))
            menu.addAction(act)
        pos = self.text_bg_btn.mapToGlobal(self.text_bg_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()
        if self.text_bg_btn.rect().contains(self.text_bg_btn.mapFromGlobal(QCursor.pos())):
            self._mark_closed(self.text_bg_btn)

    def _set_text_bg(self, mode: str) -> None:
        self._text_style.bg_mode = mode
        self._emit_text_style()

    def _toggle_palette(self) -> None:
        if self.palette_popup.isVisible():
            self.palette_popup.hide()
            return
        if self._just_closed(self.swatch_btn):
            return
        self.palette_popup.adjustSize()
        pos = self.swatch_btn.mapToGlobal(self.swatch_btn.rect().topLeft())
        self.palette_popup.move(pos.x() - self.palette_popup.width() // 2 + 12, pos.y() - self.palette_popup.height() - 8)
        self.palette_popup.show()

    def _on_palette_color(self, color: QColor) -> None:
        self.brush_color_changed.emit(color)
        if self._cur_tool == "eyedropper":
            self.tool_selected.emit(self._last_draw_tool)

    def _on_size_slider(self, raw: int) -> None:
        if self._size_mode == "tolerance":
            self.size_lbl.setText(f"Tol. {raw}")
            self.size_lbl.set_bounds(0, 100, raw, suffix="")
            self.tolerance_changed.emit(raw)
            return
        if self._size_mode == "shape":
            self.size_lbl.setText(f"{raw} px")
            self.size_lbl.set_bounds(1, 60, raw, suffix=" px")
            self.shape_width_changed.emit(raw)
            return
        px = brush_slider_to_px(raw)
        self.size_lbl.setText(f"{px} px")
        self.size_lbl.set_bounds(1, 180, px, suffix=" px")
        self.brush_changed.emit(px)

    def _on_size_entered(self, val: int) -> None:
        if self._size_mode == "tolerance":
            self.size_slider.setValue(max(0, min(100, val)))
        elif self._size_mode == "shape":
            self.size_slider.setValue(max(1, min(60, val)))
        else:
            px = max(1, min(180, val))
            self.size_slider.blockSignals(True)
            self.size_slider.setValue(px_to_brush_slider(px))
            self.size_slider.blockSignals(False)
            self.size_lbl.setText(f"{px} px")
            self.size_lbl.set_bounds(1, 180, px, suffix=" px")
            self.brush_changed.emit(px)

    def _on_size_wheel(self, direction: int) -> None:
        if self._size_mode == "tolerance":
            self.size_slider.setValue(max(0, min(100, self.size_slider.value() + direction * 2)))
        elif self._size_mode == "shape":
            self.size_slider.setValue(max(1, min(60, self.size_slider.value() + direction)))
        else:
            cur = self.size_lbl._value
            step = 1 if cur < 20 else (2 if cur < 60 else 5)
            self._on_size_entered(cur + direction * step)

    def sync(
        self,
        editor,
        *,
        has_image: bool,
        tolerance: int = 35,
        has_preview: bool = False,
        has_selection: bool = False,
        has_pending_commit: bool = False,
    ) -> None:
        has_overlay = editor.overlay is not None
        self._cur_tool = editor.tool
        self._last_draw_tool = editor.last_draw_tool
        self._last_shape_tool = editor.last_shape_tool
        self._last_eraser_tool = editor.last_eraser_tool
        self._last_select_tool = editor.last_select_tool
        self._cur_shape_mode = editor.shape_mode
        self._text_style = editor.text_style.copy()
        self._has_selection = has_selection
        self._has_preview = has_preview
        self._has_overlay = has_overlay

        # --- Нижний ярус: состояние кнопок ---
        for tool_name, button in (
            ("view", self.pan_btn),
            ("move", self.move_btn),
            ("eyedropper", self.eyedropper_btn),
            ("text", self.text_btn),
            ("crop", self.crop_btn),
            ("restore", self.restore_btn),
        ):
            button.setChecked(editor.tool == tool_name)

        self.brush_btn.setChecked(editor.tool in DRAW_TOOLS)
        self.shape_btn.setChecked(editor.tool in SHAPE_TOOLS)
        self.eraser_btn.setChecked(editor.tool in ERASER_TOOLS)
        self.select_btn.setChecked(editor.tool in SELECT_TOOLS)

        for key, act in self.draw_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)
        for key, act in self.shape_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)
        for key, act in self.eraser_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)
        for key in SELECT_TOOLS:
            act = self.region_buttons[key]
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)

        draw_key = editor.tool if editor.tool in DRAW_TOOLS else editor.last_draw_tool
        self.brush_btn.setText(DRAW_TOOL_LABELS.get(draw_key, "Brush"))
        if self.brush_btn.property("drawIcon") != draw_key:
            self.brush_btn.setIcon(_make_tool_icon(draw_key))
            self.brush_btn.setProperty("drawIcon", draw_key)

        shape_key = editor.tool if editor.tool in SHAPE_TOOLS else editor.last_shape_tool
        self.shape_btn.setText(SHAPE_TOOL_LABELS.get(shape_key, "Shapes") if editor.tool in SHAPE_TOOLS else "Shapes")
        if self.shape_btn.property("shapeIcon") != shape_key:
            self.shape_btn.setIcon(_make_tool_icon(shape_key))
            self.shape_btn.setProperty("shapeIcon", shape_key)

        eraser_key = editor.tool if editor.tool in ERASER_TOOLS else editor.last_eraser_tool
        self.eraser_btn.setText(ERASER_TOOL_LABELS.get(eraser_key, "Eraser") if editor.tool in ERASER_TOOLS else "Eraser")
        if self.eraser_btn.property("eraserIcon") != eraser_key:
            self.eraser_btn.setIcon(_make_tool_icon(eraser_key))
            self.eraser_btn.setProperty("eraserIcon", eraser_key)

        sel_key = editor.tool if editor.tool in SELECT_TOOLS else editor.last_select_tool
        self.select_btn.setText(self.selection_names.get(editor.tool, "Select"))
        sel_icon = {"magic_wand": "magic_erase", "magnetic_lasso": "magnetic_lasso", "rectangle": "shape_rect", "ellipse": "shape_ellipse"}.get(sel_key, "lasso")
        if self.select_btn.property("selectionIcon") != sel_icon:
            self.select_btn.setIcon(_make_tool_icon(sel_icon))
            self.select_btn.setProperty("selectionIcon", sel_icon)

        for b in (self.brush_btn, self.shape_btn, self.text_btn, self.eraser_btn, self.restore_btn, self.select_btn, self.crop_btn, self.eyedropper_btn, self.swatch_btn):
            b.setEnabled(has_image)
        self.move_btn.setEnabled(has_image and has_overlay)
        self.move_btn.setVisible(has_overlay)
        self._layer_pill.setVisible(has_overlay)
        self.base_layer_btn.setText("L1" if self._compact else "Base")
        self.top_layer_btn.setText("L2" if self._compact else "Object")
        self.base_layer_btn.setEnabled(has_image)
        self.top_layer_btn.setEnabled(has_image and has_overlay)
        self.base_layer_btn.setChecked(editor.active_layer == "base" or not has_overlay)
        self.top_layer_btn.setChecked(has_overlay and editor.active_layer == "overlay")
        self.add_btn.setVisible(not has_selection and editor.tool != "text")
        self.del_layer_btn.setVisible(has_overlay and not has_selection)
        self._hist_sep.setVisible(has_overlay or (not has_selection and editor.tool != "text"))

        # --- Верхний контекстный ярус ---
        color_tool = editor.tool in ("brush", "highlighter", "soft_brush", "eyedropper", "text", *SHAPE_TOOLS)
        self._color_pill.setVisible(color_tool)
        self.swatch_btn.set_brush(editor.brush_color, editor.brush_opacity, editor.prev_brush_color)
        pct = round(editor.brush_opacity * 100)
        self._opacity_badge.setText(f"{pct}%")
        self._opacity_badge.setVisible(color_tool and pct < 100 and not self._compact)
        self.palette_popup.sync(editor.brush_color, editor.brush_opacity, editor.recent_colors)

        is_box_shape = editor.tool in ("shape_rect", "shape_ellipse")
        self._shape_mode_pill.setVisible(is_box_shape)
        if is_box_shape:
            for m, btn in self.shape_mode_buttons.items():
                btn.blockSignals(True)
                btn.setChecked(m == editor.shape_mode)
                btn.blockSignals(False)

        is_color_scope = editor.tool in ("magic_erase", "magic_wand")
        self._scope_pill.setVisible(is_color_scope)

        is_text = editor.tool == "text"
        for w in (self._font_pill, self._style_pill, self._align_pill, self._decor_pill, self.more_text_btn):
            w.setVisible(is_text)
        if is_text:
            fm = self.font_btn.fontMetrics()
            self.font_btn.setText(fm.elidedText(editor.text_style.font_family, Qt.ElideRight, 62) + " ˅")
            self.font_btn.setToolTip(f"Font: {editor.text_style.font_family}")
            self.font_size.blockSignals(True)
            self.font_size.setValue(editor.text_style.font_size)
            self.font_size.blockSignals(False)
            for btn, val in (
                (self.bold_btn, editor.text_style.bold),
                (self.italic_btn, editor.text_style.italic),
                (self.underline_btn, editor.text_style.underline),
                (self.text_outline_btn, editor.text_style.outline),
                (self.text_shadow_btn, editor.text_style.shadow),
            ):
                btn.blockSignals(True)
                btn.setChecked(val)
                btn.blockSignals(False)
            for m, btn in self.align_buttons.items():
                btn.blockSignals(True)
                btn.setChecked(m == editor.text_style.align)
                btn.blockSignals(False)
            self.text_bg_btn.setChecked(editor.text_style.bg_mode != "none")
            self.text_bg_btn.setToolTip("Background · " + TEXT_BG_LABELS[editor.text_style.bg_mode])
            if self.text_options_popup.isVisible():
                self.text_options_popup.sync(
                    editor.text_style,
                    show_shadow=not self.text_shadow_btn.isVisible(),
                    show_italic=not self.italic_btn.isVisible(),
                    show_underline=not self.underline_btn.isVisible(),
                    show_align=not self._align_pill.isVisible(),
                )

        # Слайдер размера / порога
        self._color_mode = is_color_scope
        if self._color_mode:
            self._size_mode = "tolerance"
        elif editor.tool in SHAPE_TOOLS:
            self._size_mode = "shape"
        else:
            self._size_mode = "brush"
        sizing = self._color_mode or editor.tool in (*DRAW_TOOLS, *SHAPE_TOOLS, "eraser", "restore", "heal")
        self._size_pill.setVisible(sizing)
        if sizing:
            if self._color_mode:
                self.size_lbl.setFixedWidth(self.size_lbl.fontMetrics().horizontalAdvance("Tol. 100") + 4)
            else:
                self.size_lbl.setFixedWidth(44)
            self.size_slider.blockSignals(True)
            if self._size_mode == "tolerance":
                self.size_slider.setRange(0, 100)
                self.size_slider.setValue(tolerance)
                self.size_slider.setToolTip("Tolerance: 0 exact, 100 all colors")
                self.size_lbl.setText(f"Tol. {tolerance}")
                self.size_lbl.set_bounds(0, 100, tolerance, suffix="")
            elif self._size_mode == "shape":
                self.size_slider.setRange(1, 60)
                self.size_slider.setValue(editor.shape_width)
                self.size_slider.setToolTip("Stroke width in px ([ / ] or Shift+Wheel)")
                self.size_lbl.setText(f"{editor.shape_width} px")
                self.size_lbl.set_bounds(1, 60, editor.shape_width, suffix=" px")
            else:
                self.size_slider.setRange(0, 100)
                self.size_slider.setValue(px_to_brush_slider(editor.brush_size))
                self.size_slider.setToolTip("Brush / eraser width in px ([ / ] or Shift+Wheel)")
                self.size_lbl.setText(f"{editor.brush_size} px")
                self.size_lbl.set_bounds(1, 180, editor.brush_size, suffix=" px")
            self.size_slider.blockSignals(False)

        # Капсулы выделения и превью
        self._apply_preview.setVisible(has_preview)
        self._apply_preview.setToolTip("Commit (Enter)" if has_pending_commit else "Apply color erase (Enter)")
        self._delete_selection.setVisible(has_selection)
        self._erase_outside.setVisible(has_selection)
        self._deselect.setVisible(has_preview or has_selection)
        self._sel_clip_pill.setVisible(has_selection)
        self._sel_ops_pill.setVisible(has_preview or has_selection)

        has_context = color_tool or is_box_shape or is_color_scope or is_text or sizing or has_preview or has_selection
        self._context_wrap.setVisible(has_context)
        self._row_sep.setVisible(has_context)

        self.add_btn.setEnabled(has_image)
        self.del_layer_btn.setEnabled(has_overlay)
        self.undo_btn.setEnabled(editor.can_undo())
        self.redo_btn.setEnabled(editor.can_redo())
        self.save_btn.setEnabled(has_image and (editor.dirty or has_overlay))
