"""Двухъярусная панель редактора фото (PhotoEditBar): нижний ярус инструментов + контекстный ярус."""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QAction, QColor, QCursor
from PySide6.QtWidgets import QBoxLayout, QFontDialog, QFrame, QHBoxLayout, QToolButton, QVBoxLayout, QWidget

from ..draw import (
    CURATED_FONTS,
    DRAW_TOOL_LABELS,
    DRAW_TOOLS,
    SHAPE_TOOL_LABELS,
    SHAPE_TOOLS,
    TEXT_BG_LABELS,
    TEXT_BG_MODES,
    TextStyle,
)
from .context_row import PhotoEditContextRow
from .icons import _make_tool_icon
from .popups import BrushPalettePopup, TextOptionsPopup
from .widgets import (
    ERASER_TOOL_LABELS,
    ERASER_TOOLS,
    FILL_TOOL_LABELS,
    FILL_TOOLS,
    SELECT_TOOLS,
    _make_pill,
    _MenuAction,
    _SplitToolButton,
    make_divider,
    make_icon_btn,
    make_label_btn,
)


class PhotoEditBar(QFrame):
    """Двухъярусная панель редактора фото: верхний контекстный ярус с капсулами + стабильный нижний ярус инструментов."""

    tool_selected = Signal(str)
    layer_selected = Signal(str)
    brush_changed = Signal(int)
    shape_width_changed = Signal(int)
    shape_mode_changed = Signal(str)
    text_style_changed = Signal(object)
    tolerance_changed = Signal(int)
    apply_preview_clicked = Signal()
    fill_selection_clicked = Signal()
    delete_selection_clicked = Signal()
    erase_outside_clicked = Signal()
    deselect_clicked = Signal()
    brush_color_changed = Signal(QColor)
    brush_opacity_changed = Signal(float)
    recolor_mode_changed = Signal(str)
    swap_colors_clicked = Signal()
    add_layer_clicked = Signal()
    remove_layer_clicked = Signal()
    undo_clicked = Signal()
    redo_clicked = Signal()
    compare_changed = Signal(bool)
    copy_clicked = Signal()
    cut_clicked = Signal()
    contiguous_changed = Signal(bool)
    anti_alias_changed = Signal(bool)
    erase_opacity_changed = Signal(int)
    sample_all_layers_changed = Signal(bool)
    sample_size_changed = Signal(int)
    save_clicked = Signal()
    export_clicked = Signal()
    close_clicked = Signal()
    layout_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PhotoEditBar")
        self.setAttribute(Qt.WA_StyledBackground)
        self._compact = False
        self._cur_tool = "view"
        self._last_draw_tool = "brush"
        self._last_fill_tool = "fill"
        self._last_shape_tool = "shape_arrow"
        self._last_eraser_tool = "eraser"
        self._last_select_tool = "lasso"
        self._text_style = TextStyle()
        self._has_selection = False
        self._has_preview = False
        self._has_overlay = False
        self._closed_menu_anchor: QWidget | None = None
        self._closed_menu_at: float = 0.0

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(8, 5, 8, 5)
        self._root.setSpacing(5)

        self._build_context_row()
        self._row_sep = QFrame(self, objectName="PhotoRowSep")
        self._row_sep.setFixedHeight(1)
        self._root.addWidget(self._row_sep)
        self._build_main_row()
        self._build_popups()

    def _build_context_row(self) -> None:
        ctx = self.context_row = PhotoEditContextRow(self)
        self._context_wrap = ctx
        self._root.addWidget(ctx, 0, Qt.AlignHCenter)

        # Публичные ссылки на элементы верхнего яруса
        self.swatch_btn = ctx.swatch_btn
        self.eyedropper_btn = ctx.eyedropper_btn
        self.shape_mode_buttons = ctx.shape_mode_buttons
        self.local_scope_btn = ctx.local_scope_btn
        self.all_scope_btn = ctx.all_scope_btn
        self.connected_btn = ctx.local_scope_btn
        self.aa_btn = ctx.aa_btn
        self.sample_size_btn = ctx.sample_size_btn
        self.sample_layers_btn = ctx.sample_layers_btn
        self.erase_opacity_lbl = ctx.erase_opacity_lbl
        self.font_btn = ctx.font_btn
        self.font_size = ctx.font_size
        self.bold_btn = ctx.bold_btn
        self.italic_btn = ctx.italic_btn
        self.underline_btn = ctx.underline_btn
        self.align_buttons = ctx.align_buttons
        self.text_align_btn = ctx.align_buttons["left"]
        self.text_bg_btn = ctx.text_bg_btn
        self.text_outline_btn = ctx.text_outline_btn
        self.text_shadow_btn = ctx.text_shadow_btn
        self.more_text_btn = ctx.more_text_btn
        self.size_slider = ctx.size_slider
        self.size_lbl = ctx.size_lbl
        self.copy_btn = ctx.copy_btn
        self.cut_btn = ctx.cut_btn
        self._apply_preview = ctx.apply_preview_btn
        self._fill_selection = ctx.fill_selection_btn
        self._delete_selection = ctx.delete_selection_btn
        self._erase_outside = ctx.erase_outside_btn
        self._deselect = ctx.deselect_btn

        ctx.tool_selected.connect(self.tool_selected)
        ctx.palette_requested.connect(self._toggle_palette)
        ctx.shape_mode_changed.connect(self.shape_mode_changed)
        ctx.contiguous_changed.connect(self.contiguous_changed)
        ctx.anti_alias_changed.connect(self.anti_alias_changed)
        ctx.erase_opacity_changed.connect(self.erase_opacity_changed)
        ctx.sample_all_layers_changed.connect(self.sample_all_layers_changed)
        ctx.sample_size_changed.connect(self.sample_size_changed)
        ctx.recolor_mode_changed.connect(self.recolor_mode_changed)
        ctx.font_menu_requested.connect(self._font_menu)
        ctx.font_size_changed.connect(self._on_font_size)
        ctx.text_toggle_changed.connect(self._on_text_toggle)
        ctx.text_align_changed.connect(self._set_text_align)
        ctx.text_bg_menu_requested.connect(self._text_bg_menu)
        ctx.text_options_requested.connect(self._toggle_text_options)
        ctx.brush_changed.connect(self.brush_changed)
        ctx.shape_width_changed.connect(self.shape_width_changed)
        ctx.tolerance_changed.connect(self.tolerance_changed)
        ctx.apply_preview_clicked.connect(self.apply_preview_clicked)
        ctx.fill_selection_clicked.connect(self.fill_selection_clicked)
        ctx.copy_clicked.connect(self.copy_clicked)
        ctx.cut_clicked.connect(self.cut_clicked)
        ctx.delete_selection_clicked.connect(self.delete_selection_clicked)
        ctx.erase_outside_clicked.connect(self.erase_outside_clicked)
        ctx.deselect_clicked.connect(self.deselect_clicked)

    def _build_main_row(self) -> None:
        self._main_wrap = QWidget(self)
        self._main_box = QBoxLayout(QBoxLayout.LeftToRight, self._main_wrap)
        self._main_box.setContentsMargins(0, 0, 0, 0)
        self._main_box.setSpacing(6)
        self._tools = QHBoxLayout()
        self._tools.setContentsMargins(0, 0, 0, 0)
        self._tools.setSpacing(3)
        self._actions = QHBoxLayout()
        self._actions.setContentsMargins(0, 0, 0, 0)
        self._actions.setSpacing(3)

        self._action_divider = make_divider()
        self._main_box.addLayout(self._tools)
        self._main_box.addWidget(self._action_divider)
        self._main_box.addLayout(self._actions)
        self._main_box.setAlignment(self._tools, Qt.AlignHCenter)
        self._main_box.setAlignment(self._actions, Qt.AlignHCenter)
        self._root.addWidget(self._main_wrap)

        self._tool_seps: list[QFrame] = []
        self._build_tool_buttons()
        self._build_action_buttons()

    def _add_tool_sep(self) -> QWidget:
        wrap = QWidget(self)
        lay = QHBoxLayout(wrap)
        lay.setContentsMargins(3, 0, 3, 0)
        lay.setSpacing(0)
        lay.addWidget(make_divider())
        self._tools.addWidget(wrap)
        self._tool_seps.append(wrap)
        return wrap

    def _build_tool_buttons(self) -> None:
        # 1. Навигация
        self.pan_btn = make_icon_btn("pan", "Pan (Esc / Space) · drag corner to rotate", checkable=True, vector=True, target_lay=self._tools)
        self.move_btn = make_icon_btn("move", "Move object · drag corner to resize · outside to rotate", checkable=True, vector=True, target_lay=self._tools)
        self.pan_btn.clicked.connect(lambda: self.tool_selected.emit("view"))
        self.move_btn.clicked.connect(lambda: self.tool_selected.emit("move"))
        self._add_tool_sep()

        # 2. Рисование: Brush ▾ · Shapes ▾ · Text
        self.brush_btn = _SplitToolButton("Brush", "Drawing tools: Brush, Marker, Soft Brush, Blur, Pixelate (D)", self)
        self.brush_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.brush_btn.setIcon(_make_tool_icon("brush"))
        self.brush_btn.setIconSize(QSize(14, 14))
        self.draw_actions: dict[str, _MenuAction] = {}
        for key in DRAW_TOOLS:
            act = _MenuAction(_make_tool_icon(key), DRAW_TOOL_LABELS[key], self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.draw_actions[key] = act
        self.brush_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_draw_tool))
        self.brush_btn.menu_requested.connect(self._draw_menu)
        self._tools.addWidget(self.brush_btn)

        self.fill_btn = _SplitToolButton("Fill", "Fill (Paint Bucket), Magic Recolor", self)
        self.fill_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.fill_btn.setIcon(_make_tool_icon("fill"))
        self.fill_btn.setIconSize(QSize(14, 14))
        self.fill_actions: dict[str, _MenuAction] = {}
        for key in FILL_TOOLS:
            act = _MenuAction(_make_tool_icon(key), FILL_TOOL_LABELS[key], self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.fill_actions[key] = act
        self.fill_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_fill_tool))
        self.fill_btn.menu_requested.connect(self._fill_menu)
        self._tools.addWidget(self.fill_btn)

        self.shape_btn = _SplitToolButton("Shapes", "Shapes: Arrow, Line, Rectangle, Ellipse", self)
        self.shape_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.shape_btn.setIcon(_make_tool_icon("shape_arrow"))
        self.shape_btn.setIconSize(QSize(14, 14))
        self.shape_actions: dict[str, _MenuAction] = {}
        for key in SHAPE_TOOLS:
            act = _MenuAction(_make_tool_icon(key), SHAPE_TOOL_LABELS[key], self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.shape_actions[key] = act
        self.shape_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_shape_tool))
        self.shape_btn.menu_requested.connect(self._shape_menu)
        self._tools.addWidget(self.shape_btn)

        self.text_btn = make_icon_btn("text", "Text tool", checkable=True, vector=True, target_lay=self._tools)
        self.text_btn.clicked.connect(lambda: self.tool_selected.emit("text"))
        self._add_tool_sep()

        # 3. Ретушь: Eraser ▾ (Eraser / Magic Eraser / Heal) + Restore erased
        self.region_buttons: dict[str, object] = {}
        self.eraser_btn = _SplitToolButton("Eraser", "Eraser (B), Magic Eraser, Heal", self)
        self.eraser_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.eraser_btn.setIcon(_make_tool_icon("eraser"))
        self.eraser_btn.setIconSize(QSize(14, 14))
        self.eraser_actions: dict[str, _MenuAction] = {}
        for key in ERASER_TOOLS:
            act = _MenuAction(_make_tool_icon(key), ERASER_TOOL_LABELS[key], self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.eraser_actions[key] = act
        self.region_buttons["magic_erase"] = self.eraser_actions["magic_erase"]
        self.region_buttons["heal"] = self.eraser_actions["heal"]
        self.heal_btn = self.eraser_actions["heal"]
        self.eraser_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_eraser_tool))
        self.eraser_btn.menu_requested.connect(self._eraser_menu)
        self._tools.addWidget(self.eraser_btn)

        self.restore_btn = make_icon_btn("restore", "Restore erased pixels (U)", checkable=True, vector=True, target_lay=self._tools)
        self.restore_btn.clicked.connect(lambda: self.tool_selected.emit("restore"))
        self._add_tool_sep()

        # 4. Выделение и кроп: Select ▾ + Crop
        self.select_btn = _SplitToolButton("Select", "Selection tools: Rectangle, Ellipse, Lasso, Polygon, Magnetic, Magic Wand", self)
        self.select_btn.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.select_btn.setIcon(_make_tool_icon("lasso"))
        self.select_btn.setIconSize(QSize(14, 14))
        self.selection_names = {
            "rectangle": "Rectangle",
            "ellipse": "Ellipse",
            "lasso": "Lasso",
            "polygon": "Polygon",
            "magnetic_lasso": "Magnetic",
            "magic_wand": "Magic Wand",
        }
        sel_icons = {
            "rectangle": "shape_rect",
            "ellipse": "shape_ellipse",
            "lasso": "lasso",
            "polygon": "lasso",
            "magnetic_lasso": "magnetic_lasso",
            "magic_wand": "magic_erase",
        }
        for key in SELECT_TOOLS:
            title = "Magnetic Lasso (anchors)" if key == "magnetic_lasso" else self.selection_names[key]
            act = _MenuAction(_make_tool_icon(sel_icons[key]), title, self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, name=key: self.tool_selected.emit(name))
            self.region_buttons[key] = act
        self.select_btn.primary_clicked.connect(lambda: self.tool_selected.emit(self._last_select_tool))
        self.select_btn.menu_requested.connect(self._selection_menu)
        self._tools.addWidget(self.select_btn)

        self.crop_btn = make_icon_btn("crop", "Crop active layer or canvas (C)", checkable=True, vector=True, target_lay=self._tools)
        self.crop_btn.clicked.connect(lambda: self.tool_selected.emit("crop"))

    def _build_action_buttons(self) -> None:
        self.base_layer_btn = make_label_btn("Base", "Edit the background")
        self.top_layer_btn = make_label_btn("Object", "Edit the inserted object")
        self.base_layer_btn.setProperty("layerTab", True)
        self.top_layer_btn.setProperty("layerTab", True)
        self.base_layer_btn.clicked.connect(lambda: self.layer_selected.emit("base"))
        self.top_layer_btn.clicked.connect(lambda: self.layer_selected.emit("overlay"))
        self._layer_pill, _ = _make_pill(self, self.base_layer_btn, self.top_layer_btn, spacing=2)
        self._actions.addWidget(self._layer_pill)

        self.add_btn = make_icon_btn("add", "Overlay another image on top", target_lay=self._actions)
        self.del_layer_btn = make_icon_btn("trash", "Remove Layer 2", vector=True, target_lay=self._actions)
        self._hist_sep = make_divider()
        self._actions.addWidget(self._hist_sep)
        self.undo_btn = make_icon_btn("undo", "Undo (Ctrl+Z)", vector=True, target_lay=self._actions)
        self.redo_btn = make_icon_btn("redo", "Redo (Ctrl+Y)", vector=True, target_lay=self._actions)
        self.compare_btn = make_icon_btn("compare", "Before / After (hold \\)", vector=True, target_lay=self._actions)
        self._save_sep = make_divider()
        self._actions.addSpacing(2)
        self._actions.addWidget(self._save_sep)
        self._actions.addSpacing(2)
        self.save_btn = make_icon_btn("save", "Save composite copy (Ctrl+S)", vector=True, target_lay=self._actions)
        self.export_btn = make_icon_btn(
            "export",
            "Export copy… (resize, format, target size, EXIF — Ctrl+Shift+S)",
            vector=True,
            target_lay=self._actions,
        )
        self.close_btn = make_icon_btn("close", "Hide edit bar", vector=True, target_lay=self._actions)

        self.add_btn.clicked.connect(self.add_layer_clicked)
        self.del_layer_btn.clicked.connect(self.remove_layer_clicked)
        self.undo_btn.clicked.connect(self.undo_clicked)
        self.redo_btn.clicked.connect(self.redo_clicked)
        self.compare_btn.pressed.connect(lambda: self.compare_changed.emit(True))
        self.compare_btn.released.connect(lambda: self.compare_changed.emit(False))
        self.save_btn.clicked.connect(self.save_clicked)
        self.export_btn.clicked.connect(self.export_clicked)
        self.close_btn.clicked.connect(self.close_clicked)

    def _build_popups(self) -> None:
        self.palette_popup = BrushPalettePopup(self)
        self.palette_popup.color_picked.connect(self._on_palette_color)
        self.palette_popup.opacity_changed.connect(self.brush_opacity_changed)
        self.palette_popup.eyedropper_requested.connect(lambda: self.tool_selected.emit("eyedropper"))
        self.palette_popup.swap_requested.connect(self.swap_colors_clicked)
        self.palette_popup.closed.connect(lambda: self._mark_closed(self.swatch_btn))

        self.text_options_popup = TextOptionsPopup(self)
        self.text_options_popup.preset_selected.connect(self.text_style_changed)
        self.text_options_popup.option_changed.connect(self._set_text_option)
        self.text_options_popup.closed.connect(lambda: self._mark_closed(self.more_text_btn))

    # --- адаптивная раскладка -----------------------------------------------------
    def measure_for_width(self, available_width: int) -> QSize:
        compact = available_width < 580
        tight = available_width < 460
        self._compact = compact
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

        def _set_text(btn: QToolButton, txt: str) -> None:
            nonlocal changed
            if btn.text() != txt:
                btn.setText(txt)
                changed = True

        spacing = 0 if tight else (1 if compact else 3)
        _set_spacing(self._tools, spacing)
        _set_spacing(self._actions, spacing)
        margin_x = 4 if tight else 8
        cur_m = self._root.contentsMargins()
        if cur_m.left() != margin_x or cur_m.right() != margin_x:
            self._root.setContentsMargins(margin_x, cur_m.top(), margin_x, cur_m.bottom())
            changed = True

        style = Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon
        for btn in (self.brush_btn, self.fill_btn, self.shape_btn, self.eraser_btn, self.select_btn):
            if btn.toolButtonStyle() != style:
                btn.setToolButtonStyle(style)
                changed = True
        for sep in self._tool_seps:
            _set_vis(sep, not tight)

        _set_text(self.base_layer_btn, "L1" if compact else "Base")
        _set_text(self.top_layer_btn, "L2" if compact else "Object")

        margins = self._root.contentsMargins()
        frame = self.contentsMargins()
        inner_width = max(120, available_width - margins.left() - margins.right() - frame.left() - frame.right())

        main_w = self._tools.sizeHint().width() + self._actions.sizeHint().width() + self._action_divider.width() + 2 * self._main_box.spacing()
        wrap_main = inner_width < main_w
        main_dir = QBoxLayout.TopToBottom if wrap_main else QBoxLayout.LeftToRight
        if self._main_box.direction() != main_dir:
            self._main_box.setDirection(main_dir)
            changed = True
        _set_vis(self._action_divider, not wrap_main)

        if self.context_row.apply_responsive(
            available_width,
            inner_width,
            compact=compact,
            tight=tight,
            cur_tool=self._cur_tool,
            has_selection=self._has_selection,
            has_preview=self._has_preview,
        ):
            changed = True

        if changed:
            self._root.invalidate()
            self._root.activate()
        return self.sizeHint()

    def hideEvent(self, e) -> None:
        self.compare_changed.emit(False)
        super().hideEvent(e)

    def event(self, e) -> bool:
        handled = super().event(e)
        if e.type() == QEvent.LayoutRequest and self.isVisible():
            self.layout_changed.emit()
        return handled

    # --- выпадающие меню и поповеры -----------------------------------------------
    def _mark_closed(self, anchor: QWidget) -> None:
        self._closed_menu_anchor = anchor
        self._closed_menu_at = time.monotonic()

    def _just_closed(self, anchor: QWidget) -> bool:
        if anchor is self._closed_menu_anchor and (time.monotonic() - self._closed_menu_at) < 0.25:
            self._closed_menu_anchor = None
            return True
        return False

    def _exec_bar_menu(self, anchor: QToolButton, actions) -> None:
        if self._just_closed(anchor):
            return
        menu = self.window().create_menu(parent=self)
        for act in actions:
            menu.addAction(act)
        pos = anchor.mapToGlobal(anchor.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()
        if anchor.rect().contains(anchor.mapFromGlobal(QCursor.pos())):
            self._mark_closed(anchor)

    def _draw_menu(self) -> None:
        self._exec_bar_menu(self.brush_btn, [self.draw_actions[k] for k in DRAW_TOOLS])
        self.brush_btn.setChecked(self._cur_tool in DRAW_TOOLS)

    def _fill_menu(self) -> None:
        self._exec_bar_menu(self.fill_btn, [self.fill_actions[k] for k in FILL_TOOLS])
        self.fill_btn.setChecked(self._cur_tool in FILL_TOOLS)

    def _shape_menu(self) -> None:
        self._exec_bar_menu(self.shape_btn, [self.shape_actions[k] for k in SHAPE_TOOLS])
        self.shape_btn.setChecked(self._cur_tool in SHAPE_TOOLS)

    def _eraser_menu(self) -> None:
        self._exec_bar_menu(self.eraser_btn, [self.eraser_actions[k] for k in ERASER_TOOLS])
        self.eraser_btn.setChecked(self._cur_tool in ERASER_TOOLS)

    def _selection_menu(self) -> None:
        self._exec_bar_menu(self.select_btn, [self.region_buttons[k] for k in SELECT_TOOLS])
        self.select_btn.setChecked(self._cur_tool in SELECT_TOOLS)

    def _emit_text_style(self) -> None:
        self.text_style_changed.emit(self._text_style.copy())

    def _font_menu(self) -> None:
        if self._just_closed(self.font_btn):
            return
        menu = self.window().create_menu(parent=self)
        for family in CURATED_FONTS:
            act = QAction(family, menu)
            act.setCheckable(True)
            act.setChecked(self._text_style.font_family == family)
            preview = act.font()
            preview.setFamily(family)
            act.setFont(preview)
            act.triggered.connect(lambda _=False, f=family: self._set_font_family(f))
            menu.addAction(act)
        menu.addSeparator()
        more = QAction("More fonts…", menu)
        more.triggered.connect(self._choose_custom_font)
        menu.addAction(more)
        pos = self.font_btn.mapToGlobal(self.font_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()
        if self.font_btn.rect().contains(self.font_btn.mapFromGlobal(QCursor.pos())):
            self._mark_closed(self.font_btn)

    def _set_font_family(self, family: str) -> None:
        self._text_style.font_family = family
        self._emit_text_style()

    def _choose_custom_font(self) -> None:
        ok, font = QFontDialog.getFont(self._text_style.make_font(), self, "Choose font")
        if ok:
            self._text_style.font_family = font.family()
            self._emit_text_style()

    def _on_font_size(self, val: int) -> None:
        self._text_style.font_size = max(6, min(999, int(val)))
        self._emit_text_style()

    def _on_text_toggle(self) -> None:
        self._text_style.bold = self.bold_btn.isChecked()
        self._text_style.italic = self.italic_btn.isChecked()
        self._text_style.underline = self.underline_btn.isChecked()
        self._text_style.outline = self.text_outline_btn.isChecked()
        self._text_style.shadow = self.text_shadow_btn.isChecked()
        self._emit_text_style()

    def _set_text_align(self, mode: str) -> None:
        self._text_style.align = mode
        for m, btn in self.align_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(m == mode)
            btn.blockSignals(False)
        self._emit_text_style()

    def _toggle_text_options(self) -> None:
        if self.text_options_popup.isVisible():
            self.text_options_popup.hide()
            return
        if self._just_closed(self.more_text_btn):
            return
        self.text_options_popup.sync(
            self._text_style,
            show_shadow=not self.text_shadow_btn.isVisible(),
            show_italic=not self.italic_btn.isVisible(),
            show_underline=not self.underline_btn.isVisible(),
            show_align=not self.context_row.align_pill.isVisible(),
        )
        self.text_options_popup.adjustSize()
        pos = self.more_text_btn.mapToGlobal(QPoint(0, 0))
        x = pos.x() - self.text_options_popup.width() + self.more_text_btn.width()
        y = pos.y() - self.text_options_popup.height() - 8
        self.text_options_popup.move(x, y)
        self.text_options_popup.show()

    def _set_text_option(self, field: str, value) -> None:
        if field in ("shadow", "italic", "underline"):
            setattr(self._text_style, field, bool(value))
        elif field == "align":
            self._text_style.align = str(value)
        else:
            setattr(self._text_style, field, int(value))
            if field == "outline_percent":
                self._text_style.outline = int(value) > 0
            if field == "background_opacity" and self._text_style.bg_mode == "none" and int(value) > 0:
                self._text_style.bg_mode = "dark"
        self._emit_text_style()

    def _text_bg_menu(self) -> None:
        if self._just_closed(self.text_bg_btn):
            return
        menu = self.window().create_menu(parent=self)
        for mode in TEXT_BG_MODES:
            act = QAction(TEXT_BG_LABELS[mode], menu)
            act.setCheckable(True)
            act.setChecked(self._text_style.bg_mode == mode)
            act.triggered.connect(lambda _=False, m=mode: self._set_text_bg(m))
            menu.addAction(act)
        pos = self.text_bg_btn.mapToGlobal(self.text_bg_btn.rect().topLeft())
        pos.setY(pos.y() - menu.sizeHint().height() - 6)
        menu.exec(pos)
        menu.deleteLater()
        if self.text_bg_btn.rect().contains(self.text_bg_btn.mapFromGlobal(QCursor.pos())):
            self._mark_closed(self.text_bg_btn)

    def _set_text_bg(self, mode: str) -> None:
        self._text_style.bg_mode = mode
        self._emit_text_style()

    def _toggle_palette(self) -> None:
        if self.palette_popup.isVisible():
            self.palette_popup.hide()
            return
        if self._just_closed(self.swatch_btn):
            return
        self.palette_popup.adjustSize()
        pos = self.swatch_btn.mapToGlobal(QPoint(0, 0))
        x = pos.x() - self.palette_popup.width() // 2 + self.swatch_btn.width() // 2
        y = pos.y() - self.palette_popup.height() - 8
        self.palette_popup.move(x, y)
        self.palette_popup.show()

    def _on_palette_color(self, color: QColor) -> None:
        self.swatch_btn.set_color(color)
        self.brush_color_changed.emit(color)

    # --- синхронизация состояния --------------------------------------------------
    def _sync_tool_row(self, editor, *, has_image: bool, has_overlay: bool, has_selection: bool) -> None:
        for tool_name, button in (
            ("view", self.pan_btn),
            ("move", self.move_btn),
            ("eyedropper", self.eyedropper_btn),
            ("text", self.text_btn),
            ("crop", self.crop_btn),
            ("restore", self.restore_btn),
        ):
            button.setChecked(editor.tool == tool_name)

        self.brush_btn.setChecked(editor.tool in DRAW_TOOLS)
        self.fill_btn.setChecked(editor.tool in FILL_TOOLS)
        self.shape_btn.setChecked(editor.tool in SHAPE_TOOLS)
        self.eraser_btn.setChecked(editor.tool in ERASER_TOOLS)
        self.select_btn.setChecked(editor.tool in SELECT_TOOLS)

        for key, act in self.draw_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)
        for key, act in self.fill_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)
        for key, act in self.shape_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)
        for key, act in self.eraser_actions.items():
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)
        for key in SELECT_TOOLS:
            act = self.region_buttons[key]
            act.setChecked(editor.tool == key)
            act.setEnabled(has_image)

        draw_key = editor.tool if editor.tool in DRAW_TOOLS else editor.last_draw_tool
        self.brush_btn.setText(DRAW_TOOL_LABELS.get(draw_key, "Brush"))
        if self.brush_btn.property("drawIcon") != draw_key:
            self.brush_btn.setIcon(_make_tool_icon(draw_key))
            self.brush_btn.setProperty("drawIcon", draw_key)

        fill_key = editor.tool if editor.tool in FILL_TOOLS else getattr(editor, "last_fill_tool", "fill")
        self.fill_btn.setText("Recolor" if editor.tool == "magic_recolor" else "Fill")
        if self.fill_btn.property("fillIcon") != fill_key:
            self.fill_btn.setIcon(_make_tool_icon(fill_key))
            self.fill_btn.setProperty("fillIcon", fill_key)

        shape_key = editor.tool if editor.tool in SHAPE_TOOLS else editor.last_shape_tool
        self.shape_btn.setText(SHAPE_TOOL_LABELS.get(shape_key, "Shapes") if editor.tool in SHAPE_TOOLS else "Shapes")
        if self.shape_btn.property("shapeIcon") != shape_key:
            self.shape_btn.setIcon(_make_tool_icon(shape_key))
            self.shape_btn.setProperty("shapeIcon", shape_key)

        eraser_key = editor.tool if editor.tool in ERASER_TOOLS else editor.last_eraser_tool
        self.eraser_btn.setText(ERASER_TOOL_LABELS.get(eraser_key, "Eraser") if editor.tool in ERASER_TOOLS else "Eraser")
        if self.eraser_btn.property("eraserIcon") != eraser_key:
            self.eraser_btn.setIcon(_make_tool_icon(eraser_key))
            self.eraser_btn.setProperty("eraserIcon", eraser_key)

        sel_key = editor.tool if editor.tool in SELECT_TOOLS else editor.last_select_tool
        self.select_btn.setText(self.selection_names.get(editor.tool, "Select"))
        sel_icon = {
            "magic_wand": "magic_erase",
            "magnetic_lasso": "magnetic_lasso",
            "rectangle": "shape_rect",
            "ellipse": "shape_ellipse",
        }.get(sel_key, "lasso")
        if self.select_btn.property("selectionIcon") != sel_icon:
            self.select_btn.setIcon(_make_tool_icon(sel_icon))
            self.select_btn.setProperty("selectionIcon", sel_icon)

        for b in (
            self.brush_btn, self.fill_btn, self.shape_btn, self.text_btn, self.eraser_btn,
            self.restore_btn, self.select_btn, self.crop_btn, self.eyedropper_btn, self.swatch_btn,
        ):
            b.setEnabled(has_image)
        self.move_btn.setEnabled(has_image and has_overlay)
        self.move_btn.setVisible(has_overlay)
        self._layer_pill.setVisible(has_overlay)
        self.base_layer_btn.setText("L1" if self._compact else "Base")
        self.top_layer_btn.setText("L2" if self._compact else "Object")
        self.base_layer_btn.setEnabled(has_image)
        self.top_layer_btn.setEnabled(has_image and has_overlay)
        self.base_layer_btn.setChecked(editor.active_layer == "base" or not has_overlay)
        self.top_layer_btn.setChecked(has_overlay and editor.active_layer == "overlay")
        self.add_btn.setVisible(editor.tool != "text")
        self.del_layer_btn.setVisible(has_overlay)
        self._hist_sep.setVisible(has_overlay or editor.tool != "text")

    def sync(
        self,
        editor,
        *,
        has_image: bool,
        tolerance: int = 32,
        contiguous: bool = True,
        anti_alias: bool = True,
        erase_opacity: int = 100,
        sample_all_layers: bool = False,
        sample_size: int = 1,
        has_preview: bool = False,
        preview_ready: bool = True,
        has_selection: bool = False,
        has_pending_commit: bool = False,
    ) -> None:
        has_overlay = editor.overlay is not None
        self._cur_tool = editor.tool
        self._last_draw_tool = editor.last_draw_tool
        self._last_fill_tool = getattr(editor, "last_fill_tool", "fill")
        self._last_shape_tool = editor.last_shape_tool
        self._last_eraser_tool = editor.last_eraser_tool
        self._last_select_tool = editor.last_select_tool
        self._text_style = editor.text_style.copy()
        self._has_selection = has_selection
        self._has_preview = has_preview
        self._has_overlay = has_overlay

        self._sync_tool_row(editor, has_image=has_image, has_overlay=has_overlay, has_selection=has_selection)
        has_context = self.context_row.sync(
            editor,
            compact=self._compact,
            tolerance=tolerance,
            contiguous=contiguous,
            anti_alias=anti_alias,
            erase_opacity=erase_opacity,
            sample_all_layers=sample_all_layers,
            sample_size=sample_size,
            has_preview=has_preview,
            has_selection=has_selection,
            has_pending_commit=has_pending_commit,
            palette_popup=self.palette_popup,
            text_options_popup=self.text_options_popup,
        )
        self.context_row.apply_preview_btn.setEnabled(preview_ready)
        self.context_row.setVisible(has_context)
        self._row_sep.setVisible(has_context)

        self.add_btn.setEnabled(has_image)
        self.del_layer_btn.setEnabled(has_overlay)
        self.undo_btn.setEnabled(editor.can_undo())
        self.redo_btn.setEnabled(editor.can_redo())
        self.compare_btn.setEnabled(has_image and (editor.dirty or has_overlay))
        self.save_btn.setEnabled(has_image and (editor.dirty or has_overlay))
        self.export_btn.setEnabled(has_image)
