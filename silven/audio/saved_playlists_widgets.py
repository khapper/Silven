"""Виджеты, диалоги и делегаты карточек для страницы сохранённых плейлистов."""
from __future__ import annotations

import math
from typing import Callable

from PySide6.QtCore import (
    QModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from .common import (
    ROLE_PATH,
    alpha_color,
    draw_heart,
)
from .favorites import FAVORITES_ID
from .queue_delegate import MarqueeItemDelegate, visible_scrollbar
from .queue_widgets import QueueScrollBar, TrackListBase

ROLE_PLAYLIST_ID = Qt.UserRole + 10
ROLE_CARD_TITLE = Qt.UserRole + 11
ROLE_CARD_COUNT = Qt.UserRole + 12
ROLE_CARD_ACTIVE = Qt.UserRole + 13
ROLE_CARD_COVER = Qt.UserRole + 14
ROLE_CARD_TRACKS = Qt.UserRole + 15

CARD_ROW_HEIGHT = 64
CARD_THUMB_PX = 48
SEARCH_THRESHOLD = 5
MAX_CUSTOM_COVERS = 48


class _ElidedLabel(QLabel):
    """Однострочная надпись, которая не раздувает минимальную ширину макета."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setFont(self.font())
        p.setPen(self.palette().windowText().color())
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, max(self.width(), 0))
        p.drawText(self.rect(), int(self.alignment() | Qt.AlignVCenter), text)
        p.end()


class _NameDialog(QDialog):
    """Компактный тёмный диалог для создания или переименования плейлиста."""

    def __init__(self, title: str, *, initial: str = "", ok_text: str = "Save", parent=None):
        super().__init__(parent)
        self.setObjectName("AudioDarkDialog")
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModal)
        self.setFixedWidth(310)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        lbl = QLabel(title, self)
        lbl.setObjectName("AudioDialogTitle")
        lay.addWidget(lbl)

        self.edit = QLineEdit(initial, self)
        self.edit.setPlaceholderText("Playlist name…")
        self.edit.selectAll()
        lay.addWidget(self.edit)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        cancel = QPushButton("Cancel", self)
        cancel.setFocusPolicy(Qt.NoFocus)
        cancel.clicked.connect(self.reject)
        self.ok_btn = QPushButton(ok_text, self)
        self.ok_btn.setProperty("role", "primary")
        self.ok_btn.setDefault(True)
        self.ok_btn.setFocusPolicy(Qt.NoFocus)
        self.ok_btn.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(self.ok_btn)
        lay.addLayout(row)

        self.edit.textChanged.connect(self._sync_ok)
        self.edit.returnPressed.connect(lambda: self.accept() if self.edit.text().strip() else None)
        self._sync_ok()

    def _sync_ok(self):
        self.ok_btn.setEnabled(bool(self.edit.text().strip()))

    @classmethod
    def ask(cls, parent, title: str, *, initial: str = "", ok_text: str = "Save") -> str:
        host = parent.window() if isinstance(parent, QWidget) else parent
        dlg = cls(title, initial=initial, ok_text=ok_text, parent=host)
        dlg.edit.setFocus()
        name = dlg.edit.text().strip() if dlg.exec() == QDialog.Accepted else ""
        dlg.deleteLater()
        return name


class _ConfirmDialog(QDialog):
    """Тёмное окно подтверждения опасных действий (удаление плейлиста)."""

    def __init__(self, title: str, message: str, *, ok_text: str = "Delete", parent=None):
        super().__init__(parent)
        self.setObjectName("AudioDarkDialog")
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModal)
        self.setFixedWidth(316)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        head = QLabel(title, self)
        head.setObjectName("AudioDialogTitle")
        lay.addWidget(head)

        body = QLabel(message, self)
        body.setObjectName("AudioDialogBody")
        body.setTextFormat(Qt.PlainText)
        body.setWordWrap(True)
        lay.addWidget(body)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        cancel = QPushButton("Cancel", self)
        cancel.setFocusPolicy(Qt.NoFocus)
        cancel.clicked.connect(self.reject)
        ok = QPushButton(ok_text, self)
        ok.setProperty("role", "danger")
        ok.setAutoDefault(False)
        cancel.setDefault(True)
        ok.clicked.connect(self.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        lay.addLayout(row)

    @classmethod
    def ask(cls, parent, title: str, message: str, *, ok_text: str = "Delete") -> bool:
        host = parent.window() if isinstance(parent, QWidget) else parent
        dlg = cls(title, message, ok_text=ok_text, parent=host)
        accepted = dlg.exec() == QDialog.Accepted
        dlg.deleteLater()
        return accepted


class _PlaylistCardDelegate(QStyledItemDelegate):
    """Карточка плейлиста: обложка/коллаж 2×2, название, счётчик треков и кнопки при наведении."""

    ROW_HEIGHT = CARD_ROW_HEIGHT

    def __init__(
        self,
        view: QListWidget,
        *,
        cover_provider: Callable[[str | None, list[str]], list[QPixmap]],
        parent=None,
    ):
        super().__init__(parent or view)
        self._view = view
        self._cover_provider = cover_provider
        self._hovered_row = -1
        self._hovered_action = ""  # "" | "play" | "more"
        self._drop_row = -1
        self._active_thumbs: tuple[str, list[QPixmap]] | None = None
        self._phase = 0
        self._playing = False
        self._animated_row = -1
        self._pulse = QTimer(self, interval=80)
        self._pulse.timeout.connect(self._advance_bars)
        self._accent = QColor(theme.ACCENT)
        self._accent_hi = QColor(theme.ACCENT_HI)

    def set_accent(self, accent: QColor, accent_hi: QColor) -> None:
        acc = QColor(accent) if accent.isValid() else QColor(theme.ACCENT)
        acc_hi = QColor(accent_hi) if accent_hi.isValid() else QColor(theme.ACCENT_HI)
        if acc != self._accent or acc_hi != self._accent_hi:
            self._accent = acc
            self._accent_hi = acc_hi
            vp = self._view.viewport()
            if vp is not None:
                vp.update()

    def invalidate_thumbs(self):
        self._active_thumbs = None

    def set_playing(self, playing: bool):
        self._playing = playing
        if not playing:
            self._pulse.stop()
        self._view.viewport().update()

    def _advance_bars(self):
        index = self._view.model().index(self._animated_row, 0)
        rect = self._view.visualRect(index)
        vp = self._view.viewport()
        if (
            not vp.isVisible()
            or not rect.intersects(vp.rect())
            or not index.data(ROLE_CARD_ACTIVE)
            or self._hovered_row == self._animated_row
        ):
            self._pulse.stop()
            return
        self._phase = (self._phase + 1) % 40
        vp.update(self.action_rects(rect)[0])

    def set_hover(self, row: int, action: str = ""):
        if row == self._hovered_row and action == self._hovered_action:
            return
        old = self._hovered_row
        self._hovered_row = row
        self._hovered_action = action if row >= 0 else ""
        vp = self._view.viewport()
        for r in {old, row}:
            if 0 <= r < self._view.count():
                vp.update(self._view.visualRect(self._view.model().index(r, 0)))

    def set_drop_row(self, row: int):
        if row == self._drop_row:
            return
        old = self._drop_row
        self._drop_row = row
        vp = self._view.viewport()
        for r in {old, row}:
            if 0 <= r < self._view.count():
                vp.update(self._view.visualRect(self._view.model().index(r, 0)))

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(0, self.ROW_HEIGHT)

    def _scrollbar_visible(self) -> bool:
        return visible_scrollbar(self._view)

    @staticmethod
    def action_rects(item_rect: QRect, *, scrollbar_visible: bool = False) -> tuple[QRect, QRect]:
        right_pad = -4 if scrollbar_visible else 0
        box = item_rect.adjusted(2, 2, right_pad, -2)
        cy = box.top() + (box.height() - 24) // 2
        more_rect = QRect(box.right() - 28, cy, 24, 24)
        ty = box.top() + (box.height() - CARD_THUMB_PX) // 2
        play_rect = QRect(box.left() + 8, ty, CARD_THUMB_PX, CARD_THUMB_PX)
        return play_rect, more_rect

    @staticmethod
    def _fonts(base: QFont) -> tuple[QFont, QFont]:
        fam = theme.UI_FAMILY or base.family()
        f_title = QFont(fam)
        f_title.setPointSizeF(9.5)
        f_title.setWeight(theme.SEMIBOLD)
        f_title.setHintingPreference(QFont.PreferNoHinting)

        f_sub = QFont(fam)
        f_sub.setPointSizeF(8.25)
        f_sub.setWeight(QFont.Normal)
        f_sub.setHintingPreference(QFont.PreferNoHinting)
        return f_title, f_sub

    def _draw_cover(
        self,
        painter: QPainter,
        rect: QRect,
        thumbs: list[QPixmap],
        is_active: bool,
        show_play: bool,
        favorite: bool,
    ):
        rf = QRectF(rect)
        clip = QPainterPath()
        clip.addRoundedRect(rf, 7.0, 7.0)
        painter.save()
        painter.setClipPath(clip)
        if favorite:
            gradient = QLinearGradient(rf.topLeft(), rf.bottomRight())
            gradient.setColorAt(0, QColor("#ff6686"))
            gradient.setColorAt(1, QColor("#821941"))
            painter.fillRect(rf, gradient)
            if not (is_active or show_play):
                draw_heart(painter, rf.center(), 23, True, white=True)
        elif len(thumbs) >= 4:
            hw = rect.width() // 2
            hh = rect.height() // 2
            quads = (
                QRect(rect.left(), rect.top(), hw, hh),
                QRect(rect.left() + hw, rect.top(), rect.width() - hw, hh),
                QRect(rect.left(), rect.top() + hh, hw, rect.height() - hh),
                QRect(rect.left() + hw, rect.top() + hh, rect.width() - hw, rect.height() - hh),
            )
            for qrect, pm in zip(quads, thumbs[:4]):
                painter.drawPixmap(qrect, pm)
        elif thumbs:
            painter.drawPixmap(rect, thumbs[0])
        else:
            painter.fillRect(rf, QColor(255, 255, 255, 16))
            if not (show_play or is_active):
                painter.setFont(QFont(theme.UI_FAMILY, 13))
                painter.setPen(alpha_color(theme.TERTIARY, 195))
                painter.drawText(rect, Qt.AlignCenter, "\u266b")

        if show_play or is_active:
            hot = show_play and self._hovered_action == "play"
            painter.fillRect(rf, QColor(0, 0, 0, 164 if hot else 125))
            painter.translate(rf.center())
            painter.setPen(Qt.NoPen)
            if show_play:
                painter.setBrush(QColor("#ffffff"))
                tri = QPainterPath()
                tri.moveTo(-5, -8)
                tri.lineTo(8, 0)
                tri.lineTo(-5, 8)
                tri.closeSubpath()
                painter.drawPath(tri)
            else:
                painter.setBrush(self._accent_hi)
                for i, x in enumerate((-9, -4, 1, 6)):
                    height = (
                        12 + 6 * math.sin(math.pi * self._phase * (i + 2) / 20 + i)
                        if self._playing
                        else (8, 15, 11, 6)[i]
                    )
                    painter.drawRoundedRect(QRectF(x, 9 - height, 3, height), 1.5, 1.5)
        painter.restore()

        border = QColor(self._accent) if is_active else QColor(255, 255, 255, 24)
        painter.setPen(border)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rf.adjusted(0.5, 0.5, -0.5, -0.5), 7.0, 7.0)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        row = index.row()
        is_active = bool(index.data(ROLE_CARD_ACTIVE))
        is_hover = row == self._hovered_row
        is_drop = row == self._drop_row

        sb_vis = self._scrollbar_visible()
        box = option.rect.adjusted(2, 2, -4 if sb_vis else 0, -2)
        thumb_rect, more_rect = self.action_rects(option.rect, scrollbar_visible=sb_vis)
        right_edge = (more_rect.left() - 6) if is_hover else (box.right() - 10)
        text_x = thumb_rect.right() + 10
        text_w = max(right_edge - text_x, 0)

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        if is_drop:
            painter.setPen(QPen(QColor(self._accent_hi), 1.5))
            painter.setBrush(alpha_color(self._accent, 64))
            painter.drawRoundedRect(QRectF(box).adjusted(0.5, 0.5, -0.5, -0.5), 8.0, 8.0)
        elif is_active:
            painter.setPen(alpha_color(self._accent, 125))
            painter.setBrush(alpha_color(self._accent, 48))
            painter.drawRoundedRect(QRectF(box).adjusted(0.5, 0.5, -0.5, -0.5), 8.0, 8.0)
        elif is_hover:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 18))
            painter.drawRoundedRect(QRectF(box), 8.0, 8.0)

        # На каждом кадре эквалайзера используем уже собранный коллаж.
        pid = index.data(ROLE_PLAYLIST_ID)
        if pid == FAVORITES_ID:
            thumbs = []
        elif is_active and self._active_thumbs and self._active_thumbs[0] == pid:
            thumbs = self._active_thumbs[1]
        else:
            thumbs = self._cover_provider(index.data(ROLE_CARD_COVER), index.data(ROLE_CARD_TRACKS) or [])
            if is_active:
                self._active_thumbs = (pid, thumbs)

        title = str(index.data(ROLE_CARD_TITLE) or "")
        count = int(index.data(ROLE_CARD_COUNT) or 0)
        sub = "Empty playlist" if count == 0 else ("1 track" if count == 1 else f"{count} tracks")
        show_play = is_hover and count > 0
        self._draw_cover(painter, thumb_rect, thumbs, is_active, show_play, pid == FAVORITES_ID)
        if is_active and self._playing and not show_play:
            self._animated_row = row
            if not self._pulse.isActive():
                self._pulse.start()

        f_title, f_sub = self._fonts(option.font)
        title_col = QColor("#ffffff") if is_active else QColor(theme.TEXT)
        sub_col = self._accent_hi.lighter(145) if is_active else QColor(theme.SECONDARY)

        painter.setFont(f_title)
        painter.setPen(title_col)
        elided_title = QFontMetricsF(f_title).elidedText(title, Qt.ElideRight, text_w)
        painter.drawText(QRect(text_x, box.top() + 12, text_w, 19), Qt.AlignLeft | Qt.AlignVCenter, elided_title)

        painter.setFont(f_sub)
        painter.setPen(sub_col)
        elided_sub = QFontMetricsF(f_sub).elidedText(sub, Qt.ElideRight, text_w)
        painter.drawText(QRect(text_x, box.top() + 33, text_w, 16), Qt.AlignLeft | Qt.AlignVCenter, elided_sub)

        if is_hover:
            m_hot = self._hovered_action == "more"
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(255, 255, 255, 34 if m_hot else 18))
            painter.drawRoundedRect(QRectF(more_rect), 6.0, 6.0)
            painter.setBrush(QColor("#ffffff" if m_hot else theme.SECONDARY))
            mcx, mcy = more_rect.center().x() + 0.5, more_rect.center().y() + 0.5
            for dx in (-4.0, 0.0, 4.0):
                painter.drawEllipse(QRectF(mcx + dx - 1.2, mcy - 1.2, 2.4, 2.4))

        painter.restore()


class _PlaylistOverviewList(QListWidget):
    """Список карточек плейлистов: клик открывает, hover-кнопки Play/More и Drop файлов."""

    open_requested = Signal(str)
    play_requested = Signal(str)
    action_menu_requested = Signal(str, QPoint)
    files_dropped = Signal(str, list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._press_info = None
        self.setFrameShape(QFrame.NoFrame)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setUniformItemSizes(True)
        self.setAcceptDrops(True)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        sb = QueueScrollBar(self)
        sb.setSingleStep(24)
        self.setVerticalScrollBar(sb)

    def _hit_action(self, pos: QPoint) -> tuple[int, str, QRect]:
        idx = self.indexAt(pos)
        if not idx.isValid():
            return -1, "", QRect()
        row = idx.row()
        vr = self.visualRect(idx)
        play_rect, more_rect = _PlaylistCardDelegate.action_rects(
            vr,
            scrollbar_visible=visible_scrollbar(self),
        )
        count = int(idx.data(ROLE_CARD_COUNT) or 0)
        if count > 0 and play_rect.contains(pos):
            return row, "play", play_rect
        if more_rect.contains(pos):
            return row, "more", more_rect
        return row, "", QRect()

    def _update_hover(self, pos: QPoint):
        dlg = self.itemDelegate()
        if isinstance(dlg, _PlaylistCardDelegate):
            row, action, _ = self._hit_action(pos)
            dlg.set_hover(row, action)

    def leaveEvent(self, e):
        dlg = self.itemDelegate()
        if isinstance(dlg, _PlaylistCardDelegate):
            dlg.set_hover(-1, "")
        super().leaveEvent(e)

    def mouseMoveEvent(self, e: QMouseEvent):
        win_drag = getattr(self, "_win_drag_pos", None)
        if win_drag is not None and (e.buttons() & Qt.LeftButton):
            if (e.position().toPoint() - win_drag).manhattanLength() >= QApplication.startDragDistance():
                from ..titlebar import start_system_drag

                self._win_drag_pos = None
                win = self.window()
                if win is not None and not win.isFullScreen():
                    start_system_drag(win)
                e.accept()
                return
        self._update_hover(e.position().toPoint())
        super().mouseMoveEvent(e)

    def mousePressEvent(self, e: QMouseEvent):
        self._win_drag_pos = None
        if e.button() == Qt.LeftButton:
            pos = e.position().toPoint()
            row, action, _ = self._hit_action(pos)
            if row >= 0:
                item = self.item(row)
                self._press_info = (pos, item.data(ROLE_PLAYLIST_ID), action)
                e.accept()
                return
            if e.modifiers() == Qt.NoModifier:
                self._press_info = None
                self._win_drag_pos = pos
                e.accept()
                return
        self._press_info = None
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e: QMouseEvent):
        self._win_drag_pos = None
        if e.button() == Qt.LeftButton and self._press_info is not None:
            press_pos, pid, press_action = self._press_info
            self._press_info = None
            pos = e.position().toPoint()
            if (pos - press_pos).manhattanLength() < QApplication.startDragDistance():
                row, cur_action, rect = self._hit_action(pos)
                item = self.item(row) if row >= 0 else None
                if item is not None and item.data(ROLE_PLAYLIST_ID) == pid:
                    if press_action == "play" and cur_action == "play":
                        self.play_requested.emit(pid)
                    elif press_action == "more" and cur_action == "more":
                        gpos = self.viewport().mapToGlobal(rect.bottomLeft())
                        self.action_menu_requested.emit(pid, gpos)
                    elif press_action == "":
                        self.open_requested.emit(pid)
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def contextMenuEvent(self, e):
        item = self.itemAt(e.pos())
        if item is None:
            return
        pid = item.data(ROLE_PLAYLIST_ID)
        if pid:
            e.accept()
            self.action_menu_requested.emit(pid, e.globalPos())

    @staticmethod
    def _has_external_urls(mime) -> bool:
        return mime.hasUrls() and any(u.isLocalFile() and bool(u.toLocalFile()) for u in mime.urls())

    def dragEnterEvent(self, e):
        if e.source() is None and self._has_external_urls(e.mimeData()):
            e.acceptProposedAction()
            return
        e.ignore()

    def dragMoveEvent(self, e):
        if e.source() is None and self._has_external_urls(e.mimeData()):
            idx = self.indexAt(e.position().toPoint())
            dlg = self.itemDelegate()
            if isinstance(dlg, _PlaylistCardDelegate):
                dlg.set_drop_row(idx.row() if idx.isValid() else -1)
            e.acceptProposedAction()
            return
        e.ignore()

    def dragLeaveEvent(self, e):
        dlg = self.itemDelegate()
        if isinstance(dlg, _PlaylistCardDelegate):
            dlg.set_drop_row(-1)
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        dlg = self.itemDelegate()
        if isinstance(dlg, _PlaylistCardDelegate):
            dlg.set_drop_row(-1)
        if e.source() is not None or not self._has_external_urls(e.mimeData()):
            e.ignore()
            return
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile() and u.toLocalFile()]
        if not paths:
            e.ignore()
            return
        idx = self.indexAt(e.position().toPoint())
        pid = idx.data(ROLE_PLAYLIST_ID) if idx.isValid() else ""
        self.files_dropped.emit(str(pid or ""), paths)
        e.acceptProposedAction()


class _TrackList(TrackListBase):
    """Список треков плейлиста: запуск, избранное, InternalMove и внешний Drop."""

    reordered = Signal()
    drag_finished = Signal()
    track_menu_requested = Signal(QPoint, str)
    files_dropped = Signal(list, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._drop_active = False
        self.empty_favorites = False
        self.dragging_tracks = False

        self.setFrameShape(QFrame.NoFrame)
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setUniformItemSizes(True)
        self.setTextElideMode(Qt.ElideNone)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setDropIndicatorShown(True)
        sb = QueueScrollBar(self)
        sb.setSingleStep(24)
        self.setVerticalScrollBar(sb)

    def _update_hover(self, pos: QPoint):
        delegate = self.itemDelegate()
        if isinstance(delegate, MarqueeItemDelegate):
            delegate.set_hovered_row(self.indexAt(pos).row())

    def leaveEvent(self, e):
        dlg = self.itemDelegate()
        if isinstance(dlg, MarqueeItemDelegate):
            dlg.set_hovered_row(-1)
        super().leaveEvent(e)

    def mousePressEvent(self, e: QMouseEvent):
        # ПКМ не меняет группу до выбора действия в меню.
        if e.button() == Qt.RightButton:
            e.accept()
            return
        super().mousePressEvent(e)

    def startDrag(self, supported_actions):
        self.dragging_tracks = True
        try:
            super().startDrag(supported_actions)
        finally:
            self.dragging_tracks = False
            self.drag_finished.emit()

    def mouseMoveEvent(self, e: QMouseEvent):
        pos = e.position().toPoint()
        self._update_hover(pos)
        super().mouseMoveEvent(e)

    def contextMenuEvent(self, e):
        item = self.itemAt(e.pos())
        if item is None:
            return
        e.accept()
        self.track_menu_requested.emit(e.globalPos(), str(item.data(ROLE_PATH)))

    @staticmethod
    def _has_external_urls(mime) -> bool:
        return mime.hasUrls() and any(u.isLocalFile() and bool(u.toLocalFile()) for u in mime.urls())

    def dragEnterEvent(self, e):
        if e.source() is self and self.dragEnabled():
            super().dragEnterEvent(e)
            return
        if e.source() is None and self._has_external_urls(e.mimeData()):
            self._drop_active = True
            self.viewport().update()
            e.acceptProposedAction()
            return
        e.ignore()

    def dragMoveEvent(self, e):
        if e.source() is self and self.dragEnabled():
            super().dragMoveEvent(e)
            return
        if e.source() is None and self._has_external_urls(e.mimeData()):
            e.acceptProposedAction()
            return
        e.ignore()

    def dragLeaveEvent(self, e):
        self._drop_active = False
        self.viewport().update()
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        if e.source() is None and self._has_external_urls(e.mimeData()):
            self._drop_active = False
            self.viewport().update()
            paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile() and u.toLocalFile()]
            if not paths:
                e.ignore()
                return
            pos = e.position().toPoint()
            idx = self.indexAt(pos)
            insert_at = idx.row() if idx.isValid() else self.count()
            if idx.isValid():
                vr = self.visualRect(idx)
                if pos.y() > vr.center().y():
                    insert_at += 1
            self.files_dropped.emit(paths, insert_at)
            e.acceptProposedAction()
            return
        if e.source() is not self or not self.dragEnabled():
            e.ignore()
            return
        sb = self.verticalScrollBar()
        old_scroll = sb.value()
        super().dropEvent(e)
        sb.setValue(old_scroll)
        if e.isAccepted():
            self.reordered.emit()

    def set_accent(self, accent: QColor, accent_hi: QColor) -> None:
        self._accent = QColor(accent) if accent.isValid() else QColor(theme.ACCENT)
        self._accent_hi = QColor(accent_hi) if accent_hi.isValid() else QColor(theme.ACCENT_HI)
        if self._drop_active:
            self.viewport().update()

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.empty_favorites and not self.count():
            p = QPainter(self.viewport())
            p.setRenderHint(QPainter.Antialiasing)
            area = self.viewport().rect().adjusted(12, 0, -12, 0)
            center = QRectF(area).center()
            center.setY(max(18.0, area.height() * 0.30))
            draw_heart(p, center, 26, True)
            p.setPen(QColor(theme.SECONDARY))
            area.setTop(round(center.y()) + 24)
            p.drawText(
                area,
                Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                "Click a track cover in the queue or drop files here to add favorites.",
            )
            p.end()
        if self._drop_active:
            acc = getattr(self, "_accent", QColor(theme.ACCENT))
            acc_hi = getattr(self, "_accent_hi", QColor(theme.ACCENT_HI))
            p = QPainter(self.viewport())
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(acc_hi), 1.6))
            p.setBrush(alpha_color(acc, 22))
            p.drawRoundedRect(QRectF(self.viewport().rect()).adjusted(2, 2, -2, -2), 8.0, 8.0)
            p.end()
