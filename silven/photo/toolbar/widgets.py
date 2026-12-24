"""Примитивные виджеты, константы и функции маппинга панели редактора фото."""
from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QSlider, QSpinBox, QToolButton, QWidget

from ... import theme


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

FILL_TOOLS = ("fill", "magic_recolor")
FILL_TOOL_LABELS = {
    "fill": "Fill",
    "magic_recolor": "Magic Recolor",
}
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

    @property
    def value(self) -> int:
        return self._value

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
        spin.setObjectName("PhotoPopupSpin")
        spin.setRange(self._low, self._high)
        spin.setValue(self._value)
        spin.setSuffix(self._suffix)
        spin.setFixedWidth(74)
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

    def set_color(self, color: QColor) -> None:
        self.set_brush(color, self._opacity, self._prev_color)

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



class _PaletteSwatchButton(QToolButton):
    """Круглая кнопка-образец цвета в палитре без инлайн setStyleSheet()."""

    def __init__(self, color: QColor | None = None, parent=None):
        super().__init__(parent)
        self._swatch_color = QColor(color) if color is not None else QColor("#000000")
        self._active = False
        self.setFixedSize(20, 20)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def set_swatch(self, color: QColor, active: bool) -> None:
        new_col = QColor(color)
        active = bool(active)
        if new_col != self._swatch_color or active != self._active:
            self._swatch_color = new_col
            self._active = active
            self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        highlighted = self._active or self.underMouse()
        pen_w = 2.0 if highlighted else 1.0
        pen_col = QColor("#ffffff") if highlighted else QColor(255, 255, 255, 72)
        inset = pen_w * 0.5 + 0.5
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        p.setBrush(self._swatch_color)
        p.setPen(QPen(pen_col, pen_w))
        p.drawEllipse(rect)
        p.end()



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



def make_divider() -> QFrame:
    line = QFrame(objectName="PhotoSep")
    line.setFixedSize(1, 18)
    return line


def make_inner_sep() -> QFrame:
    line = QFrame(objectName="PhotoInnerSep")
    line.setFixedSize(1, 14)
    return line


def make_icon_btn(
    icon_name: str,
    tip: str,
    *,
    checkable: bool = False,
    vector: bool = False,
    pill_option: bool = False,
    target_lay=None,
) -> QToolButton:
    from .icons import _make_tool_icon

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


def make_label_btn(
    text: str,
    tip: str,
    *,
    checkable: bool = True,
    pill_option: bool = False,
    target_lay=None,
) -> QToolButton:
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
