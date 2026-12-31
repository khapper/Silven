"""Вспомогательные виджеты боковой панели очереди: списки треков, скроллбар и вкладки."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QCursor, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QListWidget,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QWidget,
)

from .. import theme
from .common import (
    ROLE_ARTIST,
    ROLE_CURRENT,
    ROLE_DURATION,
    ROLE_INDEX,
    ROLE_MISSING,
    ROLE_PATH,
    ROLE_TITLE,
    fmt_short_duration,
    format_track_entry,
)
from .queue_delegate import MarqueeItemDelegate


class TrackListBase(QListWidget):
    """Отличает клик по обложке от запуска трека, выделения и перетаскивания."""

    track_activated = Signal(object)
    _press_state: tuple[QPoint, str, bool] | None = None
    _win_drag_pos: QPoint | None = None

    def refresh_tag_rows(self, paths: set[Path], get_tags):
        # Не пересоздаём строки под курсором при поступлении очередной порции тегов.
        for i in range(self.count()):
            item = self.item(i)
            raw = item.data(ROLE_PATH)
            path = raw if isinstance(raw, Path) else Path(raw)
            if path not in paths:
                continue
            tags = get_tags(path)
            if tags is None:
                continue
            title, artist, _, display = format_track_entry(path, tags)
            item.setText(display)
            item.setData(ROLE_TITLE, title)
            if not item.data(ROLE_MISSING):
                item.setData(ROLE_ARTIST, artist)
                item.setData(ROLE_DURATION, fmt_short_duration(tags.duration) if tags.duration > 0 else "")

    def _on_thumb(self, item, pos: QPoint) -> bool:
        delegate = self.itemDelegate()
        return (
            isinstance(delegate, MarqueeItemDelegate)
            and delegate.favorites is not None
            and bool(item.data(ROLE_CURRENT))
            and not bool(item.data(ROLE_MISSING))
            and delegate._columns(self.visualItemRect(item))[1].contains(pos)
        )

    def mousePressEvent(self, e):
        self._press_state = None
        self._win_drag_pos = None
        if e.button() == Qt.LeftButton and e.modifiers() == Qt.NoModifier:
            pos = e.position().toPoint()
            item = self.itemAt(pos)
            if item is not None:
                self._press_state = (pos, str(item.data(ROLE_PATH)), self._on_thumb(item, pos))
            else:
                self.clearSelection()
                self._win_drag_pos = pos
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._win_drag_pos is not None and (e.buttons() & Qt.LeftButton):
            if (e.position().toPoint() - self._win_drag_pos).manhattanLength() >= QApplication.startDragDistance():
                from ..titlebar import start_system_drag

                self._win_drag_pos = None
                win = self.window()
                if win is not None and not win.isFullScreen():
                    start_system_drag(win)
                e.accept()
                return
        if self._press_state is not None:
            if (e.position().toPoint() - self._press_state[0]).manhattanLength() >= QApplication.startDragDistance():
                self._press_state = None
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._win_drag_pos = None
        press = self._press_state
        self._press_state = None
        super().mouseReleaseEvent(e)
        if not press or e.button() != Qt.LeftButton or e.modifiers() != Qt.NoModifier:
            return
        start, path, thumb = press
        pos = e.position().toPoint()
        item = self.itemAt(pos)
        if (
            item is None
            or str(item.data(ROLE_PATH)) != path
            or self._on_thumb(item, pos) != thumb
            or (pos - start).manhattanLength() >= QApplication.startDragDistance()
        ):
            return
        self.clearSelection()
        if thumb:
            delegate = self.itemDelegate()
            if isinstance(delegate, MarqueeItemDelegate) and delegate.favorites is not None:
                delegate.favorites.toggle(self, path)
        else:
            self.track_activated.emit(item)


class QueueListWidget(TrackListBase):
    """Список очереди с перетаскиванием строк и сохранением пользовательского порядка."""

    reordered = Signal(list)
    item_menu_requested = Signal(int, QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDropIndicatorShown(True)

    def dragEnterEvent(self, e):
        if e.source() is not self or not self.dragEnabled():
            e.ignore()
            return
        super().dragEnterEvent(e)

    def dragMoveEvent(self, e):
        if e.source() is not self or not self.dragEnabled():
            e.ignore()
            return
        super().dragMoveEvent(e)

    def dropEvent(self, e):
        if e.source() is not self or not self.dragEnabled():
            e.ignore()
            return
        sb = self.verticalScrollBar()
        old_scroll = sb.value()
        super().dropEvent(e)
        order: list[int] = []
        for r in range(self.count()):
            it = self.item(r)
            idx = it.data(ROLE_INDEX) if it is not None else None
            if isinstance(idx, int):
                order.append(idx)
        sb.setValue(old_scroll)
        if order:
            self.reordered.emit(order)

    def mousePressEvent(self, e):
        # ПКМ открывает меню строки, не меняя выделение для групповых действий.
        if e.button() == Qt.RightButton:
            e.accept()
            return
        super().mousePressEvent(e)

    def contextMenuEvent(self, e):
        it = self.itemAt(e.pos())
        if it is None:
            return
        idx = it.data(ROLE_INDEX)
        if isinstance(idx, int):
            e.accept()
            self.item_menu_requested.emit(idx, e.globalPos())


class QueueScrollBar(QScrollBar):
    """Скруглённая тонированная дорожка прокрутки с мгновенной перемоткой кликом по всей линии."""

    BAR_WIDTH = 12
    OVERLAY_WIDTH = 8
    drag_finished = Signal()

    def __init__(self, parent=None, *, width: int = BAR_WIDTH):
        super().__init__(Qt.Vertical, parent)
        self._bar_width = int(width)
        self._opacity = 1.0
        self.setFixedWidth(self._bar_width)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover)
        self._hovered = False
        self._dragging = False
        self._drag_offset = 0.0

    def set_opacity(self, alpha: float):
        next_alpha = max(0.0, min(1.0, float(alpha)))
        if abs(next_alpha - self._opacity) > 1e-4:
            self._opacity = next_alpha
            self.update()

    def sizeHint(self) -> QSize:
        s = super().sizeHint()
        return QSize(self._bar_width, s.height())

    def _track_bounds(self) -> tuple[float, float]:
        top = 3.0
        track_h = max(float(self.height()) - 6.0, 1.0)
        return top, track_h

    def _handle_metrics(self) -> tuple[float, float, float]:
        top, track_h = self._track_bounds()
        span = max(self.maximum() - self.minimum(), 0)
        if span <= 0:
            return top, track_h, 0.0
        page = max(self.pageStep(), 1)
        h = max(28.0, min(track_h, track_h * (page / float(span + page))))
        usable = max(track_h - h, 0.0)
        ratio = (self.value() - self.minimum()) / span
        return top + ratio * usable, h, usable

    def _value_from_handle_top(self, hy: float, usable: float) -> int:
        top, _ = self._track_bounds()
        span = max(self.maximum() - self.minimum(), 0)
        if span <= 0 or usable <= 0.0:
            return self.minimum()
        ratio = max(0.0, min(1.0, (hy - top) / usable))
        return int(round(self.minimum() + ratio * span))

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e: QMouseEvent):
        if e.button() == Qt.LeftButton and self.maximum() > self.minimum():
            y = e.position().y()
            hy, hh, usable = self._handle_metrics()
            self._dragging = True
            if hy <= y <= hy + hh:
                self._drag_offset = y - hy
            else:
                self._drag_offset = hh / 2.0
                self.setValue(self._value_from_handle_top(y - self._drag_offset, usable))
            self.setSliderDown(True)
            self.update()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent):
        if self._dragging and self.maximum() > self.minimum():
            _, _, usable = self._handle_metrics()
            self.setValue(self._value_from_handle_top(e.position().y() - self._drag_offset, usable))
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent):
        if self._dragging and e.button() == Qt.LeftButton:
            self._dragging = False
            self.setSliderDown(False)
            self.update()
            self.drag_finished.emit()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def paintEvent(self, e):
        if self._opacity <= 0.001 or self.maximum() <= self.minimum():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self._opacity < 0.999:
            p.setOpacity(self._opacity)

        # Видимая скруглённая дорожка с безопасным запасом от границ, чтобы овал не резался
        w = float(self.width())
        pad_x = 1.0 if self._bar_width < 10 else 1.5
        tw = max(w - 2.0 * pad_x, 4.0)
        track_rect = QRectF(pad_x, 2.5, tw, max(float(self.height()) - 5.0, 8.0))
        track_bg = QColor(255, 255, 255, 24 if (self._hovered or self._dragging) else 17)
        track_bd = QColor(255, 255, 255, 22 if (self._hovered or self._dragging) else 13)
        p.setPen(track_bd)
        p.setBrush(track_bg)
        p.drawRoundedRect(track_rect, tw / 2.0, tw / 2.0)

        # Ползунок-капсула со скруглёнными краями
        hy, hh, _ = self._handle_metrics()
        hw = max(tw - 2.0, 4.0)
        handle_rect = QRectF((w - hw) / 2.0, hy, hw, hh)
        if self._dragging:
            col = QColor(theme.ACCENT)
        elif self._hovered:
            col = QColor(255, 255, 255, 132)
        else:
            col = QColor(255, 255, 255, 86)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(handle_rect, hw / 2.0, hw / 2.0)
        p.end()


class OverlayScrollBarController(QObject):
    """Оверлейный скроллбар для списка: карточки выравниваются по ширине поиска,
    а сам ползунок плавно появляется при прокрутке или наведении к правому краю."""

    HOVER_EDGE_PX = 14
    HOLD_MS = 600
    FADE_IN_MS = 100
    FADE_OUT_MS = 500

    def __init__(self, view: QAbstractItemView, host: QWidget | None = None):
        super().__init__(host or view)
        self._view = view
        self._host = host or view.parentWidget()
        self._source = view.verticalScrollBar()
        self._enabled = False
        self._animations = True
        self._alpha = 0.0
        self._hot = False
        self._syncing = False
        self._silent_depth = 0

        self.overlay = QueueScrollBar(self._host, width=QueueScrollBar.OVERLAY_WIDTH)
        self.overlay.setObjectName("AudioOverlayScrollBar")
        self.overlay.set_opacity(0.0)
        self.overlay.hide()

        self._anim = QVariantAnimation(self)
        self._anim.setEasingCurve(QEasingCurve.InOutQuad)
        self._anim.valueChanged.connect(self._set_alpha)

        self._hold = QTimer(self, singleShot=True, interval=self.HOLD_MS)
        self._hold.timeout.connect(self._on_hold_timeout)

        if self._source is not None:
            self._source.rangeChanged.connect(self._sync_from_source)
            self._source.valueChanged.connect(self._on_source_value)
        self.overlay.valueChanged.connect(self._on_overlay_value)
        self.overlay.drag_finished.connect(self._on_drag_finished)

        if self._host is not None:
            self._host.setMouseTracking(True)
            self._host.installEventFilter(self)
        self._view.installEventFilter(self)
        if self._view.viewport() is not None:
            self._view.viewport().installEventFilter(self)
        self.overlay.installEventFilter(self)

    def set_animations(self, animations: bool):
        self._animations = bool(animations)

    def set_enabled(self, enabled: bool, *, animations: bool | None = None):
        if animations is not None:
            self._animations = bool(animations)
        enabled = bool(enabled)
        if enabled == self._enabled:
            if enabled:
                self._sync_from_source()
            return
        self._enabled = enabled
        self._reset_hidden()
        if enabled:
            self._view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self._sync_from_source()
        else:
            self._view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._view.updateGeometry()
        if self._view.viewport() is not None:
            self._view.viewport().update()

    @contextmanager
    def silent(self):
        self._silent_depth += 1
        try:
            yield
        finally:
            self._silent_depth = max(0, self._silent_depth - 1)
            if self._silent_depth == 0 and self._enabled:
                self._sync_from_source()

    def _can_scroll(self) -> bool:
        return self._source is not None and self._source.maximum() > self._source.minimum()

    def _view_rect_in_host(self) -> QRect:
        if self._host is None:
            return QRect()
        return QRect(self._view.mapTo(self._host, QPoint(0, 0)), self._view.size())

    def _update_geometry(self):
        if self._host is None or not self._enabled or not self._view.isVisible():
            return
        vr = self._view_rect_in_host()
        if vr.isEmpty():
            return
        w = QueueScrollBar.OVERLAY_WIDTH
        x = max(0, min(self._host.width() - w - 2, vr.right() + 3))
        self.overlay.setGeometry(x, vr.top(), w, vr.height())

    def _sync_from_source(self, *_args):
        if not self._enabled or self._syncing or self._source is None:
            return
        self._syncing = True
        try:
            with QSignalBlocker(self.overlay):
                self.overlay.setRange(self._source.minimum(), self._source.maximum())
                self.overlay.setPageStep(self._source.pageStep())
                self.overlay.setSingleStep(self._source.singleStep())
                self.overlay.setValue(self._source.value())
        finally:
            self._syncing = False
        if not self._can_scroll():
            self._reset_hidden()
        else:
            self._update_geometry()

    def _on_source_value(self, _value: int):
        if not self._enabled or self._syncing:
            return
        self._sync_from_source()
        if self._silent_depth == 0 and self._can_scroll() and self._view.isVisible():
            self._wake()

    def _on_overlay_value(self, value: int):
        if not self._enabled or self._syncing or self._source is None:
            return
        self._syncing = True
        try:
            self._source.setValue(value)
        finally:
            self._syncing = False
        if self._can_scroll():
            self._wake()

    def _set_alpha(self, alpha: float):
        alpha = max(0.0, min(1.0, float(alpha)))
        self._alpha = alpha
        if alpha > 0.01 and self._enabled and self._can_scroll() and self._view.isVisible():
            self._update_geometry()
            if self.overlay.isHidden():
                self.overlay.show()
            self.overlay.raise_()
        elif alpha <= 0.01 and self.overlay.isVisible():
            self.overlay.hide()
        self.overlay.set_opacity(alpha)

    def _fade(self, show: bool, *, immediate: bool = False):
        target = 1.0 if (show and self._enabled and self._can_scroll() and self._view.isVisible()) else 0.0
        if (
            not immediate
            and self._anim.endValue() == target
            and self._anim.state() == QAbstractAnimation.State.Running
        ):
            return
        self._anim.stop()
        start = self._alpha
        if immediate or not self._animations or abs(target - start) < 1e-4:
            self._set_alpha(target)
            return
        with QSignalBlocker(self._anim):
            self._anim.setCurrentTime(0)
            self._anim.setDuration(self.FADE_IN_MS if show else self.FADE_OUT_MS)
            self._anim.setStartValue(start)
            self._anim.setEndValue(target)
        self._anim.start()

    def _wake(self):
        self._fade(True)
        if self._hot or self.overlay._dragging:
            self._hold.stop()
        else:
            self._hold.start()

    def _on_hold_timeout(self):
        if self._hot or self.overlay._dragging:
            return
        self._fade(False)

    def _on_drag_finished(self):
        if self._enabled and self._can_scroll() and not self._hot:
            self._hold.start()

    def _reset_hidden(self):
        self._hot = False
        self._hold.stop()
        self._anim.stop()
        self._set_alpha(0.0)

    def _in_hover_zone(self, global_pos: QPoint) -> bool:
        if not (self._enabled and self._can_scroll() and self._view.isVisible() and self._host is not None):
            return False
        if self.overlay.isVisible() and self.overlay.rect().contains(self.overlay.mapFromGlobal(global_pos)):
            return True
        vr = self._view_rect_in_host()
        hp = self._host.mapFromGlobal(global_pos)
        return (
            (vr.right() - self.HOVER_EDGE_PX) <= hp.x() <= (self._host.width() - 1)
            and vr.top() <= hp.y() <= vr.bottom()
        )

    def _update_hover(self, global_pos: QPoint):
        in_zone = self._in_hover_zone(global_pos)
        if in_zone:
            self._hot = True
            self._hold.stop()
            self._fade(True)
        elif self._hot:
            self._hot = False
            if not self.overlay._dragging:
                self._hold.start()

    def eventFilter(self, obj, e):
        et = e.type()
        if et in (QEvent.Resize, QEvent.Move, QEvent.Show) and obj in (self._view, self._host):
            if self._enabled:
                self._update_geometry()
        elif et == QEvent.Hide and obj is self._view:
            self._reset_hidden()
        elif self._enabled:
            if et == QEvent.Wheel and obj in (self._view, self._view.viewport()) and self._can_scroll():
                self._wake()
            elif et == QEvent.MouseMove and obj in (self._host, self._view.viewport(), self.overlay):
                gpos = (
                    e.globalPosition().toPoint()
                    if hasattr(e, "globalPosition")
                    else obj.mapToGlobal(e.position().toPoint())
                )
                self._update_hover(gpos)
            elif et in (QEvent.Enter, QEvent.HoverEnter) and obj is self.overlay and self._can_scroll():
                self._hot = True
                self._hold.stop()
                self._fade(True)
            elif et == QEvent.Leave and obj in (self._host, self._view.viewport(), self.overlay):
                if self._hot and not self.overlay._dragging and not self._in_hover_zone(QCursor.pos()):
                    self._hot = False
                    self._hold.start()
        return super().eventFilter(obj, e)


class _SidebarPages(QWidget):
    """Две живые страницы боковой панели с мгновенным переключением."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.queue = QWidget(self)
        self._library: QWidget | None = None
        self._active = 0

    def set_library(self, pane: QWidget | None) -> None:
        if pane is self._library:
            return
        if self._library is not None:
            self._library.hide()
        self._library = pane
        if pane is not None:
            pane.setParent(self)
        self._place_pages()
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        size = self.queue.sizeHint()
        return size.expandedTo(self._library.sizeHint()) if self._library is not None else size

    def minimumSizeHint(self) -> QSize:
        size = self.queue.minimumSizeHint()
        return size.expandedTo(self._library.minimumSizeHint()) if self._library is not None else size

    def select(self, index: int) -> None:
        self._active = index
        self._place_pages()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_pages()

    def _place_pages(self) -> None:
        w = self.width()
        h = self.height()
        for index, page in enumerate((self.queue, self._library)):
            if page is None:
                continue
            active = index == self._active
            if not active:
                focus = page.focusWidget()
                if focus is not None and focus.hasFocus():
                    focus.clearFocus()
            if active:
                if page.geometry() != QRect(0, 0, w, h):
                    page.setGeometry(0, 0, w, h)
                if page.isHidden():
                    page.show()
            elif not page.isHidden():
                page.hide()


class _SidebarTabs(QFrame):
    """Вкладки очереди и библиотеки с одинаковыми областями нажатия."""

    currentChanged = Signal(int)

    def __init__(self, labels: tuple[str, str], parent=None):
        super().__init__(parent)
        self.setObjectName("AudioSidebarTabs")
        self.setFixedHeight(32)
        self._accent = QColor(theme.ACCENT_HI)
        self._animations_enabled = True
        self._active_index = 0
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(260)
        self._slide.setEasingCurve(QEasingCurve.InOutSine)
        self._slide.setStartValue(0.0)
        self._slide.setEndValue(1.0)
        self._slide.valueChanged.connect(self._on_slide)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 4)
        row.setSpacing(0)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: list[QPushButton] = []
        for idx, text in enumerate(labels):
            btn = QPushButton(text, self)
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
            self._group.addButton(btn, idx)
            row.addWidget(btn, 1)
            self._buttons.append(btn)
        self._buttons[0].setChecked(True)
        self._group.idClicked.connect(self._on_tab_clicked)

    def _on_tab_clicked(self, index: int):
        if index == self._active_index:
            return
        self._active_index = index
        self.currentChanged.emit(index)
        self._move_indicator(index, True)

    def _on_slide(self, value):
        self.update()

    def _move_indicator(self, index: int, checked: bool):
        if not checked:
            return
        if not self._animations_enabled or not self.isVisible():
            self._snap_indicator()
            return
        target = float(index)
        running = self._slide.state() == QAbstractAnimation.Running
        if not running and abs(float(self._slide.currentValue() or 0.0) - target) < 1e-6:
            return
        # При быстром обратном клике продолжаем с текущего кадра.
        self._slide.setDirection(QAbstractAnimation.Forward if index else QAbstractAnimation.Backward)
        if not running:
            self._slide.start()

    def _snap_indicator(self):
        self._slide.stop()
        target_ms = self._slide.duration() if self._active_index == 1 else 0
        self._slide.setCurrentTime(target_ms)
        self.update()

    def set_animations_enabled(self, enabled: bool):
        self._animations_enabled = enabled
        if not enabled:
            self._snap_indicator()

    def hideEvent(self, e):
        self._snap_indicator()
        super().hideEvent(e)

    def paintEvent(self, e):
        # Доля пути остаётся верной при растягивании панели и смене Playlists на Favorites.
        t = self._slide.currentValue()
        left, right = self._buttons
        center = (1 - t) * QRectF(left.geometry()).center().x() + t * QRectF(right.geometry()).center().x()
        width = (
            (1 - t) * left.fontMetrics().horizontalAdvance(left.text())
            + t * right.fontMetrics().horizontalAdvance(right.text())
            + 6
        )
        p = QPainter(self)
        p.fillRect(0, self.height() - 1, self.width(), 1, QColor(255, 255, 255, 32))
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(self._accent)
        p.drawRoundedRect(QRectF(center - width / 2, self.height() - 2, width, 2), 1, 1)
        p.end()

    def set_favorites_only(self, enabled: bool):
        self._buttons[1].setText("Favorites" if enabled else "Playlists")
        self.update()

    def currentIndex(self) -> int:
        return self._active_index

    def setCurrentIndex(self, index: int) -> None:
        if not (0 <= index < len(self._buttons)):
            return
        if index == self._active_index:
            return
        self._active_index = index
        self._buttons[index].setChecked(True)
        self.currentChanged.emit(index)
        self._move_indicator(index, True)

    def set_accent(self, accent: QColor) -> None:
        self._accent = QColor(accent)
        self.update()
