"""Карточки панели монтажа: TrimCard, SpeedCard, CropCard, ExportCard и базовые виджеты."""
from __future__ import annotations

import re
from PySide6.QtCore import QPoint, QRectF, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QImage,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
    QTransform,
)
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from .common import RoundMenu, Switch, fmt_percent, fmt_time, set_prop
from .sliders import AppleSlider, SpeedSlider, add_slider

ROW_H = 28


# ==========================================================================
# Базовые хелперы
# ==========================================================================
def same_width(*widgets: QWidget, minimum: int = 0):
    """Парные кнопки одной (минимальной) ширины; в широкой карточке растягиваются вместе."""
    w = max([minimum] + [x.sizeHint().width() for x in widgets])
    for x in widgets:
        x.setMinimumWidth(w)
        x.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)


def btn(text: str, tip: str, signal=None, name: str | None = None) -> QPushButton:
    """Вспомогательная кнопка с всплывающей подсказкой и стилем."""
    b = QPushButton(text)
    if name:
        b.setObjectName(name)
    b.setToolTip(tip)
    b.setFocusPolicy(Qt.NoFocus)
    b.setCursor(Qt.PointingHandCursor)
    if signal is not None:
        b.clicked.connect(signal)
    return b


def switch_row(text: str, tip: str) -> tuple[QWidget, Switch]:
    """Строка с выключателем Switch и поясняющей подписью."""
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(8)
    sw = Switch(False)
    sw.setFixedSize(34, 20)
    sw.setToolTip(tip)
    lbl = QLabel(text, objectName="CardText")
    lbl.setToolTip(tip)
    h.addWidget(sw)
    h.addWidget(lbl)
    h.addStretch(1)
    return w, sw


def set_checked_silent(widget: QWidget, checked: bool) -> None:
    """Переключить состояние чекаемого виджета без генерации сигналов."""
    widget.blockSignals(True)
    widget.setChecked(checked)
    widget.blockSignals(False)
    widget.update()


def checkable_menu(button: QPushButton, items: list[tuple], handler, parent: QWidget | None = None) -> list:
    """Меню с взаимоисключающим выбором (QActionGroup)."""
    group = QActionGroup(parent or button)
    actions = []
    for name, value in items:
        if name == "-":
            button.menu().addSeparator()
            continue
        act = button.menu().addAction(name)
        act.setCheckable(True)
        act.setActionGroup(group)
        act.triggered.connect(lambda _=False, n=name, v=value: handler(n, v))
        actions.append((value, act))
    return actions


def trigger_menu_action(actions: list[tuple], target_value) -> bool:
    """Найти действие по значению и активировать его, если оно доступно."""
    for value, act in actions:
        if value == target_value:
            if not act.isEnabled():
                return False
            act.trigger()
            return True
    return False


def popup_menu(button: QWidget, menu: QMenu):
    """Открыть выпадающее меню прямо под кнопкой с зазором и toggle-закрытием."""
    import time

    if menu.isEmpty():
        return
    if menu.isVisible():
        menu.close()
        return
    closed_at = getattr(menu, "_closed_at", 0.0)
    if closed_at and (time.monotonic() - closed_at) < 0.18:
        return
    menu.exec(button.mapToGlobal(QPoint(0, button.height() + 4)))


def _selector_btn(text: str, tip: str, *, menu: RoundMenu | None = None) -> QPushButton:
    """Кнопка-селектор с аккуратным шевроном ▾, отличная по стилю от кнопок действий."""
    b = btn(text, tip, None)
    b.setProperty("role", "selector")
    if menu is not None:
        menu.anchor = b
        b.setMenu(menu)
    return b


# ==========================================================================
# Базовые вспомогательные виджеты карточек
# ==========================================================================
class ElidedLabel(QLabel):
    """Подпись, которая не раздвигает панель, а обрезается многоточием
    (или вовсе прячется, если hide_if_cut — для второстепенных подсказок)."""

    def __init__(self, text: str = "", parent=None, hide_if_cut: bool = False):
        super().__init__(text, parent)
        self.hide_if_cut = hide_if_cut
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(40)

    def setText(self, text: str):
        self.setToolTip(text)
        super().setText(text)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideMiddle, self.width())
        if self.hide_if_cut and text != self.text():
            p.end()
            return
        p.drawText(self.rect(), int(self.alignment() | Qt.AlignVCenter), text)
        p.end()


class EditCard(QFrame):
    """Карточка-блок: цветная метка + заголовок, под ним сетка из двух строк."""

    def __init__(self, title: str, color: str | None, parent=None):
        super().__init__(parent)
        self.setObjectName("EditCard")
        head = QHBoxLayout()
        head.setSpacing(6)
        dot = QLabel()
        dot.setFixedSize(7, 7)
        if color is None:  # акцентный цвет — из общих стилей, чтобы менялся вместе с настройкой
            dot.setObjectName("AccentDot")
        else:
            dot.setStyleSheet(f"background: {color}; border-radius: 3px;")
        label = QLabel(title.upper(), objectName="CardTitle")
        head.addWidget(dot, 0, Qt.AlignVCenter)
        head.addWidget(label)
        head.addStretch(1)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(6)
        self.grid.setVerticalSpacing(6)
        # Одинаковая высота строк во всех карточках — строки совпадают по горизонтали.
        for row in range(3):
            self.grid.setRowMinimumHeight(row, ROW_H)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 10)
        lay.setSpacing(8)
        lay.addLayout(head)
        lay.addLayout(self.grid)
        lay.addStretch(1)


class Thumb(QWidget):
    """Миниатюра кадра 16:9 со скруглёнными углами, подписью и (по желанию) рамкой кадра."""

    clicked = Signal()

    def __init__(self, w: int = 104, h: int = 58, parent=None):
        super().__init__(parent)
        self.setFixedSize(w, h)
        self.setCursor(Qt.PointingHandCursor)
        self.image: QImage | None = None
        self.caption = ""
        self.placeholder = ""
        self.crop_norm: QRectF | None = None  # рамка кадрирования (0…1)
        self.rotate = 0
        self.hflip = False
        self.accent = QColor(theme.TRIM)

    def set_image(self, img: QImage | None):
        self.image = img
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.clicked.emit()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        clip = QPainterPath()
        clip.addRoundedRect(r, 6, 6)
        p.setClipPath(clip)
        p.fillRect(r, QColor("#0c0c0d"))
        if self.image is not None:
            img = self.image
            if self.crop_norm is not None:
                n = self.crop_norm
                img = img.copy(int(n.x() * img.width()), int(n.y() * img.height()),
                               max(1, int(n.width() * img.width())), max(1, int(n.height() * img.height())))
            if self.rotate or self.hflip:
                t = QTransform()
                # В Qt матрица применяется справа налево: сначала rotate, затем отражение hflip,
                # как при экспорте в ffmpeg (export.py).
                if self.hflip:
                    t.scale(-1, 1)
                if self.rotate:
                    t.rotate(self.rotate)
                img = img.transformed(t, Qt.SmoothTransformation)
            scale = min(r.width() / img.width(), r.height() / img.height())
            w, h = img.width() * scale, img.height() * scale
            p.drawImage(QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h), img)
        elif self.placeholder:
            p.setPen(QColor(theme.TERTIARY))
            p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap, self.placeholder)
        if self.caption:
            f = p.font()
            f.setPointSizeF(8)
            f.setWeight(theme.SEMIBOLD)
            p.setFont(f)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(self.caption) + 10
            box = QRectF(r.center().x() - tw / 2, r.bottom() - fm.height() - 5, tw, fm.height() + 2)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 170))
            p.drawRoundedRect(box, 4, 4)
            p.setPen(self.accent)
            p.drawText(box, Qt.AlignCenter, self.caption)
        p.setClipping(False)
        p.setPen(QPen(QColor(255, 255, 255, 30), 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, 6, 6)
        p.end()


class MixRow(QWidget):
    """Строка микшера звуковых дорожек (в меню «Audio»): вкл/выкл, название,
    громкость 0–200 % и «слушать только эту дорожку».
    changed — когда отпустили ползунок или щёлкнули выключателем."""

    changed = Signal(int, bool, float)   # номер дорожки, включена, громкость (1.0 = как есть)
    solo = Signal(int, bool)             # номер дорожки, слушать только её
    clean = Signal(int, bool)            # номер дорожки, очистка голоса

    def __init__(self, index: int, label: str, parent=None):
        super().__init__(parent)
        self.index = index
        self.on = Switch(True)
        self.on.setFixedSize(32, 18)
        self.on.setToolTip("Include this track in the clip")
        self.name = ElidedLabel(label)
        self.name.setFixedWidth(150)
        self.name.setToolTip(label)
        self.level = AppleSlider(fill=theme.ACCENT)
        self.level.setRange(0, 200)
        self.level.setValue(100)
        self.level.setFixedWidth(130)
        self.level.setToolTip("Volume of this track in the clip")
        self.percent = QLabel("100%", objectName="CardHint")
        self.percent.setFixedWidth(40)
        self.listen = QToolButton(text="\U0001f3a7")
        self.listen.setCheckable(True)
        self.listen.setToolTip("Listen to this track only")
        self.listen.setFocusPolicy(Qt.NoFocus)
        self.voice = QToolButton(text="\U0001f399")
        self.voice.setObjectName("VoiceClean")
        self.voice.setCheckable(True)
        self.voice.setToolTip("Clean up voice: cut low hum and background noise.\n"
                              "For microphone tracks; it can spoil game sound and music.\n"
                              "You hear the result while playing.")
        self.voice.setFocusPolicy(Qt.NoFocus)
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 3, 8, 3)
        h.setSpacing(8)
        for w in (self.on, self.name, self.level, self.percent, self.voice, self.listen):
            h.addWidget(w)
        self.level.valueChanged.connect(lambda v: self.percent.setText(f"{v}%"))
        self.level.sliderReleased.connect(self._released)
        self.on.toggled.connect(lambda _: self._emit())
        self.listen.toggled.connect(lambda on: self.solo.emit(self.index, on))
        self.voice.toggled.connect(lambda on: self.clean.emit(self.index, on))

    def _released(self):
        if not self.on.isChecked():  # двинули громкость — значит, дорожка нужна
            set_checked_silent(self.on, True)
        self._emit()

    def _emit(self):
        self.level.setEnabled(self.on.isChecked())
        self.changed.emit(self.index, self.on.isChecked(), self.level.value() / 100)

    def set_state(self, on: bool, level: float, solo: bool, clean: bool = False):
        for w, v in ((self.on, on), (self.listen, solo), (self.voice, clean)):
            set_checked_silent(w, v)
        self.level.blockSignals(True)
        self.level.setValue(round(level * 100))
        self.level.blockSignals(False)
        self.percent.setText(f"{round(level * 100)}%")
        self.level.setEnabled(on)


# ==========================================================================
# 1. Карточка обрезки (TrimCard)
# ==========================================================================
class TrimCard(EditCard):
    """Карточка обрезки: точки In/Out, миниатюры, подгонка, вырезка, вставки и склейка."""

    set_in = Signal()
    set_out = Signal()
    zoom = Signal()
    nudge = Signal(str, int)          # ("in"/"out", ±1 кадр)
    jump_to = Signal(float)
    cut_mark = Signal()
    cut_remove = Signal(int)
    clear_cuts = Signal()
    insert_media = Signal()
    insert_remove = Signal(int)
    insert_look = Signal(int)
    clear_inserts = Signal()
    join_add = Signal()

    def __init__(self, parent=None):
        super().__init__("Trim", theme.TRIM, parent)
        self._trim = (None, None)

        self.thumb_in = Thumb()
        self.thumb_out = Thumb()
        self.thumb_in.setToolTip("First frame of the clip — click to jump")
        self.thumb_out.setToolTip("Last frame of the clip — click to jump")
        self.thumb_in.clicked.connect(lambda: self.jump_to_point(0))
        self.thumb_out.clicked.connect(lambda: self.jump_to_point(1))

        self.in_btn = btn("⇤  In", "Set clip start at the current position (I)", self.set_in)
        self.out_btn = btn("Out  ⇥", "Set clip end at the current position (O)", self.set_out)
        self.cut_btn = btn("Cut out part", "First press marks the start, second marks the end (X)",
                           self.cut_mark, "CutMark")
        self.cuts_btn = btn("Nothing cut", "Cut parts: jump to or restore", None, "LinkButton")
        self.cuts_menu = RoundMenu(self)
        self.cuts_btn.clicked.connect(lambda: popup_menu(self.cuts_btn, self.cuts_menu))

        self.inserts_btn = btn("", "Inserted photos and videos: jump to or remove", None, "LinkButton")
        self.inserts_menu = RoundMenu(self)
        self.inserts_btn.clicked.connect(lambda: popup_menu(self.inserts_btn, self.inserts_menu))
        self.inserts_btn.hide()
        self.trim_len = QLabel("", objectName="CardHint")

        g = self.grid
        col = 0
        for thumb, which, button in ((self.thumb_in, "in", self.in_btn), (self.thumb_out, "out", self.out_btn)):
            label = "start" if which == "in" else "end"
            g.addWidget(self._nudge_btn("‹", which, -1, f"Move the {label} point one frame back"), 0, col, 2, 1, Qt.AlignVCenter)
            g.addWidget(thumb, 0, col + 1, 2, 1, Qt.AlignCenter)
            g.addWidget(self._nudge_btn("›", which, +1, f"Move the {label} point one frame forward"), 0, col + 2, 2, 1, Qt.AlignVCenter)
            button.setFixedWidth(thumb.width())
            button.setFixedHeight(ROW_H)
            g.addWidget(button, 2, col + 1)
            col += 3
        g.setRowMinimumHeight(2, ROW_H)
        g.setColumnMinimumWidth(col, 10)
        g.setColumnStretch(col + 1, 1)  # «Вырезать кусок» забирает лишнюю ширину

        right = QVBoxLayout()
        right.setSpacing(6)
        right.addWidget(self.cut_btn)

        self.zoom_btn = btn("Zoom to clip", "Show only the selected part on the timeline (W)",
                            self.zoom, "LinkButton")
        self.zoom_btn.setEnabled(False)

        self.join_btn = btn("+ Add to join", "Add this clip with all its edits to the join list (Ctrl+J)",
                            self.join_add, "LinkButton")
        self.insert_btn = btn("+ Insert  ▾", "Insert a photo, video or Join piece into the clip at "
                              "the playhead (Ctrl+I) — it goes into the file when you save",
                              self.insert_media, "LinkButton")

        links = QGridLayout()
        links.setHorizontalSpacing(14)
        links.setVerticalSpacing(6)
        links.addWidget(self.cuts_btn, 0, 0, Qt.AlignLeft)
        links.addWidget(self.inserts_btn, 0, 1, Qt.AlignLeft)
        links.addWidget(self.insert_btn, 1, 0, Qt.AlignLeft)
        links.addWidget(self.join_btn, 1, 1, Qt.AlignLeft)
        links.setRowStretch(2, 1)
        links.addWidget(self.trim_len, 3, 0, Qt.AlignLeft)
        links.addWidget(self.zoom_btn, 3, 1, Qt.AlignLeft)
        links.setColumnStretch(0, 1)
        right.addLayout(links, 1)
        g.addLayout(right, 0, col + 1, 3, 1)

    def _nudge_btn(self, text: str, which: str, step: int, tip: str) -> QToolButton:
        b = QToolButton(text=text, objectName="NudgeButton")
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.setAutoRepeat(True)
        b.setAutoRepeatDelay(350)
        b.setAutoRepeatInterval(90)
        b.clicked.connect(lambda: self.nudge.emit(which, step))
        return b

    def jump_to_point(self, which: str | int):
        """Переход к метке In (0 / 'in') или Out (1 / 'out')."""
        idx = 0 if which in (0, "in") else 1
        t = self._trim[idx]
        self.jump_to.emit(t if t is not None else (0.0 if idx == 0 else -1.0))

    def set_trim(self, t_in: float | None, t_out: float | None, duration: float):
        self._trim = (t_in, t_out)
        self.thumb_in.caption = fmt_time(t_in if t_in is not None else 0, ms=True)
        self.thumb_out.caption = fmt_time(t_out if t_out is not None else duration, ms=True)
        self.thumb_in.accent = QColor(theme.TRIM if t_in is not None else theme.SECONDARY)
        self.thumb_out.accent = QColor(theme.TRIM if t_out is not None else theme.SECONDARY)
        self.thumb_in.update()
        self.thumb_out.update()
        a = t_in or 0.0
        b = t_out if t_out is not None else duration
        self.trim_len.setText(f"length {fmt_time(max(b - a, 0))}" if duration else "")

    def set_zoom(self, mode: str):
        """mode: "off" — нечего приближать, "in" — можно приблизить к отрезку,
        "deeper" — уже приближено, но отрезок стал уже, "out" — вернуть всё видео."""
        text = {"in": "Zoom to clip", "deeper": "Zoom in more", "out": "Show full video",
                "off": "Zoom to clip"}[mode]
        self.zoom_btn.setText(text)
        self.zoom_btn.setEnabled(mode != "off")

    def set_thumb(self, slot: str, img: QImage | None):
        if slot == "in":
            self.thumb_in.set_image(img)
        elif slot == "out":
            self.thumb_out.set_image(img)

    def set_cuts(self, cuts: list[tuple[float, float]], pending: bool):
        n = len(cuts)
        self.cut_btn.setText("End of part" if pending else "Cut out part")
        set_prop(self.cut_btn, "pending", "true" if pending else "false")
        self.cuts_btn.setText(f"Cut: {n}  ▾" if n else "Nothing cut")
        self.cuts_btn.setEnabled(bool(cuts))
        m = self.cuts_menu
        m.clear()
        for i, (a, b) in enumerate(cuts):
            sub = m.addMenu(f"{fmt_time(a, ms=True)} – {fmt_time(b, ms=True)}")
            sub.addAction("Jump to", lambda t=a: self.jump_to.emit(t))
            sub.addSeparator()
            sub.addAction("Restore this part", lambda i=i: self.cut_remove.emit(i))
        if cuts:
            m.addSeparator()
            m.addAction("Restore all cut parts", self.clear_cuts.emit)

    def set_inserts(self, inserts: list):
        """Вставки: join.Insert."""
        n = len(inserts)
        self.inserts_btn.setVisible(bool(n))
        self.inserts_btn.setText(f"Inserted: {n}  ▾")
        m = self.inserts_menu
        m.clear()
        for i, ins in enumerate(inserts):
            sub = m.addMenu(f"{fmt_time(ins.at, ms=True)}  ·  {ins.label()}")
            sub.addAction("Jump to", lambda t=ins.at: self.jump_to.emit(t))
            sub.addAction("Transition and look…", lambda i=i: self.insert_look.emit(i))
            sub.addSeparator()
            sub.addAction("Remove", lambda i=i: self.insert_remove.emit(i))
        if inserts:
            m.addSeparator()
            m.addAction("Remove all inserts", self.clear_inserts.emit)

    def set_join(self, count: int, editing: bool):
        self.join_btn.setText("✓ Update join piece" if editing else "+ Add to join")
        self.join_btn.setToolTip("Save these edits into the join piece (Ctrl+J)" if editing else
                                 "Add this clip with all its edits to the join list (Ctrl+J)")


# ==========================================================================
# 2. Карточка скорости (SpeedCard)
# ==========================================================================
class SpeedCard(EditCard):
    """Карточка скорости: разметка замедления/ускорения, выбор скорости, сглаживание, список участков."""

    slow_mark = Signal()
    speed_changed = Signal(float)
    segment_speed = Signal(int, float)
    segment_remove = Signal(int)
    clear_slows = Signal()
    ramp_changed = Signal(bool)
    jump_to = Signal(float)

    def __init__(self, speeds: list[float] | None = None, parent=None):
        super().__init__("Speed", theme.SLOW, parent)
        self._speeds = speeds or []
        self._slow_speed = 0.5
        self._seg_sliders: list[tuple[QMenu, QMenu, SpeedSlider]] = []

        self.mark_btn = btn("Mark segment", "First press marks the start, second marks the end (Z)",
                            self.slow_mark, "SlowMark")
        self.mark_btn.setMinimumWidth(138)

        self.speed_btn = _selector_btn("50%  ▾", "Speed of the next segment: below 100% slows down, above speeds up")
        self.speed_btn.setFixedWidth(78)

        # Ползунок 1–1000 % для следующего участка — в меню над кнопкой
        self.new_seg_slider = self._segment_slider(width=78 - 12)
        self.new_seg_slider.changed.connect(self.set_slow_speed)
        new_menu = RoundMenu(self)
        new_menu.open_up, new_menu.anchor = True, self.speed_btn
        add_slider(new_menu, self.new_seg_slider)
        self.speed_btn.setMenu(new_menu)

        ramp_row, self.ramp = switch_row("Smooth ramp", "Speed eases in and out over ≈0.5 s instead of jumping")
        self.ramp.toggled.connect(self.ramp_changed)

        self.segments_btn = btn("No segments", "Segments: jump to, change speed, delete", None, "LinkButton")
        self.segments_menu = RoundMenu(self)
        self.segments_btn.clicked.connect(lambda: popup_menu(self.segments_btn, self.segments_menu))

        g = self.grid
        g.setColumnStretch(0, 1)
        g.setRowMinimumHeight(0, ROW_H)
        g.setRowMinimumHeight(1, ROW_H)
        g.setRowMinimumHeight(2, ROW_H)
        g.addWidget(self.mark_btn, 0, 0)
        g.addWidget(self.speed_btn, 0, 1)
        g.addWidget(ramp_row, 1, 0, 1, 2)
        g.addWidget(self.segments_btn, 2, 0, 1, 2, Qt.AlignLeft | Qt.AlignVCenter)

    @staticmethod
    def _segment_slider(width: int = 56) -> SpeedSlider:
        return SpeedSlider(minimum=0.01, maximum=10.0, height=180, log_upper=True, width=width)

    @staticmethod
    def _segment_title(seg) -> str:
        kind = "slow motion" if seg.speed < 1 else ("fast forward" if seg.speed > 1 else "normal")
        return (f"{fmt_time(seg.start, ms=True)} – {fmt_time(seg.end, ms=True)}   ·   "
                f"{fmt_percent(seg.speed)} {kind}")

    def set_slow_speed(self, sp: float):
        self._slow_speed = sp
        self.speed_btn.setText(f"{fmt_percent(sp)}  ▾")
        if abs(self.new_seg_slider.value - sp) > 1e-9:
            self.new_seg_slider.set_value(sp)
        self.speed_changed.emit(sp)

    def current_slow_speed(self) -> float:
        return self._slow_speed

    def set_pending(self, pending: bool):
        self.mark_btn.setText("End segment" if pending else "Mark segment")
        set_prop(self.mark_btn, "pending", "true" if pending else "false")

    def set_ramp(self, ramp: bool):
        set_checked_silent(self.ramp, ramp)

    def set_slows(self, segments: list):
        n = len(segments)
        self.segments_btn.setText(f"Segments: {n}  ▾" if n else "No segments")
        self.segments_btn.setEnabled(bool(segments))
        m = self.segments_menu
        # Меню открыто (меняют скорость ползунком) — обновляем на месте, не пересобирая:
        # иначе ползунок под курсором исчез бы и меню закрылось.
        if m.isVisible() and len(self._seg_sliders) == n:
            for (sub, speed_sub, slider), seg in zip(self._seg_sliders, segments):
                sub.setTitle(self._segment_title(seg))
                speed_sub.setTitle(f"Speed: {fmt_percent(seg.speed)}")
                if not slider._dragging:
                    slider.set_value(seg.speed)
            return
        m.clear()
        self._seg_sliders = []
        for i, seg in enumerate(segments):
            # Участок ▸ «Jump to» / «Speed: 50%» ▸ ползунок / «Delete segment»
            sub = m.addMenu(self._segment_title(seg))
            sub.addAction("Jump to", lambda t=seg.start: self.jump_to.emit(t))
            speed_sub = sub.addMenu(f"Speed: {fmt_percent(seg.speed)}")
            speed_sub.open_up = True  # ползунок растёт вверх от пункта
            slider = self._segment_slider()
            slider.set_value(seg.speed)

            # подписи — сразу, сам участок — когда отпустили (один шаг Ctrl+Z)
            def live(sp, sub=sub, speed_sub=speed_sub, seg=seg):
                sub.setTitle(self._segment_title(type(seg)(seg.start, seg.end, sp)))
                speed_sub.setTitle(f"Speed: {fmt_percent(sp)}")

            slider.changed.connect(live)
            slider.released.connect(lambda sp, i=i: self.segment_speed.emit(i, sp))
            add_slider(speed_sub, slider)
            sub.addSeparator()
            sub.addAction("Delete segment", lambda i=i: self.segment_remove.emit(i))
            self._seg_sliders.append((sub, speed_sub, slider))
        if segments:
            m.addSeparator()
            m.addAction("Delete all segments", self.clear_slows.emit)


# ==========================================================================
# 3. Карточка кадра (CropCard)
# ==========================================================================
class CropCard(EditCard):
    """Карточка кадра: миниатюра кадрирования, пропорции кадра, поворот, отражение."""

    crop_toggle = Signal()
    crop_ratio = Signal(object)
    crop_reset = Signal()
    rotate = Signal()
    flip = Signal()

    def __init__(self, ratios: list[tuple] | None = None, parent=None):
        super().__init__("Frame", theme.SUCCESS, parent)

        self.thumb_crop = Thumb()
        self.thumb_crop.accent = QColor("#ffffff")
        self.thumb_crop.setToolTip("Preview of the output frame")
        self.thumb_crop.clicked.connect(self.crop_toggle)

        self.crop_btn = btn("Crop", "Frame over the video: drag corners and edges (C)", self.crop_toggle,
                            "CropButton")

        self.ratio_btn = _selector_btn("Free  ▾", "Aspect ratio", menu=RoundMenu(self))
        self.ratio_btn.setFixedWidth(96)
        self._ratio_actions = checkable_menu(self.ratio_btn, ratios or [], self._choose_ratio, parent=self)
        if self._ratio_actions:
            self._ratio_actions[0][1].setChecked(True)

        self.rotate_btn = btn("↻  90°", "Rotate 90° clockwise (R)", self.rotate)
        self.flip_btn = btn("⇋  Flip", "Flip horizontally", self.flip)
        self.flip_btn.setCheckable(True)

        self.ratio_btn.setMinimumWidth(0)
        self.ratio_btn.setMaximumWidth(16777215)
        same_width(self.crop_btn, self.rotate_btn, minimum=104)
        same_width(self.ratio_btn, self.flip_btn, minimum=96)

        self.crop_info = QLabel("full frame", objectName="CardHint")
        self.crop_reset_btn = btn("Reset", "Reset crop, rotation and flip", self.crop_reset, "LinkButton")

        g = self.grid
        g.setColumnStretch(1, 1)
        g.setColumnStretch(2, 1)
        g.setRowMinimumHeight(0, ROW_H)
        g.setRowMinimumHeight(1, ROW_H)
        g.setRowMinimumHeight(2, ROW_H)
        g.addWidget(self.thumb_crop, 0, 0, 2, 1, Qt.AlignCenter)
        g.addWidget(self.crop_btn, 0, 1)
        g.addWidget(self.ratio_btn, 0, 2)
        g.addWidget(self.rotate_btn, 1, 1)
        g.addWidget(self.flip_btn, 1, 2)

        info = QHBoxLayout()
        info.setSpacing(8)
        info.addWidget(self.crop_info)
        info.addWidget(self.crop_reset_btn)
        info.addStretch(1)
        g.addLayout(info, 2, 0, 1, 3)

    def _choose_ratio(self, name: str, value):
        self.ratio_btn.setText(f"{name.split('— ')[-1]}  ▾")
        self.crop_ratio.emit(value)

    def ratios(self) -> list:
        """Доступные значения соотношения сторон."""
        return [value for value, _ in self._ratio_actions]

    def select_ratio(self, ratio) -> bool:
        """Выбрать соотношение сторон по значению."""
        return trigger_menu_action(self._ratio_actions, ratio)

    def set_thumb(self, img: QImage | None):
        self.thumb_crop.set_image(img)

    def set_crop(self, crop, editing: bool, rotate: int = 0, hflip: bool = False,
                 norm: QRectF | None = None, size: tuple[int, int] | None = None):
        self.crop_btn.setText("Done" if editing else "Crop")
        set_prop(self.crop_btn, "active", "true" if editing else "false")
        parts = []
        if size:
            parts.append(f"{size[0]} × {size[1]}")
        elif crop:
            parts.append(f"{crop[2]} × {crop[3]}")
        else:
            parts.append("full frame")
        if rotate:
            parts.append(f"↻ {rotate}°")
        if hflip:
            parts.append("flipped")
        self.crop_info.setText("  ·  ".join(parts))
        self.crop_reset_btn.setVisible(bool(crop) or editing or bool(rotate) or hflip)
        self.crop_reset_btn.setText("Cancel" if editing else "Reset")
        set_checked_silent(self.flip_btn, hflip)
        t = self.thumb_crop
        t.crop_norm, t.rotate, t.hflip = norm, rotate, hflip
        t.update()


# ==========================================================================
# 4. Карточка экспорта (ExportCard) и инлайн-размер (TargetSizeWidget)
# ==========================================================================
def short_target(mb) -> str:
    if not mb:
        return "Size: original"
    if mb >= 1000:
        return f"Max {mb / 1000:g} GB"
    return f"Max {mb:g} MB"


def parse_size_input(text: str) -> float | None:
    """Парсит строку пользователя в мегабайты.
    Примеры:
      '15' -> 15.0
      '15 MB' -> 15.0
      '15.5' -> 15.5
      '15,5' -> 15.5
      '1.5 GB' -> 1500.0
      '2gb' -> 2000.0
      '0', '', 'original' -> None
    """
    s = text.strip().replace(",", ".").lower()
    if not s or s in ("0", "original", "none", "оригинал"):
        return None
    for pattern, scale in (
        (r"^([0-9]+(?:\.[0-9]+)?)\s*(?:gb|гб)$", 1000.0),
        (r"^([0-9]+(?:\.[0-9]+)?)\s*(?:mb|мб|m|м)?$", 1.0),
    ):
        m = re.match(pattern, s)
        if m:
            try:
                val = float(m.group(1)) * scale
                return val if val > 0 else None
            except ValueError:
                return None
    return None


class InlineSizeEdit(QLineEdit):
    """Поле инлайн-ввода целевого размера (МБ)."""

    committed = Signal(object)  # float or None
    cancelled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("InlineSizeEdit")
        self.setPlaceholderText("Size in MB (0 = original)")
        self.setAlignment(Qt.AlignCenter)
        self.returnPressed.connect(self._commit)

    def keyPressEvent(self, e: QKeyEvent):
        if e.key() == Qt.Key_Escape:
            self.cancelled.emit()
            return
        super().keyPressEvent(e)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self._commit()

    def _commit(self):
        val = parse_size_input(self.text())
        self.committed.emit(val)


class TargetSizeWidget(QWidget):
    """Инлайн-виджет целевого размера: кнопка при клике превращается в поле ввода."""

    changed = Signal(object)  # float MB or None

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("TargetSizeWidget")
        self._target_mb: float | None = None
        self._custom_label: str = ""
        self._is_editing = False

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

        # Кнопка в режиме просмотра: всегда полной ширины
        self.btn = btn("Size: original", "Target file size — click to limit (e.g. 15 MB)", self.start_edit)
        self.btn.setProperty("role", "selector")
        self.btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        # Кнопка сброса лимита '✕' встроена прямо внутрь кнопки справа
        self.clear_btn = QPushButton("✕", self.btn)
        self.clear_btn.setObjectName("SizeClearButton")
        self.clear_btn.setFixedSize(18, 18)
        self.clear_btn.setFocusPolicy(Qt.NoFocus)
        self.clear_btn.setCursor(Qt.PointingHandCursor)
        self.clear_btn.setToolTip("Reset to original size")
        self.clear_btn.clicked.connect(self.clear_target)
        self.clear_btn.hide()

        btn_layout = QHBoxLayout(self.btn)
        btn_layout.setContentsMargins(0, 0, 6, 0)
        btn_layout.addStretch()
        btn_layout.addWidget(self.clear_btn)

        # Поле ввода в режиме редактирования
        self.editor = InlineSizeEdit(self)
        self.editor.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.editor.setFixedHeight(ROW_H)
        self.editor.committed.connect(self.finish_edit)
        self.editor.cancelled.connect(self.cancel_edit)
        self.editor.hide()

        self._layout.addWidget(self.btn)
        self._layout.addWidget(self.editor)

    def target_mb(self) -> float | None:
        return self._target_mb

    def set_target(self, mb: float | None):
        self._target_mb = float(mb) if (mb and float(mb) > 0) else None
        self._update_display()

    def set_custom(self, label: str):
        self._custom_label = label
        self._update_display()

    def _update_display(self):
        if self._is_editing:
            return
        if self._custom_label:
            self.btn.setText(self._custom_label)
            self.btn.setToolTip(f"{self._custom_label} — click to enter custom size")
            self.clear_btn.show()
        elif self._target_mb is None:
            self.btn.setText("Size: original")
            self.btn.setToolTip("Target file size — click to limit (e.g. 15 MB)")
            self.clear_btn.hide()
        else:
            txt = short_target(self._target_mb)
            self.btn.setText(txt)
            self.btn.setToolTip(f"File will not exceed {txt} — click to change")
            self.clear_btn.show()

    def start_edit(self):
        if not self.isEnabled():
            return
        self._is_editing = True
        self.btn.hide()
        self.clear_btn.hide()
        if self._target_mb:
            self.editor.setText(f"{self._target_mb:g}")
        else:
            self.editor.setText("")
        self.editor.show()
        self.editor.setFocus()
        self.editor.selectAll()

    def finish_edit(self, val: float | None):
        if not self._is_editing:
            return
        self._is_editing = False
        self.editor.hide()
        self.btn.show()
        old_val = self._target_mb
        was_custom = bool(self._custom_label)
        self._custom_label = ""
        self.set_target(val)
        if was_custom or val != old_val:
            self.changed.emit(val)

    def cancel_edit(self):
        if not self._is_editing:
            return
        self._is_editing = False
        self.editor.hide()
        self.btn.show()
        self._update_display()

    def clear_target(self):
        self._custom_label = ""
        self.set_target(None)
        self.changed.emit(None)

    def setEnabled(self, enabled: bool):
        super().setEnabled(enabled)
        self.btn.setEnabled(enabled)
        self.clear_btn.setEnabled(enabled)
        self.editor.setEnabled(enabled)


class ExportCard(EditCard):
    """Карточка экспорта: формат, размер, звуковые дорожки/микшер, кнопки сохранения."""

    format_changed = Signal(str)
    target_changed = Signal(object)   # МБ или None
    mute_changed = Signal(bool)
    audio_mode_changed = Signal(str)  # one / all / mix — для файлов с несколькими дорожками
    mix_changed = Signal(int, bool, float)  # микшер: дорожка, включена, громкость
    solo_changed = Signal(object)           # слушать только дорожку N (None — смесь)
    clean_changed = Signal(int, bool)       # очистка голоса на дорожке
    custom_requested = Signal()             # «Custom…» — окно со всеми параметрами
    custom_reset = Signal()                 # вернуть параметры из настроек
    save_copy = Signal()
    replace_original = Signal()

    FORMATS = [("MP4 — video", "mp4"), ("GIF — animation", "gif"), ("MP3 — audio only", "mp3")]
    AUDIO_MODES = [("Audio: playing track", "one"), ("Audio: all tracks", "all"),
                   ("Audio: mix into one", "mix")]
    TARGETS = [("Size: original", None)]

    def __init__(self, parent=None):
        super().__init__("Export", None, parent)
        self._target = None
        self._custom_label = ""
        self._audio = (1, "one", "mp4", False)  # дорожек, режим, формат, без звука
        self._mix_rows: list[MixRow] = []       # строки микшера в том же меню
        self._mix_actions: list = []
        self._mix_custom = False

        self.format_btn = _selector_btn("MP4 — video  ▾", "Output format", menu=RoundMenu(self))
        self.format_btn.setFixedWidth(156)
        self._format_actions = checkable_menu(self.format_btn, self.FORMATS,
                                              lambda n, v: self._choose_format(n, v), parent=self)

        self.target_box = TargetSizeWidget(self)
        self.target_box.changed.connect(self.target_changed)
        self.target_btn = self.target_box.btn  # обратная совместимость
        self.reset_custom_act = QAction("Reset to settings", self)
        self.reset_custom_act.triggered.connect(self.custom_reset)
        self.reset_custom_act.setVisible(False)

        mute_row, self.mute = switch_row("No audio", "Save the video without its audio track")
        self.mute.toggled.connect(self.mute_changed)

        self.audio_btn = _selector_btn("Audio: playing track  ▾",
                                       "This file has several audio tracks: keep the one you hear, "
                                       "keep all of them, or mix them into one",
                                       menu=RoundMenu(self))
        self.audio_btn.setFixedWidth(156)
        self._audio_actions = checkable_menu(self.audio_btn, self.AUDIO_MODES,
                                             lambda n, v: self.audio_mode_changed.emit(v), parent=self)
        self.audio_btn.hide()

        self.save_btn = btn("Save Copy", "Save to the clips folder (Ctrl+S)", self.save_copy)
        self.save_btn.setProperty("primary", True)
        self.replace_btn = btn("Replace Original",
                               "Overwrite the open file; the original goes to the Recycle Bin (Ctrl+Shift+S)",
                               self.replace_original)

        same_width(self.save_btn, self.replace_btn, self.format_btn, self.target_box, minimum=156)
        self.format_btn.setMaximumWidth(16777215)
        self.target_box.setMaximumWidth(16777215)
        self.audio_btn.setMaximumWidth(16777215)

        g = self.grid
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        g.setRowMinimumHeight(0, ROW_H)
        g.setRowMinimumHeight(1, ROW_H)
        g.setRowMinimumHeight(2, ROW_H)
        g.addWidget(self.format_btn, 0, 0)
        g.addWidget(self.save_btn, 0, 1)
        g.addWidget(self.target_box, 1, 0)
        g.addWidget(self.replace_btn, 1, 1)
        g.addWidget(mute_row, 2, 0, Qt.AlignVCenter)
        g.addWidget(self.audio_btn, 2, 1)

    def _choose_format(self, name: str, value: str):
        self.format_btn.setText(f"{name}  ▾")
        self.format_changed.emit(value)

    def formats(self) -> list[str]:
        """Доступные форматы экспорта."""
        return [value for value, _ in self._format_actions]

    def select_format(self, fmt: str) -> bool:
        """Выбрать формат экспорта по значению."""
        return trigger_menu_action(self._format_actions, fmt)

    def audio_modes(self) -> list[str]:
        """Доступные режимы звуковых дорожек."""
        return [value for value, _ in self._audio_actions]

    def select_audio_mode(self, mode: str) -> bool:
        """Выбрать режим звуковых дорожек."""
        return trigger_menu_action(self._audio_actions, mode)

    def mix_rows(self) -> list[MixRow]:
        """Строки микшера звуковых дорожек."""
        return list(self._mix_rows)

    def set_custom(self, label: str):
        self._custom_label = label
        self.target_box.set_custom(label)

    def set_export(self, fmt: str | None = None, target="keep", mute: bool | None = None):
        if fmt is not None:
            for value, act in self._format_actions:
                act.setChecked(value == fmt)
                if value == fmt:
                    self.format_btn.setText(f"{act.text()}  ▾")
            self.mute.setEnabled(fmt == "mp4")
            self.target_box.setEnabled(fmt == "mp4")
        if target != "keep":
            self._target = target
            self.target_box.set_target(target)
        if mute is not None:
            set_checked_silent(self.mute, mute)

    def set_audio(self, count: int | None = None, mode: str | None = None,
                  fmt: str | None = None, mute: bool | None = None):
        c, m, f, mu = self._audio
        self._audio = (c if count is None else count, m if mode is None else mode,
                       f if fmt is None else fmt, mu if mute is None else mute)
        count, mode, fmt, mute = self._audio
        self.audio_btn.setVisible(count > 1 and fmt != "gif")
        self.audio_btn.setEnabled(not mute)
        shown = "mix" if (fmt == "mp3" and mode == "all") else mode
        for value, act in self._audio_actions:
            act.setChecked(value == shown)
            act.setEnabled(not (fmt == "mp3" and value == "all"))
            if value == shown:
                label = "Audio: custom mix" if (value == "mix" and self._mix_custom) else act.text()
                self.audio_btn.setText(f"{label}  ▾")

    def set_mix(self, labels: list[str], levels: list[tuple[bool, float]], solo: int | None,
                clean: list[bool] | None = None):
        menu = self.audio_btn.menu()
        if [r.name.toolTip() for r in self._mix_rows] != labels:
            for act in self._mix_actions:
                menu.removeAction(act)
            self._mix_actions, self._mix_rows = [], []
            if len(labels) > 1:
                sep = menu.addSeparator()
                self._mix_actions.append(sep)
                for i, label in enumerate(labels):
                    row = MixRow(i, label)
                    row.changed.connect(self.mix_changed)
                    row.solo.connect(self._solo)
                    row.clean.connect(self.clean_changed)
                    self._mix_rows.append(row)
                    self._mix_actions.append(add_slider(menu, row))
        for i, row in enumerate(self._mix_rows):
            on, level = levels[i] if i < len(levels) else (True, 1.0)
            row.set_state(on, level, solo == i, bool(clean and i < len(clean) and clean[i]))
        self._mix_custom = any((not on) or abs(level - 1.0) > 1e-9 for on, level in levels)
        self.set_audio()

    def _solo(self, index: int, on: bool):
        for row in self._mix_rows:
            if row.index != index and row.listen.isChecked():
                set_checked_silent(row.listen, False)
        self.solo_changed.emit(index if on else None)

    def set_busy(self, busy: bool):
        self.save_btn.setEnabled(not busy)
        self.replace_btn.setEnabled(not busy)
