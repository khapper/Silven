"""Контроллер горячих клавиш и контекстного меню PhotoWindow."""
from __future__ import annotations

from PySide6.QtCore import QMimeData, QUrl
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from .. import shortcuts, theme
from .draw import DRAW_TOOLS, SHAPE_TOOLS
from .ports import PhotoMenuHost


class PhotoMenuController:
    """Хранит таблицу горячих клавиш режима Photo и строит контекстное меню."""

    def __init__(self, host: PhotoMenuHost) -> None:
        self.host = host
        self.bindings: dict[str, list[str]] = {}
        self.shortcuts: dict[str, tuple] = {}
        self.reload_bindings()

    def reload_bindings(self, bindings: dict[str, list[str]] | None = None) -> None:
        self.bindings = shortcuts.load(mode="photo") if bindings is None else bindings
        self.shortcuts = self._build_shortcuts()

    def _build_shortcuts(self) -> dict[str, tuple]:
        h = self.host
        v = h.view
        dm = h.display_modes
        fo = h.file_ops
        repeat_ids = {a.id for a in shortcuts.PHOTO_ACTIONS if a.repeat}
        actions = {
            "next_file": lambda: v.step(+1),
            "prev_file": lambda: v.step(-1),
            "first_file": lambda: v.go_to(0),
            "last_file": lambda: v.go_to(len(v.files) - 1),
            "zoom_in": lambda: v.zoom_at(1.25),
            "zoom_out": lambda: v.zoom_at(0.8),
            "zoom_fit": v.reset_zoom,
            "zoom_100": lambda: v.zoom_at(1.0 / v.zoom),
            "toggle_editor": lambda: (dm.exit_pure_mode(), v.toggle_editor()),
            "rotate_cw": lambda: v.rotate(90),
            "rotate_ccw": lambda: v.rotate(-90),
            "crop": lambda: (dm.exit_pure_mode(), v.start_crop()),
            "brush": lambda: (dm.exit_pure_mode(), v.set_tool("view" if v.active_tool in DRAW_TOOLS else v.editor.last_draw_tool)),
            "shapes": lambda: (dm.exit_pure_mode(), v.set_tool("view" if v.active_tool in SHAPE_TOOLS else v.editor.last_shape_tool)),
            "text_tool": lambda: (dm.exit_pure_mode(), v.set_tool("view" if v.active_tool == "text" else "text")),
            "eraser": lambda: (dm.exit_pure_mode(), v.set_tool("view" if v.active_tool == "eraser" else "eraser")),
            "restore": lambda: (dm.exit_pure_mode(), v.set_tool("view" if v.active_tool == "restore" else "restore")),
            "eyedropper": lambda: (dm.exit_pure_mode(), v.set_tool("eyedropper")),
            "swap_colors": lambda: (dm.exit_pure_mode(), v.swap_brush_colors()),
            "brush_smaller": lambda: v.step_tool_size(-2),
            "brush_larger": lambda: v.step_tool_size(2),
            "overlay_file": lambda: (dm.exit_pure_mode(), fo.choose_overlay_file()),
            "paste_layer": lambda: (dm.exit_pure_mode(), fo.paste_overlay()),
            "undo": v.undo_edit,
            "redo": v.redo_edit,
            "copy_image": v.copy_image,
            "copy_merged": lambda: v.copy_image(merged=True),
            "cut_selection": lambda: v.copy_image(cut=True),
            "save_copy": lambda: fo.save_copy(None),
            "export_copy": fo.export_copy,
            "pure_mode": dm.toggle_pure_mode,
            "fullscreen": dm.toggle_fullscreen,
            "exit_mode": lambda: dm.exit_pure_mode() if dm.is_pure_mode() else dm.exit_fullscreen(),
            "on_top": h.toggle_on_top,
            "open": lambda: h.viewer.open_dialog(h.as_widget()),
            "delete_file": fo.delete_current_photo,
            "settings": lambda: h.open_settings(),
            "photo_info": h.open_info,
            "help": h.show_keys,
            "close": h.close,
        }
        return {
            key: (actions[aid], aid in repeat_ids)
            for aid, keys in self.bindings.items()
            if aid in actions
            for key in keys
        }

    def has_shortcut(self, token: str) -> bool:
        return token in self.shortcuts

    def run_shortcut(self, token: str, *, is_repeat: bool = False) -> bool:
        entry = self.shortcuts.get(token)
        if entry is None and token == "Shift+=":
            entry = self.shortcuts.get("=")
        if entry is None:
            return False
        fn, allow_repeat = entry
        if allow_repeat or not is_repeat:
            fn()
        return True

    def create_menu(self, *, parent=None):
        from ..widgets import RoundMenu
        from ..widgets.common import style_menu

        menu = RoundMenu(parent or self.host.display_window())
        return style_menu(
            menu,
            accent=theme.ACCENT,
            panel_alpha=max(0.84, float(getattr(self.host.cfg, "photo_panel_alpha", theme.PANEL_ALPHA))),
        )

    def _action_label(self, label: str, action_id: str) -> str:
        keys = self.bindings.get(action_id, [])
        return f"{label}\t{shortcuts.display(keys[0])}" if keys else label

    def show_menu(self, pos) -> None:
        h = self.host
        v = h.view
        dm = h.display_modes
        fo = h.file_ops
        m = self.create_menu()
        top = m.addAction(self._action_label("Always on Top", "on_top"), h.toggle_on_top)
        top.setCheckable(True)
        top.setChecked(h.on_top)
        pure_act = m.addAction(self._action_label("Picture-only Mode", "pure_mode"), dm.toggle_pure_mode)
        pure_act.setCheckable(True)
        pure_act.setChecked(dm.is_pure_mode())
        pure_act.setEnabled(dm.is_pure_mode() or not v.editing)
        fs_lbl = "Exit Full Screen" if h.isFullScreen() else "Full Screen"
        m.addAction(self._action_label(fs_lbl, "fullscreen"), dm.toggle_fullscreen)
        m.addAction("Fit to Screen", lambda: dm.set_screen_fit("fit"))
        m.addAction("Fill Screen", lambda: dm.set_screen_fit("fill"))
        m.addAction(self._action_label("Actual Size", "zoom_100"), lambda: v.zoom_at(1 / v.zoom))
        m.addAction("Fit to Window / 100%\tDouble-click", v.toggle_fit)
        m.addSeparator()

        edit_act = m.addAction(
            self._action_label("Photo Editor", "toggle_editor"),
            lambda: (dm.exit_pure_mode(), v.toggle_editor()),
        )
        edit_act.setCheckable(True)
        edit_act.setChecked(v.editing)

        sub = self.create_menu(parent=m)
        sub.setTitle("Edit && Layers")
        for tool_id, title, action_id in (
            ("brush", "Brush", "brush"),
            ("eraser", "Eraser", "eraser"),
            ("restore", "Restore Erased", "restore"),
            ("eyedropper", "Eyedropper", "eyedropper"),
        ):
            t_act = sub.addAction(
                self._action_label(title, action_id),
                lambda tid=tool_id: (dm.exit_pure_mode(), v.set_tool("view" if v.active_tool == tid else tid)),
            )
            t_act.setCheckable(True)
            t_act.setChecked(v.active_tool == tool_id)
        sub.addSeparator()
        sub.addAction(self._action_label("Crop…", "crop"), lambda: (dm.exit_pure_mode(), v.start_crop()))
        sub.addAction(self._action_label("Rotate Right 90°", "rotate_cw"), lambda: v.rotate(90))
        sub.addAction(self._action_label("Rotate Left 90°", "rotate_ccw"), lambda: v.rotate(-90))
        sub.addSeparator()
        sub.addAction(
            self._action_label("Overlay Image (Layer 2)…", "overlay_file"),
            lambda: (dm.exit_pure_mode(), fo.choose_overlay_file()),
        )
        sub.addAction(
            self._action_label("Paste as Layer 2", "paste_layer"),
            lambda: (dm.exit_pure_mode(), fo.paste_overlay()),
        )
        rem_layer = sub.addAction("Remove Layer 2", lambda: (dm.exit_pure_mode(), v.remove_overlay()))
        rem_layer.setEnabled(v.has_overlay())
        sub.addSeparator()
        merge = sub.addAction("Merge text and shapes into layer", v.merge_annotations)
        merge.setEnabled(v.has_annotations_or_pending())
        undo_act = sub.addAction(self._action_label("Undo", "undo"), v.undo_edit)
        undo_act.setEnabled(v.can_undo_edit())
        sub.addAction(self._action_label("Redo", "redo"), v.redo_edit).setEnabled(v.can_redo_edit())
        m.addMenu(sub)

        m.addAction(self._action_label("Copy Image or Selection", "copy_image"), v.copy_image)
        if v.path:
            path = str(v.path)

            def copy_file():
                data = QMimeData()
                data.setUrls([QUrl.fromLocalFile(path)])
                QApplication.clipboard().setMimeData(data)

            m.addAction("Copy File", copy_file)
            m.addAction("Copy File Path", lambda: QApplication.clipboard().setText(path))
        save = m.addAction(self._action_label("Save a Copy", "save_copy"), lambda: fo.save_copy(None))
        save.setEnabled(bool(v.rotation or v.has_edits))
        exp = m.addAction(self._action_label("Export Copy…", "export_copy"), fo.export_copy)
        exp.setEnabled(v.path is not None and not v.image.isNull())
        m.addSeparator()

        m.addAction(self._action_label("Open…", "open"), lambda: h.viewer.open_dialog(h.as_widget()))
        rev = m.addAction("Show in Explorer", fo.reveal_in_explorer)
        rev.setEnabled(v.path is not None)
        info_act = m.addAction(self._action_label("Photo Info / EXIF", "photo_info"), h.open_info)
        info_act.setEnabled(v.path is not None)
        m.addSeparator()

        m.addAction(self._action_label("Settings…", "settings"), lambda: h.open_settings())
        m.addAction(self._action_label("Keyboard Shortcuts", "help"), h.show_keys)
        m.addAction(self._action_label("Close", "close"), h.close)
        m.exec(v.mapToGlobal(pos))
        if isValid(m):
            m.deleteLater()
