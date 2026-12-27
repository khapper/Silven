"""Окно настроек в духе macOS и его виджеты."""
from __future__ import annotations

import os
import random
import sys
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPointF, QSize, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QImageReader, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QColorDialog,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME, media, theme
from .cache import LIMITS
from .storage_ui import StoragePanel
from . import winintegration as wi
from .paths import LIB_DIR
from .settings import (
    BACKGROUND_DEFAULT,
    BACKGROUND_FILTER,
    BACKGROUND_NONE,
    CODEC_CHOICES,
    CODEC_HINTS,
    FIT_AUDIO,
    FIT_FPS,
    FIT_PRIORITY,
    FIT_PRIORITY_HINTS,
    FIT_SPEED,
    FIT_SPEED_HINTS,
    PRESET_HINTS,
    PRESETS,
    QUALITY,
    QUALITY_HINTS,
    SEGMENT_SPEEDS,
    SIZE_LIMIT_NOTE,
    Settings,
    default_screenshots_dir,
)
from .titlebar import attach_window_chrome, sync_titlebar_on_show
from .widgets.common import Switch, apply_tooltip_policy, set_prop
from .widgets.sliders import AppleSlider
from .winintegration import reveal_in_explorer


# ==========================================================================
# Элементы окна настроек
# ==========================================================================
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
    scroll._align = _ScrollAlign(scroll, layout, margin)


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
        row.hint = None
        if hint:
            hl = QLabel(hint, objectName="RowHint")
            hl.setWordWrap(True)
            text.addWidget(hl)
            row.hint = hl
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
        if QImage(path).isNull():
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
        reader = QImageReader(str(path))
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
        from .widgets.magic import build, render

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


class SettingsDialog(QDialog):
    MODES = ("general", "video", "audio", "photo")
    _SECTION_TITLES = {
        "general": "General",
        "video": "Video",
        "audio": "Audio",
        "photo": "Photo",
    }
    _update_checked = Signal(object, object)

    def __init__(self, settings: Settings, parent=None, *, mode: str = "video"):
        super().__init__(parent)
        self.s = settings
        self._initial_mode = mode if mode in self.MODES else "video"
        self.mode = self._initial_mode
        self.setObjectName("SettingsDialog")
        from . import __version__

        self._version = __version__
        self._video_encoders_started = False
        self.resize(700, 740)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=settings.window_frame_mode,
            title=self._title_for(self.mode),
            translucent=False,
            accept_drops=False,
            init_attrs=False,
            mode="compact",
            animations=lambda: settings.animations,
        )
        self._titlebar.compact_bar.min_btn.hide()
        self._titlebar.compact_bar.max_btn.hide()
        self._titlebar.compact_bar._on_toggle_max = lambda: None

        # Строим отдельные страницы для каждого раздела: General (Appearance + System),
        # Video, Audio, Photo (последние три — с собственной вкладкой Shortcuts).
        self._scrolls: dict[str, QScrollArea] = {}
        self._mode_stacks: dict[str, QStackedWidget] = {}
        self.shortcuts_pages: dict[str, ShortcutsPage] = {}
        self._initial_bindings: dict[str, dict[str, list[str]]] = {}

        general_scroll, general_col = self._make_scroll_page()
        self._build_appearance_section(self._add_section(general_col, "Appearance"), settings)
        self._build_player_section(self._add_section(general_col, "System"), settings)
        storage = self._add_section(general_col, "Storage")
        limits = [("Auto" if n == 0 else "1 GB" if n == 1024 else f"{n} MB", n) for n in LIMITS]
        self.storage = StoragePanel(_combo(limits, settings.cache_limit_mb), general_scroll)
        storage.lay.addWidget(self.storage)
        general_col.addStretch(1)
        self._scrolls["general"] = general_scroll

        video_scroll, video_col = self._make_scroll_page()
        self._build_controls_section(self._add_section(video_col, "Playback & Controls"), settings)
        self._build_clips_section(self._add_section(video_col, "Saving clips"), settings)
        self._build_compress_section(self._add_section(video_col, "Compressing to a size limit"), settings)
        self._build_slow_section(self._add_section(video_col, "Speed segments"), settings)
        self._build_screenshots_section(self._add_section(video_col, "Screenshots"), settings)
        video_col.addStretch(1)
        self._scrolls["video"] = video_scroll

        audio_scroll, audio_col = self._make_scroll_page()
        self._build_audio_section(self._add_section(audio_col, "Audio playback"), settings)
        self._build_audio_display_section(self._add_section(audio_col, "Animations & Live Info"), settings)
        audio_col.addStretch(1)
        self._scrolls["audio"] = audio_scroll

        photo_scroll, photo_col = self._make_scroll_page()
        self._build_photo_section(self._add_section(photo_col, "Photo viewing & saving"), settings)
        photo_col.addStretch(1)
        self._scrolls["photo"] = photo_scroll

        # Общий шаг громкости колесом на вкладках Video и Audio синхронизируется в обе стороны.
        self.video_wheel.valueChanged.connect(lambda v: self._sync_wheel(self.audio_wheel, v))
        self.audio_wheel.valueChanged.connect(lambda v: self._sync_wheel(self.video_wheel, v))

        self.section_stack = QStackedWidget()
        for m in self.MODES:
            stack = QStackedWidget()
            stack.setContentsMargins(0, 0, 8, 0)
            stack.addWidget(self._scrolls[m])
            if m in ("video", "audio", "photo"):
                sp = ShortcutsPage(mode=m)
                self.shortcuts_pages[m] = sp
                self._initial_bindings[m] = {k: list(v) for k, v in sp.bindings.items()}
                stack.addWidget(sp)
            self._mode_stacks[m] = stack
            self.section_stack.addWidget(stack)

        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        done = QPushButton("Done")
        done.setProperty("primary", True)
        done.setDefault(True)
        done.clicked.connect(self._save)
        self._done_btn = done

        footer = QFrame(objectName="SettingsFooter")
        buttons = QHBoxLayout(footer)
        buttons.setContentsMargins(20, 12, 20, 14)
        buttons.setSpacing(10)
        credit = QLabel("Created by a.khapper & AI", objectName="Credit")
        buttons.addWidget(credit, 0, Qt.AlignVCenter)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(done)
        for b in (cancel, done):
            b.setMinimumWidth(96)

        # Верхний переключатель разделов: General | Video | Audio | Photo
        section_bar = QHBoxLayout()
        section_bar.setContentsMargins(20, 12, 20, 4)
        section_bar.addStretch(1)
        sec_seg = QWidget(objectName="Segmented")
        sec_seg.setAttribute(Qt.WA_StyledBackground)
        sec_h = QHBoxLayout(sec_seg)
        sec_h.setContentsMargins(2, 2, 2, 2)
        sec_h.setSpacing(2)
        self.section_group = QButtonGroup(self)
        self._section_buttons: dict[str, QPushButton] = {}
        for i, m in enumerate(self.MODES):
            b = QPushButton(self._SECTION_TITLES[m], objectName="SegmentButton")
            b.setCheckable(True)
            b.setChecked(m == self.mode)
            b.setFocusPolicy(Qt.NoFocus)
            b.setMinimumWidth(96)
            self.section_group.addButton(b, i)
            self._section_buttons[m] = b
            sec_h.addWidget(b)
        self.section_group.idClicked.connect(lambda idx: self.set_section(self.MODES[idx]))
        section_bar.addWidget(sec_seg)
        section_bar.addStretch(1)

        # Подпереключатель Settings | Shortcuts (виден на Video / Audio / Photo)
        self.subtabs_wrap = QWidget()
        sub_row = QHBoxLayout(self.subtabs_wrap)
        sub_row.setContentsMargins(20, 4, 20, 4)
        sub_row.addStretch(1)
        sub_seg = QWidget(objectName="SubSegmented")
        sub_seg.setAttribute(Qt.WA_StyledBackground)
        sub_h = QHBoxLayout(sub_seg)
        sub_h.setContentsMargins(2, 2, 2, 2)
        sub_h.setSpacing(2)
        self.tab_group = QButtonGroup(self)
        for i, name in enumerate(("Settings", "Shortcuts")):
            b = QPushButton(name, objectName="SegmentButton")
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setFocusPolicy(Qt.NoFocus)
            b.setMinimumWidth(104)
            self.tab_group.addButton(b, i)
            sub_h.addWidget(b)
        self.tab_group.idClicked.connect(self._switch_tab)
        sub_row.addWidget(sub_seg)
        sub_row.addStretch(1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._titlebar.compact_bar)
        lay.addLayout(section_bar)
        lay.addWidget(self.subtabs_wrap)
        lay.addWidget(self.section_stack, 1)
        lay.addWidget(footer)

        self.set_section(self.mode)

    @staticmethod
    def _make_scroll_page() -> tuple[QScrollArea, QVBoxLayout]:
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(20, 8, 20, 18)
        col.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        scroll.setFrameShape(QFrame.NoFrame)
        align_with_scrollbar(scroll, col)
        return scroll, col

    @staticmethod
    def _sync_wheel(target: QSpinBox, value: int) -> None:
        if target.value() != value:
            target.blockSignals(True)
            target.setValue(value)
            target.blockSignals(False)

    @property
    def wheel(self) -> QSpinBox:
        return self.audio_wheel if self.mode == "audio" else self.video_wheel

    @property
    def pages(self) -> QStackedWidget:
        return self._mode_stacks[self.mode]

    @property
    def general_scroll(self) -> QScrollArea:
        return self._scrolls[self.mode]

    @property
    def shortcuts_page(self) -> ShortcutsPage:
        return self.shortcuts_pages.get(self.mode, self.shortcuts_pages["video"])

    def _title_for(self, mode: str) -> str:
        return f"Settings — {self._SECTION_TITLES.get(mode, 'Video')}  ·  v{self._version}"

    def set_section(self, mode: str) -> None:
        if mode not in self.MODES:
            return
        self.mode = mode
        btn = self._section_buttons.get(mode)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        stack = self._mode_stacks[mode]
        self.section_stack.setCurrentWidget(stack)
        self.setWindowTitle(self._title_for(mode))
        has_subtabs = mode in ("video", "audio", "photo")
        self.subtabs_wrap.setVisible(has_subtabs)
        if has_subtabs:
            idx = stack.currentIndex()
            sub_btn = self.tab_group.button(idx)
            if sub_btn is not None:
                sub_btn.setChecked(True)
            if idx == 1:
                self.shortcuts_pages[mode].ensure_built()
        if mode == "video":
            self._ensure_video_encoders_ready()

    def _ensure_video_encoders_ready(self) -> None:
        if self._video_encoders_started:
            return
        self._video_encoders_started = True
        self.encoder_choices.changed.connect(self._sync_done_enabled)
        self.encoder_choices.refresh()
        self._sync_done_enabled()

    def _sync_done_enabled(self) -> None:
        self._done_btn.setEnabled(
            not self._video_encoders_started
            or self.encoder_choices.valid
            or self.encoder_choices.scan_failed
        )

    def _switch_tab(self, index: int) -> None:
        if self.mode not in ("video", "audio", "photo"):
            return
        if index == 1:
            self.shortcuts_pages[self.mode].ensure_built()
        self._mode_stacks[self.mode].setCurrentIndex(index)
        sub_btn = self.tab_group.button(index)
        if sub_btn is not None and not sub_btn.isChecked():
            sub_btn.setChecked(True)

    def showEvent(self, e):
        super().showEvent(e)
        sync_titlebar_on_show(self)

    def nativeEvent(self, event_type, message):
        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            handled, res = tb.handle_native_event(event_type, message)
            if handled:
                return True, res
        return super().nativeEvent(event_type, message)

    @staticmethod
    def _add_section(col: QVBoxLayout, title: str) -> Card:
        if col.count():
            col.addSpacing(14)
        col.addWidget(QLabel(title.upper(), objectName="SectionTitle"))
        card = Card()
        col.addWidget(card)
        return card

    # --- секции вкладки General -----------------------------------------------
    @staticmethod
    def _audio_device_combo(backend, saved_id: str) -> _NoWheelCombo:
        from .sound import audio_output_choices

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

    def _mpv_audio_backend(self, preferred: str):
        """Найти живой экземпляр libmpv (player или engine) для списка аудиоустройств."""
        parent = self.parent()
        first = getattr(parent, preferred, None)
        if first is not None:
            return first
        other = "engine" if preferred == "player" else "player"
        second = getattr(parent, other, None)
        if second is not None:
            return second
        app = QApplication.instance()
        host = getattr(app, "_silven_resident_host", None) if app is not None else None
        if host is None:
            return None
        vwin = getattr(host, "_video_win", None)
        if vwin is not None and getattr(vwin, "player", None) is not None:
            return vwin.player
        aapp = getattr(host, "_audio_app", None)
        awin = getattr(aapp, "window", None) if aapp is not None else None
        if awin is not None and getattr(awin, "engine", None) is not None:
            return awin.engine
        return None

    def _build_controls_section(self, card: Card, settings: Settings):
        from .settings import HWDEC_CHOICES
        from .sound import VIDEO_SOUND

        self.video_sound = _combo(VIDEO_SOUND, settings.video_sound)
        self.video_hwdec = _combo(HWDEC_CHOICES, settings.video_hwdec)
        self.video_audio_device = self._audio_device_combo(
            self._mpv_audio_backend("player"), settings.video_audio_device,
        )
        self.video_audio_exclusive = Switch(settings.video_audio_exclusive)
        self.video_wheel = _spin(1, 25, settings.wheel_volume_step, " %")
        self.keys = _spin(1, 25, settings.key_volume_step, " %")
        self.seek = _NoWheelDoubleSpin(
            minimum=0.5,
            maximum=120,
            singleStep=0.5,
            suffix=" s",
            decimals=1,
            value=settings.seek_step,
        )
        self.seek.setAlignment(Qt.AlignRight)
        self.seek.setFixedWidth(CONTROL_WIDTH)
        self.video_resume_playback = Switch(settings.video_resume_playback)
        self.video_fit_window = Switch(settings.video_fit_window)
        self.video_lock_aspect = Switch(settings.video_lock_aspect)
        self.video_autohide_bar = Switch(settings.video_autohide_bar)
        self.show_osd = Switch(settings.show_osd)

        card.add_row("Playback sound", self.video_sound)
        card.add_row("Audio output", self.video_audio_device, "Separate output device for video playback")
        if wi.IS_WIN:
            card.add_row(
                "WASAPI exclusive mode",
                self.video_audio_exclusive,
                "Bypass Windows mixer for lower latency (mutes other apps while playing)",
            )
        card.add_row("Volume with mouse wheel", self.video_wheel, "Step per wheel notch")
        card.add_row("Volume with ↑ ↓ keys", self.keys)
        card.add_row("Seek with ← → keys", self.seek, "Shift — 1 s, Ctrl — 60 s")
        card.add_row(
            "Resume playback position",
            self.video_resume_playback,
            "Continue the last video and Video Queue branches where you left off",
        )
        card.add_row(
            "Resize window to video",
            self.video_fit_window,
            "Scale the window to fit each opened video (up to screen size)",
        )
        card.add_row(
            "Lock window aspect ratio",
            self.video_lock_aspect,
            "Keep the window proportional to the video so resizing adds no black bars",
        )
        card.add_row(
            "Auto-hide bottom bar",
            self.video_autohide_bar,
            "Show controls over the video when hovering near the bottom",
        )
        card.add_row(
            "Show on-screen notifications (OSD)",
            self.show_osd,
            "Brief status messages over the video (volume, seek, speed, edits)",
        )
        card.add_row(
            "Hardware decoding",
            self.video_hwdec,
            "Switch to Copy-back or Off if playback stutters or shows artifacts",
        )

    def _build_clips_section(self, card: Card, settings: Settings):
        self.clips = FolderPicker(
            settings.clips_dir,
            "Not set — will ask on first save",
            "Folder for clips",
        )
        self.auto_number = Switch(settings.auto_number)
        self.reveal = Switch(settings.reveal_after_save)
        self.quality = _combo(QUALITY, settings.crf)
        self.preset = _combo(PRESETS, settings.preset)
        self.fast_trim = Switch(settings.fast_trim)
        self.confirm = Switch(settings.confirm_replace)
        clips_row = card.add_row("Folder", self.clips, self.clips.display_text())
        self.clips.changed.connect(clips_row.hint.setText)
        card.add_row(
            "Number files in order",
            self.auto_number,
            "1.mp4, 2.mp4, 3.mp4 … — next number after the largest one in the folder",
        )
        card.add_row("Show file after saving", self.reveal)
        q_row = card.add_row("Quality", self.quality, " ")
        p_row = card.add_row("Encoding speed", self.preset, " ")

        def explain():
            q_row.hint.setText(QUALITY_HINTS.get(self.quality.currentData(), "") + SIZE_LIMIT_NOTE)
            p_row.hint.setText(PRESET_HINTS.get(self.preset.currentData(), ""))

        self.quality.currentIndexChanged.connect(explain)
        self.preset.currentIndexChanged.connect(explain)
        explain()

        from .export import ffmpeg_graph
        from .export.model import ENCODERS, ENCODER_CHOICES, HARDWARE_ENCODERS
        from .widgets.encoderchoices import EncoderChoices

        self.codec = _combo(CODEC_CHOICES, settings.codec)
        ffmpeg = media.find_ffmpeg(LIB_DIR)

        def apply_codecs(available):
            if not available:
                return
            for index in range(self.codec.count()):
                codec = self.codec.itemData(index)
                supported = available.intersection(ENCODERS[codec]) or any(
                    name in HARDWARE_ENCODERS and name.startswith(f"{codec}_") for name in available
                )
                self.codec.model().item(index).setEnabled(bool(supported))
            if not self.codec.model().item(self.codec.currentIndex()).isEnabled():
                for index in range(self.codec.count()):
                    if self.codec.model().item(index).isEnabled():
                        self.codec.setCurrentIndex(index)
                        break

        initial_available = None
        if ffmpeg:
            if not hasattr(ffmpeg_graph.available_encoders, "cache_info"):
                initial_available = ffmpeg_graph.available_encoders(ffmpeg)
                apply_codecs(initial_available)
            else:
                cached = ffmpeg_graph.cached_available_encoders(ffmpeg)
                if cached is not None:
                    initial_available = cached
                    apply_codecs(cached)
        codec_row = card.add_row("Video codec", self.codec, " ")
        self.codec.currentIndexChanged.connect(
            lambda: codec_row.hint.setText(
                CODEC_HINTS.get(self.codec.currentData(), "")
            )
        )
        self.codec.currentIndexChanged.emit(self.codec.currentIndex())
        self.h264_encoder = _combo(ENCODER_CHOICES, settings.h264_encoder)
        encoder_row = card.add_row("Video encoder", self.h264_encoder, " ")
        self.export_ten_bit = Switch(settings.export_ten_bit)
        card.add_row("10-bit color", self.export_ten_bit, "Available for H.265 and AV1")
        self.encoder_choices = EncoderChoices(
            ffmpeg, self.codec, self.h264_encoder, self.export_ten_bit, encoder_row.hint,
            initial_available=initial_available,
        )
        self.encoder_choices.available_ready.connect(apply_codecs)
        card.add_row(
            "Trim without re-encoding",
            self.fast_trim,
            "Instant and lossless when nothing else changes, but cuts snap to keyframes",
        )
        card.add_row("Ask before “Replace original”", self.confirm)

    def _build_compress_section(self, card: Card, settings: Settings):
        self.fit_priority = _combo(FIT_PRIORITY, settings.fit_priority)
        self.fit_fps = _combo(FIT_FPS, settings.fit_fps)
        self.fit_speed = _combo(FIT_SPEED, settings.fit_speed)
        self.fit_single_pass = Switch(settings.fit_single_pass)
        self.fit_audio = _combo(FIT_AUDIO, settings.fit_audio_kbps)
        pr_row = card.add_row("When the limit is tight, keep", self.fit_priority, " ")
        card.add_row("Frame rate", self.fit_fps)
        sp_row = card.add_row("Encoding speed", self.fit_speed, " ")
        card.add_row("Single-pass H.264 (CPU)", self.fit_single_pass,
                     "Faster with a size limit. Two passes typically use more of the available budget.")
        card.add_row(
            "Audio, per track",
            self.fit_audio,
            "If the file still comes out bigger than the limit, it is encoded once more",
        )

        def explain_fit():
            pr_row.hint.setText(FIT_PRIORITY_HINTS.get(self.fit_priority.currentData(), ""))
            sp_row.hint.setText(FIT_SPEED_HINTS.get(self.fit_speed.currentData(), ""))

        self.fit_priority.currentIndexChanged.connect(explain_fit)
        self.fit_speed.currentIndexChanged.connect(explain_fit)
        explain_fit()

    def _build_slow_section(self, card: Card, settings: Settings):
        self.slow_speed = _combo([(f"{sp:g}×", sp) for sp in SEGMENT_SPEEDS], settings.slow_speed)
        self.slow_audio = _combo(
            [("Slow down (pitch preserved)", "stretch"), ("Silence", "mute")],
            settings.slow_audio,
        )
        card.add_row("Default speed for a new segment", self.slow_speed)
        card.add_row("Audio in slow-motion segments", self.slow_audio)

    def _build_screenshots_section(self, card: Card, settings: Settings):
        self.shots = FolderPicker(
            settings.screenshots_dir,
            str(default_screenshots_dir()),
            "Folder for screenshots",
        )
        self.shot_format = _combo(
            [("PNG — lossless", "png"), ("JPEG — smaller", "jpg")],
            settings.screenshot_format,
        )
        shots_row = card.add_row("Folder", self.shots, self.shots.display_text())
        self.shots.changed.connect(shots_row.hint.setText)
        card.add_row("Format", self.shot_format, "Take a screenshot with S or the camera button")

    def _build_audio_section(self, card: Card, settings: Settings) -> None:
        from .sound import REPLAY_GAIN

        self.replaygain = _combo(REPLAY_GAIN, settings.audio_replaygain)
        self.audio_device = self._audio_device_combo(
            self._mpv_audio_backend("engine"), settings.audio_device,
        )
        self.audio_exclusive = Switch(settings.audio_exclusive)
        self.audio_wheel = _spin(1, 25, settings.wheel_volume_step, " %")
        self.audio_start_paused = Switch(settings.audio_start_paused)
        self.audio_resume_playback = Switch(settings.audio_resume_playback)
        self.audio_large_cover = Switch(settings.audio_large_cover)
        self.audio_dynamic_accent = Switch(settings.audio_dynamic_accent)
        self.audio_show_album = Switch(settings.audio_show_album)
        self.audio_folder_cover = Switch(settings.audio_folder_cover)
        self.audio_saved_playlists = Switch(settings.audio_saved_playlists)
        self.audio_autohide_scrollbar = Switch(settings.audio_autohide_scrollbar)

        card.add_row("Normalize volume", self.replaygain, "Analyzes untagged tracks individually in the background")
        card.add_row("Audio output", self.audio_device, "Separate output device for music playback")
        if wi.IS_WIN:
            card.add_row(
                "WASAPI exclusive mode",
                self.audio_exclusive,
                "Bypass Windows mixer for direct output (mutes other apps while playing)",
            )
        card.add_row("Wheel volume step", self.audio_wheel, "Per mouse wheel notch")
        card.add_row(
            "Start paused on player launch",
            self.audio_start_paused,
            "Pause the restored track when opening the audio player directly",
        )
        card.add_row(
            "Resume last track position",
            self.audio_resume_playback,
            "Continue the last audio track from where you closed the player",
        )
        card.add_row("Show large cover", self.audio_large_cover, "Hide the cover to reduce the window height")
        card.add_row(
            "Dynamic accent from cover",
            self.audio_dynamic_accent,
            "Tint active audio controls, queue highlight, and mini-player progress from the track cover",
        )
        card.add_row(
            "Show album name",
            self.audio_show_album,
            "Show album after the artist name under the track title",
        )
        card.add_row(
            "Folder cover fallback",
            self.audio_folder_cover,
            "Use cover.jpg / folder.jpg if track tags have no embedded art",
        )
        card.add_row("Saved playlists", self.audio_saved_playlists,
                     "Create named playlists from tracks in different folders")
        card.add_row(
            "Auto-hide scrollbar",
            self.audio_autohide_scrollbar,
            "Align track cards with the search bar and fade scrollbar in when scrolling",
        )
        if wi.IS_WIN:
            self.audio_windows_media_controls = Switch(settings.audio_windows_media_controls)
            card.add_row("Windows media controls", self.audio_windows_media_controls,
                         "Show the current track in Windows and support media keys on headsets and keyboards")

    def _build_audio_display_section(self, card: Card, settings: Settings) -> None:
        from .marquee import MARQUEE_FPS_CHOICES

        self.audio_marquee = Switch(settings.audio_marquee)
        self.audio_queue_marquee = Switch(settings.audio_queue_marquee)
        self.audio_marquee_fps = _combo(
            [(f"{fps} fps", fps) for fps in MARQUEE_FPS_CHOICES],
            settings.audio_marquee_fps,
        )
        self.audio_live_bitrate = Switch(settings.audio_live_bitrate)

        card.add_row(
            "Scroll track title",
            self.audio_marquee,
            "Scroll long track names under the cover, in the audio title bar, and mini player (requires Animations)",
        )
        card.add_row(
            "Scroll queue & playlist tracks",
            self.audio_queue_marquee,
            "Scroll long names on the current and hovered track rows (requires Animations)",
        )
        card.add_row(
            "Scrolling frame rate",
            self.audio_marquee_fps,
            "Higher FPS looks smoother and uses slightly more CPU while text is scrolling",
        )
        card.add_row(
            "Live bitrate (kbps)",
            self.audio_live_bitrate,
            "Poll real-time bitrate from mpv every second while playing instead of showing the track average",
        )

    def _build_photo_section(self, card: Card, settings: Settings) -> None:
        self.photo_loop = Switch(settings.photo_loop)
        self.photo_sort = _combo(
            [
                ("Name (natural)", "name"),
                ("Modified date", "mtime"),
                ("File size", "size"),
            ],
            settings.photo_sort,
        )
        self.photo_jpeg_quality = PercentSlider(70, 100, settings.photo_jpeg_quality / 100.0)
        self.photo_pure_fullscreen = Switch(settings.photo_pure_fullscreen)
        self.photo_drop_as_layer = Switch(settings.photo_drop_as_layer)
        self.photo_fit_window = Switch(settings.photo_fit_window)
        self.photo_lock_aspect = Switch(settings.photo_lock_aspect)
        self.photo_drag_window = Switch(settings.photo_drag_window)
        self.photo_autohide_bar = Switch(settings.photo_autohide_bar)
        card.add_row(
            "Loop folder navigation",
            self.photo_loop,
            "Wrap around from the last photo to the first (and back)",
        )
        card.add_row("Folder sort order", self.photo_sort, "Order when stepping through photos")
        card.add_row(
            "Resize window to image",
            self.photo_fit_window,
            "Scale the window to fit each opened photo (up to screen size)",
        )
        card.add_row(
            "Lock window aspect ratio",
            self.photo_lock_aspect,
            "Keep the window proportional to the photo while resizing",
        )
        card.add_row(
            "Drag window by photo",
            self.photo_drag_window,
            "Move the window by dragging the image when it fits in the window",
        )
        card.add_row(
            "Auto-hide bottom bar",
            self.photo_autohide_bar,
            "Fade out controls when idle and reveal on bottom hover",
        )
        card.add_row("JPEG save quality", self.photo_jpeg_quality, "Quality for cropped / rotated copies")
        card.add_row(
            "Scale to full screen in Pure mode",
            self.photo_pure_fullscreen,
            "Off keeps the photo in place without moving or scaling",
        )
        card.add_row(
            "Drop image as Layer 2",
            self.photo_drop_as_layer,
            "Drag & drop overlays a picture on top instead of opening it separately (Shift+Drop always overlays)",
        )

    @staticmethod
    def _glass_hint_for(scope: str) -> str:
        if scope in ("audio", "photo"):
            return "Blurred desktop behind the window. Takes effect immediately."
        return "Blurred desktop behind the panels. Video takes effect after restarting the player."

    def _build_appearance_section(self, card: Card, settings: Settings):
        self._look_orig: dict[str, dict] = {m: dict(settings.look(m)) for m in ("video", "audio", "photo")}
        self._look_edits: dict[str, dict] = {m: dict(self._look_orig[m]) for m in ("video", "audio", "photo")}
        self._glass_orig: dict[str, bool] = {m: settings.is_glass(m) for m in ("video", "audio", "photo")}
        self._glass_edits: dict[str, bool] = dict(self._glass_orig)
        self._look_scope_val = "all" if self._initial_mode == "general" else self._initial_mode
        base_mode = "video" if self._look_scope_val == "all" else self._look_scope_val

        self.look_scope = _combo(
            [
                ("All modes", "all"),
                ("Video", "video"),
                ("Audio", "audio"),
                ("Photo", "photo"),
            ],
            self._look_scope_val,
        )
        card.add_row(
            "Transparency profile",
            self.look_scope,
            "Apply glass and opacity to all modes or customize a single player",
        )
        self.glass = Switch(self._glass_edits[base_mode])
        self._glass_row = card.add_row("Translucent window", self.glass, self._glass_hint_for(self._look_scope_val))
        self.window_frame_mode = _combo(
            [
                ("Classic borderless (0px)", "legacy"),
                ("Smooth resize (1px native frame)", "native_1px"),
                ("Windows title bar (opaque, alpha)", "system"),
            ],
            settings.window_frame_mode,
        )
        card.add_row(
            "Window frame mode",
            self.window_frame_mode,
            "Applies to all modes after restart. Windows title bars disable window transparency.",
        )
        self.animations = Switch(settings.animations)
        card.add_row(
            "Animations",
            self.animations,
            "Master switch for UI fades, transitions, background motion, and scrolling titles across all modes",
        )
        self.show_tooltips = Switch(settings.show_tooltips)
        card.add_row(
            "Show tooltips",
            self.show_tooltips,
            "Hover hints on buttons and controls across all modes",
        )
        self.background = BackgroundPicker(settings)
        card.add_row(
            "Start screen background",
            self.background,
            "Your own picture is copied into the program’s folder, so it stays "
            "even if the original is moved or deleted",
        )
        self._look0 = dict(self._look_orig[base_mode])  # что вернуть при «Cancel»
        look = self._look0
        self._applied_look = dict(look)
        self.accent = ColorPicker(ACCENT_PRESETS, look["accent"], "Accent color")
        self.tint = ColorPicker(TINT_PRESETS, look["tint"], "Background tint")
        self.panel = ColorPicker(PANEL_PRESETS, look["panel"], "Panel color")
        self.tint_alpha = PercentSlider(20, 100, look["tint_alpha"])
        self.panel_alpha = PercentSlider(50, 100, look["panel_alpha"])
        self._scope_loaded = (
            self.glass.isChecked(),
            self.tint_alpha.value(),
            self.panel_alpha.value(),
        )
        card.add_row("Accent color", self.accent, "Buttons, highlights and sliders")
        card.add_row("Panel color", self.panel)
        self._alpha_rows = [
            card.add_row("Panel opacity", self.panel_alpha, "Lower — more of the desktop shows through"),
            card.add_row("Background tint", self.tint, "Color laid over the blurred desktop"),
            card.add_row(
                "Background opacity",
                self.tint_alpha,
                "How much the tint covers the desktop behind the window and photos",
            ),
        ]
        reset = QPushButton("Reset appearance")
        reset.setProperty("flat", True)
        reset.clicked.connect(self._reset_look)
        card.add_row("", reset)
        for w in (self.accent, self.tint, self.panel):
            w.changed.connect(self._schedule_preview)
        for w in (self.tint_alpha, self.panel_alpha):
            w.changed.connect(self._schedule_preview)
        self.look_scope.currentIndexChanged.connect(self._on_look_scope_changed)
        self.window_frame_mode.currentIndexChanged.connect(self._update_alpha_rows)
        self.glass.toggled.connect(self._update_alpha_rows)
        self._update_alpha_rows()
        # Предпросмотр на лету; при перетаскивании ползунка — не чаще ~15 раз в секунду
        self._preview_timer = QTimer(self, singleShot=True, interval=60)
        self._preview_timer.timeout.connect(self._preview)

    def _build_player_section(self, card: Card, settings: Settings):
        self.single = Switch(settings.single_instance)
        card.add_row(
            "Open files in the running window",
            self.single,
            "Double-clicking a video won’t spawn new windows",
        )
        self.warmup = Switch(settings.background_warmup)
        card.add_row(
            "Start in background with Windows",
            self.warmup,
            "Keeps a lightweight process with tray icon warm in the background for instant launch",
        )
        self.default_status = QLabel()
        self.default_status.setFixedWidth(CONTROL_WIDTH)
        self.default_status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.default_btn = QPushButton()
        self.default_btn.clicked.connect(self._make_default)
        self.unregister_btn = QPushButton("Remove")
        self.unregister_btn.clicked.connect(self._unregister)
        box = QWidget()
        box.setFixedWidth(CONTROL_WIDTH)
        bh = QHBoxLayout(box)
        bh.setContentsMargins(0, 0, 0, 0)
        bh.setSpacing(6)
        bh.addWidget(self.unregister_btn, 1)
        bh.addWidget(self.default_btn, 1)
        hint = "Windows asks you to confirm in Settings — that’s how it protects default apps."
        if not getattr(sys, "frozen", False):
            hint += f" Best done from the installed {APP_NAME}.exe, so the path won’t change."
        card.add_row("Default media player", box, hint)
        card.add_row("Status", self.default_status)
        if wi.IS_WIN:
            sc_box = QWidget()
            sc_box.setFixedWidth(CONTROL_WIDTH)
            sc_h = QHBoxLayout(sc_box)
            sc_h.setContentsMargins(0, 0, 0, 0)
            sc_h.setSpacing(6)
            for sc_mode, sc_label in (("video", "Video"), ("audio", "Audio"), ("photo", "Photo")):
                btn = QPushButton(sc_label, objectName="CompactBtn")
                btn.clicked.connect(lambda _=False, m=sc_mode: self._create_mode_shortcut(m))
                sc_h.addWidget(btn, 1)
            card.add_row("Desktop shortcuts", sc_box, "Create a shortcut on your desktop for any mode")

        self._refresh_default()
        if not wi.IS_WIN:
            for w in (self.default_btn, self.unregister_btn, self.warmup):
                w.setEnabled(False)

        self.check_updates = Switch(settings.check_updates)
        card.add_row(
            "Check for updates on startup",
            self.check_updates,
            "Checks GitHub Releases once a day and shows a single quiet notification",
        )

        self.update_btn = QPushButton("Check for updates")
        self.update_btn.clicked.connect(self._check_updates)
        self._update_checked.connect(self._on_update_checked)
        card.add_row(
            "Updates",
            self.update_btn,
            "Opens GitHub Releases (khapper/Silven) if a newer version is available",
        )

    def _check_updates(self):
        from threading import Thread

        from .updater import check_latest_release

        self.update_btn.setEnabled(False)
        self.update_btn.setText("Checking…")

        def worker():
            try:
                info = check_latest_release()
                exc = None
            except Exception as err:
                info = None
                exc = err
            try:
                self._update_checked.emit(info, exc)
            except RuntimeError:
                pass  # Диалог закрыли до завершения запроса.

        Thread(target=worker, daemon=True).start()

    def _on_update_checked(self, info, exc):
        from . import __version__
        from .updater import is_newer, open_releases_page

        self.update_btn.setEnabled(True)
        self.update_btn.setText("Check for updates")
        if not self.isVisible():
            return
        if exc is not None:
            QMessageBox.warning(self, APP_NAME, f"Could not check for updates.\n\n{exc}")
            return
        if info is None or not is_newer(info.version, __version__):
            QMessageBox.information(self, APP_NAME, f"You have the latest version of {APP_NAME} (v{__version__}).")
            return
        ans = QMessageBox.question(
            self,
            f"{APP_NAME} v{info.version}",
            f"{APP_NAME} v{info.version} is available (current: v{__version__}).\n\n"
            "Open the GitHub release page?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if ans == QMessageBox.Yes:
            open_releases_page(info)

    def _create_mode_shortcut(self, target_mode: str | None = None):
        from .winintegration.shell import create_desktop_shortcut

        mode = target_mode or (self.mode if self.mode in ("video", "audio", "photo") else "video")
        try:
            desktop = QStandardPaths.writableLocation(QStandardPaths.DesktopLocation)
            if not desktop:
                raise OSError("The Windows desktop folder is unavailable.")
            path = create_desktop_shortcut(Path(desktop), mode)
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, f"Could not create the desktop shortcut.\n\n{exc}")
            return
        QMessageBox.information(self, APP_NAME, f"{path.name} is ready on your desktop.")

    # --- плеер по умолчанию -------------------------------------------------
    def _refresh_default(self):
        registered = wi.is_registered()
        self.default_status.setText(
            f"{APP_NAME} is registered with Windows" if registered else "Not registered"
        )
        self.default_status.setObjectName("DefaultStatus")
        self.default_status.setProperty("registered", bool(registered))
        self.default_status.style().unpolish(self.default_status)
        self.default_status.style().polish(self.default_status)
        self.default_btn.setText("Open Default apps…" if registered else "Register and open Settings…")
        self.default_btn.setProperty("primary", not registered)
        self.default_btn.style().unpolish(self.default_btn)
        self.default_btn.style().polish(self.default_btn)
        self.unregister_btn.setVisible(registered)

    def _make_default(self):
        registration_error = None
        try:
            if not wi.is_registered():
                wi.register()
        except OSError as exc:
            registration_error = exc
        self._refresh_default()
        try:
            wi.open_default_apps_settings(registered=registration_error is None)
        except OSError as exc:
            errors = [f"Could not open Windows Default apps: {exc}"]
            if registration_error is not None:
                errors.insert(0, f"Could not register {APP_NAME}: {registration_error}")
            QMessageBox.warning(self, APP_NAME, "\n\n".join(errors))
        else:
            if registration_error is not None:
                QMessageBox.warning(self, APP_NAME, f"Could not register {APP_NAME}: {registration_error}")

    def _unregister(self):
        wi.unregister()
        self._refresh_default()

    # --- внешний вид ----------------------------------------------------------
    def _commit_scope_edits(self, *, only_changed: bool = False) -> None:
        """Зафиксировать текущие значения glass / прозрачности в буфере активного профиля."""
        scope = self._look_scope_val
        targets = ("video", "audio", "photo") if scope == "all" else (scope,)
        g_cur = self.glass.isChecked()
        ta_cur = self.tint_alpha.value()
        pa_cur = self.panel_alpha.value()
        g_prev, ta_prev, pa_prev = self._scope_loaded
        for m in targets:
            if not only_changed or g_cur != g_prev:
                self._glass_edits[m] = g_cur
            if not only_changed or abs(ta_cur - ta_prev) > 1e-6:
                self._look_edits[m]["tint_alpha"] = ta_cur
            if not only_changed or abs(pa_cur - pa_prev) > 1e-6:
                self._look_edits[m]["panel_alpha"] = pa_cur
        for m in ("video", "audio", "photo"):
            self._look_edits[m]["accent"] = self.accent.color
            self._look_edits[m]["tint"] = self.tint.color
            self._look_edits[m]["panel"] = self.panel.color
        self._scope_loaded = (g_cur, ta_cur, pa_cur)

    def _on_look_scope_changed(self, *_):
        new_scope = self.look_scope.currentData()
        if new_scope == self._look_scope_val:
            return
        self._commit_scope_edits(only_changed=True)
        self._look_scope_val = new_scope
        src = "video" if new_scope == "all" else new_scope
        self.glass.blockSignals(True)
        self.glass.setChecked(self._glass_edits[src])
        self.glass.blockSignals(False)
        self.tint_alpha.set_value(self._look_edits[src]["tint_alpha"])
        self.panel_alpha.set_value(self._look_edits[src]["panel_alpha"])
        self._scope_loaded = (
            self.glass.isChecked(),
            self.tint_alpha.value(),
            self.panel_alpha.value(),
        )
        self._glass_row.hint.setText(self._glass_hint_for(new_scope))
        self._update_alpha_rows()

    def _current_look(self) -> dict:
        return {
            "accent": self.accent.color,
            "tint": self.tint.color,
            "tint_alpha": self.tint_alpha.value(),
            "panel": self.panel.color,
            "panel_alpha": self.panel_alpha.value(),
        }

    def _schedule_preview(self, *_):
        self._preview_timer.start()

    def _apply_look(self, look: dict) -> None:
        if (
            look == self._applied_look
            and theme.ACCENT == look["accent"]
            and theme.TINT == look["tint"]
            and abs(theme.TINT_ALPHA - look["tint_alpha"]) < 1e-6
            and theme.PANEL == look["panel"]
            and abs(theme.PANEL_ALPHA - look["panel_alpha"]) < 1e-6
        ):
            return
        theme.customize(**look)
        self._applied_look = dict(look)
        theme.restyle(QApplication.instance())
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.restyle()
        for w in QApplication.topLevelWidgets():
            w.update()
        for s in (self.tint_alpha, self.panel_alpha):
            s.set_fill(theme.ACCENT)

    def _preview(self):
        self._apply_look(self._current_look())

    def _update_alpha_rows(self, *_):
        # прозрачность имеет смысл только у «стеклянного» окна (Windows)
        system = self.window_frame_mode.currentData() == "system"
        for row in [self._glass_row, *self._alpha_rows]:
            enabled = not system and (row is self._glass_row or (wi.IS_WIN and self.glass.isChecked()))
            row.setEnabled(enabled)
            if system and row.graphicsEffect() is None:
                dim = QGraphicsOpacityEffect(row)
                dim.setOpacity(.48)
                row.setGraphicsEffect(dim)
            elif not system and row.graphicsEffect() is not None:
                row.setGraphicsEffect(None)

    def _reset_look(self):
        d = theme.DEFAULT_LOOK
        self.accent.set_color(d["accent"])
        self.panel.set_color(d["panel"])
        if self.window_frame_mode.currentData() != "system":
            self.tint.set_color(d["tint"])
            self.tint_alpha.set_value(d["tint_alpha"])
            self.panel_alpha.set_value(d["panel_alpha"])
        self._commit_scope_edits(only_changed=False)
        self._preview()

    def reject(self):
        self._preview_timer.stop()
        if self._applied_look != self._look0:
            theme.customize(**self._look0)
            theme.restyle(QApplication.instance())
            if getattr(self, "_titlebar", None) is not None:
                self._titlebar.restyle()
            self._applied_look = dict(self._look0)
        super().reject()

    # --- сохранение -----------------------------------------------------------
    def _save(self):
        s = self.s
        if self._video_encoders_started and not (self.encoder_choices.valid or self.encoder_choices.scan_failed):
            return

        # Video
        s.set("wheel_volume_step", self.video_wheel.value())
        s.set("video_sound", self.video_sound.currentData())
        s.set("video_hwdec", self.video_hwdec.currentData())
        s.set("video_audio_device", self.video_audio_device.currentData())
        if wi.IS_WIN:
            s.set("video_audio_exclusive", self.video_audio_exclusive.isChecked())
        s.set("key_volume_step", self.keys.value())
        s.set("seek_step", self.seek.value())
        s.set("show_osd", self.show_osd.isChecked())
        s.set("video_resume_playback", self.video_resume_playback.isChecked())
        s.set("video_fit_window", self.video_fit_window.isChecked())
        s.set("video_lock_aspect", self.video_lock_aspect.isChecked())
        s.set("video_autohide_bar", self.video_autohide_bar.isChecked())
        s.set("clips_dir", self.clips.path)
        s.set("auto_number", self.auto_number.isChecked())
        s.set("reveal_after_save", self.reveal.isChecked())
        s.set("crf", self.quality.currentData())
        s.set("preset", self.preset.currentData())
        s.set("fast_trim", self.fast_trim.isChecked())
        if self._video_encoders_started and self.encoder_choices.valid:
            s.set("codec", self.codec.currentData())
            s.set("h264_encoder", self.h264_encoder.currentData())
            s.set("export_ten_bit", self.export_ten_bit.isChecked())
        s.set("fit_priority", self.fit_priority.currentData())
        s.set("fit_fps", self.fit_fps.currentData())
        s.set("fit_speed", self.fit_speed.currentData())
        s.set("fit_single_pass", self.fit_single_pass.isChecked())
        s.set("fit_audio_kbps", self.fit_audio.currentData())
        s.set("confirm_replace", self.confirm.isChecked())
        s.set("slow_speed", self.slow_speed.currentData())
        s.set("slow_audio", self.slow_audio.currentData())
        s.set("screenshots_dir", self.shots.path)
        s.set("screenshot_format", self.shot_format.currentData())

        # Audio
        s.set("audio_folder_cover", self.audio_folder_cover.isChecked())
        s.set("audio_large_cover", self.audio_large_cover.isChecked())
        s.set("audio_dynamic_accent", self.audio_dynamic_accent.isChecked())
        s.set("audio_show_album", self.audio_show_album.isChecked())
        s.set("audio_saved_playlists", self.audio_saved_playlists.isChecked())
        s.set("audio_autohide_scrollbar", self.audio_autohide_scrollbar.isChecked())
        if wi.IS_WIN:
            s.set("audio_windows_media_controls", self.audio_windows_media_controls.isChecked())
        s.set("audio_replaygain", self.replaygain.currentData())
        s.set("audio_device", self.audio_device.currentData())
        if wi.IS_WIN:
            s.set("audio_exclusive", self.audio_exclusive.isChecked())
        s.set("audio_marquee", self.audio_marquee.isChecked())
        s.set("audio_queue_marquee", self.audio_queue_marquee.isChecked())
        s.set("audio_marquee_fps", self.audio_marquee_fps.currentData())
        s.set("audio_live_bitrate", self.audio_live_bitrate.isChecked())
        s.set("audio_start_paused", self.audio_start_paused.isChecked())
        s.set("audio_resume_playback", self.audio_resume_playback.isChecked())

        # Photo
        s.set("photo_loop", self.photo_loop.isChecked())
        s.set("photo_fit_window", self.photo_fit_window.isChecked())
        s.set("photo_lock_aspect", self.photo_lock_aspect.isChecked())
        s.set("photo_drag_window", self.photo_drag_window.isChecked())
        s.set("photo_autohide_bar", self.photo_autohide_bar.isChecked())
        s.set("photo_sort", self.photo_sort.currentData())
        s.set("photo_jpeg_quality", round(self.photo_jpeg_quality.value() * 100))
        s.set("photo_pure_fullscreen", self.photo_pure_fullscreen.isChecked())
        s.set("photo_drop_as_layer", self.photo_drop_as_layer.isChecked())

        # General / System / Appearance
        self.storage.save_limit(s)
        s.set("single_instance", self.single.isChecked())
        s.set("check_updates", self.check_updates.isChecked())
        prev_warmup = s.background_warmup
        warmup_on = self.warmup.isChecked()
        s.set("background_warmup", warmup_on)
        isolated = bool(os.environ.get("SILVEN_SETTINGS")) or QCoreApplication.applicationName() != APP_NAME
        if wi.IS_WIN and not isolated and (warmup_on != prev_warmup or
                                           (warmup_on and not wi.is_autostart_enabled())):
            try:
                wi.set_autostart(warmup_on)
            except OSError as exc:
                QMessageBox.warning(self, APP_NAME, f"Couldn’t update Windows autostart: {exc}")
        app = QApplication.instance()
        host = getattr(app, "_silven_resident_host", None) if app is not None else None

        self._commit_scope_edits(only_changed=True)
        for m in ("video", "audio", "photo"):
            if self._glass_edits[m] != self._glass_orig[m]:
                s.set_glass(m, self._glass_edits[m])
            ta_key, pa_key = s.look_keys(m)
            if abs(self._look_edits[m]["tint_alpha"] - self._look_orig[m]["tint_alpha"]) > 1e-6:
                s.set(ta_key, self._look_edits[m]["tint_alpha"])
            if abs(self._look_edits[m]["panel_alpha"] - self._look_orig[m]["panel_alpha"]) > 1e-6:
                s.set(pa_key, self._look_edits[m]["panel_alpha"])
        for k in ("accent", "tint", "panel"):
            s.set(k, self._look_edits["video"][k])

        s.set("window_frame_mode", self.window_frame_mode.currentData())
        s.set("animations", self.animations.isChecked())
        show_tips = self.show_tooltips.isChecked()
        s.set("show_tooltips", show_tips)
        apply_tooltip_policy(show_tips)
        if self.background.choice != s.start_background:
            try:
                s.set_background(self.background.choice)
            except OSError as exc:
                QMessageBox.warning(self, APP_NAME, f"Couldn’t set the background picture: {exc}")
        self._preview_timer.stop()
        active_look_mode = "video" if self._initial_mode == "general" else self._initial_mode
        self._apply_look(self._look_edits[active_look_mode])

        from . import shortcuts

        for m, page in self.shortcuts_pages.items():
            if page.bindings != self._initial_bindings[m]:
                shortcuts.save(page.bindings, mode=m)
        if host is not None and hasattr(host, "apply_settings_to_open_windows"):
            host.apply_settings_to_open_windows(exclude=self.parent())
        if host is not None:
            host.set_enabled(warmup_on)
        elif app is not None and not isolated:
            app.setProperty("_silven_spawn_warmup_on_quit", bool(warmup_on))
        self.accept()


# ==========================================================================
# Вкладка «Shortcuts»
# ==========================================================================
class KeyChip(QPushButton):
    """Клавиша-«чип». Клик — ждём новую клавишу, правый клик — убрать."""

    captured = Signal(str)   # новая клавиша
    removed = Signal()

    def __init__(self, key: str | None, parent=None, *, allow_wheel: bool = False,
                 allow_modifier: bool = False):
        super().__init__(parent)
        self.setObjectName("KeyChip")
        self.key = key
        self.capturing = False
        self._allow_wheel = bool(allow_wheel)
        self._allow_modifier = bool(allow_modifier)
        self._pending_mod: str | None = None
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.ClickFocus)
        empty_tip = "Click and press a key or scroll wheel" if self._allow_wheel else "Click and press a key"
        self.setToolTip("Click to change · right-click to remove" if key else empty_tip)
        self.clicked.connect(self._start)
        self._refresh(repolish=False)

    def _refresh(self, *, repolish: bool = True):
        if self.capturing:
            self.setText("Press key / wheel…" if self._allow_wheel else "Press a key…")
        elif self.key:
            from . import shortcuts

            self.setText(shortcuts.display(self.key))
        else:
            self.setText("+")
        state = "capture" if self.capturing else ("set" if self.key else "add")
        if repolish:
            set_prop(self, "state", state)
        else:
            self.setProperty("state", state)

    def _start(self):
        self.capturing = True
        self._pending_mod = None
        self._refresh()
        self.setFocus()
        self.grabKeyboard()

    def _stop(self):
        self.capturing = False
        self._pending_mod = None
        self.releaseKeyboard()
        self._refresh()

    def event(self, e):
        # Tab/Enter (и колесо мыши в фоторежиме) тоже должны назначаться, а не уводить фокус.
        if self.capturing and e.type() == QEvent.KeyPress:
            self.keyPressEvent(e)
            return True
        if self.capturing and e.type() == QEvent.KeyRelease:
            self.keyReleaseEvent(e)
            return True
        if self.capturing and self._allow_wheel and e.type() == QEvent.Wheel:
            from .keys import wheel_name

            name = wheel_name(e)
            if name is not None:
                self._stop()
                self.captured.emit(name)
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        if not self.capturing:
            return super().keyPressEvent(e)
        from .keys import key_name, modifier_name

        name = key_name(e)
        if name is None:  # нажат только Ctrl/Shift/Alt — ждём саму клавишу (или отпускание для hold)
            if self._allow_modifier and not e.isAutoRepeat():
                self._pending_mod = modifier_name(e)
            return
        self._pending_mod = None
        self._stop()
        if name == "ESC":  # Esc — отмена
            return
        self.captured.emit(name)

    def keyReleaseEvent(self, e):
        if self.capturing and self._allow_modifier and self._pending_mod and not e.isAutoRepeat():
            from .keys import modifier_name

            if modifier_name(e) == self._pending_mod:
                mod = self._pending_mod
                self._stop()
                self.captured.emit(mod)
                return
        super().keyReleaseEvent(e)

    def focusOutEvent(self, e):
        if self.capturing:
            self._stop()
        super().focusOutEvent(e)

    def contextMenuEvent(self, e):
        if self.key:
            self.removed.emit()


class ShortcutsPage(QWidget):
    def __init__(self, parent=None, *, audio=False, mode: str | None = None):
        super().__init__(parent)
        from . import shortcuts

        self.mode = "audio" if audio else (mode or "video")
        self.actions, _, self.max_keys = shortcuts._mode_spec(self.mode)
        self.by_id = {a.id: a for a in self.actions}
        self.bindings = shortcuts.load(mode=self.mode)
        self.search = QLineEdit(placeholderText="Search shortcuts")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        reset = QPushButton("Reset to Defaults")
        reset.clicked.connect(self._reset)

        top = QHBoxLayout()
        top.setContentsMargins(20, 10, 20, 4)
        top.addWidget(self.search, 1)
        top.addWidget(reset)

        self.body = QWidget()
        self.col = QVBoxLayout(self.body)
        self.col.setContentsMargins(20, 0, 20, 18)
        self.col.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.body)
        scroll.setFrameShape(QFrame.NoFrame)
        align_with_scrollbar(scroll, self.col)
        self.scroll = scroll

        if self.mode == "audio":
            mode_hint = "Use the mouse wheel to change volume."
        elif self.mode == "photo":
            mode_hint = "You can also bind Mouse Wheel (e.g. for next/previous photo) or Esc (close)."
        else:
            mode_hint = "Mouse controls and keys 0–9 (jump to 0–90%) are fixed."
        hint = QLabel(
            "Click a key to change it, right-click to remove it, Esc to cancel. " + mode_hint,
            objectName="RowHint",
        )
        hint.setWordWrap(True)
        hint.setContentsMargins(22, 2, 22, 0)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addLayout(top)
        lay.addWidget(hint)
        lay.addWidget(scroll, 1)
        self._rows: list[tuple[QWidget, str]] = []
        self._built = False

    def ensure_built(self):
        if not self._built:
            self._built = True
            self._build()

    def showEvent(self, e):
        self.ensure_built()
        super().showEvent(e)

    def _build(self):
        from . import shortcuts

        while self.col.count():
            item = self.col.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._rows = []
        allow_wheel = self.mode == "photo"
        for group in dict.fromkeys(a.group for a in self.actions):
            title = QLabel(group.upper(), objectName="SectionTitle")
            card = Card()
            self.col.addSpacing(10)
            self.col.addWidget(title)
            self.col.addWidget(card)
            for a in self.actions:
                if a.group != group:
                    continue
                keys = QWidget()
                kh = QHBoxLayout(keys)
                kh.setContentsMargins(0, 0, 0, 0)
                kh.setSpacing(6)
                current = self.bindings.get(a.id, [])
                allow_mod = a.id in shortcuts.HOLD_ACTIONS
                for i, key in enumerate(current):
                    chip = KeyChip(key, allow_wheel=allow_wheel, allow_modifier=allow_mod)
                    chip.captured.connect(lambda k, aid=a.id, i=i: self._assign(aid, i, k))
                    chip.removed.connect(lambda aid=a.id, i=i: self._remove(aid, i))
                    kh.addWidget(chip)
                if len(current) < self.max_keys:
                    add = KeyChip(None, allow_wheel=allow_wheel, allow_modifier=allow_mod)
                    add.captured.connect(lambda k, aid=a.id: self._assign(aid, None, k))
                    kh.addWidget(add)
                row = card.add_row(a.title, keys)
                self._rows.append(
                    (
                        row,
                        f"{a.title} {a.group} " + " ".join(shortcuts.display(k) for k in current),
                    )
                )
        self.col.addStretch(1)
        self._filter(self.search.text())

    def _filter(self, text: str):
        text = text.strip().lower()
        if not self._built:
            if not text:
                return
            self.ensure_built()
        for row, haystack in self._rows:
            row.setVisible(not text or text in haystack.lower())

    def _owner(self, key: str) -> str | None:
        return next((aid for aid, keys in self.bindings.items() if key in keys), None)

    def _rebuild_preserving_scroll(self):
        val = self.scroll.verticalScrollBar().value()
        self._build()
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(val))

    def _assign(self, aid: str, index: int | None, key: str):
        from . import shortcuts

        owner = self._owner(key)
        if owner and owner != aid:
            other = self.by_id[owner].title
            r = QMessageBox.question(
                self,
                "Shortcut in use",
                f"“{shortcuts.display(key)}” is already used for “{other}”.\n"
                f"Use it for “{self.by_id[aid].title}” instead?",
            )
            if r != QMessageBox.Yes:
                return
            self.bindings[owner] = [k for k in self.bindings[owner] if k != key]
        keys = [k for k in self.bindings.get(aid, []) if k != key]
        if index is None or index >= len(keys):
            keys.append(key)
        else:
            keys[index] = key
        self.bindings[aid] = keys[:self.max_keys]
        QTimer.singleShot(0, self._rebuild_preserving_scroll)

    def _remove(self, aid: str, index: int):
        keys = list(self.bindings.get(aid, []))
        if 0 <= index < len(keys):
            del keys[index]
        self.bindings[aid] = keys
        QTimer.singleShot(0, self._rebuild_preserving_scroll)

    def _reset(self):
        self.bindings = {a.id: list(a.default) for a in self.actions}
        self._built = True
        self._build()
