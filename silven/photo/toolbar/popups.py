"""Всплывающие поповеры панели редактора: палитра цветов и расширенные настройки текста."""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QColorDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ... import theme
from ..draw import TextStyle
from .icons import _make_tool_icon
from .widgets import BRUSH_PALETTE, _PaletteSwatchButton, _ResetSlider, _RoundedPopup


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
        recent_lbl = QLabel("Recent", objectName="PhotoRecentLabel")
        recent_v.addWidget(recent_lbl)
        self._recent_row = QHBoxLayout()
        self._recent_row.setContentsMargins(0, 0, 0, 0)
        self._recent_row.setSpacing(5)
        self._recent_btns: list[_PaletteSwatchButton] = []
        for idx in range(7):
            b = _PaletteSwatchButton()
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
        self._swatches: list[tuple[QColor, _PaletteSwatchButton]] = []
        for idx, hex_col in enumerate(BRUSH_PALETTE):
            col = QColor(hex_col)
            b = _PaletteSwatchButton(col)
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

    def _refresh_swatch_styles(self) -> None:
        cur = self._color.name().lower()
        for col, btn in self._swatches:
            btn.set_swatch(col, col.name().lower() == cur)
        for i, btn in enumerate(self._recent_btns):
            if i < len(self._recent_colors):
                c = self._recent_colors[i]
                btn.set_swatch(c, c.name().lower() == cur)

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

