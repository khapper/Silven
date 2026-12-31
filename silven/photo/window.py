"""Фасад окна просмотра фотографий (PhotoWindow) с композицией контроллеров."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget

from .. import APP_NAME
from ..keys import key_name
from ..settings import Settings
from ..titlebar import (
    WindowTitleController,
    apply_backdrop,
    apply_custom_frame_margins,
    apply_media_aspect_sizing_msg,
    apply_on_top,
    fit_window_aspect_preserving_size,
    fit_window_to_content,
    setup_window_chrome,
    sync_titlebar_on_show,
    window_frame_options,
)
from .bar_autohide import BarAutohideController
from .common import TRANSLUCENT
from .display_modes import DisplayModeController
from .file_ops import PhotoFileOpsController
from .home import PhotoToolbar, _PhotoHome
from .menu_shortcuts import PhotoMenuController
from .view import PhotoView

if TYPE_CHECKING:
    from .app import PhotoApp


class PhotoWindow(QWidget):
    """Окно одного фото. viewer (PhotoApp) открывает файлы и завершает процесс,
    когда закрыто последнее окно."""

    def __init__(self, viewer: PhotoApp):
        super().__init__(None, Qt.Window)
        self.viewer = viewer
        self._closing = False
        self._last_fit_key = None
        self._was_editing = False
        self._fit_ready = False
        self._user_moved = False
        self._programmatic_move = False
        self.cfg = Settings()
        from ..widgets.common import apply_tooltip_policy

        apply_tooltip_policy(self.cfg.show_tooltips)
        setup_window_chrome(
            self,
            title=APP_NAME,
            translucent=TRANSLUCENT and self.cfg.window_frame_mode != "system",
            accept_drops=True,
            min_size=(420, 300),
            init_attrs=True,
        )
        glass_frame, highlight = window_frame_options(TRANSLUCENT, self.cfg.window_frame_mode)
        if glass_frame:
            apply_custom_frame_margins(self)

        self.view = PhotoView(self, owner=self, confirm_leave=self.confirm_leave)
        self.bar = PhotoToolbar(self)
        self._edit_bar = None
        self._empty_home: _PhotoHome | None = None

        self._titlebar = WindowTitleController(
            self,
            mode="compact",
            glass_frame=glass_frame,
            system_frame=self.cfg.window_frame_mode == "system",
            highlight_active=highlight,
            animations=lambda: self.cfg.animations,
            on_pin=self.toggle_on_top,
            on_settings=self.open_settings,
            is_busy=lambda: QApplication.activePopupWidget() is not None,
        )
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        if not self._system_frame:
            self._layout.addWidget(self._titlebar.compact_bar)
        else:
            self._dock_actions()
        self._layout.addWidget(self.view, 1)

        # Композиция контроллеров (порты объявлены в silven/photo/ports.py)
        self.bar_autohide = BarAutohideController(self)
        self.display_modes = DisplayModeController(self)
        self.file_ops = PhotoFileOpsController(self)
        self.menu_shortcuts = PhotoMenuController(self)

        self.view.changed.connect(self._refresh)
        self.view.crop_finished.connect(self.save_copy)
        b = self.bar
        b.first.clicked.connect(lambda: self.view.go_to(0))
        b.prev.clicked.connect(lambda: self.view.step(-1))
        b.next.clicked.connect(lambda: self.view.step(+1))
        b.last.clicked.connect(lambda: self.view.go_to(len(self.view.files) - 1))
        b.rotate.clicked.connect(lambda: self.view.rotate(90))
        b.crop.clicked.connect(self.view.start_crop)
        b.edit.clicked.connect(lambda: self.view.toggle_editor())
        b.info.clicked.connect(self.open_info)
        b.fullscreen.clicked.connect(self.toggle_fullscreen)

        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.show_menu)

    # --- реализация портов контроллеров -------------------------------------------
    def as_widget(self) -> QWidget:
        return self

    def edit_bar_if_created(self):
        return self._edit_bar

    def is_closing(self) -> bool:
        return self._closing

    def is_system_frame(self) -> bool:
        return bool(self._system_frame)

    def is_pure_window(self) -> bool:
        return False

    def bottom_overlay_height(self) -> float:
        bottom_ui = 0.0
        for widget in (self.bar, self._edit_bar):
            if widget is not None and widget.isVisible():
                bottom_ui += widget.height() + 10.0
        return bottom_ui

    def view_paint_options(self) -> tuple[bool, bool, float | None]:
        win_glass = bool(self.cfg.photo_glass) and not self._system_frame
        return win_glass, bool(self.backdrop), self.cfg.photo_tint_alpha

    def main_layout(self) -> QVBoxLayout:
        return self._layout

    def titlebar_controller(self) -> WindowTitleController | None:
        return getattr(self, "_titlebar", None)

    def refresh_ui(self) -> None:
        self._refresh()

    def handle_drop_paths(self, paths: list[str], modifiers=Qt.NoModifier) -> None:
        self.file_ops.handle_drop_paths(paths, modifiers)

    def confirm_leave(self) -> bool:
        return self.file_ops.confirm_leave()

    def photo_bindings(self) -> dict[str, list[str]]:
        return self.menu_shortcuts.bindings

    # --- панель редактора ---------------------------------------------------------
    @property
    def edit_bar(self):
        if self._edit_bar is None:
            self._create_edit_bar()
        return self._edit_bar

    def _create_edit_bar(self):
        from .toolbar import PhotoEditBar

        self._edit_bar = PhotoEditBar(self)
        self._edit_bar.hide()
        eb = self._edit_bar
        eb.tool_selected.connect(self.view.set_tool)
        eb.layer_selected.connect(self.view.set_active_layer)
        eb.brush_changed.connect(self.view.set_brush_size)
        eb.shape_width_changed.connect(self.view.set_shape_width)
        eb.shape_mode_changed.connect(self.view.set_shape_mode)
        eb.text_style_changed.connect(self.view.set_text_style)
        eb.tolerance_changed.connect(self.view.regions.set_tolerance)
        eb.apply_preview_clicked.connect(self.view.apply_pending_edit)
        eb.fill_selection_clicked.connect(self.view.regions.fill_selection)
        eb.delete_selection_clicked.connect(self.view.regions.delete_selection)
        eb.erase_outside_clicked.connect(lambda: self.view.regions.delete_selection(outside=True))
        eb.deselect_clicked.connect(self.view.cancel_pending_edit)
        eb.brush_color_changed.connect(self.view.set_brush_color)
        eb.brush_opacity_changed.connect(self.view.set_brush_opacity)
        eb.recolor_mode_changed.connect(self.view.set_recolor_mode)
        eb.swap_colors_clicked.connect(self.view.swap_brush_colors)
        eb.add_layer_clicked.connect(self.choose_overlay_file)
        eb.remove_layer_clicked.connect(self.view.remove_overlay)
        eb.undo_clicked.connect(self.view.undo_edit)
        eb.redo_clicked.connect(self.view.redo_edit)
        eb.compare_changed.connect(self.view.set_compare_original)
        eb.copy_clicked.connect(self.view.copy_image)
        eb.cut_clicked.connect(lambda: self.view.copy_image(cut=True))
        eb.contiguous_changed.connect(self.view.regions.set_contiguous)
        eb.anti_alias_changed.connect(self.view.regions.set_anti_alias)
        eb.erase_opacity_changed.connect(self.view.regions.set_erase_opacity)
        eb.sample_all_layers_changed.connect(self.view.regions.set_sample_all_layers)
        eb.sample_size_changed.connect(self.view.regions.set_sample_size)
        eb.save_clicked.connect(lambda: self.save_copy(None))
        eb.export_clicked.connect(self.export_copy)
        eb.close_clicked.connect(lambda: self.view.toggle_editor(False))
        eb.layout_changed.connect(self.bar_autohide.place_bar)

    # --- публичные делегаты режимов, меню и файловых операций ---------------------
    def is_pure_mode(self) -> bool:
        return self.display_modes.is_pure_mode()

    def display_window(self) -> QWidget:
        return self.display_modes.display_window()

    def saved_geometry(self) -> tuple[QRect, bool]:
        return self.display_modes.saved_geometry()

    def toggle_fullscreen(self) -> None:
        self.display_modes.toggle_fullscreen()

    def enter_fullscreen(self) -> None:
        self.display_modes.enter_fullscreen()

    def set_screen_fit(self, mode: str) -> None:
        self.display_modes.set_screen_fit(mode)

    def exit_fullscreen(self) -> None:
        self.display_modes.exit_fullscreen()

    def toggle_pure_mode(self) -> None:
        self.display_modes.toggle_pure_mode()

    def enter_pure_mode(self) -> None:
        self.display_modes.enter_pure_mode()

    def exit_pure_mode(self) -> None:
        self.display_modes.exit_pure_mode()

    def delete_current_photo(self) -> bool:
        return self.file_ops.delete_current_photo()

    def paste_overlay(self) -> bool:
        return self.file_ops.paste_overlay()

    def choose_overlay_file(self) -> bool:
        return self.file_ops.choose_overlay_file()

    def save_copy(self, rect: QRect | None, *, open_saved: bool = True) -> bool:
        return self.file_ops.save_copy(rect, open_saved=open_saved)

    def export_copy(self) -> bool:
        return self.file_ops.export_copy()

    def has_photo_shortcut(self, token: str) -> bool:
        return self.menu_shortcuts.has_shortcut(token)

    def run_photo_shortcut(self, token: str, *, is_repeat: bool = False) -> bool:
        return self.menu_shortcuts.run_shortcut(token, is_repeat=is_repeat)

    def create_menu(self, *, parent=None):
        return self.menu_shortcuts.create_menu(parent=parent)

    def show_menu(self, pos) -> None:
        self.menu_shortcuts.show_menu(pos)

    def show_keys(self) -> None:
        self.open_settings(keys=True)

    def open_info(self) -> None:
        """Открыть компактный инспектор информации о фото и EXIF (F3)."""
        path = self.view.path
        if path is None:
            return
        from ..photo_meta import read_photo_meta
        from .common import has_transparent_pixels
        from .info_dialog import PhotoInfoDialog

        img = self.view.original if not self.view.original.isNull() else self.view.image
        w = img.width() if not img.isNull() else 0
        h = img.height() if not img.isNull() else 0
        has_alpha: bool | None = None
        if not img.isNull():
            if not img.hasAlphaChannel():
                has_alpha = False
            elif w * h >= 2048 * 2048:
                has_alpha = True
            else:
                has_alpha = bool(has_transparent_pixels(img))
        meta = read_photo_meta(path, width=w, height=h, has_alpha=has_alpha)
        dlg = PhotoInfoDialog(
            meta,
            self.cfg,
            has_unsaved_edits=bool(self.view.has_edits or self.view.rotation),
            parent=self.display_window(),
        )
        dlg.exec()
        dlg.deleteLater()

    # --- настройки и внешний вид --------------------------------------------------
    def open_settings(self, *, keys: bool = False) -> None:
        from ..settings_ui import SettingsDialog

        fit_was_enabled = self.cfg.photo_fit_window
        lock_was_enabled = self.cfg.photo_lock_aspect
        dlg = SettingsDialog(self.cfg, self.display_window(), mode="photo")
        if keys and hasattr(dlg, "tab_group"):
            dlg.tab_group.button(1).click()
        accepted = dlg.exec()
        dlg.deleteLater()
        if accepted:
            self.apply_settings_change(
                fit_was_enabled=fit_was_enabled,
                lock_was_enabled=lock_was_enabled,
            )

    def _on_backdrop_applied(self) -> None:
        self.view.update()
        if self._empty_home is not None:
            self._empty_home.update()

    def sync_folder_and_shortcuts(self, bindings: dict[str, list[str]], sort: str) -> None:
        self.menu_shortcuts.reload_bindings(bindings)
        if self.view.path is not None:
            self.view.reload_folder_files(sort)
        self._refresh_navigation()

    def apply_settings_change(
        self,
        *,
        fit_was_enabled: bool | None = None,
        lock_was_enabled: bool | None = None,
    ) -> None:
        if fit_was_enabled is None:
            fit_was_enabled = bool(self.cfg.photo_fit_window)
        if lock_was_enabled is None:
            lock_was_enabled = bool(self.cfg.photo_lock_aspect)
        self.viewer.sync_photo_settings(self)
        if self.cfg.photo_glass:
            apply_backdrop(self, enabled=TRANSLUCENT, on_applied=self._on_backdrop_applied)
        else:
            self.backdrop = False
            apply_backdrop(self, enabled=False, on_applied=self._on_backdrop_applied)
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.restyle()
        if (
            (self.cfg.photo_fit_window and not fit_was_enabled)
            or (self.cfg.photo_lock_aspect and not lock_was_enabled)
        ):
            self._last_fit_key = None
            self._refresh()
        elif not self.cfg.photo_fit_window and not self.cfg.photo_lock_aspect:
            self._last_fit_key = None
        self.bar_autohide.sync(initial=True)
        if self._empty_home is not None:
            self._empty_home.sync_magic()
            self._empty_home.update()
        self.view.update()

    def toggle_on_top(self) -> None:
        self.on_top = not self.on_top
        apply_on_top(self, self.on_top, sync_titlebar=True)
        self.display_modes.sync_pure_on_top(self.on_top)
        self.view.show_hint("Always on top: on" if self.on_top else "Always on top: off")

    # --- открытие, домашний экран и обновление UI ---------------------------------
    def _dock_actions(self) -> None:
        actions = self._titlebar.compact_bar
        actions.use_actions(inline=True)
        self.bar.layout().addWidget(actions)
        self._titlebar.sync_layout()

    def is_empty_home(self) -> bool:
        return self._empty_home is not None and self._empty_home.isVisible()

    def show_empty_home(self) -> None:
        """Показать домашний экран фотопросмотрщика (--photo без файла)."""
        if self._empty_home is None:
            self._empty_home = _PhotoHome(self, animations=lambda: self.cfg.animations)
            self._empty_home.open_clicked.connect(lambda: self.viewer.open_dialog(self))
            self._empty_home.recent_clicked.connect(lambda p: self.viewer.open([p], self))
            self._layout.addWidget(self._empty_home, 1)
        else:
            self._empty_home.set_recent(Settings().recent_photos()[:4])
        self.view.hide()
        self._empty_home.show()
        if self._system_frame:
            actions = self._titlebar.compact_bar
            actions.setParent(self)
            actions.use_actions()
            self._titlebar.sync_layout()
        self.bar_autohide.sync(initial=True)
        self.setWindowTitle(f"{APP_NAME} — Photo")

    def open(self, path: Path, folder_files: list[Path] | None = None) -> bool:
        if not self.view.open(path, folder_files=folder_files):
            return False
        if self._empty_home is not None:
            self._empty_home.hide()
            if self._system_frame and self._titlebar.compact_bar.parentWidget() is self:
                self._dock_actions()
        self.view.show()
        self.bar_autohide.sync(initial=True)
        self.view.setFocus()
        return True

    def _update_title(self) -> None:
        v = self.view
        if v.path is None:
            return
        zoom = "" if v.fit else f"  ·  {round(v.zoom * 100)}%"
        title = f"{v.path.name}{zoom}"
        self.setWindowTitle(title)
        self.display_modes.update_pure_title(title)

    def _photo_aspect(self) -> float | None:
        img = self.view.image
        if img.isNull() or img.height() <= 0:
            return None
        return img.width() / img.height()

    def _sync_locked_aspect(self) -> None:
        if (
            not getattr(self.cfg, "photo_lock_aspect", False)
            or self.view.editing
            or self.isFullScreen()
            or self.isMaximized()
            or self.is_pure_mode()
            or self.is_empty_home()
        ):
            return
        aspect = self._photo_aspect()
        if aspect is None:
            return
        chrome_h = 0 if self._system_frame else self._titlebar.compact_height()
        fit_window_aspect_preserving_size(self, aspect, chrome_h=chrome_h)

    def _fit_to_image(self) -> None:
        v = self.view
        if (
            not self.cfg.photo_fit_window
            or v.image.isNull()
            or self.isFullScreen()
            or self.isMaximized()
            or self.is_pure_mode()
        ):
            return
        ratio = max(1.0, float(self.devicePixelRatioF()))
        chrome_h = self._titlebar.compact_height()
        self._programmatic_move = True
        try:
            fit_window_to_content(
                self,
                v.image.width() / ratio,
                v.image.height() / ratio,
                chrome_h=chrome_h,
                cap=1.0,
                center=not self._user_moved,
            )
        finally:
            self._programmatic_move = False
        v.fit = True
        v.fit_view()

    def _refresh(self) -> None:
        v = self.view
        self._refresh_navigation()
        self.bar.edit.setChecked(v.editing)
        if self._edit_bar is not None or v.editing:
            self.edit_bar.setVisible(v.editing and not self.is_pure_mode())
        if v.editing:
            self.edit_bar.sync(
                v.editor,
                has_image=not v.image.isNull(),
                tolerance=v.regions.tolerance,
                contiguous=v.regions.contiguous,
                anti_alias=v.regions.anti_alias,
                erase_opacity=v.regions.erase_opacity,
                sample_all_layers=v.regions.sample_all_layers,
                sample_size=v.regions.sample_size,
                has_preview=v.regions.has_color_preview(),
                preview_ready=not v.regions.preview.isNull(),
                has_selection=not v.regions.selection.isEmpty(),
                has_pending_commit=v.has_pending_draw(),
            )
            has_changes = bool(v.has_edits or v.rotation)
            self.edit_bar.save_btn.setEnabled(has_changes)
            self.edit_bar.compare_btn.setEnabled(has_changes)
            c_keys = self.menu_shortcuts.bindings.get("compare_original", [])
            if c_keys:
                from .. import shortcuts as _sc

                self.edit_bar.compare_btn.setToolTip(f"Before / After (hold {_sc.display(c_keys[0])})")
            else:
                self.edit_bar.compare_btn.setToolTip("Before / After (hold)")
            if not has_changes:
                v.set_compare_original(False)
            self.edit_bar.undo_btn.setEnabled(v.can_undo_edit())
            self.edit_bar.redo_btn.setEnabled(v.can_redo_edit())
        was_editing = self._was_editing
        self._was_editing = v.editing
        if was_editing and not v.editing and self.cfg.photo_lock_aspect and not self.cfg.photo_fit_window:
            self._last_fit_key = None
        fit_key = (v.path, v.image.width(), v.image.height())
        if (
            not v.editing
            and v.path is not None
            and not v.image.isNull()
            and not v.is_loading()
            and fit_key != self._last_fit_key
        ):
            if self.cfg.photo_fit_window:
                self._last_fit_key = fit_key
                self._fit_to_image()
            elif self.cfg.photo_lock_aspect:
                self._last_fit_key = fit_key
                self._sync_locked_aspect()
        self._update_title()
        self.bar_autohide.place_bar()
        if self.bar_autohide.auto_bar() and self.bar_autohide.bar_keep_open():
            self.bar_autohide.wake_cursor()
            self.bar_autohide.show_animated()

    def _refresh_navigation(self) -> None:
        v = self.view
        n = len(v.files)
        wrap = self.cfg.photo_loop and n > 1
        self.bar.counter.setText(f"{v.index + 1} / {n}" if n else "")
        for btn, ok in (
            (self.bar.first, v.index > 0),
            (self.bar.prev, wrap or v.index > 0),
            (self.bar.next, wrap or v.index < n - 1),
            (self.bar.last, v.index < n - 1),
            (self.bar.info, v.path is not None),
        ):
            btn.setEnabled(ok)

    # --- события Qt и нативная рамка Windows --------------------------------------
    def hideEvent(self, e):
        if not self.is_pure_mode():
            self.view.release_prefetch(cancel_running=True)
            self.view.clear_mips()
        super().hideEvent(e)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange and self.on_top and not self.isMinimized():
            apply_on_top(self, True, sync_titlebar=True)

    def closeEvent(self, e):
        if self._closing:
            e.accept()
            return
        if not self.file_ops.confirm_leave():
            e.ignore()
            return
        self._closing = True
        self.bar_autohide.stop_all()
        geo_snapshot = self.saved_geometry()
        self.view.release_memory()
        self.display_modes.close_pure_window()
        super().closeEvent(e)
        # запомнить место окна; если это было последнее окно — завершить просмотр фото
        self.viewer.window_closed(self, geo_snapshot)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.bar_autohide.place_bar()

    def moveEvent(self, e):
        super().moveEvent(e)
        if (
            self.isVisible()
            and self._fit_ready
            and not self._programmatic_move
            and not self.isMinimized()
            and not self.isFullScreen()
            and not self.isMaximized()
            and not self.is_pure_mode()
        ):
            self._user_moved = True

    def nativeEvent(self, event_type, message):
        # При создании HWND холст и контроллер режимов ещё могут быть не готовы.
        modes = getattr(self, "display_modes", None)
        aspect_snapped = False
        if (
            modes is not None
            and sys.platform == "win32"
            and QApplication.platformName() == "windows"
            and bytes(event_type) == b"windows_generic_MSG"
            and not self.view.editing
            and not self.is_pure_mode()
            and not self.is_empty_home()
            and getattr(self.cfg, "photo_lock_aspect", False)
        ):
            aspect = self._photo_aspect()
            if aspect is not None:
                chrome_h = 0 if self._system_frame else self._titlebar.compact_height()
                aspect_snapped = apply_media_aspect_sizing_msg(
                    self, int(message), aspect, chrome_h=chrome_h,
                )
        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            handled, res = tb.handle_native_event(
                event_type,
                message,
                restoring_maximized=modes.restoring_maximized if modes is not None else False,
            )
            if handled:
                return True, res
        if aspect_snapped:
            return True, 1
        return super().nativeEvent(event_type, message)

    def showEvent(self, e):
        super().showEvent(e)
        apply_backdrop(self, enabled=TRANSLUCENT and self.cfg.photo_glass, on_applied=self._on_backdrop_applied)
        sync_titlebar_on_show(self)
        self.bar_autohide.sync(initial=True)
        from ..updater import schedule_update_check

        schedule_update_check(self, self.cfg)
        if not self._fit_ready:
            QTimer.singleShot(0, lambda: setattr(self, "_fit_ready", True))

    def keyPressEvent(self, e):
        name = key_name(e)
        if name and self.view.handle_key(name, is_repeat=e.isAutoRepeat()):
            e.accept()
            return
        self.view.keyPressEvent(e)
        if e.isAccepted():
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        self.view.keyReleaseEvent(e)
        if e.isAccepted():
            return
        super().keyReleaseEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() or u.toString() for u in e.mimeData().urls()]
        if paths:
            self.file_ops.handle_drop_paths(paths, e.modifiers())
