"""Контроллер вида окна: «стекло», раскладка нижнего блока, слой для мыши, полный экран с HUD, «поверх всех окон»."""
from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QRect,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
)

from ..titlebar import (
    RESIZE_BORDER,
    apply_backdrop,
    apply_on_top as titlebar_apply_on_top,
    flush_overlay_resize,
    place_tool_overlay,
    sync_titlebar_on_show,
)
from ..widgets import (
    HudWindow,
    set_prop,
)
from .common import HUD_ZONE, timer_ctx_of

if TYPE_CHECKING:
    from .ports import FullscreenHost


class FullscreenController:
    """Вид окна: «стекло», раскладка нижнего блока, слой для мыши, полный экран со всплывающей панелью, «поверх всех окон»."""

    def __init__(self, host: FullscreenHost) -> None:
        self.host = host
        self.hud_win: HudWindow | None = None
        self._hud_anim: QVariantAnimation | None = None
        self._hud_offset: int = 0
        self._was_maximized: bool = False
        self._restoring_maximized = False
        ctx = host if isinstance(host, QObject) else None
        self._restore_glass = QTimer(ctx, singleShot=True)
        self._restore_glass.timeout.connect(self._finish_restore)
        self.hide_timer = QTimer(ctx, singleShot=True, interval=1200)
        self.hide_timer.timeout.connect(self._autohide_bar)
        # В полном экране следим за курсором сами: события мыши от окна mpv
        # на Windows приходят ненадёжно.
        self._fs_poll = QTimer(ctx, interval=80)
        self._fs_poll.timeout.connect(self._poll_fullscreen_cursor)
        self._mini_poll = QTimer(ctx, interval=80)
        self._mini_poll.timeout.connect(self._poll_mini_cursor)
        self._mini_last_pos: QPoint | None = None
        self._mini_anim: QVariantAnimation | None = None
        self._mini_opacity: float = 1.0
        self._mini_layout_key: tuple[int, int, int, int, bool] | None = None
        self._window_hud: bool = False
        self._win_poll = QTimer(ctx, interval=80)
        self._win_poll.timeout.connect(self._poll_window_cursor)

    def eventFilter(self, obj, event) -> bool:
        h = self.host
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.WindowStateChange,
                            QEvent.Show, QEvent.Hide):
            if h.video_mini_active and event.type() in (QEvent.Move, QEvent.Resize):
                self._sync_click_overlay()
                self.sync_mini_overlays()
            elif self._window_hud and event.type() in (QEvent.Move, QEvent.Resize, QEvent.WindowStateChange):
                self._sync_click_overlay()
                self.sync_window_hud_geometry()
                if event.type() == QEvent.WindowStateChange:
                    QTimer.singleShot(0, self.sync_window_hud_geometry)
            else:
                h._overlay_timer.start()
        if obj is h and event.type() == QEvent.Resize and not getattr(h, "_sizemove_active", False):
            QTimer.singleShot(0, h._fit_min_height)
        if obj is h and event.type() == QEvent.WindowStateChange:
            # «Поверх всех» включается в обход Qt (см. apply_on_top), и смена состояния
            # окна (полный экран, развернуть, Win+↑) может его сбросить. Событие приходит,
            # когда Qt уже закончил менять окно, — тут и возвращаем режим.
            if h.on_top and not h.isMinimized():
                self._apply_on_top()
        if (obj is h and event.type() in (QEvent.WindowStateChange, QEvent.Show)
                and h.isVisible() and not h.isMinimized()):
            if h.isFullScreen():
                if not self._fs_poll.isActive():
                    self._fs_poll.start()
            elif h.video_mini_active:
                if not self._mini_poll.isActive():
                    self._mini_poll.start()
            elif self._window_hud and not self._win_poll.isActive():
                self._win_poll.start()
        if h.crop_ctrl.cropping and event.type() in (QEvent.Move, QEvent.Resize, QEvent.WindowStateChange):
            if h.isMinimized():
                h.crop_ctrl.crop_overlay.hide()
            else:
                QTimer.singleShot(0, h._position_crop_overlay)
                if not h.crop_ctrl.crop_overlay.isVisible():
                    h.crop_ctrl.crop_overlay.show()
        return False

    def handle_native_event(self, event_type, message):
        h = self.host
        tb = getattr(h, "_titlebar", None)
        if tb is not None:
            return tb.handle_native_event(
                event_type, message, restoring_maximized=self._restoring_maximized,
            )
        return False, 0

    def on_show(self) -> None:
        h = self.host
        apply_backdrop(h, enabled=h.glass, on_applied=self._apply_glass)
        sync_titlebar_on_show(h)

    def _apply_glass(self) -> None:
        """Панели со скруглениями на полупрозрачном «стекле» (если оно включилось)."""
        h = self.host
        on = h.backdrop
        set_prop(h.central, "glass", "true" if on else "false")
        # стили зависят от свойства предка — перечитываем их у затронутых панелей
        for w in [h.bottom, h.bar] + ([h.editing.existing_panel] if h.editing.existing_panel is not None else []):
            w.style().unpolish(w)
            w.style().polish(w)
            w.update()
        self._bottom_margins()
        self._update_frame_fill()
        if getattr(h, "_titlebar", None) is not None:
            h._titlebar.restyle()

    def _update_frame_fill(self) -> None:
        h = self.host
        # поля вокруг кадра: в «стекле» — прозрачные, в полном экране — чёрные
        h.video_frame.set_solid(not (h.backdrop and not h.isFullScreen()))

    def _finish_restore(self) -> None:
        h = self.host
        set_prop(h.central, "restoring", "false")
        self._update_frame_fill()
        h.central.update()

    def _bottom_margins(self) -> None:
        h = self.host
        # в «стекле» нижние панели — отдельные скруглённые плашки с отступами;
        # в полном экране панель плавающая и отступы ей не нужны
        if h.bottom.hud:  # плашки в полном экране: без полей, с зазором между ними
            h._bottom_layout.setContentsMargins(0, 0, 0, 0)
            h._bottom_layout.setSpacing(8)
        elif h.backdrop:
            h._bottom_layout.setContentsMargins(10, 4, 10, 8)
            h._bottom_layout.setSpacing(6)
        else:
            h._bottom_layout.setContentsMargins(0, 0, 0, 0)
            h._bottom_layout.setSpacing(0)

    def _fit_min_height(self) -> None:
        """Окно не даём сжать ниже, чем нужно нижней панели (с монтажом карточки
        переносятся в несколько рядов) плюс полоска видео — иначе панели налезают.
        Читает _edit_visible()/_edit без ленивого создания EditBar."""
        h = self.host
        if h.isFullScreen() or h.video_mini_active or getattr(h, "_sizemove_active", False):
            return
        need = 340
        if h._edit_visible() and not self._window_hud:
            margins = h._bottom_layout.contentsMargins()
            self._fit_edit_to(h.central.width() - margins.left() - margins.right())
            chrome = h.height() - h.central.height()  # заголовок и рамка не входят
            extra = h._titlebar.compact_height() if getattr(h, "_titlebar", None) is not None else 0
            need = max(need, 120 + extra + h.bottom.heightForWidth(h.central.width()) + max(chrome, 0))
        if h.minimumHeight() != need:
            h.setMinimumHeight(need)

    def _fit_edit_to(self, width: int) -> None:
        """Панель монтажа получает ровно ту высоту, что нужна её рядам карточек при этой
        ширине. Ширина у панели своя в окне и в полном экране (там она в плавающей
        полосе), и число рядов разное — поэтому пересчитываем при каждой смене ширины,
        иначе остаётся пустое место (или обрезка) от прежней раскладки."""
        h = self.host
        h.editing.fit_panel_to_width(width)

    # --- слой для мыши поверх видео --------------------------------------------
    def _sync_click_overlay(self) -> None:
        """Слой лежит ровно над видео, пока видео открыто (и не идёт кадрирование)."""
        h = self.host
        ov = getattr(h, "click_overlay", None)
        if ov is None or not h.updatesEnabled():
            return
        # Оставляем рамку главному HWND: и mpv, и слой мыши имеют собственные окна.
        border = (RESIZE_BORDER if not h.idle and h._titlebar.frameless_active
                  and not h.isMaximized() and not h.isFullScreen() else 0)
        b_bot = border if h.video_mini_active else 0
        if h.stack.contentsMargins().left() != border or h.stack.contentsMargins().bottom() != b_bot:
            h.stack.setContentsMargins(border, border, border, b_bot)
        want = (not h.idle and not h.crop_ctrl.cropping and h.isVisible()
                and not h.isMinimized() and h.video_frame.isVisible())
        if h._system_frame:
            actions = h._titlebar.compact_bar
            parent = h if h.idle else ov
            if actions.parentWidget() is not parent:
                actions.setParent(parent)
                h._titlebar.sync_layout()
        if not want:
            ov.hide()
            return
        vf = h.video_frame  # вся область видео, вместе с полями
        vf_tl = vf.mapTo(h, QPoint(0, 0))
        _, resized = place_tool_overlay(h, ov, vf_tl.x(), vf_tl.y(), vf.width(), vf.height())
        just_shown = False
        if not ov.isVisible():
            just_shown = True
            ov.show()
            ov._wake_cursor()
            place_tool_overlay(h, ov, vf_tl.x(), vf_tl.y(), vf.width(), vf.height())
        if h._system_frame:
            h._titlebar.compact_bar.place_actions(vf.width())
        # При чистом переносе (SWP_NOZORDER) Z-порядок не меняется — не дёргаем raise_() на каждый пиксель.
        if just_shown or resized:
            if (h.isFullScreen() or self._window_hud) and self._hud_shown() and self.hud_win is not None:
                self.hud_win.raise_()  # плавающая панель — поверх слоя
            if getattr(h, "_titlebar", None) is not None:
                h._titlebar.raise_overlay_if_shown()

    # ======================================================================
    # Полный экран
    # ======================================================================
    def toggle_fullscreen(self) -> None:
        h = self.host
        if h.isFullScreen():
            self.exit_fullscreen()
        else:
            self.enter_fullscreen()

    def enter_fullscreen(self) -> None:
        h = self.host
        if h.isFullScreen():
            return
        if self._restore_glass.isActive():
            self._restore_glass.stop()
            set_prop(h.central, "restoring", "false")
        if h.video_mini_active:
            h.exit_video_mini()
        h.editing.finish_panel_transition()
        self.freeze_mini_motion()
        self.hide_timer.stop()
        self._was_maximized = h.isMaximized()
        self._win_poll.stop()
        self._window_hud = False
        # Нижний блок становится плавающей HUD-панелью поверх видео
        # (поверх нативного окна mpv обычный виджет не нарисовать).
        if self.hud_win is None:
            self.hud_win = HudWindow(h)
        h.setUpdatesEnabled(False)
        try:
            self.hud_win.hide()
            self.hud_win.setMinimumSize(0, 0)
            self.hud_win.setMaximumSize(16777215, 16777215)
            if h.bottom.parentWidget() is not self.hud_win:
                h.layout_.removeWidget(h.bottom)
                self.hud_win.lay.addWidget(h.bottom)  # переезжает в прозрачное окно
            h.bottom.set_hud(True)
            h.bottom.show()
            self._bottom_margins()
            h.bar.set_fullscreen(True)
            h.video_frame.set_solid(True)
            h.showFullScreen()
            h.layout_.activate()
            self._fs_poll.start()
        finally:
            h.setUpdatesEnabled(True)
        self._sync_click_overlay()
        # Слой для мыши подстроится сам: окно и область видео, меняя размер, присылают
        # события Resize/Move/WindowStateChange, а eventFilter на них его подгоняет.

    def exit_fullscreen(self) -> None:
        h = self.host
        if not h.isFullScreen():
            return
        h.editing.finish_panel_transition()
        self.hide_timer.stop()
        self._fs_poll.stop()
        if self._hud_anim is not None:
            self._hud_anim.stop()
        self._hud_offset = 0
        # Keep a solid backing during the native resize and the first paint.
        # Disabling the whole window also freezes the native mpv child.
        if h.glass:
            self._restore_glass.stop()
            set_prop(h.central, "restoring", "true")
            h.central.repaint()
        h.bottom.setUpdatesEnabled(False)
        try:
            self.hud_win.hide()
            self.hud_win.setWindowOpacity(1.0)
            # Переключаем FullScreen -> Maximized/Normal атомарно до перекладки панелей,
            # чтобы Qt не дёргал окно через промежуточный normal-размер.
            target_state = h.windowState() & ~Qt.WindowFullScreen
            if self._was_maximized:
                target_state |= Qt.WindowMaximized
            else:
                target_state &= ~Qt.WindowMaximized
            # Win32 запрашивает рамку синхронно, пока Qt ещё сообщает FullScreen.
            self._restoring_maximized = self._was_maximized
            try:
                h.setWindowState(target_state)
            finally:
                self._restoring_maximized = False
            self.hud_win.lay.removeWidget(h.bottom)
            h.bottom.setParent(h.central)
            h.bottom.set_hud(False)
            self._bottom_margins()
            h.layout_.addWidget(h.bottom)
            h.bar.set_fullscreen(False)
            h.bottom.show()
            if not h.glass:
                self._update_frame_fill()
            self.sync_autohide_mode()
            self._fit_min_height()
            h.layout_.activate()
            h._bottom_layout.activate()
        finally:
            h.bottom.setUpdatesEnabled(True)
            if h.glass:
                # Commit the opaque backing before allowing transparent margins again.
                h.repaint()
                if sys.platform == "win32" and QApplication.platformName() == "windows":
                    import ctypes
                    ctypes.windll.dwmapi.DwmFlush()
                self._restore_glass.start(80)
        self._sync_click_overlay()
        # Пересчитать высоту панели монтажа под ширину обычного окна, даже если Resize не пришёл.
        QTimer.singleShot(0, h._fit_min_height)
        # Слой для мыши и «поверх всех» восстанавливаются по событиям (см. eventFilter).

    def _show_bar_temporarily(self) -> None:
        h = self.host
        if not h.isFullScreen():
            return
        geo = h.screen().geometry()
        # С панелью монтажа нужно больше места: при ~1440 px карточки встают в один ряд.
        wide = h._edit_visible()
        w = geo.width() - 80
        if wide:
            m = h._bottom_layout.contentsMargins()
            self._fit_edit_to(w - m.left() - m.right())  # ряды карточек — по ширине полосы
        h._bottom_layout.invalidate()
        h_px = h.bottom.heightForWidth(w)
        if h_px <= 0:
            h_px = h.bottom.sizeHint().height()
        h_px = min(h_px + 8, geo.height() - 56)
        rect = QRect(geo.center().x() - w // 2, geo.bottom() - h_px - 28 + self._hud_offset, w, h_px)
        self._present_hud(rect)

    def _present_hud(self, rect: QRect) -> None:
        """Плавно показать (или удержать) HudWindow в заданной геометрии и запустить таймер скрытия."""
        h = self.host
        hiding = (
            self._hud_anim is not None
            and self._hud_anim.state() == QVariantAnimation.Running
            and self._hud_anim.endValue() == 0.0
        )
        if hiding:  # мышь вернулась, пока панель гасла, — показываем обратно
            self._hud_anim.stop()
            self._animate_hud(True)
        if self.hud_win.geometry() != rect:
            self.hud_win.setGeometry(rect)
            self.hud_win.lay.activate()
            h._bottom_layout.activate()
        if not self._hud_shown():
            if h.cfg.animations:
                self._hud_offset = 0
                self.hud_win.setWindowOpacity(0.0)
                self._animate_hud(True)
            else:
                self.hud_win.setWindowOpacity(1.0)
            self.hud_win.show()
            self.hud_win.raise_()
        self.hide_timer.start()

    def _animate_hud(self, show: bool) -> None:
        """Fade at the final position, including when reversing a hide."""
        if self._hud_anim is None:
            self._hud_anim = QVariantAnimation(timer_ctx_of(self.host))
            self._hud_anim.valueChanged.connect(self._hud_step)
            self._hud_anim.finished.connect(self._hud_done)
        a = self._hud_anim
        a.stop()
        a.setStartValue(float(self.hud_win.windowOpacity()))
        a.setEndValue(1.0 if show else 0.0)
        a.setDuration(200 if show else 160)
        a.setEasingCurve(QEasingCurve.OutCubic)
        a.start()

    def _hud_step(self, v) -> None:
        v = float(v)
        self.hud_win.setWindowOpacity(v)

    def _hud_done(self) -> None:
        if self._hud_anim.endValue() == 0.0:
            self.hud_win.hide()
            self.hud_win.setWindowOpacity(1.0)
        self._hud_offset = 0

    def _hud_shown(self) -> bool:
        if self.host.video_mini_active and not self.host.isFullScreen():
            return self._mini_hud_shown()
        return self.hud_win is not None and self.hud_win.isVisible()

    def _mini_hud_shown(self) -> bool:
        h = self.host
        return (
            h.video_mini_active
            and h.bottom.parentWidget() is h.click_overlay
            and h.bottom.isVisible()
        )

    def _mini_pip_bar(self):
        tb = getattr(self.host, "_titlebar", None)
        return tb.pip_bar if tb is not None else None

    def _mini_controls_visible(self) -> bool:
        bar = self._mini_pip_bar()
        return self._mini_hud_shown() or (bar is not None and bar.isVisible())

    def _hud_wanted(self) -> bool:
        """Курсор у нижнего края экрана или над самой панелью."""
        h = self.host
        pos = QCursor.pos()
        geo = h.screen().geometry()
        if not geo.contains(pos):
            return False
        over_zone = pos.y() >= geo.bottom() - HUD_ZONE
        over_hud = self._hud_shown() and self.hud_win.frameGeometry().adjusted(-24, -24, 24, 24).contains(pos)
        if not (over_zone or over_hud):
            return False
        return self._mini_window_unobscured(pos)

    def _suspend_hud_poll(self, timer: QTimer) -> bool:
        # После скрытия опрос возобновит Show/WindowStateChange. Диалог этих событий не даёт.
        hidden = not self.host.isVisible() or self.host.isMinimized()
        if hidden:
            timer.stop()
        if not hidden and QApplication.activeModalWidget() is None:
            return False
        if self._hud_anim is not None:
            self._hud_anim.stop()
        if self._hud_shown():
            self.hud_win.hide()
        return True

    def _poll_fullscreen_cursor(self) -> None:
        if not self.host.isFullScreen():
            self._fs_poll.stop()
            return
        if self._suspend_hud_poll(self._fs_poll):
            return
        if self._hud_wanted():
            self._show_bar_temporarily()

    def _autohide_bar(self) -> None:
        h = self.host
        if h.video_mini_active and not h.isFullScreen():
            pos = QCursor.pos()
            busy = (h.bar.dragging or QApplication.activePopupWidget() is not None
                    or h.crop_ctrl.cropping or self._mini_over_controls(pos))
            if busy:
                self.hide_timer.start()
            else:
                self._hide_mini_hud(animate=True)
            return
        if self._window_hud and not h.isFullScreen():
            busy = (
                h.bar.dragging
                or QApplication.activePopupWidget() is not None
                or h.crop_ctrl.cropping
                or h._edit_visible()
                or self._window_hud_wanted()
            )
            if busy:
                self.hide_timer.start()
            elif h.cfg.animations and self._hud_shown():
                self._animate_hud(False)
            elif self.hud_win is not None:
                self.hud_win.hide()
            return
        if not h.isFullScreen():
            return
        busy = (h.bar.dragging or QApplication.activePopupWidget() is not None
                or h.crop_ctrl.cropping)
        if busy or self._hud_wanted():
            self.hide_timer.start()
        elif h.cfg.animations and self._hud_shown():
            self._animate_hud(False)
        else:
            self.hud_win.hide()

    # --- Оконный авто-скрытый HUD -------------------------------------------
    def sync_autohide_mode(self) -> None:
        h = self.host
        if h.isFullScreen() or h.video_mini_active:
            return
        # Во время монтажа и кадрирования панель всегда закреплена под видео,
        # чтобы не перекрывать кадр и не ломать раскладку при смене размера окна.
        want = (
            bool(h.cfg.video_autohide_bar)
            and not h.idle
            and not h._edit_visible()
            and not h.crop_ctrl.cropping
        )
        if want == self._window_hud:
            if want and not self._window_hud_wanted() and self._hud_shown():
                self.hide_timer.start()
            return
        if want:
            self._enter_window_hud()
        else:
            self._exit_window_hud()
        if getattr(h.cfg, "video_lock_aspect", False):
            QTimer.singleShot(0, h._sync_locked_aspect)

    def _enter_window_hud(self) -> None:
        h = self.host
        if self.hud_win is None:
            self.hud_win = HudWindow(h)
        self.hud_win.setMinimumSize(0, 0)
        self.hud_win.setMaximumSize(16777215, 16777215)
        if h.bottom.parentWidget() is not self.hud_win:
            h.layout_.removeWidget(h.bottom)
            self.hud_win.lay.addWidget(h.bottom)
        h.bottom.set_hud(True)
        self._window_hud = True
        self._bottom_margins()
        h.bottom.show()
        self.hud_win.hide()
        if h.isVisible() and not h.isMinimized():
            self._win_poll.start()
        if h._edit_visible() or h.crop_ctrl.cropping or self._window_hud_wanted():
            self._show_window_hud()
        QTimer.singleShot(0, h._fit_min_height)

    def _exit_window_hud(self) -> None:
        h = self.host
        self.hide_timer.stop()
        self._win_poll.stop()
        if self._hud_anim is not None:
            self._hud_anim.stop()
        self._hud_offset = 0
        self._window_hud = False
        if self.hud_win is not None:
            self.hud_win.hide()
            self.hud_win.setWindowOpacity(1.0)
            self.hud_win.setMinimumSize(0, 0)
            self.hud_win.setMaximumSize(16777215, 16777215)
            self.hud_win.lay.removeWidget(h.bottom)
        h.bottom.setParent(h.central)
        h.bottom.set_hud(False)
        self._bottom_margins()
        h.layout_.addWidget(h.bottom)
        h.bottom.show()
        QTimer.singleShot(0, h._fit_min_height)

    def _window_hud_layout(self) -> tuple[int, int, int, int]:
        h = self.host
        avail_w = max(440, h.central.width() - 24)
        wide = h._edit_visible()
        if wide:
            m = h._bottom_layout.contentsMargins()
            self._fit_edit_to(avail_w - m.left() - m.right())
        w = avail_w
        h.bar._update_responsive(w)
        h._bottom_layout.invalidate()
        h_px = h.bottom.heightForWidth(w)
        if h_px <= 0:
            h_px = h.bottom.sizeHint().height()
        h_px = min(h_px + 8, max(60, h.central.height() - 24))
        return (h.width() - w) // 2, h.height() - h_px - 16 + self._hud_offset, w, h_px

    def _window_hud_rect(self) -> QRect:
        tl = self.host.mapToGlobal(QPoint(0, 0))
        rx, ry, rw, rh = self._window_hud_layout()
        return QRect(tl.x() + rx, tl.y() + ry, rw, rh)

    def sync_window_hud_geometry(self) -> None:
        h = self.host
        if not self._window_hud or h.isFullScreen() or h.video_mini_active or self.hud_win is None:
            return
        if self._hud_shown():
            rx, ry, rw, rh = self._window_hud_layout()
            _, resized = place_tool_overlay(h, self.hud_win, rx, ry, rw, rh)
            if resized:
                h.bar._update_responsive(max(1, self.hud_win.width()))
                flush_overlay_resize(self.hud_win)

    def _window_hud_wanted(self) -> bool:
        h = self.host
        if not h.isVisible() or h.isMinimized():
            return False
        pos = QCursor.pos()
        fg = h.frameGeometry()
        over_hud = self._hud_shown() and self.hud_win.frameGeometry().adjusted(-18, -18, 18, 18).contains(pos)
        in_zone = fg.contains(pos) and pos.y() >= fg.bottom() - HUD_ZONE
        if not (over_hud or in_zone):
            return False
        return self._mini_window_unobscured(pos)

    def _show_window_hud(self) -> None:
        h = self.host
        if not self._window_hud or h.isFullScreen() or h.video_mini_active or self.hud_win is None:
            return
        self._present_hud(self._window_hud_rect())

    def _poll_window_cursor(self) -> None:
        h = self.host
        if not self._window_hud or h.isFullScreen() or h.video_mini_active:
            self._win_poll.stop()
            return
        if self._suspend_hud_poll(self._win_poll):
            return
        if h._edit_visible() or h.crop_ctrl.cropping or self._window_hud_wanted():
            self._show_window_hud()

    # --- Мини-плеер (единый оверлей поверх видео в ClickOverlay) -------------
    def _mini_control_widgets(self):
        widgets = [self.host.bottom]
        bar = self._mini_pip_bar()
        if bar is not None:
            widgets.append(bar)
        return widgets

    def _set_mini_opacity(self, alpha: float) -> None:
        for w in self._mini_control_widgets():
            if not w.isVisible() or alpha >= 0.999:
                if w.graphicsEffect() is not None:
                    w.setGraphicsEffect(None)
                continue
            eff = w.graphicsEffect()
            if not isinstance(eff, QGraphicsOpacityEffect):
                eff = QGraphicsOpacityEffect(w)
                w.setGraphicsEffect(eff)
            eff.setOpacity(alpha)

    def _animate_mini(self, show: bool) -> None:
        if self._mini_anim is None:
            self._mini_anim = QVariantAnimation(timer_ctx_of(self.host))
            self._mini_anim.valueChanged.connect(self._mini_anim_step)
            self._mini_anim.finished.connect(self._mini_anim_done)
        a = self._mini_anim
        a.stop()
        a.setStartValue(float(self._mini_opacity))
        a.setEndValue(1.0 if show else 0.0)
        a.setDuration(180 if show else 150)
        a.setEasingCurve(QEasingCurve.OutCubic)
        a.start()

    def _mini_anim_step(self, v) -> None:
        self._mini_opacity = float(v)
        self._set_mini_opacity(self._mini_opacity)

    def _mini_anim_done(self) -> None:
        h = self.host
        if self._mini_anim is not None and self._mini_anim.endValue() == 0.0:
            h.bottom.setGraphicsEffect(None)
            h.bottom.hide()
            tb = getattr(h, "_titlebar", None)
            if tb is not None:
                tb.hide_overlay(animate=False)
        else:
            self._set_mini_opacity(1.0)
        self._mini_opacity = 1.0

    def freeze_mini_motion(self) -> None:
        if self._mini_anim is not None:
            self._mini_anim.stop()
        if self._hud_anim is not None:
            self._hud_anim.stop()
        self._hud_offset = 0
        self._mini_opacity = 1.0
        self._set_mini_opacity(1.0)
        if self.hud_win is not None and self.hud_win.isVisible():
            self.hud_win.setWindowOpacity(1.0)

    def enter_mini_hud(self) -> None:
        self.freeze_mini_motion()
        h = self.host
        self._win_poll.stop()
        self._window_hud = False
        if self.hud_win is not None:
            self.hud_win.hide()
            self.hud_win.setWindowOpacity(1.0)
            if h.bottom.parentWidget() is self.hud_win:
                self.hud_win.lay.removeWidget(h.bottom)
        if h.bottom.parentWidget() is h.central:
            h.layout_.removeWidget(h.bottom)
        h.bottom.setParent(h.click_overlay)
        h.bottom.set_hud(True)
        h.bottom.setGraphicsEffect(None)
        h.click_overlay.cancel_pointer()
        h.bar.set_mini(True)
        self._bottom_margins()
        h.bottom.hide()
        tb = getattr(h, "_titlebar", None)
        if tb is not None:
            tb.attach_pip_bar(h.click_overlay)
        self._mini_last_pos = None
        self._mini_layout_key = None
        self._mini_opacity = 1.0
        self._mini_poll.start()

    def exit_mini_hud(self) -> None:
        h = self.host
        self.hide_timer.stop()
        self._mini_poll.stop()
        self._mini_last_pos = None
        self._mini_layout_key = None
        self.freeze_mini_motion()
        h.bottom.setGraphicsEffect(None)
        h.bottom.hide()
        h.bottom.setParent(h.central)
        h.bottom.set_hud(False)
        h.click_overlay.cancel_pointer()
        h.bar.set_mini(False)
        self._bottom_margins()
        h.layout_.addWidget(h.bottom)
        h.bottom.show()
        tb = getattr(h, "_titlebar", None)
        if tb is not None:
            tb.attach_pip_bar(None)

    def _mini_inset(self) -> int:
        h = self.host
        border = (
            RESIZE_BORDER
            if not h.idle and h._titlebar.frameless_active
            and not h.isMaximized() and not h.isFullScreen()
            else 0
        )
        return max(2, 8 - border)

    def _mini_hud_layout(self) -> tuple[int, int, int, int]:
        h = self.host
        ov = h.click_overlay
        inset = self._mini_inset()
        border = (
            RESIZE_BORDER
            if not h.idle and h._titlebar.frameless_active
            and not h.isMaximized() and not h.isFullScreen()
            else 0
        )
        ov_w = ov.width() if ov.width() > 0 else max(1, h.width() - 2 * border)
        ov_h = ov.height() if ov.height() > 0 else max(1, h.height() - 2 * border)
        w = max(1, ov_w - 2 * inset) if ov_w > 2 * inset else max(1, ov_w)
        h.bar.fit_mini(w, h.height())
        h.bar._update_responsive(w)
        h.bar.grid.invalidate()
        h.bar.grid.activate()
        h.bar.updateGeometry()
        h._bottom_layout.invalidate()
        h_px = max(h.bottom.heightForWidth(w), h.bottom.sizeHint().height(), 40)
        h_px = min(h_px, max(40, ov_h - inset * 2))
        return (ov_w - w) // 2, max(inset, ov_h - h_px - inset), w, h_px

    def _sync_mini_hud_box(self) -> None:
        h = self.host
        ov = h.click_overlay
        if h.bottom.parentWidget() is not ov:
            return
        key = (ov.width(), ov.height(), h.width(), h.height(), h.bar.mini_inline)
        if self._mini_layout_key == key and h.bottom.isVisible():
            return
        rx, ry, rw, rh = self._mini_hud_layout()
        rect = QRect(rx, ry, rw, rh)
        if h.bottom.geometry() != rect:
            h.bottom.setGeometry(rect)
        h._bottom_layout.activate()
        h.bottom.raise_()
        self._mini_layout_key = (ov.width(), ov.height(), h.width(), h.height(), h.bar.mini_inline)

    def sync_mini_overlays(self) -> None:
        h = self.host
        if not h.video_mini_active or h.isFullScreen():
            return
        if self._mini_hud_shown():
            self._sync_mini_hud_box()
        tb = getattr(h, "_titlebar", None)
        if tb is not None and tb.overlay_shown():
            tb.position_pip_bar()

    def wake_mini_hud(self) -> None:
        h = self.host
        if not h.video_mini_active or h.isFullScreen() or not h.isVisible() or h.isMinimized():
            return
        if QApplication.activeModalWidget() is not None:
            return
        if not self._mini_poll.isActive():
            self._mini_poll.start()
        self._mini_last_pos = QPoint(QCursor.pos())
        self._show_mini_hud()

    def _mini_window_unobscured(self, pos: QPoint) -> bool:
        """True, если в точке курсора находится сам мини-плеер/его оверлей, а не другое окно поверх."""
        if QApplication.activeModalWidget() is not None:
            return False
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            return True
        h = self.host
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            pt = wintypes.POINT()
            if not user32.GetCursorPos(ctypes.byref(pt)):
                return True
            hwnd_at = user32.WindowFromPoint(pt)
            if not hwnd_at:
                return True
            root_at = int(user32.GetAncestor(hwnd_at, 2) or hwnd_at)  # GA_ROOT = 2
            allowed = {int(h.winId())}
            if self.hud_win is not None and self.hud_win.isVisible():
                allowed.add(int(self.hud_win.winId()))
            ov = getattr(h, "click_overlay", None)
            if ov is not None and ov.isVisible():
                allowed.add(int(ov.winId()))
            tb = getattr(h, "_titlebar", None)
            if tb is not None and tb._overlay is not None and tb._overlay.isVisible():
                allowed.add(int(tb._overlay.winId()))
            return root_at in allowed
        except Exception:
            return True

    def _mini_over_controls(self, pos: QPoint) -> bool:
        h = self.host
        over_hud = False
        if self._mini_hud_shown():
            tl = h.bottom.mapToGlobal(QPoint(0, 0))
            over_hud = QRect(tl, h.bottom.size()).adjusted(-8, -8, 8, 8).contains(pos)
        bar = self._mini_pip_bar()
        over_tb = False
        if bar is not None and bar.isVisible():
            tl = bar.mapToGlobal(QPoint(0, 0))
            over_tb = QRect(tl, bar.size()).adjusted(0, -4, 0, 8).contains(pos)
        return over_hud or over_tb

    def _poll_mini_cursor(self) -> None:
        h = self.host
        if not h.video_mini_active or not h.isVisible() or h.isMinimized():
            self._mini_poll.stop()
            self._hide_mini_hud(animate=False)
            return
        if QApplication.activeModalWidget() is not None:
            self._mini_last_pos = None
            self._hide_mini_hud(animate=False)
            return
        pos = QCursor.pos()
        in_win = (h.frameGeometry().contains(pos) or self._mini_over_controls(pos)) and self._mini_window_unobscured(pos)
        busy = h.bar.dragging or QApplication.activePopupWidget() is not None
        if not in_win and not busy:
            self._mini_last_pos = None
            self._hide_mini_hud(animate=True)
            return
        if pos != self._mini_last_pos:
            self._mini_last_pos = QPoint(pos)
            self._show_mini_hud()

    def _show_mini_hud(self) -> None:
        h = self.host
        if not h.video_mini_active or h.isFullScreen():
            return
        if not h.click_overlay.isVisible() or h.click_overlay.size() != h.video_frame.size():
            self._sync_click_overlay()
        tb = getattr(h, "_titlebar", None)
        short = h.bar.needs_inline_seek(h.width() - 16, h.height()) and not h.bar.dragging
        want_title = tb is not None
        want_bottom = True
        if tb is not None and short:
            # В компактном окне показываем только панель, ближайшую к курсору.
            if tb._trigger_wanted():
                want_bottom = False
            else:
                want_title = False

        was_any = self._mini_controls_visible()
        hiding = (
            self._mini_anim is not None
            and self._mini_anim.state() == QVariantAnimation.Running
            and self._mini_anim.endValue() == 0.0
        )

        if want_bottom:
            self._sync_mini_hud_box()
            if not h.bottom.isVisible():
                h.bottom.show()
            h.bottom.raise_()
        else:
            h.bottom.setGraphicsEffect(None)
            h.bottom.hide()

        if want_title and tb is not None:
            tb.show_overlay(auto_hide=False)
        elif tb is not None:
            tb.hide_overlay(animate=False)

        if hiding:
            self._animate_mini(True)
        elif not was_any:
            if h.cfg.animations:
                self._mini_opacity = 0.0
                self._set_mini_opacity(0.0)
                self._animate_mini(True)
            else:
                self._mini_opacity = 1.0
                self._set_mini_opacity(1.0)
        elif self._mini_anim is None or self._mini_anim.state() != QVariantAnimation.Running:
            self._mini_opacity = 1.0
            self._set_mini_opacity(1.0)
        self.hide_timer.start()

    def _hide_mini_hud(self, *, animate: bool = True) -> None:
        h = self.host
        if not self._mini_controls_visible():
            return
        if animate and h.cfg.animations:
            if self._mini_anim is None or self._mini_anim.state() != QVariantAnimation.Running or self._mini_anim.endValue() != 0.0:
                self._animate_mini(False)
            return
        if self._mini_anim is not None:
            self._mini_anim.stop()
        self._mini_opacity = 1.0
        h.bottom.setGraphicsEffect(None)
        h.bottom.hide()
        tb = getattr(h, "_titlebar", None)
        if tb is not None and tb.overlay_shown():
            tb.hide_overlay(animate=False)

    def shutdown(self) -> None:
        """Остановить таймеры/анимации и закрыть вспомогательные окна HUD и клик-оверлея."""
        h = self.host
        self._restore_glass.stop()
        self.hide_timer.stop()
        self._fs_poll.stop()
        self._mini_poll.stop()
        self._win_poll.stop()
        self._window_hud = False
        if self._mini_anim is not None:
            self._mini_anim.stop()
        if self._hud_anim is not None:
            self._hud_anim.stop()
        if self.hud_win is not None:
            self.hud_win.close()
        ov = getattr(h, "click_overlay", None)
        if ov is not None:
            ov.close()

    # --- поверх всех окон ----------------------------------------------------
    def toggle_on_top(self) -> None:
        h = self.host
        h.on_top = not h.on_top
        h.apply_on_top(h, h.on_top)
        if getattr(h, "_titlebar", None) is not None:
            h._titlebar.sync_title()
        h.player.osd("Always on top: on" if h.on_top else "Always on top: off")

    def _apply_on_top(self) -> None:
        h = self.host
        h.apply_on_top(h, h.on_top)

    @staticmethod
    def apply_on_top(window, on: bool) -> None:
        """«Поверх всех окон» (см. titlebar.apply_on_top)."""
        titlebar_apply_on_top(window, on, sync_titlebar=True)
