"""Общие мелочи интерфейса: форматирование времени, свойства стилей, переключатель, меню."""
from __future__ import annotations

import math
from typing import Callable

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, QVariantAnimation, Signal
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
    if accent is not None and hasattr(menu, "_menu_accent"):
        col = QColor(accent)
        if col.isValid():
            menu._menu_accent = col
    for act in menu.actions():
        sub = act.menu()
        if sub is not None:
            style_menu(sub, accent=accent, qss=sheet)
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
    """Векторная кнопка воспроизведения с опциональной светлой подложкой."""

    filled = False

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        d = min(self.width(), self.height())
        p.translate(self.width() / 2, self.height() / 2)
        scale = d / 40 * (0.94 if self.isDown() else 1)
        p.scale(scale, scale)
        p.setPen(Qt.NoPen)
        if self.filled:
            p.setBrush(QColor("#cfd4df" if self.isDown() else "#ffffff" if self.underMouse() else theme.TEXT))
            p.drawEllipse(QPointF(), 20, 20)
        elif self.isDown() or self.underMouse():
            p.setBrush(QColor(255, 255, 255, 36 if self.isDown() else 20))
            p.drawEllipse(QPointF(), 19, 19)
        fg = "#182130" if self.filled else theme.TEXT
        p.setBrush(QColor(fg if self.isEnabled() else "#74747a"))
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
        self._menu_accent: QColor | None = None
        self.setStyleSheet(menu_qss())

    def paintEvent(self, e):
        super().paintEvent(e)
        acc = self._menu_accent if self._menu_accent is not None and self._menu_accent.isValid() else QColor(theme.ACCENT)
        acc_hi = acc.lighter(145)
        active = self.activeAction()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        for act in self.actions():
            if not act.isVisible() or act.isSeparator() or not (act.isCheckable() and act.isChecked()):
                continue
            r = self.actionGeometry(act)
            if not r.isValid() or r.isEmpty():
                continue
            selected = act is active and act.isEnabled()
            col = QColor("#ffffff") if selected else (acc_hi if act.isEnabled() else QColor(theme.TERTIARY))
            # Компактная вертикальная полоска слева — никогда не перекрывает текст и шорткаты
            bar = QRectF(r.left() + 3.0, r.center().y() - 5.5, 2.5, 11.0)
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(bar, 1.25, 1.25)
            # Чёткая галочка справа, если пункт без шортката и подменю
            if act.menu() is None and "\t" not in act.text():
                cx = r.right() - 14.0
                cy = r.center().y() + 0.5
                p.setPen(QPen(col, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.setBrush(Qt.NoBrush)
                p.drawLine(QPointF(cx - 3.5, cy), QPointF(cx - 1.0, cy + 2.6))
                p.drawLine(QPointF(cx - 1.0, cy + 2.6), QPointF(cx + 3.8, cy - 2.6))
        p.end()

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
            if self._menu_accent is not None:
                sub._menu_accent = QColor(self._menu_accent)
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


class PinButton(QToolButton):
    """Анимированная кнопка закрепления поверх окон: в покое под 45°, активная — вертикально вниз."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        compact_pill: bool = False,
        animations: Callable[[], bool] | None = None,
    ):
        super().__init__(parent)
        self._compact_pill = compact_pill
        self._animations_cb = animations
        self._animations = True
        self._accent: QColor | None = None
        self.setFocusPolicy(Qt.NoFocus)
        self.setCheckable(True)
        self.setAccessibleName("Always on top")
        self._turn = QVariantAnimation(self)
        self._turn.setDuration(150)
        self._turn.setEasingCurve(QEasingCurve.OutCubic)
        self._turn.setStartValue(0.0)
        self._turn.setEndValue(0.0)
        self._turn.setCurrentTime(self._turn.duration())
        self._turn.valueChanged.connect(lambda _: self.update())
        self.toggled.connect(self._sync)

    @property
    def accent(self) -> QColor:
        return QColor(self._accent) if self._accent is not None else QColor(theme.ACCENT_HI)

    @accent.setter
    def accent(self, color: QColor | None) -> None:
        self.set_accent(color)

    def set_accent(self, color: QColor | None) -> None:
        col = QColor(color) if color is not None and color.isValid() else None
        if col != self._accent:
            self._accent = col
            self.update()

    def _animations_enabled(self) -> bool:
        if self._animations_cb is not None:
            return bool(self._animations_cb())
        return self._animations

    def set_animations(self, enabled: bool) -> None:
        self._animations = bool(enabled)
        if not self._animations:
            self._sync(self.isChecked())

    def sync_animation_state(self) -> None:
        if not self._animations_enabled():
            self._sync(self.isChecked())

    def _sync(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        value = float(self._turn.currentValue() or 0.0)
        self._turn.stop()
        self._turn.setStartValue(value)
        self._turn.setEndValue(target)
        if self._animations_enabled() and self.isVisible() and value != target:
            self._turn.start()
        else:
            self._turn.setCurrentTime(self._turn.duration())
            self.update()

    def paintEvent(self, e):
        t = float(self._turn.currentValue() or 0.0)
        accent = self.accent
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)

        if self._compact_pill:
            p.save()
            p.translate(self.width() / 2.0, self.height() / 2.0)
            if self.underMouse() or self.isDown():
                p.setBrush(QColor(255, 255, 255, 36 if self.isDown() else 18))
                p.drawRoundedRect(QRectF(-10.0, -10.0, 20.0, 20.0), 6.0, 6.0)
            if t > 0.001:
                tint = QColor(accent)
                tint.setAlpha(round(48 * t))
                p.setBrush(tint)
                p.drawRoundedRect(QRectF(-10.0, -10.0, 20.0, 20.0), 6.0, 6.0)
            p.restore()
            col = accent if self.isChecked() else QColor(theme.TEXT if self.underMouse() else theme.SECONDARY)
        else:
            actions_only = bool(self.property("tbActionsOnly"))
            floating = bool(self.property("tbFloating"))
            highlighted = bool(self.property("tbHighlighted"))
            radius = 5.0 if (floating or actions_only) else 0.0
            rect = QRectF(self.rect())
            if self.underMouse() or self.isDown():
                p.setBrush(QColor(255, 255, 255, 42 if self.isDown() else 22))
                if radius > 0.0:
                    p.drawRoundedRect(rect, radius, radius)
                else:
                    p.fillRect(rect, p.brush())
            if actions_only and t > 0.001:
                tint = QColor(accent)
                tint.setAlpha(round(48 * t))
                p.setBrush(tint)
                p.drawRoundedRect(rect, radius, radius)
            if self.isChecked():
                col = accent
            elif self.underMouse() or self.isDown() or highlighted:
                col = QColor("#ffffff")
            elif actions_only:
                col = QColor(theme.TEXT)
            else:
                col = QColor(theme.SECONDARY)

        p.translate(self.width() / 2.0, self.height() / 2.0)
        p.rotate(45.0 * (1.0 - t))
        p.setPen(QPen(col, 1.25, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        path = QPainterPath(QPointF(-3.0, -5.5))
        for x, y in ((3.0, -5.5), (2.4, -1.0), (4.4, 1.0), (-4.4, 1.0), (-2.4, -1.0)):
            path.lineTo(x, y)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(0.0, 1.0), QPointF(0.0, 6.0))
        p.end()
