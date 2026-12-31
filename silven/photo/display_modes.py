"""Контроллер режимов отображения PhotoWindow: Fullscreen и Pure Mode («только картинка»)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtWidgets import QVBoxLayout, QWidget

from ..keys import key_name
from ..titlebar import apply_on_top
from .ports import DisplayModeHost


class _PurePhotoWindow(QWidget):
    """Полноэкранный прозрачный холст режима «только картинка»: без фона, шапки и кнопок."""

    def __init__(self, owner: DisplayModeHost):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.owner = owner
        self.pure_mode = True
        self.backdrop = False
        self._exiting = False
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAcceptDrops(True)
        self.setWindowTitle(owner.windowTitle())
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

    def mark_exiting(self) -> None:
        self._exiting = True

    def is_pure_window(self) -> bool:
        return True

    def bottom_overlay_height(self) -> float:
        return 0.0

    def view_paint_options(self) -> tuple[bool, bool, float | None]:
        return False, False, None

    def attach_view(self, view: QWidget) -> None:
        self._layout.addWidget(view)

    def detach_view(self, view: QWidget) -> None:
        self._layout.removeWidget(view)

    def activate_layout(self) -> None:
        self._layout.activate()

    def keyPressEvent(self, e):
        name = key_name(e)
        if name and self.owner.view.handle_key(name, is_repeat=e.isAutoRepeat()):
            e.accept()
            return
        self.owner.view.keyPressEvent(e)
        if e.isAccepted():
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        self.owner.view.keyReleaseEvent(e)
        if e.isAccepted():
            return
        super().keyReleaseEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() or u.toString() for u in e.mimeData().urls()]
        if paths:
            self.owner.handle_drop_paths(paths, e.modifiers())

    def closeEvent(self, e):
        if not self._exiting and not self.owner.is_closing() and not self.owner.close():
            e.ignore()
            return
        super().closeEvent(e)


class DisplayModeController:
    """Управляет полноэкранным режимом, режимом «только картинка» и геометрией восстановления."""

    def __init__(self, host: DisplayModeHost) -> None:
        self.host = host
        self.pure_win: _PurePhotoWindow | None = None
        self.was_maximized = False
        self.restoring_maximized = False
        self._pure_restore_state = "normal"
        self._pure_scaled = False
        self._screen_restore = None

    def is_pure_mode(self) -> bool:
        return self.pure_win is not None

    def display_window(self) -> QWidget:
        return self.pure_win if self.pure_win is not None else self.host.as_widget()

    def saved_geometry(self) -> tuple[QRect, bool]:
        """Вернуть (обычный QRect, maximized) с учётом full screen и чистого режима."""
        h = self.host
        if self.pure_win is not None:
            maximized = self._pure_restore_state == "maximized"
            geo = h.normalGeometry() if self._pure_restore_state in ("maximized", "fullscreen") else h.geometry()
            return geo, maximized
        if h.isFullScreen():
            return h.normalGeometry(), self.was_maximized
        maximized = h.isMaximized()
        return (h.normalGeometry() if maximized else h.geometry()), maximized

    def update_pure_title(self, title: str) -> None:
        if self.pure_win is not None:
            self.pure_win.setWindowTitle(title)

    def sync_pure_on_top(self, on_top: bool) -> None:
        if self.pure_win is not None:
            apply_on_top(self.pure_win, on_top)

    def close_pure_window(self) -> None:
        pure = self.pure_win
        if pure is None:
            return
        pure.mark_exiting()
        self._detach_pure_view(pure)
        pure.close()
        pure.deleteLater()
        self.pure_win = None

    def toggle_fullscreen(self) -> None:
        if self.is_pure_mode() or not self.host.isFullScreen():
            self.enter_fullscreen()
        else:
            self.exit_fullscreen()

    def enter_fullscreen(self) -> None:
        h = self.host
        if self.is_pure_mode():
            self.exit_pure_mode()
        if h.isFullScreen():
            return
        self.was_maximized = h.isMaximized()
        v = h.view
        self._screen_restore = ((v.path, v.image.size()), v.fit, v.zoom, QPointF(v.center))
        v.screen_fit = "fit"
        v.fit = True
        h.showFullScreen()
        h.bar_autohide.reset_cursor_pos()
        h.bar_autohide.sync(initial=True)
        v.fit_view()
        h.refresh_ui()

    def set_screen_fit(self, mode: str) -> None:
        self.enter_fullscreen()
        self.host.view.screen_fit = mode
        self.host.view.fit = True
        self.host.view.fit_view()
        self.host.refresh_ui()

    def exit_fullscreen(self) -> None:
        h = self.host
        if not h.isFullScreen():
            return
        v = h.view
        v.screen_fit = None
        h.bar_autohide.wake_cursor()
        self.restoring_maximized = self.was_maximized
        try:
            h.showMaximized() if self.was_maximized else h.showNormal()
        finally:
            self.restoring_maximized = False
        if self._screen_restore and self._screen_restore[0] == (v.path, v.image.size()):
            _, v.fit, v.zoom, v.center = self._screen_restore
        else:
            v.fit = True
        self._screen_restore = None
        h.bar_autohide.sync(initial=True)
        if v.fit:
            v.fit_view()
        else:
            v.clamp_view()
            v.update()
        h.refresh_ui()

    def toggle_pure_mode(self) -> None:
        """Переключить режим «только картинка» без фона, панели и кнопок окна."""
        self.exit_pure_mode() if self.is_pure_mode() else self.enter_pure_mode()

    @staticmethod
    def pure_canvas_rect(screen_geo: QRect) -> QRect:
        """На 1 px ниже края экрана, чтобы DWM не включал полноэкранную оптимизацию поверх окон."""
        return screen_geo.adjusted(0, 0, 0, -1) if screen_geo.height() > 2 else QRect(screen_geo)

    def enter_pure_mode(self) -> None:
        h = self.host
        if self.pure_win is not None or h.view.editing:
            return
        if h.isFullScreen():
            self._pure_restore_state = "fullscreen"
        elif h.isMaximized():
            self._pure_restore_state = "maximized"
        else:
            self._pure_restore_state = "normal"

        h.bar_autohide.wake_cursor()
        self._pure_scaled = bool(h.cfg.photo_pure_fullscreen)
        placement = None if self._pure_scaled else h.view.screen_placement()
        h.view.set_transfer_placement(placement)
        screen_geo = h.screen().geometry()

        pure = _PurePhotoWindow(h)
        self.pure_win = pure
        h.view.reset_interaction()
        h.view.clear_last_drawn_rect()
        h.main_layout().removeWidget(h.view)
        pure.attach_view(h.view)
        h.hide()

        pure.setGeometry(self.pure_canvas_rect(screen_geo))
        if self._pure_scaled:
            h.view.fit = True
        pure.show()
        if h.on_top:
            apply_on_top(pure, True)
        pure.activate_layout()
        if placement is None:
            h.view.fit_view()
        else:
            h.view.finish_placement_transfer(placement)
        pure.raise_()
        pure.activateWindow()
        h.view.setFocus()

    def _detach_pure_view(self, pure: _PurePhotoWindow) -> None:
        h = self.host
        pure.detach_view(h.view)
        h.main_layout().addWidget(h.view, 1)
        # Reparenting puts the canvas above the floating controls, blocking clicks.
        h.view.lower()

    def exit_pure_mode(self) -> None:
        h = self.host
        pure = self.pure_win
        if pure is None:
            return
        pure.mark_exiting()
        self.pure_win = None
        placement = None if self._pure_scaled else h.view.screen_placement()
        target = self._window_around_photo(pure, placement) if placement is not None else QRect()
        h.view.set_transfer_placement(placement)
        h.view.reset_interaction()
        h.view.clear_last_drawn_rect()
        self._detach_pure_view(pure)

        state = self._pure_restore_state
        if placement is not None:
            h.view.screen_fit = None
            self._screen_restore = None
            h.setWindowState(Qt.WindowNoState)
            if target.isValid():
                h.setGeometry(target)
            h.showNormal()
        elif state == "fullscreen":
            h.showFullScreen()
        elif state == "maximized":
            h.showMaximized()
        else:
            h.showNormal()
        if h.on_top:
            apply_on_top(h.as_widget(), True, sync_titlebar=True)
        h.main_layout().activate()
        if placement is None:
            h.view.fit = True
            h.view.fit_view()
        else:
            h.view.finish_placement_transfer(placement)
        h.refresh_ui()
        h.raise_()
        h.activateWindow()
        h.view.setFocus()
        pure.close()
        pure.deleteLater()

    def _window_around_photo(self, pure: _PurePhotoWindow, placement: tuple[QPointF, float]) -> QRect:
        h = self.host
        origin, scale = placement
        content = h.view.content_rect()
        if content.isEmpty():
            content = QRectF(h.view.image.rect())
        photo = QRectF(
            origin.x() + content.x() * scale,
            origin.y() + content.y() * scale,
            content.width() * scale,
            content.height() * scale,
        )
        visible = photo.intersected(QRectF(pure.geometry()))
        if visible.isEmpty():
            return QRect()

        area = pure.screen().availableGeometry()
        tb = h.titlebar_controller()
        chrome = 0 if (h.is_system_frame() or tb is None) else tb.compact_bar.height()
        width = min(area.width(), max(h.minimumWidth(), math.ceil(visible.width())))
        height = min(area.height(), max(h.minimumHeight(), math.ceil(visible.height()) + chrome))
        x = round(visible.center().x() - width / 2)
        y = round(visible.center().y() - (height + chrome) / 2)
        return QRect(
            max(area.left(), min(x, area.right() + 1 - width)),
            max(area.top(), min(y, area.bottom() + 1 - height)),
            width,
            height,
        )
