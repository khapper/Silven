"""Верхний контекстный ярус PhotoEditBar: капсулы цвета, фигур, области, текста, размера и выделения."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QBoxLayout, QHBoxLayout, QSlider, QSpinBox, QToolButton, QWidget

from ..draw import DRAW_TOOLS, SHAPE_MODE_LABELS, SHAPE_MODES, SHAPE_TOOLS, TEXT_BG_LABELS, TextStyle
from .widgets import (
    _ClickableValueLabel,
    _ColorSwatchButton,
    _make_pill,
    brush_slider_to_px,
    make_icon_btn,
    make_inner_sep,
    make_label_btn,
    px_to_brush_slider,
)


class PhotoEditContextRow(QWidget):
    """Верхний ярус панели редактора с контекстными капсулами активного инструмента."""

    tool_selected = Signal(str)
    palette_requested = Signal()
    shape_mode_changed = Signal(str)
    contiguous_changed = Signal(bool)
    recolor_mode_changed = Signal(str)
    font_menu_requested = Signal()
    font_size_changed = Signal(int)
    text_toggle_changed = Signal()
    text_align_changed = Signal(str)
    text_bg_menu_requested = Signal()
    text_options_requested = Signal()
    brush_changed = Signal(int)
    shape_width_changed = Signal(int)
    tolerance_changed = Signal(int)
    apply_preview_clicked = Signal()
    fill_selection_clicked = Signal()
    copy_clicked = Signal()
    cut_clicked = Signal()
    delete_selection_clicked = Signal()
    erase_outside_clicked = Signal()
    deselect_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._color_mode = False
        self._size_mode = "brush"
        self._cur_shape_mode = "outline"

        self.box = QBoxLayout(QBoxLayout.LeftToRight, self)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.setSpacing(6)
        self.box.setAlignment(Qt.AlignHCenter)

        self.opts = QHBoxLayout()
        self.opts.setContentsMargins(0, 0, 0, 0)
        self.opts.setSpacing(6)
        self.opts.setAlignment(Qt.AlignHCenter)

        self.sel = QHBoxLayout()
        self.sel.setContentsMargins(0, 0, 0, 0)
        self.sel.setSpacing(5)
        self.sel.setAlignment(Qt.AlignHCenter)

        self.box.addLayout(self.opts)
        self.box.addLayout(self.sel)

        self._build_color_pill()
        self._build_shape_mode_pill()
        self._build_scope_pill()
        self._build_recolor_mode_pill()
        self._build_text_pills()
        self._build_size_pill()
        self._build_selection_pills()

    def _build_color_pill(self) -> None:
        self.swatch_btn = _ColorSwatchButton(self)
        self.swatch_btn.clicked.connect(self.palette_requested)
        self.color_sep = make_inner_sep()
        self.eyedropper_btn = make_icon_btn(
            "eyedropper", "Eyedropper: pick color (I / hold Alt)", checkable=True, vector=True, pill_option=True,
        )
        self.eyedropper_btn.clicked.connect(lambda: self.tool_selected.emit("eyedropper"))
        self.opacity_badge = make_label_btn("100%", "Opacity (click to adjust)", checkable=False)
        self.opacity_badge.setObjectName("PhotoOpacityBadge")
        self.opacity_badge.clicked.connect(self.palette_requested)
        self.opacity_badge.hide()
        self.color_pill, _ = _make_pill(
            self, self.swatch_btn, self.color_sep, self.eyedropper_btn, self.opacity_badge, spacing=3,
        )
        self.opts.addWidget(self.color_pill)

    def _build_shape_mode_pill(self) -> None:
        self.shape_mode_buttons: dict[str, QToolButton] = {}
        mode_icons = {"outline": "shape_mode_outline", "fill": "shape_mode_fill", "both": "shape_mode_both"}
        for mode in SHAPE_MODES:
            mb = make_icon_btn(mode_icons[mode], SHAPE_MODE_LABELS[mode], checkable=True, vector=True, pill_option=True)
            mb.clicked.connect(lambda _=False, m=mode: self._set_shape_mode(m))
            self.shape_mode_buttons[mode] = mb
        self.shape_mode_pill, _ = _make_pill(self, *[self.shape_mode_buttons[m] for m in SHAPE_MODES], spacing=2)
        self.opts.addWidget(self.shape_mode_pill)

    def _build_scope_pill(self) -> None:
        self.local_scope_btn = make_label_btn("Local", "Match pixels connected to the clicked area", checkable=True, pill_option=True)
        self.all_scope_btn = make_label_btn("All", "Match colors across the entire layer", checkable=True, pill_option=True)
        self.local_scope_btn.setChecked(True)
        self.local_scope_btn.clicked.connect(lambda: self._set_scope(True))
        self.all_scope_btn.clicked.connect(lambda: self._set_scope(False))
        self.scope_pill, _ = _make_pill(self, self.local_scope_btn, self.all_scope_btn, spacing=2)
        self.opts.addWidget(self.scope_pill)

    def _build_recolor_mode_pill(self) -> None:
        self.recolor_keep_btn = make_label_btn(
            "Keep Light", "Preserve shadows and highlights when recoloring", checkable=True, pill_option=True,
        )
        self.recolor_flat_btn = make_label_btn(
            "Flat", "Replace matched pixels with exact target color", checkable=True, pill_option=True,
        )
        self.recolor_keep_btn.setChecked(True)
        self.recolor_keep_btn.clicked.connect(lambda: self._set_recolor_mode("color"))
        self.recolor_flat_btn.clicked.connect(lambda: self._set_recolor_mode("flat"))
        self.recolor_mode_pill, _ = _make_pill(self, self.recolor_keep_btn, self.recolor_flat_btn, spacing=2)
        self.opts.addWidget(self.recolor_mode_pill)

    def _build_text_pills(self) -> None:
        self.font_btn = make_label_btn("Segoe UI", "Font family", checkable=False)
        self.font_btn.setMaximumWidth(96)
        self.font_btn.clicked.connect(self.font_menu_requested)
        self.font_size = QSpinBox()
        self.font_size.setObjectName("PhotoFontSizeSpin")
        self.font_size.setRange(6, 999)
        self.font_size.setSuffix(" px")
        self.font_size.setAlignment(Qt.AlignCenter)
        self.font_size.setFixedWidth(56)
        self.font_size.setToolTip("Font size · type a value or scroll")
        self.font_size.setKeyboardTracking(False)
        self.font_size.valueChanged.connect(self.font_size_changed)
        self.font_pill, _ = _make_pill(self, self.font_btn, self.font_size, spacing=4)
        self.opts.addWidget(self.font_pill)

        self.bold_btn = make_label_btn("B", "Bold", pill_option=True)
        bf = self.bold_btn.font()
        bf.setBold(True)
        self.bold_btn.setFont(bf)
        self.bold_btn.toggled.connect(lambda _=False: self.text_toggle_changed.emit())

        self.bi_sep = make_inner_sep()
        self.italic_btn = make_label_btn("I", "Italic", pill_option=True)
        itf = self.italic_btn.font()
        itf.setItalic(True)
        self.italic_btn.setFont(itf)
        self.italic_btn.toggled.connect(lambda _=False: self.text_toggle_changed.emit())

        self.iu_sep = make_inner_sep()
        self.underline_btn = make_label_btn("U", "Underline", pill_option=True)
        ulf = self.underline_btn.font()
        ulf.setUnderline(True)
        self.underline_btn.setFont(ulf)
        self.underline_btn.toggled.connect(lambda _=False: self.text_toggle_changed.emit())

        self.style_pill, _ = _make_pill(
            self, self.bold_btn, self.bi_sep, self.italic_btn, self.iu_sep, self.underline_btn, spacing=2,
        )
        self.opts.addWidget(self.style_pill)

        self.align_buttons: dict[str, QToolButton] = {}
        for mode, tip in (("left", "Align left"), ("center", "Align center"), ("right", "Align right")):
            ab = make_icon_btn(f"align_{mode}", tip, checkable=True, vector=True, pill_option=True)
            ab.clicked.connect(lambda _=False, m=mode: self.text_align_changed.emit(m))
            self.align_buttons[mode] = ab
        self.align_pill, _ = _make_pill(self, *[self.align_buttons[m] for m in ("left", "center", "right")], spacing=1)
        self.opts.addWidget(self.align_pill)

        self.text_bg_btn = make_icon_btn("text_background", "Text background", checkable=True, vector=True, pill_option=True)
        self.text_bg_btn.clicked.connect(self.text_bg_menu_requested)
        self.text_outline_btn = make_icon_btn("text_outline", "Contrast outline", checkable=True, vector=True, pill_option=True)
        self.text_outline_btn.toggled.connect(lambda _=False: self.text_toggle_changed.emit())
        self.text_shadow_btn = make_icon_btn("text_shadow", "Drop shadow", checkable=True, vector=True, pill_option=True)
        self.text_shadow_btn.toggled.connect(lambda _=False: self.text_toggle_changed.emit())
        self.decor_pill, _ = _make_pill(self, self.text_bg_btn, self.text_outline_btn, self.text_shadow_btn, spacing=2)
        self.opts.addWidget(self.decor_pill)

        self.more_text_btn = make_label_btn("•••", "Presets, shadow, outline width, opacity & spacing", checkable=False)
        self.more_text_btn.clicked.connect(self.text_options_requested)
        self.opts.addWidget(self.more_text_btn)

    def _build_size_pill(self) -> None:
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
        self.size_pill, _ = _make_pill(self, self.size_slider, self.size_lbl, spacing=6)
        self.size_pill.layout().setContentsMargins(8, 2, 7, 2)
        self.opts.addWidget(self.size_pill)

    def _build_selection_pills(self) -> None:
        self.apply_preview_btn = make_icon_btn("confirm", "Apply preview (Enter)", vector=True)
        self.fill_selection_btn = make_icon_btn("fill", "Fill selection with current color (Alt+Backspace)", vector=True)
        self.copy_btn = make_label_btn("Copy", "Copy selection (Ctrl+C)", checkable=False)
        self.cut_btn = make_label_btn("Cut", "Cut selection (Ctrl+X)", checkable=False)
        self.delete_selection_btn = make_icon_btn("delete_selection", "Erase selected pixels (Delete)", vector=True)
        self.erase_outside_btn = make_icon_btn("erase_outside", "Erase everything outside selection (Shift+Delete)", vector=True)
        self.deselect_btn = make_icon_btn("deselect", "Cancel preview or clear selection (Esc)", vector=True)

        self.apply_preview_btn.clicked.connect(self.apply_preview_clicked)
        self.fill_selection_btn.clicked.connect(self.fill_selection_clicked)
        self.copy_btn.clicked.connect(self.copy_clicked)
        self.cut_btn.clicked.connect(self.cut_clicked)
        self.delete_selection_btn.clicked.connect(self.delete_selection_clicked)
        self.erase_outside_btn.clicked.connect(self.erase_outside_clicked)
        self.deselect_btn.clicked.connect(self.deselect_clicked)

        self.sel_clip_pill, _ = _make_pill(self, self.copy_btn, self.cut_btn, spacing=2)
        self.sel_ops_pill, _ = _make_pill(
            self,
            self.apply_preview_btn,
            self.fill_selection_btn,
            self.delete_selection_btn,
            self.erase_outside_btn,
            self.deselect_btn,
            spacing=2,
        )
        self.sel.addWidget(self.sel_clip_pill)
        self.sel.addWidget(self.sel_ops_pill)

    # --- внутренние обработчики ---------------------------------------------------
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

    def _set_recolor_mode(self, mode: str) -> None:
        self.recolor_keep_btn.blockSignals(True)
        self.recolor_flat_btn.blockSignals(True)
        self.recolor_keep_btn.setChecked(mode == "color")
        self.recolor_flat_btn.setChecked(mode == "flat")
        self.recolor_keep_btn.blockSignals(False)
        self.recolor_flat_btn.blockSignals(False)
        self.recolor_mode_changed.emit(mode)

    def _on_size_slider(self, val: int) -> None:
        if self._size_mode == "tolerance":
            self.size_lbl.setText(f"Tol. {val}")
            self.size_lbl.set_bounds(0, 100, val, suffix="")
            self.tolerance_changed.emit(val)
        elif self._size_mode == "shape":
            self.size_lbl.setText(f"{val} px")
            self.size_lbl.set_bounds(1, 60, val, suffix=" px")
            self.shape_width_changed.emit(val)
        else:
            px = brush_slider_to_px(val)
            self.size_lbl.setText(f"{px} px")
            self.size_lbl.set_bounds(1, 180, px, suffix=" px")
            self.brush_changed.emit(px)

    def _on_size_entered(self, val: int) -> None:
        self.size_slider.blockSignals(True)
        if self._size_mode == "tolerance":
            self.size_slider.setValue(val)
            self.size_lbl.setText(f"Tol. {val}")
            self.tolerance_changed.emit(val)
        elif self._size_mode == "shape":
            self.size_slider.setValue(val)
            self.size_lbl.setText(f"{val} px")
            self.shape_width_changed.emit(val)
        else:
            self.size_slider.setValue(px_to_brush_slider(val))
            self.size_lbl.setText(f"{val} px")
            self.brush_changed.emit(val)
        self.size_slider.blockSignals(False)

    def _on_size_wheel(self, direction: int) -> None:
        if self._size_mode == "tolerance":
            self.size_slider.setValue(max(0, min(100, self.size_slider.value() + direction * 2)))
        elif self._size_mode == "shape":
            self.size_slider.setValue(max(1, min(60, self.size_slider.value() + direction)))
        else:
            cur = self.size_lbl.value
            step = 1 if cur < 20 else (2 if cur < 60 else 5)
            self._on_size_entered(cur + direction * step)

    # --- синхронизация и адаптивная ширина ----------------------------------------
    def sync_text_controls(self, style: TextStyle) -> None:
        fm = self.font_btn.fontMetrics()
        self.font_btn.setText(fm.elidedText(style.font_family, Qt.ElideRight, 62) + " ˅")
        self.font_btn.setToolTip(f"Font: {style.font_family}")
        self.font_size.blockSignals(True)
        self.font_size.setValue(style.font_size)
        self.font_size.blockSignals(False)
        for btn, val in (
            (self.bold_btn, style.bold),
            (self.italic_btn, style.italic),
            (self.underline_btn, style.underline),
            (self.text_outline_btn, style.outline),
            (self.text_shadow_btn, style.shadow),
        ):
            btn.blockSignals(True)
            btn.setChecked(val)
            btn.blockSignals(False)
        for m, btn in self.align_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(m == style.align)
            btn.blockSignals(False)
        self.text_bg_btn.setChecked(style.bg_mode != "none")
        self.text_bg_btn.setToolTip("Background · " + TEXT_BG_LABELS[style.bg_mode])

    def sync_size_pill(self, editor, *, is_color_scope: bool, tolerance: int) -> bool:
        self._color_mode = is_color_scope
        if self._color_mode:
            self._size_mode = "tolerance"
        elif editor.tool in SHAPE_TOOLS:
            self._size_mode = "shape"
        else:
            self._size_mode = "brush"
        sizing = self._color_mode or editor.tool in (*DRAW_TOOLS, *SHAPE_TOOLS, "eraser", "restore", "heal")
        self.size_pill.setVisible(sizing)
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
        return sizing

    def sync(
        self,
        editor,
        *,
        compact: bool,
        tolerance: int,
        has_preview: bool,
        has_selection: bool,
        has_pending_commit: bool,
        palette_popup,
        text_options_popup,
    ) -> bool:
        self._cur_shape_mode = editor.shape_mode
        color_tool = (
            editor.tool in ("brush", "highlighter", "soft_brush", "eyedropper", "text", "fill", "magic_recolor", *SHAPE_TOOLS)
            or has_selection
        )
        self.color_pill.setVisible(color_tool)
        self.swatch_btn.set_brush(editor.brush_color, editor.brush_opacity, editor.prev_brush_color)
        pct = round(editor.brush_opacity * 100)
        self.opacity_badge.setText(f"{pct}%")
        self.opacity_badge.setVisible(color_tool and pct < 100 and not compact)
        palette_popup.sync(editor.brush_color, editor.brush_opacity, editor.recent_colors)

        is_box_shape = editor.tool in ("shape_rect", "shape_ellipse")
        self.shape_mode_pill.setVisible(is_box_shape)
        if is_box_shape:
            for m, btn in self.shape_mode_buttons.items():
                btn.blockSignals(True)
                btn.setChecked(m == editor.shape_mode)
                btn.blockSignals(False)

        is_color_scope = editor.tool in ("magic_erase", "magic_wand", "fill", "magic_recolor")
        self.scope_pill.setVisible(is_color_scope)

        is_recolor = editor.tool == "magic_recolor"
        self.recolor_mode_pill.setVisible(is_recolor)
        if is_recolor:
            mode = getattr(editor, "recolor_mode", "color")
            self.recolor_keep_btn.blockSignals(True)
            self.recolor_flat_btn.blockSignals(True)
            self.recolor_keep_btn.setChecked(mode == "color")
            self.recolor_flat_btn.setChecked(mode == "flat")
            self.recolor_keep_btn.blockSignals(False)
            self.recolor_flat_btn.blockSignals(False)

        is_text = editor.tool == "text"
        for w in (self.font_pill, self.style_pill, self.align_pill, self.decor_pill, self.more_text_btn):
            w.setVisible(is_text)
        if is_text:
            self.sync_text_controls(editor.text_style)
            if text_options_popup.isVisible():
                text_options_popup.sync(
                    editor.text_style,
                    show_shadow=not self.text_shadow_btn.isVisible(),
                    show_italic=not self.italic_btn.isVisible(),
                    show_underline=not self.underline_btn.isVisible(),
                    show_align=not self.align_pill.isVisible(),
                )

        sizing = self.sync_size_pill(editor, is_color_scope=is_color_scope, tolerance=tolerance)

        self.apply_preview_btn.setVisible(has_preview)
        self.apply_preview_btn.setToolTip(
            "Commit (Enter)" if has_pending_commit else (
                "Apply recolor (Enter)" if editor.tool == "magic_recolor" else "Apply color erase (Enter)"
            )
        )
        self.fill_selection_btn.setVisible(has_selection)
        self.delete_selection_btn.setVisible(has_selection)
        self.erase_outside_btn.setVisible(has_selection)
        self.deselect_btn.setVisible(has_preview or has_selection)
        self.sel_clip_pill.setVisible(has_selection)
        self.sel_ops_pill.setVisible(has_preview or has_selection)

        return color_tool or is_box_shape or is_color_scope or is_recolor or is_text or sizing or has_preview or has_selection

    def apply_responsive(
        self,
        available_width: int,
        inner_width: int,
        *,
        compact: bool,
        tight: bool,
        cur_tool: str,
        has_selection: bool,
        has_preview: bool,
    ) -> bool:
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

        _set_spacing(self.opts, 3 if compact else 6)
        _set_spacing(self.sel, 3 if compact else 5)
        _set_spacing(self.box, 4 if compact else 6)

        slider_w = 52 if tight else (70 if compact else 92)
        if self.size_slider.minimumWidth() != slider_w or self.size_slider.maximumWidth() != slider_w:
            self.size_slider.setFixedWidth(slider_w)
            changed = True

        if cur_tool == "text":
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
            _set_vis(self.bi_sep, show_it)
            _set_vis(self.underline_btn, show_ul)
            _set_vis(self.iu_sep, show_ul)
            _set_vis(self.text_shadow_btn, available_width >= 510)
            _set_vis(self.align_pill, available_width >= 460)

        color_tool = (
            cur_tool in ("brush", "highlighter", "soft_brush", "eyedropper", "text", "fill", "magic_recolor", *SHAPE_TOOLS)
            or has_selection
        )
        show_eye = cur_tool in ("text", "eyedropper") or (color_tool and not tight)
        _set_vis(self.eyedropper_btn, show_eye)
        _set_vis(self.color_sep, show_eye)

        if not self.isHidden():
            ctx_w = self.opts.sizeHint().width() + self.sel.sizeHint().width() + self.box.spacing()
            wrap_ctx = (has_selection or has_preview) and inner_width < ctx_w
            ctx_dir = QBoxLayout.TopToBottom if wrap_ctx else QBoxLayout.LeftToRight
            if self.box.direction() != ctx_dir:
                self.box.setDirection(ctx_dir)
                changed = True

        return changed
