"""Компактное окно быстрых корректировок картинки (только живой просмотр)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPen, QWheelEvent
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..titlebar import attach_window_chrome
from ..widgets.common import Switch

ASPECT_CHOICES: tuple[tuple[str, str | int], ...] = (
    ("Auto", -1),
    ("16:9", "16:9"),
    ("4:3", "4:3"),
    ("21:9", "21:9"),
    ("1:1", "1:1"),
    ("9:16", "9:16"),
)

COLOR_PROPS: tuple[tuple[str, str], ...] = (
    ("Brightness", "brightness"),
    ("Contrast", "contrast"),
    ("Gamma", "gamma"),
    ("Saturation", "saturation"),
)


def norm_aspect_value(value) -> str | int:
    """Привести значение video-aspect-override из mpv к одному из вариантов UI."""
    if value is None or value == "" or value == -1 or str(value) in ("-1", "-1.0"):
        return -1
    text = str(value)
    for _label, choice in ASPECT_CHOICES:
        if choice != -1 and str(choice) == text:
            return choice
    return -1


def _repolish(widget: QWidget) -> None:
    st = widget.style()
    if st is not None:
        st.unpolish(widget)
        st.polish(widget)
    widget.update()


class _BipolarSlider(QSlider):
    """Биполярный ползунок -100..+100: заливка от центра 0, риска 0, snap к 0 и сброс двойным кликом."""

    SNAP_RADIUS = 3

    def __init__(self, parent: QWidget | None = None):
        super().__init__(Qt.Horizontal, parent)
        self.setRange(-100, 100)
        self.setValue(0)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover)
        self.setFixedHeight(24)
        self.setCursor(Qt.PointingHandCursor)
        self._hover = False
        self._pad = 8.0

    def _rail(self) -> tuple[float, float, float]:
        left = self._pad
        width = max(float(self.width()) - 2.0 * self._pad, 1.0)
        cy = float(self.height()) / 2.0
        return left, width, cy

    def _x_of(self, value: float) -> float:
        left, width, _ = self._rail()
        span = max(self.maximum() - self.minimum(), 1)
        ratio = min(max((value - self.minimum()) / span, 0.0), 1.0)
        return left + ratio * width

    def _value_at(self, x: float, *, snap_zero: bool = True) -> int:
        left, width, _ = self._rail()
        ratio = min(max((x - left) / width, 0.0), 1.0)
        val = int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))
        if snap_zero and abs(val) <= self.SNAP_RADIUS:
            return 0
        return max(self.minimum(), min(self.maximum(), val))

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e: QMouseEvent):
        if e.button() != Qt.LeftButton:
            return
        snap = not bool(e.modifiers() & Qt.ShiftModifier)
        self.setSliderDown(True)
        v = self._value_at(e.position().x(), snap_zero=snap)
        if v != self.value():
            self.setValue(v)
        self.update()

    def mouseMoveEvent(self, e: QMouseEvent):
        if self.isSliderDown():
            snap = not bool(e.modifiers() & Qt.ShiftModifier)
            v = self._value_at(e.position().x(), snap_zero=snap)
            if v != self.value():
                self.setValue(v)

    def mouseReleaseEvent(self, e: QMouseEvent):
        if self.isSliderDown():
            snap = not bool(e.modifiers() & Qt.ShiftModifier)
            v = self._value_at(e.position().x(), snap_zero=snap)
            if v != self.value():
                self.setValue(v)
            self.setSliderDown(False)
            self.update()

    def mouseDoubleClickEvent(self, e: QMouseEvent):
        if e.button() == Qt.LeftButton:
            self.setValue(0)
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def wheelEvent(self, e: QWheelEvent):
        dy = e.angleDelta().y()
        if dy == 0:
            return
        step = 1 if (e.modifiers() & Qt.ShiftModifier) else 5
        nxt = max(self.minimum(), min(self.maximum(), self.value() + (step if dy > 0 else -step)))
        self.setValue(nxt)
        e.accept()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        left, width, cy = self._rail()
        hot = self._hover or self.isSliderDown()
        h = 5.0 if hot else 3.5

        # Спокойная базовая дорожка
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 42))
        p.drawRoundedRect(QRectF(left, cy - h / 2.0, width, h), h / 2.0, h / 2.0)

        # Центральная риска нуля
        zero_x = self._x_of(0)
        p.setPen(QPen(QColor(255, 255, 255, 95 if hot else 68), 1.2, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(zero_x, cy - 5.5), QPointF(zero_x, cy + 5.5))

        # Заливка строго от центра 0 к текущему значению
        val = self.value()
        knob_x = self._x_of(val)
        if val != 0:
            fill_l = min(zero_x, knob_x)
            fill_w = abs(knob_x - zero_x)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.ACCENT_HI if hot else theme.ACCENT))
            p.drawRoundedRect(QRectF(fill_l, cy - h / 2.0, fill_w, h), h / 2.0, h / 2.0)

        # Ручка ползунка
        r = 6.2 if hot else 5.2
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 95))
        p.drawEllipse(QPointF(knob_x, cy + 1.0), r + 0.5, r + 0.5)
        if val != 0:
            p.setBrush(QColor("#ffffff"))
            p.setPen(QPen(QColor(theme.ACCENT_HI), 1.6))
        else:
            p.setBrush(QColor("#e5e5ea" if hot else "#b8b8c2"))
            p.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
        p.drawEllipse(QPointF(knob_x, cy), r, r)
        p.end()


class PictureDialog(QDialog):
    """Немодальный диалог корректировки картинки без перекодирования."""

    aspect_changed = Signal(object)
    deinterlace_changed = Signal(bool)
    color_changed = Signal(str, int)
    reset_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PictureDialog")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(368)

        parent_cfg = getattr(parent, "cfg", None)
        frame_mode = getattr(parent_cfg, "window_frame_mode", "legacy")
        animations_fn = (lambda: parent_cfg.animations) if parent_cfg is not None else (lambda: True)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=frame_mode,
            title="Picture Adjustments",
            translucent=False,
            accept_drops=False,
            init_attrs=False,
            mode="compact",
            animations=animations_fn,
        )
        self._titlebar.compact_bar.min_btn.hide()
        self._titlebar.compact_bar.max_btn.hide()
        self._titlebar.compact_bar._on_toggle_max = lambda: None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._titlebar.compact_bar)

        content = QWidget(self)
        root = QVBoxLayout(content)
        root.setContentsMargins(16, 10, 16, 14)
        root.setSpacing(10)

        # Строка статуса: пояснение + бейдж активных изменений
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        note = QLabel("Live preview only · resets on next video")
        note.setObjectName("RowHint")
        self._status_badge = QLabel("Default")
        self._status_badge.setObjectName("PictureBadge")
        self._status_badge.setProperty("modified", False)
        status_row.addWidget(note, 1)
        status_row.addWidget(self._status_badge, 0, Qt.AlignRight)
        root.addLayout(status_row)

        # --- Карточка 1: Frame (Aspect ratio + Deinterlace) ---
        frame_card = QFrame(content)
        frame_card.setObjectName("PictureCard")
        frame_lay = QVBoxLayout(frame_card)
        frame_lay.setContentsMargins(12, 10, 12, 10)
        frame_lay.setSpacing(8)

        sec_frame = QLabel("FRAME")
        sec_frame.setObjectName("PictureSection")
        frame_lay.addWidget(sec_frame)

        ar_lbl = QLabel("Aspect ratio")
        frame_lay.addWidget(ar_lbl)

        # Скрытый QComboBox сохраняет совместимость API; видимый UI — чипы в 1 клик
        self.aspect_combo = QComboBox(self)
        self.aspect_combo.hide()
        self._aspect_group = QButtonGroup(self)
        self._aspect_group.setExclusive(True)
        self._aspect_buttons: list[QPushButton] = []
        chips_row = QHBoxLayout()
        chips_row.setSpacing(4)
        for idx, (label, val) in enumerate(ASPECT_CHOICES):
            self.aspect_combo.addItem(label, val)
            btn = QPushButton(label, frame_card)
            btn.setObjectName("PictureChip")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setCursor(Qt.PointingHandCursor)
            self._aspect_group.addButton(btn, idx)
            self._aspect_buttons.append(btn)
            chips_row.addWidget(btn, 1)
        self._aspect_buttons[0].setChecked(True)
        self._aspect_group.idClicked.connect(self._on_aspect_chip)
        self.aspect_combo.currentIndexChanged.connect(self._on_aspect_combo)
        frame_lay.addLayout(chips_row)

        deint_row = QHBoxLayout()
        deint_row.setContentsMargins(0, 2, 0, 0)
        deint_row.setSpacing(8)
        deint_lbl = QLabel("Deinterlace")
        self._deint_state_lbl = QLabel("Off")
        self._deint_state_lbl.setObjectName("PictureStateLbl")
        self._deint_state_lbl.setProperty("active", False)
        self.deinterlace_switch = Switch(False)
        self.deinterlace_switch.toggled.connect(self._on_deinterlace)
        deint_row.addWidget(deint_lbl)
        deint_row.addStretch(1)
        deint_row.addWidget(self._deint_state_lbl)
        deint_row.addWidget(self.deinterlace_switch)
        frame_lay.addLayout(deint_row)
        root.addWidget(frame_card)

        # --- Карточка 2: Color (4 биполярных ползунка) ---
        color_card = QFrame(content)
        color_card.setObjectName("PictureCard")
        color_lay = QVBoxLayout(color_card)
        color_lay.setContentsMargins(12, 10, 12, 10)
        color_lay.setSpacing(6)

        color_hdr = QHBoxLayout()
        sec_color = QLabel("COLOR")
        sec_color.setObjectName("PictureSection")
        tip_color = QLabel("Double-click slider or value to reset")
        tip_color.setObjectName("RowHint")
        color_hdr.addWidget(sec_color)
        color_hdr.addStretch(1)
        color_hdr.addWidget(tip_color)
        color_lay.addLayout(color_hdr)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 1)

        tnum_font = QFont(theme.UI_FAMILY)
        tnum_font.setPixelSize(11)
        if hasattr(QFont, "Tag"):
            tnum_font.setFeature(QFont.Tag("tnum"), 1)

        self._sliders: dict[str, _BipolarSlider] = {}
        self._labels: dict[str, QPushButton] = {}
        for row, (title, prop) in enumerate(COLOR_PROPS):
            lbl = QLabel(title)
            lbl.setMinimumWidth(68)
            slider = _BipolarSlider(color_card)
            val_btn = QPushButton("0", color_card)
            val_btn.setObjectName("PictureValueBtn")
            val_btn.setProperty("modified", False)
            val_btn.setFocusPolicy(Qt.NoFocus)
            val_btn.setFont(tnum_font)
            val_btn.setFixedWidth(40)
            val_btn.clicked.connect(lambda _=False, s=slider: s.setValue(0))
            slider.valueChanged.connect(lambda v, p=prop, vb=val_btn: self._on_color(p, v, vb))
            grid.addWidget(lbl, row, 0)
            grid.addWidget(slider, row, 1)
            grid.addWidget(val_btn, row, 2)
            self._sliders[prop] = slider
            self._labels[prop] = val_btn
        color_lay.addLayout(grid)
        root.addWidget(color_card)

        # --- Нижняя панель действий ---
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 2, 0, 0)
        self.reset_btn = QPushButton("Reset")
        self.reset_btn.setObjectName("PictureActionBtn")
        self.reset_btn.setFocusPolicy(Qt.NoFocus)
        self.reset_btn.setCursor(Qt.PointingHandCursor)
        self.reset_btn.setEnabled(False)
        self.reset_btn.clicked.connect(self.reset_requested)
        close_btn = QPushButton("Close")
        close_btn.setObjectName("PictureActionBtn")
        close_btn.setFocusPolicy(Qt.NoFocus)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        buttons.addWidget(self.reset_btn)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)
        root.addLayout(buttons)

        outer.addWidget(content, 1)
        self._refresh_summary()

    def nativeEvent(self, eventType, message):
        if hasattr(self, "_titlebar"):
            handled, res = self._titlebar.handle_native_event(eventType, message)
            if handled:
                return True, res
        return super().nativeEvent(eventType, message)

    def _update_value_btn(self, btn: QPushButton, value: int) -> None:
        btn.setText(f"{value:+d}" if value else "0")
        modified = value != 0
        if btn.property("modified") != modified:
            btn.setProperty("modified", modified)
            _repolish(btn)
        btn.setCursor(Qt.PointingHandCursor if modified else Qt.ArrowCursor)
        btn.setToolTip("Click to reset to 0" if modified else "")

    def _update_deint_label(self, on: bool) -> None:
        self._deint_state_lbl.setText("On" if on else "Off")
        if self._deint_state_lbl.property("active") != bool(on):
            self._deint_state_lbl.setProperty("active", bool(on))
            _repolish(self._deint_state_lbl)

    def _active_count(self) -> int:
        count = 0
        if self.aspect_combo.currentData() != -1:
            count += 1
        if self.deinterlace_switch.isChecked():
            count += 1
        count += sum(1 for s in self._sliders.values() if s.value() != 0)
        return count

    def _refresh_summary(self) -> None:
        count = self._active_count()
        modified = count > 0
        self.reset_btn.setEnabled(modified)
        self.reset_btn.setText(f"Reset ({count})" if modified else "Reset")
        self._status_badge.setText(f"{count} active" if modified else "Default")
        if self._status_badge.property("modified") != modified:
            self._status_badge.setProperty("modified", modified)
            _repolish(self._status_badge)

    def _on_aspect_chip(self, idx: int) -> None:
        if 0 <= idx < self.aspect_combo.count():
            self.aspect_combo.blockSignals(True)
            self.aspect_combo.setCurrentIndex(idx)
            self.aspect_combo.blockSignals(False)
            self._refresh_summary()
            self.aspect_changed.emit(self.aspect_combo.currentData())

    def _on_aspect_combo(self, idx: int) -> None:
        if 0 <= idx < len(self._aspect_buttons):
            self._aspect_buttons[idx].setChecked(True)
        self._refresh_summary()
        if not self.aspect_combo.signalsBlocked():
            self.aspect_changed.emit(self.aspect_combo.currentData())

    def _on_deinterlace(self, on: bool) -> None:
        self._update_deint_label(on)
        self._refresh_summary()
        self.deinterlace_changed.emit(bool(on))

    def _on_color(self, prop: str, value: int, btn: QPushButton) -> None:
        self._update_value_btn(btn, value)
        self._refresh_summary()
        if not self._sliders[prop].signalsBlocked():
            self.color_changed.emit(prop, value)

    def sync_state(
        self,
        *,
        aspect: str | int,
        deinterlace: bool,
        colors: dict[str, int],
    ) -> None:
        """Обновить контролы без повторной отправки сигналов в mpv."""
        norm_a = norm_aspect_value(aspect)
        idx = self.aspect_combo.findData(norm_a)
        target_idx = idx if idx >= 0 else 0
        self.aspect_combo.blockSignals(True)
        self.aspect_combo.setCurrentIndex(target_idx)
        self.aspect_combo.blockSignals(False)
        self._aspect_buttons[target_idx].setChecked(True)

        self.deinterlace_switch.blockSignals(True)
        self.deinterlace_switch.setChecked(bool(deinterlace))
        self.deinterlace_switch.blockSignals(False)
        self._update_deint_label(bool(deinterlace))

        for _title, prop in COLOR_PROPS:
            v = max(-100, min(100, int(colors.get(prop, 0))))
            s = self._sliders[prop]
            s.blockSignals(True)
            s.setValue(v)
            s.blockSignals(False)
            self._update_value_btn(self._labels[prop], v)

        self._refresh_summary()
