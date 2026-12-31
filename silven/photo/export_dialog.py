"""Компактный диалог Export Copy… для фото: ресайз, формат, качество / динамический лимит веса и EXIF."""
from __future__ import annotations

import math
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QLocale, QPoint, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, theme
from ..photo_meta import PhotoMeta, format_file_size
from ..settings import Settings
from ..titlebar import attach_window_chrome, sync_titlebar_on_show
from ..widgets.common import Switch
from ..widgets.sliders import AppleSlider
from .export_engine import (
    FORMAT_EXTS,
    FORMAT_LABELS,
    MIN_TARGET_BYTES,
    PHOTO_EXPORT_FORMATS,
    ExportCancelled,
    PhotoExportOptions,
    PhotoExportResult,
    encode_photo,
    measure_format_ceiling,
    suggest_export_path,
    write_export_bytes,
)

_SCALE_PRESETS = (("100%", 100), ("75%", 75), ("50%", 50), ("25%", 25))
_SLIDER_MAX = 1000
_CTRL_W = 286
_COMP_LABEL_W = 68
_FIELD_H = 30
_KB = 1024
_MB = 1024 * 1024


class _TabStrip(QFrame):
    """Вкладки в стиле аудиоплеера: чистый текст, тонкая линия снизу и скользящая акцентная полоска."""

    currentChanged = Signal(int)

    def __init__(self, labels: tuple[str, ...], *, height: int = 32, animations: bool = True, parent=None):
        super().__init__(parent)
        self.setObjectName("ExportTabStrip")
        self.setFixedHeight(height)
        self._animations = animations
        self._active = 0
        self._pos = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(190)
        self._anim.setEasingCurve(QEasingCurve.InOutSine)
        self._anim.valueChanged.connect(self._on_anim)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 4)
        row.setSpacing(0)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self.buttons: list[QPushButton] = []
        for i, label in enumerate(labels):
            btn = QPushButton(label, self)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
            self._group.addButton(btn, i)
            row.addWidget(btn, 1)
            self.buttons.append(btn)
        self.buttons[0].setChecked(True)
        self._group.idClicked.connect(self._on_clicked)

    def _on_clicked(self, index: int) -> None:
        if index == self._active:
            return
        self.setCurrentIndex(index, emit=True)

    def _on_anim(self, value) -> None:
        self._pos = float(value)
        self.update()

    def currentIndex(self) -> int:
        return self._active

    def setCurrentIndex(self, index: int, *, emit: bool = False) -> None:
        if not (0 <= index < len(self.buttons)):
            return
        prev = self._active
        self._active = index
        self.buttons[index].setChecked(True)
        if not self._animations or not self.isVisible():
            self._anim.stop()
            self._pos = float(index)
            self.update()
        else:
            self._anim.stop()
            self._anim.setStartValue(self._pos)
            self._anim.setEndValue(float(index))
            self._anim.start()
        if emit and index != prev:
            self.currentChanged.emit(index)

    def paintEvent(self, e):
        if not self.buttons:
            return
        pos = max(0.0, min(float(len(self.buttons) - 1), self._pos))
        i0 = int(pos)
        i1 = min(i0 + 1, len(self.buttons) - 1)
        frac = pos - i0
        b0, b1 = self.buttons[i0], self.buttons[i1]
        cx = (1.0 - frac) * QRectF(b0.geometry()).center().x() + frac * QRectF(b1.geometry()).center().x()
        w0 = b0.fontMetrics().horizontalAdvance(b0.text()) + 10
        w1 = b1.fontMetrics().horizontalAdvance(b1.text()) + 10
        ind_w = (1.0 - frac) * w0 + frac * w1

        p = QPainter(self)
        p.fillRect(0, self.height() - 1, self.width(), 1, QColor(255, 255, 255, 32))
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(theme.ACCENT_HI))
        p.drawRoundedRect(QRectF(cx - ind_w * 0.5, self.height() - 2, ind_w, 2.0), 1.0, 1.0)
        p.end()


class _LockAspectButton(QPushButton):
    """Компактная кнопка-замок сохранения пропорций с векторной иконкой."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("LockAspectBtn")
        self.setCheckable(True)
        self.setChecked(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(_FIELD_H, _FIELD_H)
        self.setAccessibleName("Lock aspect ratio")
        self.toggled.connect(self._sync_tip)
        self._sync_tip(True)

    def _sync_tip(self, locked: bool) -> None:
        self.setToolTip(
            "Aspect ratio locked — click to unlock"
            if locked
            else "Aspect ratio unlocked — click to lock"
        )
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        locked = self.isChecked()
        col = QColor(theme.ACCENT_HI) if locked else QColor(theme.SECONDARY)
        cx, cy = self.width() * 0.5, self.height() * 0.5
        p.setPen(QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(cx - 4.5, cy - 0.5, 9.0, 6.8), 1.6, 1.6)
        shackle = QPainterPath()
        if locked:
            shackle.moveTo(cx - 2.6, cy - 0.5)
            shackle.lineTo(cx - 2.6, cy - 3.2)
            shackle.arcTo(QRectF(cx - 2.6, cy - 5.8, 5.2, 5.2), 180.0, -180.0)
            shackle.lineTo(cx + 2.6, cy - 0.5)
        else:
            shackle.moveTo(cx - 2.6, cy - 0.5)
            shackle.lineTo(cx - 2.6, cy - 3.5)
            shackle.arcTo(QRectF(cx - 2.6, cy - 6.1, 5.2, 5.2), 180.0, -135.0)
        p.drawPath(shackle)
        p.end()


class _NoWheelSpin(QSpinBox):
    """Числовое поле: Enter фиксирует и снимает фокус, Esc снимает фокус без закрытия диалога."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setLocale(QLocale.c())
        self.setFixedHeight(_FIELD_H)

    def wheelEvent(self, e):
        e.ignore()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter):
            self.interpretText()
            self.clearFocus()
            e.accept()
            return
        super().keyPressEvent(e)


class _NoWheelDoubleSpin(QDoubleSpinBox):
    """Дробное поле: Enter фиксирует и снимает фокус, Esc снимает фокус без закрытия диалога."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setLocale(QLocale.c())
        self.setFixedHeight(_FIELD_H)

    def wheelEvent(self, e):
        e.ignore()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter):
            self.interpretText()
            self.clearFocus()
            e.accept()
            return
        super().keyPressEvent(e)


class _NoWheelCombo(QComboBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(_FIELD_H)

    def wheelEvent(self, e):
        e.ignore()


def _make_card() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame(objectName="Card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 10, 14, 10)
    lay.setSpacing(10)
    return card, lay


def _section_label(text: str) -> QLabel:
    return QLabel(text.upper(), objectName="SectionTitle")


def _slider_bounds_for(max_bytes: int, actual_bytes: int = 0) -> tuple[int, int]:
    """Вычислить (min_bytes, max_bytes) для слайдера размера относительно реального потолка формата."""
    hi = max(4 * _KB, int(max_bytes), int(actual_bytes))
    lo = max(MIN_TARGET_BYTES, min(40 * _KB, hi // 10))
    if actual_bytes > 0 and actual_bytes < lo:
        lo = max(_KB, int(actual_bytes))
    if lo >= hi:
        lo = max(_KB, hi // 2)
    return lo, hi


def _slider_pos_to_bytes(pos: int, lo: int, hi: int) -> int:
    """Плавная логарифмическая кривая [0..1000] -> байты с аккуратным округлением."""
    if hi <= lo:
        return hi
    t = max(0.0, min(1.0, pos / float(_SLIDER_MAX)))
    if t <= 0.0:
        return lo
    if t >= 1.0:
        return hi
    raw = lo * ((hi / float(lo)) ** t)
    # Плавное округление, чтобы каждый шаг ощущался живым и красивым
    if raw < 100 * _KB:
        step = _KB
    elif raw < _MB:
        step = 5 * _KB
    elif raw < 5 * _MB:
        step = round(0.05 * _MB)
    else:
        step = round(0.1 * _MB)
    rounded = max(lo, min(hi, round(raw / step) * step))
    return int(rounded)


def _bytes_to_slider_pos(n_bytes: int, lo: int, hi: int) -> int:
    if hi <= lo:
        return _SLIDER_MAX
    clamped = max(lo, min(hi, int(n_bytes)))
    t = math.log(clamped / float(lo)) / math.log(hi / float(lo))
    return max(0, min(_SLIDER_MAX, round(t * _SLIDER_MAX)))


def _bytes_to_value_unit(n_bytes: int) -> tuple[float, str]:
    if n_bytes >= _MB:
        val = round(n_bytes / float(_MB), 2)
        return max(0.01, val), "MB"
    val = round(n_bytes / float(_KB))
    return float(max(1, val)), "KB"


class PhotoExportDialog(QDialog):
    """Окно экспорта копии фото с единой сеткой, плавным динамическим слайдером и Future-поллингом."""

    def __init__(
        self,
        image: QImage,
        src_path: Path,
        settings: Settings,
        *,
        meta: PhotoMeta | None = None,
        source_exif: bytes | None = None,
        has_alpha: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        # Независимая копия QImage для безопасного чтения в фоновом потоке.
        self._image = image.copy()
        self._src_path = Path(src_path)
        self._settings = settings
        self._meta = meta
        self._source_exif = source_exif
        self._has_alpha = has_alpha
        self._src_w = max(1, image.width())
        self._src_h = max(1, image.height())
        self._aspect = self._src_w / self._src_h
        self._syncing_dims = False
        self._syncing_quality = False
        self._syncing_target = False
        # Скрытый драйвер созависимых контролов: что пользователь менял последним ("quality" | "target_size").
        self._mode = "quality"

        # Диапазон слайдера File size: обновляется под реальный потолок текущего формата/размера.
        init_max = max(500 * _KB, meta.file_size if (meta is not None and meta.file_size > 0) else 2 * _MB)
        self._target_min, self._target_max = _slider_bounds_for(init_max)
        self._ceiling_cache: dict[tuple[str, int, int, bool], tuple[bytes, bool]] = {}

        # Однопоточный исполнитель + Future-поллинг в GUI-потоке (без Signal.emit из чужого потока).
        self._exec = ThreadPoolExecutor(max_workers=1, thread_name_prefix="silven-photo-export")
        self._est_gen = 0
        self._cancel_event: threading.Event | None = None
        self._active_job: tuple[int, PhotoExportOptions, Future] | None = None
        self._pending_estimate: tuple[int, PhotoExportOptions] | None = None
        self._cached_opts: PhotoExportOptions | None = None
        self._cached_result: PhotoExportResult | None = None
        self._closed = False
        self.exported_path: Path | None = None

        self.setObjectName("SettingsDialog")
        self.resize(500, 520)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=settings.window_frame_mode,
            title="Export Copy",
            translucent=False,
            accept_drops=False,
            init_attrs=False,
            mode="compact",
            animations=lambda: settings.animations,
        )
        self.setWindowModality(Qt.WindowModal)
        self._titlebar.compact_bar.min_btn.hide()
        self._titlebar.compact_bar.max_btn.hide()
        self._titlebar.compact_bar._on_toggle_max = lambda: None

        # --- ВЕРХНИЕ ВКЛАДКИ ФОРМАТА (в стиле аудиоплеера) -----------------------
        initial_fmt = self._default_format()
        fmt_labels = tuple(FORMAT_LABELS[k] for k in PHOTO_EXPORT_FORMATS)
        self.fmt_tabs = _TabStrip(fmt_labels, height=34, animations=settings.animations, parent=self)
        self.fmt_buttons: dict[str, QPushButton] = {
            key: self.fmt_tabs.buttons[i] for i, key in enumerate(PHOTO_EXPORT_FORMATS)
        }
        self.fmt_tabs.setCurrentIndex(PHOTO_EXPORT_FORMATS.index(initial_fmt), emit=False)

        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(20, 12, 20, 14)
        col.setSpacing(8)

        # --- RESOLUTION (размер в пикселях) --------------------------------------
        col.addWidget(_section_label("Resolution"))
        res_card, res_lay = _make_card()

        dims_row = QHBoxLayout()
        dims_row.setSpacing(12)
        dims_text = QVBoxLayout()
        dims_text.setSpacing(1)
        dims_text.addWidget(QLabel("Resize", objectName="RowLabel"))
        self._orig_dims_lbl = QLabel(f"Original: {self._src_w} × {self._src_h} px", objectName="RowHint")
        dims_text.addWidget(self._orig_dims_lbl)
        dims_row.addLayout(dims_text, 1)

        dims_ctrl = QWidget()
        dims_ctrl.setFixedWidth(_CTRL_W)
        dc_h = QHBoxLayout(dims_ctrl)
        dc_h.setContentsMargins(0, 0, 0, 0)
        dc_h.setSpacing(4)
        self.width_spin = _NoWheelSpin()
        self.width_spin.setRange(16, 16384)
        self.width_spin.setPrefix("W  ")
        self.width_spin.setSuffix(" px")
        self.width_spin.setValue(self._src_w)
        self.width_spin.setAlignment(Qt.AlignRight)
        self.width_spin.setFixedWidth(114)
        x_lbl = QLabel("×", objectName="RowHint")
        x_lbl.setAlignment(Qt.AlignCenter)
        x_lbl.setFixedWidth(16)
        self.height_spin = _NoWheelSpin()
        self.height_spin.setRange(16, 16384)
        self.height_spin.setPrefix("H  ")
        self.height_spin.setSuffix(" px")
        self.height_spin.setValue(self._src_h)
        self.height_spin.setAlignment(Qt.AlignRight)
        self.height_spin.setFixedWidth(114)
        self.lock_aspect_btn = _LockAspectButton()
        dc_h.addWidget(self.width_spin)
        dc_h.addWidget(x_lbl)
        dc_h.addWidget(self.height_spin)
        dc_h.addWidget(self.lock_aspect_btn)
        dims_row.addWidget(dims_ctrl, 0, Qt.AlignVCenter)
        res_lay.addLayout(dims_row)

        res_lay.addWidget(QFrame(objectName="RowSep"))

        scale_row = QHBoxLayout()
        scale_row.setSpacing(12)
        scale_row.addWidget(QLabel("Quick scale", objectName="RowLabel"), 1)
        scale_seg = QWidget(objectName="SubSegmented")
        scale_seg.setAttribute(Qt.WA_StyledBackground)
        scale_seg.setFixedWidth(_CTRL_W)
        scale_h = QHBoxLayout(scale_seg)
        scale_h.setContentsMargins(2, 2, 2, 2)
        scale_h.setSpacing(2)
        self.scale_buttons: dict[int, QPushButton] = {}
        for text, pct in _SCALE_PRESETS:
            b = QPushButton(text, objectName="SegmentButton")
            b.setCheckable(True)
            b.setChecked(pct == 100)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, p=pct: self._apply_scale_percent(p))
            self.scale_buttons[pct] = b
            scale_h.addWidget(b, 1)
        scale_row.addWidget(scale_seg, 0, Qt.AlignVCenter)
        res_lay.addLayout(scale_row)
        col.addWidget(res_card)

        # --- COMPRESSION (созависимые Quality и File size без вкладок) -----------
        col.addSpacing(4)
        col.addWidget(_section_label("Compression"))
        q_card, q_lay = _make_card()

        tnum_font = QFont(theme.UI_FAMILY)
        tnum_font.setPixelSize(11)
        tnum_font.setHintingPreference(QFont.PreferNoHinting)
        if hasattr(QFont, "Tag"):
            tnum_font.setFeature(QFont.Tag("tnum"), 1)

        # Строка Quality (видна для JPEG и WebP)
        self._quality_slider_row = QWidget()
        q_row = QHBoxLayout(self._quality_slider_row)
        q_row.setContentsMargins(0, 0, 0, 0)
        q_row.setSpacing(10)
        q_lbl = QLabel("Quality", objectName="RowLabel")
        q_lbl.setFixedWidth(_COMP_LABEL_W)
        self.quality_slider = AppleSlider(track=4, fill=theme.ACCENT)
        self.quality_slider.show_value_hover = True
        self.quality_slider.set_hover_animation(settings.animations)
        self.quality_slider.setRange(10, 100)
        self.quality_slider.setValue(max(10, min(100, int(settings.photo_jpeg_quality))))
        self.quality_val_lbl = QLabel(f"{self.quality_slider.value()}%", objectName="RowLabel")
        self.quality_val_lbl.setFixedWidth(40)
        self.quality_val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        q_row.addWidget(q_lbl)
        q_row.addWidget(self.quality_slider, 1)
        q_row.addWidget(self.quality_val_lbl)
        q_lay.addWidget(self._quality_slider_row)

        self.png_lossless_hint = QLabel(
            "Lossless PNG — full quality with standard zlib compression.",
            objectName="RowHint",
        )
        self.png_lossless_hint.setWordWrap(True)
        q_lay.addWidget(self.png_lossless_hint)

        q_lay.addWidget(QFrame(objectName="RowSep"))

        # Строка File size (сетка: метка | слайдер с min/max строго по ширине дорожки | поле + единица)
        target_grid = QGridLayout()
        target_grid.setContentsMargins(0, 0, 0, 0)
        target_grid.setHorizontalSpacing(10)
        target_grid.setVerticalSpacing(1)
        t_lbl = QLabel("File size", objectName="RowLabel")
        t_lbl.setFixedWidth(_COMP_LABEL_W)
        self.target_slider = AppleSlider(track=4, fill=theme.ACCENT)
        self.target_slider.show_value_hover = True
        self.target_slider.set_hover_animation(settings.animations)
        self.target_slider.setRange(0, _SLIDER_MAX)

        spin_box = QWidget()
        sb_h = QHBoxLayout(spin_box)
        sb_h.setContentsMargins(0, 0, 0, 0)
        sb_h.setSpacing(6)
        self.target_spin = _NoWheelDoubleSpin()
        self.target_spin.setAlignment(Qt.AlignRight)
        self.target_spin.setFixedWidth(74)
        self.target_unit = _NoWheelCombo()
        self.target_unit.addItems(["KB", "MB"])
        self.target_unit.setFixedWidth(64)
        sb_h.addWidget(self.target_spin)
        sb_h.addWidget(self.target_unit)

        bounds_row = QHBoxLayout()
        bounds_row.setContentsMargins(self.target_slider.pad, 0, self.target_slider.pad, 0)
        bounds_row.setSpacing(6)
        self._target_min_lbl = QLabel("", objectName="RowHint")
        self._target_min_lbl.setFont(tnum_font)
        self._target_max_lbl = QLabel("", objectName="RowHint")
        self._target_max_lbl.setFont(tnum_font)
        self._target_max_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bounds_row.addWidget(self._target_min_lbl)
        bounds_row.addStretch(1)
        bounds_row.addWidget(self._target_max_lbl)

        target_grid.addWidget(t_lbl, 0, 0, Qt.AlignVCenter)
        target_grid.addWidget(self.target_slider, 0, 1, Qt.AlignVCenter)
        target_grid.addWidget(spin_box, 0, 2, Qt.AlignVCenter)
        target_grid.addLayout(bounds_row, 1, 1)
        target_grid.setColumnStretch(1, 1)
        q_lay.addLayout(target_grid)
        col.addWidget(q_card)

        self._set_target_bytes(self._target_max, update_slider=True)
        self._sync_target_bounds_labels()

        # --- METADATA ------------------------------------------------------------
        col.addSpacing(4)
        col.addWidget(_section_label("Metadata"))
        meta_card, meta_lay = _make_card()
        m_row = QHBoxLayout()
        m_row.setSpacing(12)
        m_text = QVBoxLayout()
        m_text.setSpacing(2)
        self._meta_title = QLabel("Remove metadata (EXIF / GPS)", objectName="RowLabel")
        self.meta_hint = QLabel(objectName="RowHint")
        self.meta_hint.setWordWrap(True)
        m_text.addWidget(self._meta_title)
        m_text.addWidget(self.meta_hint)
        self.strip_meta_switch = Switch(True)
        m_row.addLayout(m_text, 1)
        m_row.addWidget(self.strip_meta_switch, 0, Qt.AlignVCenter)
        meta_lay.addLayout(m_row)
        col.addWidget(meta_card)

        # --- ИТОГОВАЯ СТРОКА И ПРЕДУПРЕЖДЕНИЕ ------------------------------------
        self.summary_lbl = QLabel("Estimating…", objectName="ExportSummary")
        self.summary_lbl.setWordWrap(True)
        self.warning_lbl = QLabel("", objectName="ExportWarning")
        self.warning_lbl.setWordWrap(True)
        self.warning_lbl.hide()
        col.addSpacing(4)
        col.addWidget(self.summary_lbl)
        col.addWidget(self.warning_lbl)
        col.addStretch(1)

        footer = QFrame(objectName="SettingsFooter")
        btns = QHBoxLayout(footer)
        btns.setContentsMargins(20, 12, 20, 14)
        btns.setSpacing(10)
        btns.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setMinimumWidth(92)
        cancel.setFocusPolicy(Qt.NoFocus)
        cancel.clicked.connect(self.reject)
        self.export_btn = QPushButton("Export…")
        self.export_btn.setProperty("primary", True)
        self.export_btn.setDefault(True)
        self.export_btn.setMinimumWidth(112)
        self.export_btn.clicked.connect(self._do_export)
        btns.addWidget(cancel)
        btns.addWidget(self.export_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._titlebar.compact_bar)
        root.addWidget(self.fmt_tabs)
        root.addWidget(body, 1)
        root.addWidget(footer)

        # Плавающая пилюля значения при наведении на слайдер (в стиле AudioSeekTip).
        self._slider_tip = QLabel("", self)
        self._slider_tip.setObjectName("AudioSeekTip")
        self._slider_tip.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._slider_tip.setAlignment(Qt.AlignCenter)
        tip_font = QFont(theme.UI_FAMILY)
        tip_font.setPixelSize(11)
        tip_font.setWeight(theme.SEMIBOLD)
        tip_font.setHintingPreference(QFont.PreferNoHinting)
        if hasattr(QFont, "Tag"):
            tip_font.setFeature(QFont.Tag("tnum"), 1)
        self._slider_tip.setFont(tip_font)
        self._slider_tip.hide()

        self._estimate_timer = QTimer(self, singleShot=True, interval=140)
        self._estimate_timer.timeout.connect(self._dispatch_estimate)
        self._poll_timer = QTimer(self, interval=30)
        self._poll_timer.timeout.connect(self._poll_active_job)

        self.fmt_tabs.currentChanged.connect(lambda _i: self._on_format_changed())
        self.width_spin.valueChanged.connect(self._on_width_changed)
        self.height_spin.valueChanged.connect(self._on_height_changed)
        self.quality_slider.valueChanged.connect(self._on_quality_changed)
        self.quality_slider.sliderPressed.connect(self._hide_slider_tip)
        self.quality_slider.sliderReleased.connect(lambda: self._schedule_estimate(immediate=True))
        self.quality_slider.value_hovered.connect(
            lambda x, v: self._on_slider_hover(self.quality_slider, x, f"{v}%")
        )
        self.target_slider.valueChanged.connect(self._on_target_slider_changed)
        self.target_slider.sliderPressed.connect(self._hide_slider_tip)
        self.target_slider.sliderReleased.connect(lambda: self._schedule_estimate(immediate=True))
        self.target_slider.value_hovered.connect(self._on_target_slider_hover)
        self.target_spin.valueChanged.connect(self._on_target_input_changed)
        self.target_unit.currentIndexChanged.connect(self._on_target_unit_changed)
        self.strip_meta_switch.toggled.connect(lambda _c: self._on_format_or_dims_changed())

        # Снятие фокуса с полей ввода при клике по любой свободной области окна.
        self.installEventFilter(self)
        for child in self.findChildren(QWidget):
            if not isinstance(child, (QAbstractSpinBox, QLineEdit, QComboBox)):
                child.installEventFilter(self)

        self._sync_controls()
        self._schedule_estimate(immediate=True)

    def _clear_input_focus(self) -> None:
        fw = QApplication.focusWidget()
        if fw is not None and self.isAncestorOf(fw):
            if isinstance(fw, QLineEdit) and isinstance(fw.parentWidget(), QAbstractSpinBox):
                fw.parentWidget().interpretText()
                fw.parentWidget().clearFocus()
            elif isinstance(fw, QAbstractSpinBox):
                fw.interpretText()
                fw.clearFocus()
            elif isinstance(fw, QLineEdit):
                fw.clearFocus()

    def eventFilter(self, obj, e):
        if e.type() == QEvent.MouseButtonPress:
            self._clear_input_focus()
        return super().eventFilter(obj, e)

    def _hide_slider_tip(self) -> None:
        tip = getattr(self, "_slider_tip", None)
        if tip is not None and tip.isVisible():
            tip.hide()

    def _on_target_slider_hover(self, x: float, pos: int) -> None:
        if x < 0:
            self._hide_slider_tip()
            return
        n_bytes = _slider_pos_to_bytes(pos, self._target_min, self._target_max)
        self._on_slider_hover(self.target_slider, x, format_file_size(n_bytes))

    def _on_slider_hover(self, slider: AppleSlider, x: float, text: str) -> None:
        tip = getattr(self, "_slider_tip", None)
        if tip is None:
            return
        if x < 0 or not slider.isVisible() or not slider.isEnabled() or slider.isSliderDown():
            tip.hide()
            return
        if tip.text() != text:
            tip.setText(text)
            tip.adjustSize()
            tip.resize(tip.width() + 12, max(20, tip.height() + 4))
        pos = slider.mapTo(self, QPoint(round(x), 0))
        tx = max(8, min(self.width() - tip.width() - 8, pos.x() - tip.width() // 2))
        ty = max(4, pos.y() - tip.height() - 2)
        tip.move(tx, ty)
        if tip.isHidden():
            tip.show()
        tip.raise_()

    def changeEvent(self, e):
        if e.type() in (QEvent.WindowDeactivate, QEvent.ActivationChange) and not self.isActiveWindow():
            self._hide_slider_tip()
        super().changeEvent(e)

    def _default_format(self) -> str:
        if self._has_alpha:
            return "png"
        ext = self._src_path.suffix.lower()
        if ext == ".webp":
            return "webp"
        if ext == ".png":
            return "png"
        return "jpeg"

    def current_format(self) -> str:
        return PHOTO_EXPORT_FORMATS[self.fmt_tabs.currentIndex()]

    def current_mode(self) -> str:
        return self._mode

    def _configure_spin_for_unit(self, unit: str) -> None:
        if unit == "MB":
            self.target_spin.setRange(0.01, 500.0)
            self.target_spin.setDecimals(2)
            self.target_spin.setSingleStep(0.1)
        else:
            self.target_spin.setRange(1.0, 50000.0)
            self.target_spin.setDecimals(0)
            self.target_spin.setSingleStep(10.0)

    def _set_quality_display(self, quality: int) -> None:
        q = max(10, min(100, int(quality)))
        self._syncing_quality = True
        try:
            self.quality_slider.setValue(q)
            self.quality_val_lbl.setText(f"{q}%")
        finally:
            self._syncing_quality = False

    def _set_target_bytes(self, n_bytes: int, *, update_slider: bool) -> None:
        val, unit = _bytes_to_value_unit(n_bytes)
        self._syncing_target = True
        try:
            self.target_unit.setCurrentText(unit)
            self._configure_spin_for_unit(unit)
            self.target_spin.setValue(val)
            if update_slider:
                self.target_slider.setValue(_bytes_to_slider_pos(n_bytes, self._target_min, self._target_max))
        finally:
            self._syncing_target = False

    def current_target_bytes(self) -> int:
        val = self.target_spin.value()
        mult = _MB if self.target_unit.currentText() == "MB" else _KB
        return max(MIN_TARGET_BYTES, round(val * mult))

    def _ceiling_key(self, opts: PhotoExportOptions) -> tuple[str, int, int, bool]:
        strip = opts.strip_metadata or opts.fmt == "png" or self._source_exif is None
        return (opts.fmt, opts.width, opts.height, strip)

    def current_options(self) -> PhotoExportOptions:
        return PhotoExportOptions(
            fmt=self.current_format(),
            width=self.width_spin.value(),
            height=self.height_spin.value(),
            mode=self._mode,
            quality=self.quality_slider.value(),
            target_bytes=self.current_target_bytes() if self._mode == "target_size" else 0,
            strip_metadata=self.strip_meta_switch.isChecked(),
        )

    def _apply_scale_percent(self, pct: int) -> None:
        self._clear_input_focus()
        self._syncing_dims = True
        try:
            self.width_spin.setValue(max(16, round(self._src_w * pct / 100.0)))
            self.height_spin.setValue(max(16, round(self._src_h * pct / 100.0)))
        finally:
            self._syncing_dims = False
        self._update_scale_chips()
        self._on_format_or_dims_changed()

    def _update_scale_chips(self) -> None:
        w, h = self.width_spin.value(), self.height_spin.value()
        for pct, btn in self.scale_buttons.items():
            ew = max(16, round(self._src_w * pct / 100.0))
            eh = max(16, round(self._src_h * pct / 100.0))
            btn.setChecked(w == ew and h == eh)

    def _on_width_changed(self, value: int) -> None:
        if self._syncing_dims:
            return
        if self.lock_aspect_btn.isChecked():
            self._syncing_dims = True
            try:
                self.height_spin.setValue(max(16, round(value / self._aspect)))
            finally:
                self._syncing_dims = False
        self._update_scale_chips()
        self._on_format_or_dims_changed()

    def _on_height_changed(self, value: int) -> None:
        if self._syncing_dims:
            return
        if self.lock_aspect_btn.isChecked():
            self._syncing_dims = True
            try:
                self.width_spin.setValue(max(16, round(value * self._aspect)))
            finally:
                self._syncing_dims = False
        self._update_scale_chips()
        self._on_format_or_dims_changed()

    def _on_format_changed(self) -> None:
        # При переходе в lossless PNG показываем полный размер без внезапного ресайза;
        # между JPEG и WebP сохраняем последний выбранный пользователем драйвер (Quality или File size).
        if self.current_format() == "png":
            self._mode = "quality"
        self._on_options_changed(immediate=True)

    def _on_format_or_dims_changed(self) -> None:
        self._on_options_changed(immediate=False)

    def _on_quality_changed(self, value: int) -> None:
        if self._syncing_quality:
            return
        self._mode = "quality"
        self.quality_val_lbl.setText(f"{value}%")
        self._on_options_changed(immediate=False)

    def _on_target_slider_changed(self, pos: int) -> None:
        if self._syncing_target:
            return
        self._mode = "target_size"
        n_bytes = _slider_pos_to_bytes(pos, self._target_min, self._target_max)
        self._set_target_bytes(n_bytes, update_slider=False)
        self._on_options_changed(immediate=False)

    def _on_target_unit_changed(self, _index: int) -> None:
        if self._syncing_target:
            return
        self._mode = "target_size"
        unit = self.target_unit.currentText()
        old_val = self.target_spin.value()
        # При смене KB <-> MB конвертируем текущее число осмысленно
        new_bytes = round(old_val * _KB) if unit == "MB" else round(old_val * _MB)
        new_val = round(new_bytes / float(_MB), 2) if unit == "MB" else float(round(new_bytes / float(_KB)))
        self._syncing_target = True
        try:
            self._configure_spin_for_unit(unit)
            self.target_spin.setValue(new_val)
            self.target_slider.setValue(
                _bytes_to_slider_pos(self.current_target_bytes(), self._target_min, self._target_max)
            )
        finally:
            self._syncing_target = False
        self._on_options_changed(immediate=False)

    def _on_target_input_changed(self) -> None:
        if self._syncing_target:
            return
        self._mode = "target_size"
        self._syncing_target = True
        try:
            self.target_slider.setValue(
                _bytes_to_slider_pos(self.current_target_bytes(), self._target_min, self._target_max)
            )
        finally:
            self._syncing_target = False
        self._on_options_changed(immediate=False)

    def _sync_target_bounds_labels(self) -> None:
        self._target_min_lbl.setText(format_file_size(self._target_min))
        self._target_max_lbl.setText(format_file_size(self._target_max))

    def _update_target_bounds(self, max_bytes: int, actual_bytes: int = 0) -> None:
        """Обновить реальные границы шкалы File size для текущего формата и разрешения."""
        if max_bytes <= 0 and actual_bytes <= 0:
            return
        lo, hi = _slider_bounds_for(max_bytes, actual_bytes)
        self._target_min, self._target_max = lo, hi
        self._sync_target_bounds_labels()

    def _sync_controls(self) -> None:
        self._hide_slider_tip()
        fmt = self.current_format()
        is_png = fmt == "png"
        self._quality_slider_row.setVisible(not is_png)
        self.png_lossless_hint.setVisible(is_png)
        self._sync_target_bounds_labels()

        can_toggle_exif = not is_png and self._source_exif is not None
        self._meta_title.setVisible(can_toggle_exif)
        self.strip_meta_switch.setVisible(can_toggle_exif)
        self.strip_meta_switch.setEnabled(can_toggle_exif)
        if is_png:
            self.meta_hint.setText("PNG saves clean pixels without EXIF metadata.")
        elif self._source_exif is None:
            self.meta_hint.setText("No EXIF metadata in source file.")
        elif self._meta is not None and self._meta.has_gps:
            self.meta_hint.setText(
                "Source has EXIF + GPS location. Recommended to keep enabled when sharing online."
            )
        else:
            self.meta_hint.setText(
                "Source has EXIF camera info. Turn off to preserve it (Orientation is normalized)."
            )

    def _on_options_changed(self, *, immediate: bool = False) -> None:
        self._sync_controls()
        self._schedule_estimate(immediate=immediate)

    def _schedule_estimate(self, *, immediate: bool) -> None:
        if self._closed:
            return
        self._est_gen += 1
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._cached_opts = None
        self._cached_result = None
        self.summary_lbl.setText("Estimating…")
        if immediate:
            self._estimate_timer.stop()
            self._dispatch_estimate()
        else:
            # Во время активного перетаскивания слайдера даём чуть больший debounce, чтобы UI был 60 FPS.
            dragging = self.quality_slider.isSliderDown() or self.target_slider.isSliderDown()
            self._estimate_timer.start(220 if dragging else 120)

    def _dispatch_estimate(self) -> None:
        if self._closed:
            return
        opts = self.current_options()
        gen = self._est_gen
        if self._active_job is not None:
            # Не забиваем очередь: держим только самый свежий запрос, старый уже отменён через cancel_event.
            self._pending_estimate = (gen, opts)
            return
        self._start_worker(gen, opts)

    def _start_worker(self, gen: int, opts: PhotoExportOptions) -> None:
        cancel = threading.Event()
        self._cancel_event = cancel
        img = self._image
        exif = self._source_exif
        alpha = self._has_alpha
        ckey = self._ceiling_key(opts)
        cached_top = self._ceiling_cache.get(ckey)

        def worker():
            top = cached_top
            # Потолок формата считаем сразу и кэшируем, чтобы шкала File size всегда была точной.
            need_ceiling = top is None and not (
                opts.mode == "quality" and (opts.fmt == "png" or opts.quality == 95)
            )
            if need_ceiling:
                top = measure_format_ceiling(
                    img,
                    opts.fmt,
                    opts.width,
                    opts.height,
                    source_exif=exif,
                    strip_metadata=opts.strip_metadata,
                    has_alpha=alpha,
                    cancel=cancel,
                )
            res = encode_photo(
                img,
                opts,
                source_exif=exif,
                has_alpha=alpha,
                cancel=cancel,
                precomputed_top=top,
            )
            if top is None and not res.downscaled and (opts.fmt == "png" or (res.quality is not None and res.quality >= 95)):
                top = (res.data, res.exif_preserved)
            return res, ckey, top

        fut = self._exec.submit(worker)
        self._active_job = (gen, opts, fut)
        if not self._poll_timer.isActive():
            self._poll_timer.start()

    def _poll_active_job(self) -> None:
        if self._closed or self._active_job is None:
            self._poll_timer.stop()
            return
        gen, opts, fut = self._active_job
        if not fut.done():
            return
        self._active_job = None
        pending = self._pending_estimate
        self._pending_estimate = None

        try:
            res, ckey, top = fut.result()
        except ExportCancelled:
            res, ckey, top, err = None, None, None, None
        except Exception as exc:
            res, ckey, top, err = None, None, None, exc
        else:
            err = None

        if ckey is not None and top is not None:
            self._ceiling_cache[ckey] = top

        if gen == self._est_gen and pending is None:
            ceiling_bytes = len(top[0]) if top is not None else (res.max_bytes if res is not None else 0)
            self._apply_estimate_result(opts, res, err, ceiling_bytes=ceiling_bytes)

        if pending is not None and not self._closed:
            p_gen, p_opts = pending
            if p_gen == self._est_gen:
                self._start_worker(p_gen, p_opts)
        elif self._active_job is None:
            self._poll_timer.stop()

    def _apply_estimate_result(
        self,
        opts: PhotoExportOptions,
        res: PhotoExportResult | None,
        err: Exception | None,
        *,
        ceiling_bytes: int = 0,
    ) -> None:
        if err is not None or res is None:
            if err is not None:
                self.summary_lbl.setText(f"Preview unavailable: {err}")
                self.warning_lbl.hide()
            return

        # 1. Обновляем границы шкалы File size под реальный потолок текущего формата/размера.
        self._update_target_bounds(ceiling_bytes or res.max_bytes, res.size_bytes)

        # 2. Двусторонняя синхронизация Quality <-> File size без циклов пересчёта.
        if opts.mode == "quality":
            self._set_target_bytes(res.size_bytes, update_slider=True)
        else:
            if res.quality is not None:
                self._set_quality_display(res.quality)
            cur_target = self.current_target_bytes()
            if cur_target > self._target_max:
                self._set_target_bytes(self._target_max, update_slider=True)
            else:
                self._syncing_target = True
                try:
                    self.target_slider.setValue(
                        _bytes_to_slider_pos(cur_target, self._target_min, self._target_max)
                    )
                finally:
                    self._syncing_target = False

        self._cached_opts = self.current_options()
        self._cached_result = res
        fmt_lbl = FORMAT_LABELS.get(res.fmt, res.fmt.upper())
        q_part = f" (q={res.quality})" if res.quality is not None else ""
        size_txt = format_file_size(res.size_bytes)
        was_txt = ""
        if self._meta is not None and self._meta.file_size > 0:
            was_txt = f"  (was {format_file_size(self._meta.file_size)})"
        exif_part = " · EXIF kept" if res.exif_preserved else ""
        self.summary_lbl.setText(
            f"{res.width} × {res.height} · {fmt_lbl}{q_part} · ~{size_txt}{was_txt}{exif_part}"
        )
        if res.warning:
            self.warning_lbl.setText(res.warning)
            self.warning_lbl.setProperty("bad", not res.fits_target)
            self.warning_lbl.style().unpolish(self.warning_lbl)
            self.warning_lbl.style().polish(self.warning_lbl)
            self.warning_lbl.show()
        else:
            self.warning_lbl.hide()

    def _do_export(self) -> None:
        self._clear_input_focus()
        opts = self.current_options()
        ext = FORMAT_EXTS.get(opts.fmt, ".jpg")
        fmt_lbl = FORMAT_LABELS.get(opts.fmt, "Image")
        suggested = suggest_export_path(self._src_path, opts.fmt)
        dst_str, _ = QFileDialog.getSaveFileName(
            self,
            "Export copy",
            str(suggested),
            f"{fmt_lbl} (*{ext});;All files (*)",
        )
        if not dst_str:
            return
        dst = Path(dst_str)
        if not dst.suffix:
            dst = dst.with_suffix(ext)

        if self._cached_opts == opts and self._cached_result is not None:
            result = self._cached_result
        else:
            try:
                result = encode_photo(
                    self._image,
                    opts,
                    source_exif=self._source_exif,
                    has_alpha=self._has_alpha,
                    precomputed_top=self._ceiling_cache.get(self._ceiling_key(opts)),
                )
            except Exception as exc:
                QMessageBox.warning(self, APP_NAME, f"Could not export image.\n\n{exc}")
                return

        try:
            write_export_bytes(dst, result.data)
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, f"Could not save exported file.\n\n{exc}")
            return

        self.exported_path = dst
        self.accept()

    def done(self, r: int) -> None:
        self._closed = True
        self._estimate_timer.stop()
        self._poll_timer.stop()
        self._est_gen += 1
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._pending_estimate = None
        self._exec.shutdown(wait=False, cancel_futures=True)
        super().done(r)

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
