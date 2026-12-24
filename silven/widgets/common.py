"""Общие мелочи интерфейса: форматирование времени, свойства стилей, переключатель, меню."""
from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QMenu,
    QToolButton,
    QToolTip,
    QWidget,
)

from .. import theme

SPEEDS = [0.1, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0]  # шаги [ / ] и меню; ползунок — плавно 1–200 %

# Общая сетка нижних панелей: одинаковые боковые отступы и ширина боковых колонок,
# чтобы края блоков совпадали по вертикали.
SIDE_MARGIN = 16
SIDE_COLUMN = 84


def restore_minimized(window) -> None:
    if window.isMinimized():
        window.setWindowState(window.windowState() & ~Qt.WindowMinimized)


def menu_qss(
    accent: str | QColor | None = None,
    *,
    panel_alpha: float | None = None,
) -> str:
    """Единый QSS для скруглённых полупрозрачных меню во всех режимах Silven."""
    acc = QColor(accent or theme.ACCENT)
    if not acc.isValid():
        acc = QColor(theme.ACCENT)
    acc_hex = acc.name()
    acc_hi = acc.lighter(145).name()
    alpha = max(0.84, float(theme.PANEL_ALPHA if panel_alpha is None else panel_alpha))
    panel = theme._rgba(theme.PANEL, alpha)
    border = theme._rgba(acc_hex, 0.58)
    return (
        f"QMenu {{ background: {panel}; color: {theme.TEXT}; border: 1px solid {border}; "
        "border-radius: 10px; padding: 5px; }"
        "QMenu::item { padding: 6px 26px 6px 12px; border-radius: 6px; margin: 1px 0; }"
        f"QMenu::item:selected {{ background: {acc_hex}; color: #ffffff; }}"
        f"QMenu::item:disabled {{ color: {theme.TERTIARY}; background: transparent; }}"
        f"QMenu::item:checked {{ color: {acc_hi}; font-weight: 600; }}"
        "QMenu::item:checked:selected { color: #ffffff; }"
        "QMenu::indicator { width: 0; }"
        f"QMenu::separator {{ background: {border}; height: 1px; margin: 5px 8px; }}"
    )


def style_menu(
    menu: QMenu,
    *,
    accent: str | QColor | None = None,
    panel_alpha: float | None = None,
    qss: str | None = None,
) -> QMenu:
    """Применить единый стиль Silven к меню и всем его существующим подменю."""
    sheet = qss if qss is not None else menu_qss(accent=accent, panel_alpha=panel_alpha)
    menu.setStyleSheet(sheet)
    for act in menu.actions():
        sub = act.menu()
        if sub is not None:
            style_menu(sub, qss=sheet)
    return menu


def fmt_time(seconds: float | None, ms: bool = False) -> str:
    if seconds is None or math.isnan(seconds) or seconds < 0:
        seconds = 0.0
    total_ms = int(round(seconds * 1000))
    h, rem = divmod(total_ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, msec = divmod(rem, 1000)
    text = f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    return f"{text}.{msec:03d}" if ms else text


def fmt_percent(speed: float) -> str:
    """Скорость воспроизведения в процентах: 0.35 → «35%»."""
    return f"{round(speed * 100)}%"


def paint_expand_player_icon(
    painter: QPainter,
    rect: QRectF,
    color: QColor | None = None,
    accent: QColor | None = None,
) -> None:
    """Векторная иконка «развернуть мини-плеер в полное окно» (не зависит от системного шрифта)."""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    side = min(rect.width(), rect.height())
    scale = side / 28.0
    painter.translate(rect.center().x() - 14.0 * scale, rect.center().y() - 14.0 * scale)
    painter.scale(scale, scale)
    painter.setBrush(Qt.NoBrush)
    pen = QPen(color if color is not None else QColor(theme.TEXT), 1.4)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.drawRoundedRect(QRectF(5.5, 6.5, 17, 15), 2, 2)
    painter.drawLine(QPointF(9, 10), QPointF(13, 10))
    painter.drawLine(QPointF(9, 10), QPointF(9, 14))
    painter.drawLine(QPointF(9, 10), QPointF(14, 15))
    painter.fillRect(QRectF(15, 15, 5, 4), accent if accent is not None else QColor(theme.ACCENT_HI))
    painter.restore()


class PlaybackButton(QToolButton):
    """Vector artwork in logical pixels, independent of the Windows icon font."""

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        d = min(self.width(), self.height())
        p.translate(self.width() / 2, self.height() / 2)
        scale = d / 40 * (0.94 if self.isDown() else 1)
        p.scale(scale, scale)
        p.setPen(Qt.NoPen)
        if self.isDown() or self.underMouse():
            p.setBrush(QColor(255, 255, 255, 36 if self.isDown() else 20))
            p.drawEllipse(QPointF(), 19, 19)
        p.setBrush(QColor(theme.TEXT if self.isEnabled() else "#74747a"))
        if self.text() == theme.icon("play"):
            glyph = QPainterPath()
            glyph.moveTo(-5.5, -8)
            glyph.quadTo(-5.5, -10, -3.7, -9)
            glyph.lineTo(9, -1.3)
            glyph.quadTo(11, 0, 9, 1.3)
            glyph.lineTo(-3.7, 9)
            glyph.quadTo(-5.5, 10, -5.5, 8)
            glyph.closeSubpath()
            p.drawPath(glyph)
        else:
            for x in (-6, 2):
                p.drawRoundedRect(QRectF(x, -8, 4, 16), 1.5, 1.5)
        p.end()


def set_prop(w: QWidget, name: str, value) -> None:
    """Меняет динамическое свойство и перерисовывает стиль."""
    w.setProperty(name, value)
    w.style().unpolish(w)
    w.style().polish(w)


# ==========================================================================
# Видео
# ==========================================================================
class ClickLabel(QLabel):
    clicked = Signal()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit()


# ==========================================================================
# Переключатель (как в настройках macOS/iOS)
# ==========================================================================
class Switch(QAbstractButton):
    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(38, 22)

    def sizeHint(self):
        return QSize(38, 22)

    def paintEvent(self, e):
        # Рисуем по фактическому размеру виджета (а не по 38×22), иначе при другом
        # размере правый край капсулы обрезается прямым углом.
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on = self.isChecked()
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = r.height() / 2
        p.setPen(Qt.NoPen)
        color = QColor(theme.SUCCESS if on else "#48484a")
        if not self.isEnabled():
            color.setAlpha(110)
        p.setBrush(color)
        p.drawRoundedRect(r, radius, radius)
        knob = r.height() - 4
        x = r.right() - 2 - knob if on else r.left() + 2
        p.setBrush(QColor("#ffffff") if self.isEnabled() else QColor("#9a9a9e"))
        p.drawEllipse(QRectF(x, r.top() + 2, knob, knob))
        p.end()


class RoundMenu(QMenu):
    """Меню со скруглёнными углами, которые рисует сама программа.

    Окно меню прозрачное, а скруглённый фон рисует стиль (RoundMenu в теме).
    Скругление средствами Windows 11 к меню Qt не применялось (углы оставались
    прямыми), а скругление стилями без прозрачности давало квадратную подложку."""

    def __init__(self, *args):
        super().__init__(*args)
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.setWindowFlag(Qt.NoDropShadowWindowHint, True)  # тень была бы квадратной
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        # Открываться вверх (ползунки скорости): меню кнопки — над кнопкой anchor,
        # подменю — нижним краем по своему пункту. Иначе Qt открывает вниз, если внизу
        # хватает места, и вверх — если нет, то есть по-разному при разном масштабе.
        self.open_up = False
        self.anchor = None
        self.anchor_gap = 4
        self._closed_at = 0.0
        self.setStyleSheet(menu_qss())

    def hideEvent(self, e):
        import time

        self._closed_at = time.monotonic()
        super().hideEvent(e)

    def showEvent(self, e):
        super().showEvent(e)  # окно ещё не на экране — сдвиг не будет виден как скачок
        if self.open_up:
            self._place_above()
        elif isinstance(self.parentWidget(), QMenu):
            # Небольшой горизонтальный отступ, чтобы вложенное подменю не слипалось с родителем.
            self.move(self.x() + 4, self.y())
        elif self.anchor is not None and self.anchor_gap > 0:
            self.move(self.x(), self.y() + self.anchor_gap)

    def _place_above(self):
        parent = self.parentWidget()
        if isinstance(parent, QMenu) and self.menuAction() in parent.actions():  # подменю
            item = parent.actionGeometry(self.menuAction())
            y = parent.mapToGlobal(item.bottomLeft()).y() + 1 - self.height()
        elif self.anchor is not None:
            y = self.anchor.mapToGlobal(QPoint(0, 0)).y() - self.height() - self.anchor_gap
        else:
            return
        if y >= self.screen().availableGeometry().top():  # сверху не влезает — как решил Qt
            self.move(self.x(), y)

    def addMenu(self, *args):
        if len(args) == 1 and isinstance(args[0], str):  # подменю — тоже скруглённое
            sub = RoundMenu(args[0], self)
            if self.styleSheet():
                sub.setStyleSheet(self.styleSheet())
            super().addMenu(sub)
            return sub
        return super().addMenu(*args)


class _TooltipFilter(QObject):
    """Глобально подавляет всплывающие подсказки при отключённой настройке."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.enabled = True

    def eventFilter(self, obj, event):
        if not self.enabled and event.type() in (QEvent.ToolTip, QEvent.WhatsThis):
            return True
        return False


def apply_tooltip_policy(enabled: bool) -> None:
    """Включить или выключить всплывающие подсказки (tooltips) во всём приложении."""
    app = QApplication.instance()
    if app is None:
        return
    flt = getattr(app, "_silven_tooltip_filter", None)
    if flt is None:
        flt = _TooltipFilter(app)
        app.installEventFilter(flt)
        app._silven_tooltip_filter = flt
    flt.enabled = bool(enabled)
    if not enabled:
        QToolTip.hideText()


def confirm_move_to_trash(parent: QWidget, path, settings) -> bool:
    """Подтвердить перенос файла в Корзину с галочкой «Больше не спрашивать»."""
    if not getattr(settings, "confirm_delete_to_trash", True):
        return True
    from pathlib import Path
    from PySide6.QtWidgets import QCheckBox, QMessageBox

    name = Path(path).name
    box = QMessageBox(parent)
    box.setWindowTitle("Move to Recycle Bin")
    box.setIcon(QMessageBox.Question)
    box.setText(f"Move “{name}” to the Recycle Bin?")
    cb = QCheckBox("Don't ask again")
    box.setCheckBox(cb)
    move_btn = box.addButton("Move to Recycle Bin", QMessageBox.AcceptRole)
    box.addButton(QMessageBox.Cancel)
    box.setDefaultButton(move_btn)
    box.exec()
    box.deleteLater()
    if box.clickedButton() is not move_btn:
        return False
    if cb.isChecked():
        settings.set("confirm_delete_to_trash", False)
    return True
