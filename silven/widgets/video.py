"""Область видео (окно mpv, слой для мыши, поля вокруг кадра) и нижний блок / окно панелей в полном экране."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import (
    QColor,
    QPainter,
)
from PySide6.QtWidgets import (
    QVBoxLayout,
    QWidget,
)

from .. import theme
from .common import set_prop


class VideoWidget(QWidget):
    """Нативное окно, в которое рисует mpv."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WA_NativeWindow)
        self.setAutoFillBackground(True)
        pal = self.palette()
        pal.setColor(self.backgroundRole(), QColor("#000000"))
        self.setPalette(pal)
        self.setMinimumSize(200, 112)


class ClickOverlay(QWidget):
    """Невидимый слой поверх видео, который ловит мышь.

    Окно видео принадлежит mpv, и на Windows клики по нему до нас доходят ненадёжно
    (двойной клик терялся совсем). Поэтому поверх него лежит почти прозрачное окно Qt
    (так же устроена рамка кадрирования) — все события мыши приходят сюда.
    Курсор над видео прячется через 1.5 с без движения."""

    pressed = Signal()           # одиночный клик левой кнопкой (после короткой паузы)
    double_clicked = Signal()
    context_menu = Signal()
    wheel = Signal(int)          # +1 / −1
    side_button = Signal(int)    # −1 «назад», +1 «вперёд»
    files_dropped = Signal(list)
    hovered = Signal()
    resized = Signal()

    def __init__(self, owner: QWidget):
        super().__init__(
            owner,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint,
        )
        self.setObjectName("ClickOverlay")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self._owner = owner
        self._drag_origin = None
        from PySide6.QtCore import QTimer
        self._cursor_timer = QTimer(self, singleShot=True, interval=1500)
        self._cursor_timer.timeout.connect(self._sleep_cursor)
        # Одиночный клик срабатывает с небольшой задержкой: если за это время пришёл
        # второй щелчок, это двойной клик (полный экран), и пауза не ставится.
        from PySide6.QtWidgets import QApplication
        self._click_timer = QTimer(self, singleShot=True,
                                   interval=min(QApplication.doubleClickInterval(), 280))
        self._click_timer.timeout.connect(self.pressed)

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 1))  # совсем прозрачное окно клики не получает
        p.end()

    def cancel_pointer(self):
        self._click_timer.stop()
        self._drag_origin = None
        self.update()

    def hideEvent(self, event):
        self.cancel_pointer()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        actions = self._video_actions()
        if actions is not None:
            actions.place_actions(self.width())
        self.resized.emit()

    def _video_actions(self):
        if getattr(self._owner, "_system_frame", False):
            actions = self._owner._titlebar.compact_bar
            if actions.parentWidget() is self:
                return actions
        return None

    def _pip_child_under_mouse(self) -> bool:
        if not getattr(self._owner, "video_mini_active", False):
            return False
        for child in self.children():
            if isinstance(child, QWidget) and child.isVisible() and child.underMouse():
                return True
        return False

    def _sleep_cursor(self):
        actions = self._video_actions()
        if actions is not None and actions.isVisible():
            if actions.underMouse():
                self._cursor_timer.start()
                return
            actions.hide()
        if self._pip_child_under_mouse():
            self._cursor_timer.start()
            return
        self.setCursor(Qt.BlankCursor)

    def _wake_cursor(self):
        actions = self._video_actions()
        if actions is not None and actions.isHidden() and self._owner._titlebar.compact_actions_wanted():
            actions.show()
            actions.sync_from_target()
            actions.place_actions(self.width())
        self.unsetCursor()
        self._cursor_timer.start()

    def _activate_owner(self):
        self._owner.activateWindow()  # клавиатура остаётся у главного окна

    def _can_drag_window(self) -> bool:
        from PySide6.QtWidgets import QApplication

        if self._owner.isFullScreen() or self._owner.isMaximized():
            return False
        if not getattr(self._owner, "video_mini_active", False):
            active_win = QApplication.activeWindow()
            if active_win is not None and active_win is not self._owner:
                return False
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return False
        crop_ctrl = getattr(self._owner, "crop_ctrl", None)
        return not getattr(crop_ctrl, "cropping", False)

    def leaveEvent(self, event):
        if self._drag_origin is not None:
            self._drag_origin = None
        super().leaveEvent(event)

    def focusOutEvent(self, event):
        self.cancel_pointer()
        super().focusOutEvent(event)

    def event(self, event):
        from PySide6.QtCore import QEvent

        if event.type() in (QEvent.WindowDeactivate, QEvent.UngrabMouse):
            self.cancel_pointer()
        return super().event(event)

    def mousePressEvent(self, e):
        self._wake_cursor()
        self._activate_owner()
        b = e.button()
        if b == Qt.LeftButton:
            if self._can_drag_window():
                self._drag_origin = e.globalPosition().toPoint()
            else:
                self._click_timer.start()
        elif b == Qt.RightButton:
            self.context_menu.emit()
        elif b == Qt.BackButton:
            self.side_button.emit(-1)
        elif b == Qt.ForwardButton:
            self.side_button.emit(+1)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._drag_origin = None
            self._click_timer.stop()  # это был двойной клик — одиночный отменяем
            self.double_clicked.emit()

    def enterEvent(self, e):
        self._wake_cursor()
        self.hovered.emit()
        super().enterEvent(e)

    def mouseMoveEvent(self, e):
        self._wake_cursor()
        if self._drag_origin is not None:
            from PySide6.QtWidgets import QApplication

            if not (e.buttons() & Qt.LeftButton) or not self._can_drag_window():
                self._drag_origin = None
            elif (e.globalPosition().toPoint() - self._drag_origin).manhattanLength() >= QApplication.startDragDistance():
                self._drag_origin = None
                self._click_timer.stop()
                from ..titlebar import start_system_drag
                start_system_drag(self._owner, source=self)
                return
        self.hovered.emit()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._drag_origin is not None:
            self._drag_origin = None
            self._click_timer.start()
        super().mouseReleaseEvent(e)

    def wheelEvent(self, e):
        dy = e.angleDelta().y()
        if dy:
            self.wheel.emit(1 if dy > 0 else -1)

    def keyPressEvent(self, e):  # клавиатура — главному окну
        self._owner.keyPressEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() or u.toString() for u in e.mimeData().urls()]
        if paths:
            self.files_dropped.emit(paths)


class VideoFrame(QWidget):
    """Область видео. Окно mpv внутри неё — ровно по пропорциям кадра, а поля
    вокруг рисуем мы: в режиме «стекла» они полупрозрачные (размытый рабочий стол),
    в полном экране и без «стекла» — чёрные."""

    def __init__(self, video: QWidget, parent=None):
        super().__init__(parent)
        self.video = video
        video.setParent(self)
        video.setMinimumSize(1, 1)
        self.setMinimumSize(200, 112)
        self.aspect: float | None = None   # ширина / высота кадра; None — на всю область
        self.solid = True                  # чёрные поля

    def set_aspect(self, aspect: float | None):
        if aspect != self.aspect:
            self.aspect = aspect
            self._place()

    def set_solid(self, solid: bool):
        if solid != self.solid:
            self.solid = solid
            self.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place()

    def _place(self):
        w, h = self.width(), self.height()
        if not self.aspect or w <= 0 or h <= 0:
            self.video.setGeometry(0, 0, w, h)
            return
        if w / h > self.aspect:
            vw, vh = round(h * self.aspect), h
        else:
            vw, vh = w, round(w / self.aspect)
        self.video.setGeometry((w - vw) // 2, (h - vh) // 2, vw, vh)

    def paintEvent(self, e):
        # Keep an opaque backing under the native mpv surface even when its
        # swap chain is resizing. Only the letterbox margins may show glass.
        p = QPainter(self)
        p.fillRect(self.rect() if self.solid else self.video.geometry(), QColor(theme.BG))
        p.end()


# ==========================================================================
# Нижний блок (в полноэкранном режиме — плавающая «HUD»-панель)
# ==========================================================================
class BottomPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Bottom")
        self.setAttribute(Qt.WA_StyledBackground)
        self.hud = False

    def set_hud(self, on: bool):
        self.hud = on
        # Плавающей панели размер задаём сами (_show_bar_temporarily); без явного
        # минимума Qt мог бы растянуть окно по устаревшей раскладке.
        self.setMinimumSize(1, 1) if on else self.setMinimumSize(0, 0)
        if on:
            self.setCursor(Qt.ArrowCursor)
        else:
            self.unsetCursor()
        set_prop(self, "hud", "true" if on else "false")
        # стили панелей внутри зависят от этого свойства — перечитываем их
        for w in [self, *self.findChildren(QWidget, "ControlBar"), *self.findChildren(QWidget, "EditBar")]:
            w.style().unpolish(w)
            w.style().polish(w)
            w.update()

    def mousePressEvent(self, e):
        if self.hud:
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if self.hud:
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if self.hud:
            e.accept()
            return
        super().mouseDoubleClickEvent(e)


class HudWindow(QWidget):
    """Прозрачное окно для нижнего блока в полном экране: поверх окна mpv обычный
    виджет не нарисовать, поэтому панели переезжают в отдельное окно. Само окно
    невидимо — видны только скруглённые полупрозрачные плашки, как в обычном окне.
    Прозрачность включена до создания окна (как у меню) — иначе по углам был чёрный фон."""

    def __init__(self, parent):
        super().__init__(parent, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
                         | Qt.NoDropShadowWindowHint)
        self.setObjectName("Hud")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)

    def wheelEvent(self, event):
        owner = self.parentWidget()
        if owner is not None and getattr(owner, "video_mini_active", False):
            owner.wheelEvent(event)
        else:
            super().wheelEvent(event)
