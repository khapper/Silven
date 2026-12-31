"""Содержимое шапки, кнопки и иконка приложения."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QToolButton, QWidget

from .. import APP_NAME, theme
from .constants import TITLEBAR_HEIGHT

_APP_ICON_CACHE: tuple[Path, QIcon] | None = None


def load_app_icon() -> QIcon:
    """Загрузить иконку приложения (app.ico) из ASSETS_DIR с кешированием."""
    global _APP_ICON_CACHE
    from ..paths import ASSETS_DIR

    path = ASSETS_DIR / "app.ico"
    if _APP_ICON_CACHE is not None and _APP_ICON_CACHE[0] == path:
        return _APP_ICON_CACHE[1]
    icon = QIcon(str(path)) if path.exists() else QIcon()
    _APP_ICON_CACHE = (path, icon)
    return icon


class _PipMiniButton(QToolButton):
    """Кнопка возврата из PiP: в капсуле системной рамки рисует ту же векторную иконку, что и аудио мини-плеер."""

    def paintEvent(self, event):
        if not self.property("expandIcon"):
            super().paintEvent(event)
            return
        from ..widgets.common import paint_expand_player_icon

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.isDown() or self.underMouse():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 42 if self.isDown() else 22))
            painter.drawRoundedRect(QRectF(self.rect()), 5, 5)
        paint_expand_player_icon(painter, QRectF(self.rect()), QColor(theme.TEXT), QColor(theme.ACCENT_HI))
        painter.end()


class _PipCloseButton(QToolButton):
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.isDown() or self.underMouse():
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#a3241d" if self.isDown() else "#c42b1c"))
            painter.drawRoundedRect(QRectF(self.rect()), 5, 5)
        painter.setPen(QPen(QColor("#ffffff" if self.underMouse() else theme.TEXT),
                            1.4, Qt.SolidLine, Qt.RoundCap))
        painter.translate(self.width() / 2, self.height() / 2)
        painter.drawLine(QPointF(-5, -5), QPointF(5, 5))
        painter.drawLine(QPointF(-5, 5), QPointF(5, -5))
        painter.end()


class TitleBarContent(QFrame):
    """Компактная строка заголовка: иконка, название, кнопка Pin и системные ─ □ ✕."""

    def __init__(
        self,
        target: QWidget,
        *,
        floating: bool = False,
        tooltips: bool = True,
        highlight_active: bool = False,
        animations: Callable[[], bool] | None = None,
        marquee_enabled: Callable[[], bool] | None = None,
        on_drag: Callable[[], None] | None = None,
        on_toggle_max: Callable[[], None] | None = None,
        on_pin: Callable[[], None] | None = None,
        on_queue: Callable[[], None] | None = None,
        on_mini: Callable[[], None] | None = None,
        on_settings: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._target = target
        self._floating = floating
        self._actions_only = False
        self._inline_actions = False
        self._tooltips = tooltips
        self._highlight_active = highlight_active
        self._highlighted = False
        self._animations_cb = animations
        self._marquee_enabled_cb = marquee_enabled
        self._on_drag = on_drag
        self._on_toggle_max = on_toggle_max
        self._on_pin = on_pin
        self._on_queue = on_queue
        self._on_mini = on_mini
        self._on_settings = on_settings
        self._icon_key: int | None = None
        self._floating_tier: tuple[bool, bool, bool, bool] | None = None
        self.setObjectName("TitleBarContent")
        self.setFixedHeight(TITLEBAR_HEIGHT)
        self.setMouseTracking(True)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 0, 1)
        lay.setSpacing(6)
        self._lay = lay

        self.icon_lbl = QLabel()
        self.icon_lbl.setFixedSize(16, 16)
        self.icon_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(self.icon_lbl)

        from ..marquee import MarqueeLabel

        self.title_lbl = MarqueeLabel(
            APP_NAME,
            font_px=12,
            weight=QFont.Normal,
            color=theme.SECONDARY,
            parent=self,
        )
        self.title_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.title_lbl.setMinimumWidth(0 if floating else 40)
        lay.addWidget(self.title_lbl, 1)
        if floating:
            self.setMinimumWidth(1)

        self.pin_btn = self._make_btn("pin", "Always on top (T)", 9.5, checkable=True)
        self.pin_btn.setVisible(on_pin is not None)
        if on_pin is not None:
            self.pin_btn.clicked.connect(on_pin)

        self.queue_btn = self._make_btn("queue", "Video queue", 9.5)
        self.queue_btn.setAccessibleName("Video queue")
        self.queue_btn.setVisible(on_queue is not None)
        if on_queue is not None:
            self.queue_btn.clicked.connect(on_queue)

        self.settings_btn = self._make_btn("settings", "Settings (Ctrl+,)", 9.5)
        self.settings_btn.setAccessibleName("Settings")
        self.settings_btn.setVisible(on_settings is not None)
        if on_settings is not None:
            self.settings_btn.clicked.connect(on_settings)

        self.mini_btn = self._make_btn("mini", "Mini player", 9.5, checkable=True)
        self.mini_btn.setAccessibleName("Mini player")
        self.mini_btn.setVisible(on_mini is not None)
        if on_mini is not None:
            self.mini_btn.clicked.connect(on_mini)

        self.min_btn = self._make_btn("win_min", "Minimize", 9.5)
        self.min_btn.clicked.connect(target.showMinimized)

        self.max_btn = self._make_btn("win_max", "Maximize", 9.5)
        self.max_btn.clicked.connect(self._handle_toggle_max)

        self.close_btn = self._make_btn("win_close", "Close", 9.5, danger=True)
        self.close_btn.clicked.connect(target.close)

        btn_lay = QHBoxLayout()
        btn_lay.setContentsMargins(0, 0, 0, 0)
        btn_lay.setSpacing(0)
        for b in (self.queue_btn, self.settings_btn, self.mini_btn, self.pin_btn, self.min_btn, self.max_btn, self.close_btn):
            btn_lay.addWidget(b)
        lay.addLayout(btn_lay)

        self.sync_from_target()
        self.restyle()

    def _make_btn(self, icon_name: str, tip: str, size: float, *, checkable: bool = False, danger: bool = False) -> QToolButton:
        if icon_name == "pin":
            from ..widgets.common import PinButton

            b: QToolButton = PinButton(animations=self._animations_cb)
        elif danger and self._floating:
            b = _PipCloseButton()
        elif icon_name == "mini" and self._floating:
            b = _PipMiniButton()
        else:
            b = QToolButton()
        b.setObjectName("TitleBarBtn")
        b.setProperty("tbDanger", danger)
        b.setProperty("tbAccent", checkable)
        if icon_name != "pin":
            f = theme.icon_font(size)
            if f is not None:
                b.setFont(f)
            b.setText(theme.icon(icon_name))
        if self._tooltips and tip:
            b.setToolTip(tip)
        b.setCheckable(checkable)
        b.setFixedSize(38, TITLEBAR_HEIGHT - 1)
        b.setFocusPolicy(Qt.NoFocus)
        b.setCursor(Qt.ArrowCursor)
        return b

    def use_actions(self, *, inline=False):
        """Reuse only app actions inside the client area of a native Windows frame."""
        self._actions_only = True
        self._inline_actions = inline
        for widget in (self.icon_lbl, self.title_lbl, self.min_btn, self.max_btn, self.close_btn):
            widget.hide()
        if self._floating:
            self.queue_btn.hide()
            self.settings_btn.hide()
            self.mini_btn.setProperty("expandIcon", True)
            self.mini_btn.setText("")
            self.mini_btn.setCheckable(False)
            self.mini_btn.setToolTip("Return to player")
            self.mini_btn.setAccessibleName("Return to player")
        self.pin_btn.setAccessibleName("Always on top")
        self._lay.setSpacing(2)
        pad = 0 if inline else 4
        self._lay.setContentsMargins(pad, 0, pad, 0)
        count = 0
        for button in (self.queue_btn, self.settings_btn, self.mini_btn, self.pin_btn):
            if not button.isHidden():
                count += 1
                button.setFixedSize(28, 26)
                button.setCursor(Qt.PointingHandCursor)
                if not button.toolTip():
                    button.setToolTip(button.accessibleName())
        self.setFixedSize(2 * pad + max(0, count * 30 - 2), 28 if inline else TITLEBAR_HEIGHT)
        self.setAttribute(Qt.WA_NoMousePropagation)
        self.setCursor(Qt.ArrowCursor)
        self.restyle()

    def place_actions(self, parent_width: int | None = None):
        parent = self.parentWidget()
        if self._actions_only and not self._inline_actions and not self._floating and parent:
            pw = parent.width() if parent_width is None else parent_width
            self.move(max(0, pw - self.width() - 12), 12)
            self.raise_()

    def _marquee_enabled(self) -> bool:
        if self._marquee_enabled_cb is not None:
            return bool(self._marquee_enabled_cb())
        from ..settings import Settings

        return bool(Settings().animations)

    def set_accent(self, color: QColor | None) -> None:
        if hasattr(self.pin_btn, "set_accent"):
            self.pin_btn.set_accent(color)

    def restyle(self) -> None:
        color = "#ffffff" if self._highlighted else theme.SECONDARY
        self.title_lbl.set_color(color)
        self.title_lbl.set_marquee_enabled(self._marquee_enabled())
        if hasattr(self.pin_btn, "sync_animation_state"):
            self.pin_btn.sync_animation_state()
        highlighted = bool(self._highlighted)
        floating = bool(self._floating)
        actions_only = bool(self._actions_only)
        self.setProperty("highlighted", highlighted)
        self.setProperty("floating", floating)
        self.setProperty("actionsOnly", actions_only)
        for b in (
            self.queue_btn,
            self.settings_btn,
            self.pin_btn,
            self.mini_btn,
            self.min_btn,
            self.max_btn,
            self.close_btn,
        ):
            b.setProperty("tbHighlighted", highlighted)
            b.setProperty("tbFloating", floating)
            b.setProperty("tbActionsOnly", actions_only)
            st = b.style()
            st.unpolish(b)
            st.polish(b)
        self.update()

    def _handle_toggle_max(self) -> None:
        if self._on_toggle_max is not None:
            self._on_toggle_max()
            return
        if self._target.isMaximized():
            self._target.showNormal()
        else:
            self._target.showMaximized()

    def sync_from_target(self) -> None:
        self.sync_highlight()
        ic = self._target.windowIcon()
        if ic.isNull():
            ic = load_app_icon()
        if not ic.isNull() and ic.cacheKey() != self._icon_key:
            self._icon_key = ic.cacheKey()
            self.icon_lbl.setPixmap(ic.pixmap(16, 16))
        title = self._target.windowTitle() or APP_NAME
        self.title_lbl.set_marquee_enabled(self._marquee_enabled())
        self.title_lbl.setText(title)
        is_max = self._target.isMaximized()
        self.max_btn.setText(theme.icon("win_restore" if is_max else "win_max"))
        if self._tooltips:
            self.max_btn.setToolTip("Restore" if is_max else "Maximize")
        if self._actions_only or self.pin_btn.isVisible():
            self.pin_btn.setChecked(bool(getattr(self._target, "on_top", False)))
        if self._actions_only or self.mini_btn.isVisible():
            is_mini = bool(getattr(self._target, "video_mini_active", False) or getattr(self._target, "_mini_mode", False))
            self.mini_btn.setChecked(is_mini and not self._floating)
            if hasattr(self._target, "idle"):
                self.mini_btn.setEnabled(not bool(getattr(self._target, "idle", False)))

    def sync_highlight(self) -> None:
        if self._highlight_active:
            highlighted = self._target.isActiveWindow() or bool(getattr(self._target, "on_top", False))
            if self._highlighted != highlighted:
                self._highlighted = highlighted
                self.restyle()

    def interactive_buttons(self) -> list[QWidget]:
        return [
            b for b in (self.queue_btn, self.settings_btn, self.mini_btn, self.pin_btn,
                        self.min_btn, self.max_btn, self.close_btn)
            if b.isVisible()
        ]

    def _adapt_floating_layout(self, width: int) -> None:
        """Поджимает кнопки и отступы плавающей шапки под узкий мини-плеер."""
        if self._actions_only or not self._floating:
            return
        w = max(int(width), 1)
        compact = w < 360
        tight = w < 300
        pip = bool(getattr(self._target, "video_mini_active", False))
        show_extra = w >= 275 and not pip
        tier = (compact, tight, show_extra, pip)
        if tier == self._floating_tier:
            return
        self._floating_tier = tier
        btn_w = 28 if tight else (32 if compact else 38)
        self._lay.setContentsMargins(6 if tight else (8 if compact else 10), 0, 0, 1)
        if pip:
            self._lay.setContentsMargins(9, 0, 4, 0)
        self._lay.setSpacing(2 if tight else (4 if compact else 6))
        self.mini_btn.setVisible(self._on_mini is not None)
        self.mini_btn.setProperty("expandIcon", pip)
        self.mini_btn.setText("" if pip else theme.icon("mini"))
        self.mini_btn.setCheckable(not pip)
        self.mini_btn.update()
        label = "Return to player" if pip else "Mini player"
        self.mini_btn.setAccessibleName(label)
        if self._tooltips:
            self.mini_btn.setToolTip(label)
        self.min_btn.setVisible(not pip)
        self.queue_btn.setVisible(self._on_queue is not None and show_extra)
        self.settings_btn.setVisible(self._on_settings is not None and show_extra)
        for b in (self.queue_btn, self.settings_btn, self.mini_btn, self.pin_btn,
                  self.min_btn, self.max_btn, self.close_btn):
            side = TITLEBAR_HEIGHT - (6 if pip else 1)
            b.setFixedSize(side if pip else btn_w, side)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._adapt_floating_layout(self.width())
        self.sync_from_target()

    def changeEvent(self, e):
        if e.type() in (QEvent.ApplicationPaletteChange, QEvent.PaletteChange):
            self.restyle()
        super().changeEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        bg = QColor(theme.PANEL)
        alpha = theme.PANEL_ALPHA if self._floating else (max(theme.PANEL_ALPHA, 0.92) if getattr(self._target, "backdrop", False) else 1.0)
        bg.setAlphaF(min(max(alpha, 0.72), 1.0))
        if self._inline_actions:
            p.end()
            return
        if self._actions_only or (self._floating and getattr(self._target, "video_mini_active", False)):
            p.setRenderHint(QPainter.Antialiasing)
            p.setBrush(QColor(18, 19, 24, 219))
            p.setPen(QColor(255, 255, 255, 41))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 8, 8)
            p.end()
            return
        p.fillRect(self.rect(), bg)
        # Еле заметный нижний разделитель отделяет шапку от видео/интерфейса
        p.fillRect(0, self.height() - 1, self.width(), 1, QColor(255, 255, 255, 18))
        p.end()

    def mousePressEvent(self, e):
        if not self._actions_only and e.button() == Qt.LeftButton and self._on_drag is not None:
            self._on_drag()
            e.accept()
            return
        if self._floating:
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if self._floating:
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def mouseDoubleClickEvent(self, e):
        if not self._actions_only and e.button() == Qt.LeftButton:
            self._handle_toggle_max()
            e.accept()
            return
        if self._floating:
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def wheelEvent(self, e):
        if self._floating and getattr(self._target, "video_mini_active", False):
            self._target.wheelEvent(e)
            return
        super().wheelEvent(e)
