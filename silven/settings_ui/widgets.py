"""Общие виджеты и примитивы окна настроек."""
from __future__ import annotations

import random
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QSize, QStandardPaths, Qt, Signal
from PySide6.QtGui import QColor, QImageReader, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, theme
from ..images import IMAGE_ALLOCATION_LIMIT_MB
from ..settings import (
    BACKGROUND_DEFAULT,
    BACKGROUND_FILTER,
    BACKGROUND_NONE,
    Settings,
)
from ..widgets.sliders import AppleSlider
from ..winintegration import reveal_in_explorer


class _ScrollAlign(QObject):
    """Полоса прокрутки съедает место справа — когда она видна, уменьшаем правый
    отступ содержимого на её ширину, чтобы карточки кончались ровно там же,
    где кнопки внизу окна."""

    def __init__(self, scroll: QScrollArea, layout, margin: int = 20):
        super().__init__(scroll)
        self.bar = scroll.verticalScrollBar()
        self.layout = layout
        self.margin = margin
        self.bar.installEventFilter(self)
        self._apply()

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Show, QEvent.Hide):
            self._apply()
        return False

    def _apply(self):
        m = self.layout.contentsMargins()
        right = self.margin - self.bar.width() if self.bar.isVisible() else self.margin
        self.layout.setContentsMargins(m.left(), m.top(), max(right, 0), m.bottom())


def align_with_scrollbar(scroll: QScrollArea, layout, margin: int = 20):
    scroll._align = _ScrollAlign(scroll, layout, margin)  # type: ignore[attr-defined]


class Card(QFrame):
    """Скруглённая группа строк «название — элемент управления»."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(14, 4, 14, 4)
        self.lay.setSpacing(0)
        self._rows = 0

    def add_row(self, label: str, control: QWidget | None = None, hint: str = "") -> QWidget:
        """Строка: подпись (+ серая подсказка под ней) слева, элемент справа.
        Подсказка доступна как row.hint — её можно менять на ходу."""
        if self._rows:
            sep = QFrame(objectName="RowSep")
            self.lay.addWidget(sep)
        self._rows += 1
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 9, 0, 9)
        h.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(1)
        lbl = QLabel(label, objectName="RowLabel")
        lbl.setWordWrap(True)
        text.addWidget(lbl)
        row.hint = None  # type: ignore[attr-defined]
        if hint:
            hl = QLabel(hint, objectName="RowHint")
            hl.setWordWrap(True)
            text.addWidget(hl)
            row.hint = hl  # type: ignore[attr-defined]
        h.addLayout(text, 1)
        if control is not None:
            h.addWidget(control, 0, Qt.AlignVCenter | Qt.AlignRight)
        self.lay.addWidget(row)
        return row


CONTROL_WIDTH = 276


class FolderPicker(QWidget):
    """Кнопки выбора и открытия папки в единой правой колонке; путь передаётся наружу в RowHint."""

    changed = Signal(str)

    def __init__(self, path: str, placeholder: str, title: str, parent=None):
        super().__init__(parent)
        self._title = title
        self._placeholder = placeholder
        self.path = path
        self.setFixedWidth(CONTROL_WIDTH)
        self.change_btn = QPushButton("Change…")
        self.change_btn.clicked.connect(self._choose)
        self.open_btn = QPushButton("Open")
        self.open_btn.clicked.connect(self._open)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        h.addWidget(self.change_btn, 1)
        h.addWidget(self.open_btn, 1)
        self._refresh()

    def display_text(self) -> str:
        return self.path or self._placeholder

    def _refresh(self):
        self.open_btn.setEnabled(bool(self.path) and Path(self.path).is_dir())

    def _choose(self):
        start = self.path or str(Path.home())
        path = QFileDialog.getExistingDirectory(self, self._title, start)
        if path:
            self.path = path
            self._refresh()
            self.changed.emit(self.display_text())

    def _open(self):
        if self.path and Path(self.path).is_dir():
            reveal_in_explorer(Path(self.path))


class BackgroundPicker(QWidget):
    """Фон стартового экрана: миниатюра + «Choose…» / «Default» / «None».
    Ничего не меняет до «Save»: выбор хранится в choice."""

    THUMB = (44, 26)

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        value = settings.start_background
        if value not in (BACKGROUND_DEFAULT, BACKGROUND_NONE) and not Path(value).is_file():
            value = BACKGROUND_DEFAULT  # своя картинка пропала — показывается встроенная
        self.choice = value
        self.setFixedWidth(CONTROL_WIDTH)
        self.thumb = QLabel(objectName="BgThumb")
        self.thumb.setFixedSize(*self.THUMB)
        self.thumb.setAlignment(Qt.AlignCenter)
        choose = QPushButton("Choose…", objectName="CompactBtn")
        choose.clicked.connect(self._choose)
        default = QPushButton("Default", objectName="CompactBtn")
        default.clicked.connect(lambda: self._set(BACKGROUND_DEFAULT))
        none = QPushButton("None", objectName="CompactBtn")
        none.clicked.connect(lambda: self._set(BACKGROUND_NONE))
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        h.addWidget(self.thumb)
        h.addWidget(choose, 1)
        h.addWidget(default, 1)
        h.addWidget(none, 1)
        self._refresh()

    def _set(self, choice: str):
        self.choice = choice
        self._refresh()

    def _choose(self):
        start = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation) or str(Path.home())
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Start screen background",
            start,
            f"{BACKGROUND_FILTER};;All files (*)",
        )
        if not path:
            return
        if QImageReader.allocationLimit() < IMAGE_ALLOCATION_LIMIT_MB:
            QImageReader.setAllocationLimit(IMAGE_ALLOCATION_LIMIT_MB)
        reader = QImageReader(path)
        reader.setDecideFormatFromContent(True)
        size = reader.size()
        if not reader.canRead() or not size.isValid() or size.width() <= 0 or size.height() <= 0:
            QMessageBox.warning(
                self,
                APP_NAME,
                "This file can’t be used as a background: "
                "it isn’t an image in a supported format (JPG, PNG, WebP, BMP).",
            )
            return
        self._set(path)

    _CUSTOM_THUMB_CACHE: dict[tuple[str, int, int, int], QPixmap] = {}

    def _refresh(self):
        if self.choice == BACKGROUND_NONE:
            self.thumb.setPixmap(QPixmap())
            self.thumb.setText("None")
            self.thumb.setToolTip("No background picture")
            return
        if self.choice == BACKGROUND_DEFAULT:  # встроенный фон — магические круги, не картинка
            self.thumb.setText("")
            self.thumb.setPixmap(self._circles_thumb())
            self.thumb.setToolTip("Magic circles (new every launch)")
            return
        path = Path(self.choice)
        w, h = self.THUMB
        ratio = self.devicePixelRatioF()
        tw, th = max(1, round(w * ratio)), max(1, round(h * ratio))
        cache_key = None
        try:
            st = path.stat()
            cache_key = (str(path), st.st_mtime_ns, st.st_size, round(ratio * 100))
        except OSError:
            pass
        cached = self._CUSTOM_THUMB_CACHE.get(cache_key) if cache_key is not None else None
        if cached is not None:
            self.thumb.setText("")
            self.thumb.setPixmap(cached)
            self.thumb.setToolTip(str(path))
            return
        if QImageReader.allocationLimit() < IMAGE_ALLOCATION_LIMIT_MB:
            QImageReader.setAllocationLimit(IMAGE_ALLOCATION_LIMIT_MB)
        reader = QImageReader(str(path))
        reader.setDecideFormatFromContent(True)
        reader.setAutoTransform(True)
        src_size = reader.size()
        if src_size.isValid() and src_size.width() > 0 and src_size.height() > 0:
            scale = max(tw / src_size.width(), th / src_size.height())
            sw = max(tw, round(src_size.width() * scale))
            sh = max(th, round(src_size.height() * scale))
            reader.setScaledSize(QSize(sw, sh))
        img = reader.read()
        if img.isNull():
            self.thumb.setPixmap(QPixmap())
            self.thumb.setText("—")
        else:
            if img.width() != tw or img.height() != th:
                if img.width() < tw or img.height() < th:
                    img = img.scaled(tw, th, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                img = img.copy((img.width() - tw) // 2, (img.height() - th) // 2, tw, th)
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(ratio)
            if cache_key is not None:
                if len(self._CUSTOM_THUMB_CACHE) >= 16:
                    self._CUSTOM_THUMB_CACHE.pop(next(iter(self._CUSTOM_THUMB_CACHE)))
                self._CUSTOM_THUMB_CACHE[cache_key] = pm
            self.thumb.setText("")
            self.thumb.setPixmap(pm)
        self.thumb.setToolTip(str(path))

    _CIRCLES_CACHE: dict[tuple[int, int, str, int], QPixmap] = {}

    def _circles_thumb(self) -> QPixmap:
        """Миниатюра встроенного фона: один магический круг на тёмном фоне миниатюры."""
        w, h = self.THUMB
        ratio = self.devicePixelRatioF()
        key = (w, h, theme.ACCENT, round(ratio * 100))
        cached = self._CIRCLES_CACHE.get(key)
        if cached is not None:
            return cached
        from ..widgets.magic import build, render

        pm = QPixmap(round(w * ratio), round(h * ratio))
        pm.setDevicePixelRatio(ratio)
        pm.fill(Qt.transparent)
        R = h * 0.42
        circle = render(build(random.Random(7), R), R, QColor(theme.ACCENT).lighter(125), ratio)
        side = circle.width() / ratio
        p = QPainter(pm)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.setOpacity(0.85)
        p.drawPixmap(round((w - side) / 2), round((h - side) / 2), circle)
        p.end()
        self._CIRCLES_CACHE[key] = pm
        return pm


class _NoWheelCombo(QComboBox):
    """Выпадающий список без смены значения колесом (чтобы не сбивать при прокрутке настроек)."""

    def wheelEvent(self, e):
        e.ignore()


class _NoWheelSpin(QSpinBox):
    """Числовое поле без смены значения колесом при прокрутке настроек."""

    def wheelEvent(self, e):
        e.ignore()


class _NoWheelDoubleSpin(QDoubleSpinBox):
    """Дробное поле без смены значения колесом при прокрутке настроек."""

    def wheelEvent(self, e):
        e.ignore()


def _combo(items, current) -> QComboBox:
    c = _NoWheelCombo()
    c.setFixedWidth(CONTROL_WIDTH)
    for name, data in items:
        c.addItem(name, data)
    c.setCurrentIndex(max(0, c.findData(current)))
    return c


def _spin(lo, hi, value, suffix) -> QSpinBox:
    s = _NoWheelSpin(minimum=lo, maximum=hi, value=value, suffix=suffix)
    s.setAlignment(Qt.AlignRight)
    s.setFixedWidth(CONTROL_WIDTH)
    return s


def audio_device_combo(backend, saved_id: str) -> _NoWheelCombo:
    from ..sound import audio_output_choices

    cb = _NoWheelCombo()
    cb.setFixedWidth(CONTROL_WIDTH)
    cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
    cb.setMinimumContentsLength(14)
    for dev_id, label in audio_output_choices(backend, saved_id):
        cb.addItem(label, dev_id)
    idx = cb.findData(saved_id)
    cb.setCurrentIndex(max(0, idx))
    cb.setToolTip(cb.currentText())
    cb.currentIndexChanged.connect(lambda: cb.setToolTip(cb.currentText()))
    return cb


# Готовые варианты цветов: (название, цвет)
ACCENT_PRESETS = [
    ("Lavender", "#6e7bf2"),
    ("Sky", "#4fa3f7"),
    ("Mint", "#3fc3a0"),
    ("Rose", "#f0709c"),
    ("Amber", "#f2a33a"),
    ("Silver", "#a9afc2"),
]
TINT_PRESETS = [
    ("Neutral", "#0a0a0e"),
    ("Night", "#0b1024"),
    ("Forest", "#0b1a16"),
    ("Wine", "#1c0c14"),
    ("Mist", "#3a3e4a"),
]
PANEL_PRESETS = [
    ("Graphite", "#1e1e22"),
    ("Midnight", "#1a1f33"),
    ("Moss", "#1a2622"),
    ("Plum", "#2a1c27"),
    ("Black", "#0c0c0e"),
]


class Swatch(QToolButton):
    """Кружок цвета. Отмеченный — с белым кольцом; custom — с «+» поверх."""

    def __init__(self, color: str, tip: str, custom: bool = False, parent=None):
        super().__init__(parent)
        self.color = color
        self.custom = custom
        self.setCheckable(True)
        self.setToolTip(tip)
        self.setFixedSize(24, 24)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = QPointF(self.width() / 2, self.height() / 2)
        if self.isChecked() or self.underMouse():
            p.setPen(QPen(QColor(255, 255, 255, 255 if self.isChecked() else 110), 1.6))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(c, 10.6, 10.6)
        p.setPen(QPen(QColor(255, 255, 255, 70), 1))
        p.setBrush(QColor(self.color))
        p.drawEllipse(c, 7.6, 7.6)
        if self.custom:  # «свой цвет»: значок плюса
            col = QColor(self.color)
            light = (col.red() * 299 + col.green() * 587 + col.blue() * 114) / 1000 > 150
            p.setPen(QPen(QColor("#111" if light else "#fff"), 1.6, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(c.x() - 3.5, c.y()), QPointF(c.x() + 3.5, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 3.5), QPointF(c.x(), c.y() + 3.5))
        p.end()


class ColorPicker(QWidget):
    """Ряд готовых цветов и кружок «свой цвет…» (открывает выбор цвета)."""

    changed = Signal(str)

    def __init__(self, presets, current: str, title: str, parent=None):
        super().__init__(parent)
        self.title = title
        self.presets = presets
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = []
        for name, color in presets:
            b = Swatch(color, name)
            b.clicked.connect(lambda _=False, c=color: self._pick(c))
            self.group.addButton(b)
            self.buttons.append(b)
            lay.addWidget(b)
        self.custom = Swatch(current, "Custom color…", custom=True)
        self.custom.clicked.connect(self._choose)
        self.group.addButton(self.custom)
        lay.addWidget(self.custom)
        self.set_color(current)

    def set_color(self, color: str):
        self.color = QColor(color).name()
        for b in self.buttons:
            if QColor(b.color).name() == self.color:
                b.setChecked(True)
                break
        else:
            self.custom.color = self.color
            self.custom.setChecked(True)
        self.custom.update()

    def _pick(self, color: str):
        self.set_color(color)
        self.changed.emit(self.color)

    def _choose(self):
        was = self.color
        c = QColorDialog.getColor(QColor(was), self.window(), self.title)
        if c.isValid():
            self.custom.color = c.name()
            self._pick(c.name())
        else:
            self.set_color(was)  # отмена — возвращаем отметку на прежний кружок


class PercentSlider(QWidget):
    """Горизонтальный ползунок с процентами справа."""

    changed = Signal(float)

    def __init__(self, lo: int, hi: int, value: float, parent=None):
        super().__init__(parent)
        self.setFixedWidth(CONTROL_WIDTH)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.slider = AppleSlider(track=4, fill=theme.ACCENT)
        self.slider.setRange(lo, hi)
        self.label = QLabel(objectName="RowHint")
        self.label.setFixedWidth(36)
        self.label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.label)
        self.slider.valueChanged.connect(self._moved)
        self.set_value(value)

    def value(self) -> float:
        return self.slider.value() / 100

    def set_value(self, value: float):
        self.slider.blockSignals(True)
        self.slider.setValue(round(value * 100))
        self.slider.blockSignals(False)
        self.label.setText(f"{self.slider.value()}%")

    def set_fill(self, color: str):
        self.slider._fill = QColor(color)
        self.slider.update()

    def _moved(self, v: int):
        self.label.setText(f"{v}%")
        self.changed.emit(v / 100)
