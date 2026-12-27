"""Встроенная правая выдвижная панель очереди: миниатюрные обложки, бегущая строка, поиск и сортировка."""
from __future__ import annotations

import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QIcon,
    QImage,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from .favorites import Favorites, _norm_key
from ..audiotags import AudioTags, find_folder_cover, read_audio_tags
from ..marquee import measure_text_width
from .common import (
    MARQUEE_CUR_PAUSE_S,
    MARQUEE_GAP,
    MARQUEE_HOVER_PAUSE_S,
    ROLE_ARTIST,
    ROLE_CURRENT,
    ROLE_DURATION,
    ROLE_INDEX,
    ROLE_MISSING,
    ROLE_NUM,
    ROLE_PATH,
    ROLE_TITLE,
    TRANSLUCENT,
    AudioVectorButton,
    alpha_color,
    decode_square_thumb,
    draw_heart,
    heart_animation,
    MarqueeTickHandle,
    draw_marquee_text,
    fmt_short_duration,
    format_track_entry,
    load_cached_thumb,
    save_cached_thumb,
    square_thumb_image,
    thumb_cache_key,
)

THUMB_DISPLAY_PX = 32
THUMB_DECODE_PX = 64
MAX_CACHED_THUMBS = 200
MAX_CACHED_FOLDER_THUMBS = 24


class MarqueeItemDelegate(QStyledItemDelegate):
    """Карточка трека с миниатюрой обложки и бегущей строкой на текущем/наведённом треке."""

    CUR_PAUSE_S = MARQUEE_CUR_PAUSE_S
    HOVER_PAUSE_S = MARQUEE_HOVER_PAUSE_S
    GAP = MARQUEE_GAP
    ROW_HEIGHT = 46

    def __init__(
        self,
        view: QListWidget,
        *,
        thumb_provider: Callable[[Path], QPixmap | None] | None = None,
        parent=None,
    ):
        super().__init__(parent or view)
        self._view = view
        self._thumb_provider = thumb_provider
        self.favorites: Favorites | None = None
        self._beat = heart_animation(view.viewport())
        self._beat_key = ""
        self.animations = True
        self._cur_t0 = time.monotonic()
        self._hover_t0 = time.monotonic()
        self._hovered_row = -1
        self._current_row = -1
        self._marquee_enabled = True
        self._accent = QColor(theme.ACCENT)
        self._accent_hi = QColor(theme.ACCENT_HI)
        self._fonts_cache: tuple[str, QFont, QFont, QFont] | None = None
        self._timer = MarqueeTickHandle(self, self._on_tick)

    def set_accent(self, accent: QColor, accent_hi: QColor) -> None:
        acc = QColor(accent) if accent.isValid() else QColor(theme.ACCENT)
        acc_hi = QColor(accent_hi) if accent_hi.isValid() else QColor(theme.ACCENT_HI)
        if acc != self._accent or acc_hi != self._accent_hi:
            self._accent = acc
            self._accent_hi = acc_hi
            vp = self._view.viewport()
            if vp is not None:
                vp.update()

    def bind_favorites(self, favorites: Favorites):
        self.favorites = favorites
        favorites.changed.connect(self._favorites_changed)

    def _favorites_changed(self, key: str):
        self._beat.stop()
        self._beat_key = key
        if key and self.animations and self._view.isVisible():
            self._beat.start()
        self._view.viewport().update()

    def set_marquee_enabled(self, enabled: bool) -> None:
        self._marquee_enabled = bool(enabled)
        self.sync()
        vp = self._view.viewport()
        if vp is not None:
            vp.update()

    def set_context(self, *, total_count: int, current_row: int):
        if current_row != self._current_row:
            self._current_row = current_row
            self._cur_t0 = time.monotonic()
        self.sync()

    def set_hovered_row(self, row: int):
        if row == self._hovered_row:
            return
        old = self._hovered_row
        self._hovered_row = row
        self._hover_t0 = time.monotonic()
        vp = self._view.viewport()
        for r in {old, row}:
            if 0 <= r < self._view.count():
                vp.update(self._view.visualRect(self._view.model().index(r, 0)))
        self.sync()

    def _scrollbar_visible(self) -> bool:
        return visible_scrollbar(self._view)

    def _box_rect(self, item_rect: QRect) -> QRect:
        right_pad = -4 if self._scrollbar_visible() else 0
        return item_rect.adjusted(2, 1, right_pad, -1)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        # Нулевая ширина запрещает QListWidget расширять viewport и включать горизонтальный скролл
        return QSize(0, self.ROW_HEIGHT)

    def _fonts(self, base: QFont) -> tuple[QFont, QFont, QFont]:
        fam = theme.UI_FAMILY or base.family()
        if self._fonts_cache is not None and self._fonts_cache[0] == fam:
            return self._fonts_cache[1], self._fonts_cache[2], self._fonts_cache[3]
        f_title = QFont(fam)
        f_title.setPointSizeF(9.5)
        # Используем встроенный Inter SemiBold, чтобы FreeType не перебирал шрифты Windows
        f_title.setWeight(theme.SEMIBOLD)
        f_title.setHintingPreference(QFont.PreferNoHinting)

        f_artist = QFont(fam)
        f_artist.setPointSizeF(8.25)
        f_artist.setWeight(QFont.Normal)
        f_artist.setHintingPreference(QFont.PreferNoHinting)

        f_dur = QFont(fam)
        f_dur.setPointSizeF(8.0)
        f_dur.setWeight(QFont.Normal)
        f_dur.setHintingPreference(QFont.PreferNoHinting)
        if hasattr(QFont, "Tag"):
            f_dur.setFeature(QFont.Tag("tnum"), 1)
        self._fonts_cache = (fam, f_title, f_artist, f_dur)
        return f_title, f_artist, f_dur

    def _duration_width(self, dur_text: str, f_dur: QFont) -> int:
        if not dur_text:
            return 0
        return int(measure_text_width(dur_text, f_dur) + 1.5)

    def _columns(
        self,
        item_rect: QRect,
        *,
        dur_w: int = 0,
    ) -> tuple[QRect, QRect, int, int]:
        box = self._box_rect(item_rect)
        ty = box.top() + max((box.height() - THUMB_DISPLAY_PX) // 2, 0)
        thumb_rect = QRect(box.left() + 7, ty, THUMB_DISPLAY_PX, THUMB_DISPLAY_PX)
        text_x = thumb_rect.right() + 10
        artist_right_pad = dur_w + 15 if dur_w > 0 else 10
        title_w = max(box.right() - 10 - text_x, 0)
        artist_w = max(box.right() - artist_right_pad - text_x, 0)
        return box, thumb_rect, title_w, artist_w

    def _row_has_overflow(self, row: int) -> bool:
        if not (0 <= row < self._view.count()) or not self._view.isVisible():
            return False
        vp = self._view.viewport()
        vr = self._view.visualRect(self._view.model().index(row, 0))
        if not vr.isValid() or vr.bottom() < 0 or vr.top() > vp.height():
            return False
        f_title, f_artist, f_dur = self._fonts(self._view.font())
        idx = self._view.model().index(row, 0)
        is_missing = bool(idx.data(ROLE_MISSING))
        dur_text = "" if is_missing else str(idx.data(ROLE_DURATION) or "")
        dur_w = self._duration_width(dur_text, f_dur)
        _, _, title_w, artist_w = self._columns(QRect(0, 0, vp.width(), self.ROW_HEIGHT), dur_w=dur_w)
        if title_w <= 8:
            return False
        title = str(idx.data(ROLE_TITLE) or idx.data(Qt.DisplayRole) or "")
        artist = str(idx.data(ROLE_ARTIST) or "")
        if is_missing and not artist:
            artist = "Missing file"
        return bool(
            (title and measure_text_width(title, f_title) > title_w)
            or (artist and artist_w > 8 and measure_text_width(artist, f_artist) > artist_w)
        )

    def _needs_animation(self) -> bool:
        if not self._marquee_enabled or not self._view.isVisible() or self._view.window().isMinimized():
            return False
        if self._row_has_overflow(self._current_row):
            return True
        if self._hovered_row >= 0 and self._hovered_row != self._current_row:
            return self._row_has_overflow(self._hovered_row)
        return False

    def sync(self):
        if self._needs_animation():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def _on_tick(self):
        if not self._view.isVisible() or self._view.window().isMinimized():
            self._timer.stop()
            return
        vp = self._view.viewport()
        now = time.monotonic()
        active = False
        for row in {self._current_row, self._hovered_row}:
            if not self._row_has_overflow(row):
                continue
            active = True
            start, pause = ((self._cur_t0, self.CUR_PAUSE_S) if row == self._current_row
                            else (self._hover_t0, self.HOVER_PAUSE_S))
            if now - start >= pause:
                vr = self._view.visualRect(self._view.model().index(row, 0))
                if vr.isValid() and vp.rect().intersects(vr):
                    # Обновляем только область текста, не перерисовывая обложку, рамку и силуэт.
                    _, thumb_rect, title_w, _ = self._columns(vr)
                    if title_w > 0:
                        text_rect = QRect(thumb_rect.right() + 10, vr.top() + 1, title_w, max(1, vr.height() - 2))
                        vp.update(text_rect)
                    else:
                        vp.update(vr)
        if not active:
            self._timer.stop()

    def _draw_thumb(
        self,
        painter: QPainter,
        thumb_rect: QRect,
        path: Path | None,
        is_current: bool,
        is_sel: bool,
        *,
        is_missing: bool = False,
        hover: bool = False,
    ):
        pm = None if is_missing else (
            self._thumb_provider(path) if (path is not None and self._thumb_provider is not None) else None
        )
        rf = QRectF(thumb_rect)
        clip = QPainterPath()
        clip.addRoundedRect(rf, 6.0, 6.0)
        painter.save()
        painter.setClipPath(clip)
        if pm is not None and not pm.isNull():
            painter.drawPixmap(thumb_rect, pm)
        else:
            painter.fillRect(rf, QColor(255, 69, 58, 28) if is_missing else QColor(255, 255, 255, 16))
            painter.setFont(QFont(theme.UI_FAMILY, 11, theme.SEMIBOLD if is_missing else QFont.Normal))
            painter.setPen(alpha_color(theme.DANGER, 195) if is_missing else alpha_color(theme.TERTIARY, 185))
            painter.drawText(thumb_rect, Qt.AlignCenter, "!" if is_missing else "\u266b")

        liked = self.favorites is not None and self.favorites.contains(path)
        show_heart_hover = bool(hover and is_current and not is_missing and self.favorites is not None and path)
        if show_heart_hover:
            painter.fillRect(rf, QColor(0, 0, 0, 140))
            pulse = liked and self._beat.state() == QAbstractAnimation.Running and self._beat_key == _norm_key(path)
            draw_heart(painter, rf.center(), 17 * (self._beat.currentValue() if pulse else 1), liked)
        painter.restore()

        if is_current and not is_missing:
            border = QColor(self._accent)
        elif is_missing:
            border = alpha_color(theme.DANGER, 80)
        else:
            border = QColor(255, 255, 255, 22)
        painter.setPen(border)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rf.adjusted(0.5, 0.5, -0.5, -0.5), 6.0, 6.0)
        if liked and not show_heart_hover:
            center = rf.bottomRight() - QPointF(5, 5)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#18131c"))
            painter.drawEllipse(center, 7.0, 7.0)
            draw_heart(painter, center, 9.0, True)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex):
        row = index.row()
        is_sel = bool(option.state & QStyle.State_Selected)
        is_current = bool(index.data(ROLE_CURRENT))
        is_missing = bool(index.data(ROLE_MISSING))
        is_hover = row == self._hovered_row or bool(option.state & QStyle.State_MouseOver)

        f_title, f_artist, f_dur = self._fonts(option.font)
        dur_text = "" if is_missing else str(index.data(ROLE_DURATION) or "")
        dur_w = self._duration_width(dur_text, f_dur)
        box, thumb_rect, title_w, artist_w = self._columns(option.rect, dur_w=dur_w)
        text_x = thumb_rect.right() + 10

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        if is_current:
            painter.setPen(QColor(self._accent) if is_sel else alpha_color(self._accent, 110))
            painter.setBrush(alpha_color(self._accent, 76 if is_sel else 52))
            painter.drawRoundedRect(QRectF(box).adjusted(0.5, 0.5, -0.5, -0.5), 7.0, 7.0)
        elif is_sel or is_hover:
            painter.setPen(Qt.NoPen)
            painter.setBrush(alpha_color(self._accent, 130) if is_sel else QColor(255, 255, 255, 18))
            painter.drawRoundedRect(QRectF(box), 7.0, 7.0)

        raw_path = index.data(ROLE_PATH)
        track_path = raw_path if isinstance(raw_path, Path) else (Path(raw_path) if raw_path else None)
        self._draw_thumb(painter, thumb_rect, track_path, is_current, is_sel, is_missing=is_missing, hover=is_hover)

        title = str(index.data(ROLE_TITLE) or index.data(Qt.DisplayRole) or "")
        artist = str(index.data(ROLE_ARTIST) or "")
        if is_missing:
            artist = f"{artist} · Missing" if artist else "Missing file · Click to locate"
        animate = self._marquee_enabled and (is_current or (row == self._hovered_row))
        t0 = self._cur_t0 if is_current else self._hover_t0
        pause_s = self.CUR_PAUSE_S if is_current else self.HOVER_PAUSE_S

        if is_missing:
            title_col = alpha_color(theme.TEXT, 145)
            artist_col = alpha_color(theme.DANGER, 195)
        else:
            title_col = QColor("#ffffff") if (is_sel or is_current) else QColor(theme.TEXT)
            artist_col = QColor(255, 255, 255, 200) if is_sel else QColor(theme.SECONDARY)

        if artist or (dur_text and dur_w > 0):
            draw_marquee_text(
                painter, QRect(text_x, box.top() + 5, title_w, 18), f_title, title_col, title,
                animate=animate, t0=t0, pause_s=pause_s,
            )
            if artist and artist_w > 0:
                draw_marquee_text(
                    painter, QRect(text_x, box.top() + 24, artist_w, 15), f_artist, artist_col, artist,
                    animate=animate, t0=t0, pause_s=pause_s,
                )
        else:
            draw_marquee_text(
                painter, QRect(text_x, box.top(), title_w, box.height()), f_title, title_col, title,
                animate=animate, t0=t0, pause_s=pause_s,
            )

        if dur_text and dur_w > 0:
            dur_col = (
                QColor(255, 255, 255, 195)
                if is_sel
                else (alpha_color(theme.TEXT, 165) if is_current else QColor(theme.TERTIARY))
            )
            painter.setFont(f_dur)
            painter.setPen(dur_col)
            dur_rect = QRect(box.right() - 8 - dur_w, box.top() + 24, dur_w, 15)
            painter.drawText(dur_rect, Qt.AlignRight | Qt.AlignVCenter, dur_text)
        painter.restore()


class TrackListBase(QListWidget):
    """Отличает клик по обложке от запуска трека, выделения и перетаскивания."""

    track_activated = Signal(object)
    _press_state: tuple[QPoint, str, bool] | None = None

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
        if e.button() == Qt.LeftButton and e.modifiers() == Qt.NoModifier:
            pos = e.position().toPoint()
            item = self.itemAt(pos)
            if item is not None:
                self._press_state = (pos, str(item.data(ROLE_PATH)), self._on_thumb(item, pos))
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._press_state is not None:
            if (e.position().toPoint() - self._press_state[0]).manhattanLength() >= QApplication.startDragDistance():
                self._press_state = None
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        press = self._press_state
        self._press_state = None
        super().mouseReleaseEvent(e)
        if not press or e.button() != Qt.LeftButton or e.modifiers() != Qt.NoModifier:
            return
        start, path, thumb = press
        pos = e.position().toPoint()
        item = self.itemAt(pos)
        if (item is None or str(item.data(ROLE_PATH)) != path or self._on_thumb(item, pos) != thumb
                or (pos - start).manhattanLength() >= QApplication.startDragDistance()):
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


def visible_scrollbar(view: QAbstractItemView | None) -> bool:
    """Показывать ли отступ под штатный скроллбар (в режиме автоскрытия карточки тянутся вправо)."""
    if view is None or view.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff:
        return False
    sb = view.verticalScrollBar()
    return sb is not None and sb.maximum() > sb.minimum()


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
        return (vr.right() - self.HOVER_EDGE_PX) <= hp.x() <= (self._host.width() - 1) and vr.top() <= hp.y() <= vr.bottom()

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
                gpos = e.globalPosition().toPoint() if hasattr(e, "globalPosition") else obj.mapToGlobal(e.position().toPoint())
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


class _SidebarTabs(QFrame):
    """Вкладки очереди и библиотеки с одинаковыми областями нажатия."""

    currentChanged = Signal(int)

    def __init__(self, labels: tuple[str, str], parent=None):
        super().__init__(parent)
        self.setObjectName("AudioSidebarTabs")
        self.setFixedHeight(32)
        self._accent = QColor(theme.ACCENT_HI)
        self._animations_enabled = True
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(200)
        self._slide.setEasingCurve(QEasingCurve.InOutQuad)
        self._slide.setStartValue(0.0)
        self._slide.setEndValue(1.0)
        self._slide.valueChanged.connect(lambda _: self.update())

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
        self._group.idToggled.connect(self._move_indicator)
        self._group.idClicked.connect(self.currentChanged.emit)

    def _move_indicator(self, index: int, checked: bool):
        if not checked:
            return
        if not self._animations_enabled or not self.isVisible():
            self._snap_indicator()
            return
        # При быстром обратном клике продолжаем с текущего кадра.
        self._slide.setDirection(QAbstractAnimation.Forward if index else QAbstractAnimation.Backward)
        if self._slide.state() != QAbstractAnimation.Running:
            self._slide.start()

    def _snap_indicator(self):
        self._slide.stop()
        self._slide.setCurrentTime(self._slide.duration() if self.currentIndex() == 1 else 0)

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
            + t * right.fontMetrics().horizontalAdvance(right.text()) + 6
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
        return self._group.checkedId()

    def setCurrentIndex(self, index: int) -> None:
        if not (0 <= index < len(self._buttons)):
            return
        if self._group.checkedId() == index:
            return
        self._buttons[index].setChecked(True)
        self.currentChanged.emit(index)

    def set_accent(self, accent: QColor) -> None:
        self._accent = QColor(accent)
        self.update()


class QueueSidebar(QFrame):
    """Встроенная правая панель очереди: выбор папки, мини-обложки, поиск, перемешивание."""

    track_picked = Signal(int)
    folder_requested = Signal()
    shuffle_toggled = Signal(bool)
    reordered = Signal(list)
    item_menu_requested = Signal(int, QPoint)
    thumb_updated = Signal(Path)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("AudioQueueSidebar")
        self.setMinimumWidth(225)
        self.setMaximumWidth(640)
        self._items: list[Path] = []
        self._current = -1
        self._tags: dict[Path, AudioTags] = {}
        self._allow_reorder = True
        self._tabs_enabled = False
        self._autohide_scrollbar = False
        self._animations_enabled = True
        self._marquee_enabled = True
        self._accent = QColor(theme.ACCENT)
        self._accent_hi = QColor(theme.ACCENT_HI)
        self._playlists_pane = None
        self._last_counts = (0, 0, False)

        # Ограниченный по памяти LRU-кэш миниатюр 64×64: даже 1000+ треков не раздувают ОЗУ
        self._thumbs: OrderedDict[Path, QPixmap] = OrderedDict()
        self._playlist_thumbs: OrderedDict[Path, QPixmap] = OrderedDict()
        self._thumb_sigs: dict[Path, tuple[int, int]] = {}
        self._folder_thumbs: OrderedDict[Path, QPixmap] = OrderedDict()
        self._no_cover: set[Path] = set()
        self._pending_thumbs: set[Path] = set()
        self._queued_thumb_reqs: list[Path] = []
        self._thumb_flush_scheduled = False
        self._thumb_gen = 0
        self._thumb_exec: ThreadPoolExecutor | None = None
        self._closing = False

        sidebar = QVBoxLayout(self)
        sidebar.setContentsMargins(0, 0, 0, 0)
        sidebar.setSpacing(0)
        self._tabs_wrap = QWidget(self)
        tabs_row = QVBoxLayout(self._tabs_wrap)
        tabs_row.setContentsMargins(8, 8, 10, 0)
        tabs_row.setSpacing(0)
        self._tabs_layout = tabs_row
        self._tabs = _SidebarTabs(("Queue", "Playlists"), self._tabs_wrap)
        tabs_row.addWidget(self._tabs)
        self._tabs_wrap.hide()
        self._sidebar_pages = QStackedWidget(self)
        self._tabs.currentChanged.connect(self._select_sidebar_page)
        sidebar.addWidget(self._tabs_wrap)
        sidebar.addWidget(self._sidebar_pages, 1)
        queue_page = QWidget()
        self._sidebar_pages.addWidget(queue_page)
        lay = QVBoxLayout(queue_page)
        lay.setContentsMargins(6, 12, 10, 2)
        lay.setSpacing(8)
        self._queue_layout = lay

        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 0, 0)
        hdr.setSpacing(6)
        self.header = QLabel("Queue  (0)")
        self.header.setObjectName("AudioQueueHeader")
        self.folder_btn = AudioVectorButton("folder", fixed=(26, 24), parent=self)
        self.folder_btn.setAccessibleName("Select Playlist Folder")
        self.folder_btn.clicked.connect(self.folder_requested)
        self.shuffle_btn = AudioVectorButton("shuffle", fixed=(26, 24), parent=self)
        self.shuffle_btn.setAccessibleName("Shuffle")
        self.shuffle_btn.setCheckable(True)
        self.shuffle_btn.toggled.connect(self.shuffle_toggled)
        hdr.addWidget(self.folder_btn)
        hdr.addWidget(self.header)
        hdr.addStretch(1)
        hdr.addWidget(self.shuffle_btn)
        lay.addLayout(hdr)

        search_row = QHBoxLayout()
        search_row.setContentsMargins(2, 0, 0, 0)
        search_row.setSpacing(0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search title or artist…")
        self.search.setClearButtonEnabled(True)
        self.search.setFocusPolicy(Qt.ClickFocus)
        self.search.textChanged.connect(lambda *_: self.refresh(preserve_scroll=False, ensure_visible=False))
        search_row.addWidget(self.search)
        lay.addLayout(search_row)

        self.missing_paths = set()
        self.list = QueueListWidget()
        self.list.setFont(QFont(theme.UI_FAMILY))
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.setContentsMargins(0, 0, 0, 0)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setMouseTracking(True)
        self.list.viewport().setMouseTracking(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        sb = QueueScrollBar(self.list)
        self.list.setVerticalScrollBar(sb)
        sb.setSingleStep(24)
        self.list.setTextElideMode(Qt.ElideNone)
        self.list.setUniformItemSizes(True)
        self._delegate = MarqueeItemDelegate(self.list, thumb_provider=self._provide_thumb)
        self.list.setItemDelegate(self._delegate)
        self.list.viewport().installEventFilter(self)
        self.list.verticalScrollBar().valueChanged.connect(lambda *_: self._on_scroll())
        self.list.track_activated.connect(self._on_click)
        self.list.reordered.connect(self.reordered)
        self.list.item_menu_requested.connect(self.item_menu_requested)
        lay.addWidget(self.list, 1)
        self._overlay_scroll = OverlayScrollBarController(self.list, host=queue_page)

    def _sync_margins(self):
        right = 12 if self._autohide_scrollbar else 10
        self._tabs_layout.setContentsMargins(8, 8, right, 0)
        self._queue_layout.setContentsMargins(6, 8 if self._tabs_enabled else 10, right, 2)

    def set_accent(self, accent: QColor, accent_hi: QColor) -> None:
        self._accent = QColor(accent) if accent.isValid() else QColor(theme.ACCENT)
        self._accent_hi = QColor(accent_hi) if accent_hi.isValid() else QColor(theme.ACCENT_HI)
        self._tabs.set_accent(self._accent_hi)
        self.shuffle_btn.set_accent(self._accent, self._accent_hi)
        self._delegate.set_accent(self._accent, self._accent_hi)
        if self._playlists_pane is not None and hasattr(self._playlists_pane, "set_accent"):
            self._playlists_pane.set_accent(self._accent, self._accent_hi)

    def set_autohide_scrollbar(self, enabled: bool, *, animations: bool | None = None):
        self._autohide_scrollbar = bool(enabled)
        if animations is not None:
            self._animations_enabled = bool(animations)
            self._delegate.animations = self._animations_enabled
            self._tabs.set_animations_enabled(self._animations_enabled)
        self._sync_margins()
        self._overlay_scroll.set_enabled(self._autohide_scrollbar, animations=self._animations_enabled)
        if self._playlists_pane is not None:
            self._playlists_pane.set_autohide_scrollbar(
                self._autohide_scrollbar, animations=self._animations_enabled,
            )
        self._delegate.sync()

    def set_marquee_enabled(self, enabled: bool) -> None:
        self._marquee_enabled = bool(enabled)
        self._delegate.set_marquee_enabled(self._marquee_enabled)
        if self._playlists_pane is not None:
            self._playlists_pane.set_marquee_enabled(self._marquee_enabled)

    def _update_header_text(self, shown: int, total: int, has_query: bool):
        self._last_counts = (shown, total, has_query)
        if self._tabs_enabled:
            if has_query:
                self.header.setText(f"{shown}/{total} tracks")
            else:
                self.header.setText("1 track" if total == 1 else f"{total} tracks")
        else:
            self.header.setText(f"Queue  ({shown}/{total})" if has_query else f"Queue  ({total})")

    def bind_favorites(self, favorites: Favorites):
        self._delegate.bind_favorites(favorites)

    def set_playlists_pane(self, pane, enabled: bool):
        self._tabs_enabled = bool(enabled)
        if pane is not None:
            self._tabs.set_favorites_only(pane.favorites_only)
            self._playlists_pane = pane
            pane.set_autohide_scrollbar(self._autohide_scrollbar, animations=self._animations_enabled)
            pane.set_marquee_enabled(self._marquee_enabled)
            if hasattr(pane, "set_accent"):
                pane.set_accent(self._accent, self._accent_hi)
        if enabled and pane is not None and self._sidebar_pages.indexOf(pane) < 0:
            self._sidebar_pages.addWidget(pane)
        self._tabs_wrap.setVisible(enabled)
        self._sync_margins()
        self._update_header_text(*self._last_counts)
        if not enabled:
            self.show_queue()
            if pane is not None and self._sidebar_pages.indexOf(pane) >= 0:
                self._sidebar_pages.removeWidget(pane)

    def show_queue(self):
        self._tabs.setCurrentIndex(0)

    def show_playlists(self):
        self._tabs.setCurrentIndex(1)

    def is_queue_tab(self) -> bool:
        return self._tabs.currentIndex() == 0

    def is_playlists_tab(self) -> bool:
        return self._tabs.currentIndex() == 1

    def visible_track_list(self) -> TrackListBase | None:
        if self.list.isVisible():
            return self.list
        if self._playlists_pane is not None:
            return self._playlists_pane.visible_track_list()
        return None

    def sync_delegate(self) -> None:
        self._delegate.sync()

    def _select_sidebar_page(self, index):
        self._sidebar_pages.setCurrentIndex(index)
        if index == 1 and self._sidebar_pages.count() > 1:
            self._sidebar_pages.currentWidget().refresh_overview()

    @staticmethod
    def _file_sig(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _evict_thumb_path(self, path: Path) -> None:
        self._thumbs.pop(path, None)
        self._playlist_thumbs.pop(path, None)
        self._thumb_sigs.pop(path, None)
        self._no_cover.discard(path)

    def playlist_preview_pixmap(self, path: Path, *, fetch: bool = True) -> QPixmap | None:
        sig = self._file_sig(path)
        if sig is None:
            self._evict_thumb_path(path)
            return None
        if path in self._thumbs or path in self._playlist_thumbs:
            if self._thumb_sigs.get(path) != sig:
                self._evict_thumb_path(path)
        pm = self._thumbs.get(path)
        if pm is not None:
            return pm
        pm = self._playlist_thumbs.get(path)
        if pm is not None:
            self._playlist_thumbs.move_to_end(path)
            return pm
        if fetch and path not in self._no_cover and path not in self._pending_thumbs:
            self._queue_thumb_request(path)
        return None

    def playlist_preview(self, path: Path) -> QIcon:
        image = self.playlist_preview_pixmap(path)
        return QIcon(image) if image is not None else QIcon()

    # --- кэш и ленивая загрузка мини-обложек --------------------------------
    def clear_thumbs(self):
        self._thumb_gen += 1
        self._thumbs.clear()
        self._playlist_thumbs.clear()
        self._thumb_sigs.clear()
        self._folder_thumbs.clear()
        self._no_cover.clear()
        self._pending_thumbs.clear()
        self._queued_thumb_reqs.clear()

    def shutdown_thumbs(self):
        self._closing = True
        self._thumb_gen += 1
        ex, self._thumb_exec = self._thumb_exec, None
        if ex is not None:
            ex.shutdown(wait=False, cancel_futures=True)

    def _put_thumb_pixmap(
        self,
        path: Path,
        pm: QPixmap,
        *,
        cache: OrderedDict[Path, QPixmap] | None = None,
        cap: int = MAX_CACHED_THUMBS,
        sig: tuple[int, int] | None = None,
    ):
        target = self._thumbs if cache is None else cache
        if path in target:
            target.move_to_end(path)
        target[path] = pm
        if target is not self._folder_thumbs and sig is not None:
            self._thumb_sigs[path] = sig
        while len(target) > cap:
            evicted, _ = target.popitem(last=False)
            if (
                target is not self._folder_thumbs
                and evicted not in self._thumbs
                and evicted not in self._playlist_thumbs
            ):
                self._thumb_sigs.pop(evicted, None)

    def cache_thumb_image(self, path: Path, img: QImage | None):
        """Сохранить миниатюру для трека из уже декодированного QImage."""
        if img is None or img.isNull():
            return
        sq = square_thumb_image(img, THUMB_DECODE_PX)
        if sq.isNull():
            return
        sig = self._file_sig(path)
        pm = QPixmap.fromImage(sq)
        self._no_cover.discard(path)
        self._put_thumb_pixmap(path, pm, sig=sig)
        self._put_thumb_pixmap(path, pm, cache=self._playlist_thumbs, sig=sig)
        self._repaint_path_row(path)
        self.thumb_updated.emit(path)

    def _provide_thumb(self, path: Path) -> QPixmap | None:
        pm = self._thumbs.get(path)
        if pm is not None:
            self._thumbs.move_to_end(path)
            return pm
        if path not in self._no_cover and path not in self._pending_thumbs:
            self._queue_thumb_request(path)
        return None

    def _queue_thumb_request(self, path: Path):
        if self._closing or path in self._pending_thumbs or path in self._no_cover:
            return
        self._pending_thumbs.add(path)
        self._queued_thumb_reqs.append(path)
        if not self._thumb_flush_scheduled:
            self._thumb_flush_scheduled = True
            QTimer.singleShot(15, self._flush_thumb_requests)

    def _flush_thumb_requests(self):
        self._thumb_flush_scheduled = False
        if self._closing or not self._queued_thumb_reqs:
            return
        batch = self._queued_thumb_reqs[:24]
        del self._queued_thumb_reqs[:24]
        if self._queued_thumb_reqs:
            self._thumb_flush_scheduled = True
            QTimer.singleShot(25, self._flush_thumb_requests)

        if self._thumb_exec is None:
            self._thumb_exec = ThreadPoolExecutor(max_workers=2)
        gen = self._thumb_gen
        cached_folders = set(self._folder_thumbs.keys())

        def worker():
            res: list[tuple[Path, QImage | None, Path | None, tuple[int, int] | None]] = []
            folder_cov_cache: dict[Path, Path | None] = {}
            for p in batch:
                if self._closing or gen != self._thumb_gen:
                    return res
                p_sig = self._file_sig(p)
                p_key = thumb_cache_key(p, THUMB_DECODE_PX)
                cached_img = load_cached_thumb(p, THUMB_DECODE_PX)
                if cached_img is not None:
                    res.append((p, cached_img, None, p_sig))
                    continue
                t = read_audio_tags(p, ffmpeg=None, include_folder_cover=False, include_cover=True)
                img: QImage | None = None
                folder_key: Path | None = None
                if t.cover_bytes:
                    decoded = decode_square_thumb(t.cover_bytes, THUMB_DECODE_PX)
                    if not decoded.isNull():
                        img = decoded
                        save_cached_thumb(p, THUMB_DECODE_PX, img, expected_key=p_key)
                else:
                    # Ищем сначала трековую обложку (a.png для a.mp3), общую по папке кэшируем отдельно.
                    fcov = find_folder_cover(p)
                    is_per_track = fcov is not None and fcov.stem.casefold() == p.stem.casefold()
                    if not is_per_track:
                        parent = p.parent
                        if parent in folder_cov_cache:
                            fcov = folder_cov_cache[parent]
                        else:
                            folder_cov_cache[parent] = fcov
                    if fcov is not None:
                        folder_key = fcov
                        if fcov not in cached_folders:
                            f_key = thumb_cache_key(fcov, THUMB_DECODE_PX)
                            img = load_cached_thumb(fcov, THUMB_DECODE_PX)
                            if img is None:
                                try:
                                    decoded = decode_square_thumb(fcov.read_bytes(), THUMB_DECODE_PX)
                                    if not decoded.isNull():
                                        img = decoded
                                        save_cached_thumb(fcov, THUMB_DECODE_PX, img, expected_key=f_key)
                                except OSError:
                                    img = None
                res.append((p, img, folder_key, p_sig))
            return res

        fut = self._thumb_exec.submit(worker)

        def poll():
            if self._closing or gen != self._thumb_gen:
                for p in batch:
                    self._pending_thumbs.discard(p)
                return
            if not fut.done():
                QTimer.singleShot(25, poll)
                return
            for p in batch:
                self._pending_thumbs.discard(p)
            try:
                rows = fut.result()
            except Exception:
                return
            changed = False
            updated_paths: list[Path] = []
            for p, img, folder_key, p_sig in rows:
                if folder_key is not None:
                    fpm = self._folder_thumbs.get(folder_key)
                    if fpm is None and img is not None and not img.isNull():
                        fpm = QPixmap.fromImage(img)
                        self._put_thumb_pixmap(folder_key, fpm, cache=self._folder_thumbs, cap=MAX_CACHED_FOLDER_THUMBS)
                    if fpm is not None:
                        self._put_thumb_pixmap(p, fpm, sig=p_sig)
                        self._put_thumb_pixmap(p, fpm, cache=self._playlist_thumbs, sig=p_sig)
                        updated_paths.append(p)
                        changed = True
                        continue
                if img is not None and not img.isNull():
                    pm = QPixmap.fromImage(img)
                    self._put_thumb_pixmap(p, pm, sig=p_sig)
                    self._put_thumb_pixmap(p, pm, cache=self._playlist_thumbs, sig=p_sig)
                    updated_paths.append(p)
                    changed = True
                else:
                    self._no_cover.add(p)
            if changed:
                if self.isVisible():
                    self.list.viewport().update()
                for p in updated_paths:
                    self.thumb_updated.emit(p)

        QTimer.singleShot(10, poll)

    def _repaint_path_row(self, path: Path):
        if not self.isVisible():
            return
        for r in range(self.list.count()):
            it = self.list.item(r)
            if it is not None and it.data(ROLE_PATH) == path:
                vr = self.list.visualRect(self.list.model().index(r, 0))
                if vr.isValid():
                    self.list.viewport().update(vr)

    # --- управление перетаскиванием и события списка ------------------------
    def set_reorder_enabled(self, allow: bool):
        self._allow_reorder = bool(allow)
        self._sync_drag_state()

    def _sync_drag_state(self):
        can_drag = self._allow_reorder and not bool(self.search.text().strip())
        self.list.setDragEnabled(can_drag)

    def _update_hover_from_cursor(self):
        if not self.isVisible() or not self.list.isVisible():
            self._delegate.set_hovered_row(-1)
            return
        vp = self.list.viewport()
        pos = vp.mapFromGlobal(QCursor.pos())
        if vp.rect().contains(pos):
            idx = self.list.indexAt(pos)
            self._delegate.set_hovered_row(idx.row() if idx.isValid() else -1)
        else:
            self._delegate.set_hovered_row(-1)

    def _on_scroll(self):
        self._update_hover_from_cursor()
        self._delegate.sync()

    def eventFilter(self, obj, e):
        if obj is self.list.viewport():
            et = e.type()
            if et == QEvent.MouseMove:
                idx = self.list.indexAt(e.position().toPoint())
                self._delegate.set_hovered_row(idx.row() if idx.isValid() else -1)
            elif et == QEvent.Leave:
                self._delegate.set_hovered_row(-1)
            elif et == QEvent.Wheel:
                QTimer.singleShot(0, self._on_scroll)
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e):
        win = self.window()
        if e.key() == Qt.Key_Escape and self.search.hasFocus():
            if self.search.text():
                self.search.clear()
            else:
                self.search.clearFocus()
                if win is not None:
                    win.activateWindow()
                    win.setFocus()
            e.accept()
            return
        if not self.search.hasFocus() and win is not None and win is not self:
            win.keyPressEvent(e)
            if e.isAccepted():
                return
        super().keyPressEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        self.update()
        QTimer.singleShot(0, self._on_scroll)

    def hideEvent(self, e):
        super().hideEvent(e)
        self._delegate.set_hovered_row(-1)
        self._delegate.sync()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._delegate.sync()

    def paintEvent(self, e):
        # Лёгкая полупрозрачная подложка поверх единого Acrylic-стекла основного окна
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 28) if TRANSLUCENT else QColor(0, 0, 0, 22))
        p.end()

    def _on_click(self, item: QListWidgetItem):
        if QApplication.keyboardModifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
            self.search.clearFocus()
            return
        idx = item.data(ROLE_INDEX)
        if isinstance(idx, int):
            self.list.clearSelection()
            self.search.clearFocus()
            win = self.window()
            if win is not None:
                win.activateWindow()
                win.setFocus()
            self.track_picked.emit(idx)

    def _row_fully_visible(self, row: int) -> bool:
        if not (0 <= row < self.list.count()):
            return False
        vp = self.list.viewport().rect()
        vr = self.list.visualRect(self.list.model().index(row, 0))
        return vr.isValid() and vp.top() <= vr.top() and vr.bottom() <= vp.bottom()

    def _select_without_scroll(self, item: QListWidgetItem | None):
        sb = self.list.verticalScrollBar()
        old_val = sb.value()
        sm = self.list.selectionModel()
        if item is None:
            sm.clearSelection()
            sm.clearCurrentIndex()
        else:
            midx = self.list.indexFromItem(item)
            # Воспроизводимая строка уже подсвечена делегатом. Выделение принадлежит пользователю.
            sm.setCurrentIndex(midx, QItemSelectionModel.NoUpdate)
        sb.setValue(old_val)

    def scroll_to_current(self) -> bool:
        """Прокрутить очередь ровно к месту, где находится текущий играющий трек."""
        if not (0 <= self._current < len(self._items)):
            return False
        target_it: QListWidgetItem | None = None
        for row in range(self.list.count()):
            it = self.list.item(row)
            if it is not None and it.data(ROLE_INDEX) == self._current:
                target_it = it
                break
        if target_it is None and self.search.text():
            self.search.clear()
            for row in range(self.list.count()):
                it = self.list.item(row)
                if it is not None and it.data(ROLE_INDEX) == self._current:
                    target_it = it
                    break
        if target_it is None:
            return False
        self._select_without_scroll(target_it)
        self.list.scrollToItem(target_it, QAbstractItemView.PositionAtCenter)
        self._on_scroll()
        return True

    def refresh_tag_rows(self, paths: set[Path]):
        if self.search.text().strip():
            self.refresh()
        else:
            self.list.refresh_tag_rows(paths, self._tags.get)
            self._delegate.sync()

    def _apply_item_roles(self, it: QListWidgetItem, q_idx: int, path: Path, title: str, artist: str, display: str, is_cur: bool):
        it.setData(Qt.DisplayRole, display)
        it.setData(ROLE_NUM, str(q_idx + 1))
        it.setData(ROLE_PATH, path)
        it.setData(ROLE_TITLE, title)
        missing = path in self.missing_paths
        it.setData(ROLE_MISSING, missing)
        it.setData(ROLE_ARTIST, "File unavailable" if missing else artist)
        it.setData(ROLE_CURRENT, is_cur)
        tags = self._tags.get(path)
        dur = fmt_short_duration(tags.duration) if (not missing and tags is not None and tags.duration > 0.0) else ""
        it.setData(ROLE_DURATION, dur)

    def set_data(
        self,
        items: list[Path],
        current: int,
        tags: dict[Path, AudioTags],
        *,
        ensure_visible: bool = False,
        force_rebuild: bool = False,
    ):
        has_query = bool(self.search.text().strip())
        same_items = (not force_rebuild) and (not has_query) and (self._items == items) and bool(items)
        self._items = list(items)
        self._current = current
        self._tags = tags
        if same_items and self.list.count() > 0:
            cur_visual_row = -1
            target_it: QListWidgetItem | None = None
            for row in range(self.list.count()):
                it = self.list.item(row)
                if it is None:
                    continue
                q_idx = it.data(ROLE_INDEX)
                if not isinstance(q_idx, int) or not (0 <= q_idx < len(items)):
                    continue
                p = items[q_idx]
                title, artist, _, display = format_track_entry(p, tags.get(p))
                is_cur = q_idx == current
                self._apply_item_roles(it, q_idx, p, title, artist, display, is_cur)
                if is_cur:
                    cur_visual_row = row
                    target_it = it
            if not self.list.selectedItems():
                self._select_without_scroll(target_it)
            if ensure_visible and target_it is not None and not self._row_fully_visible(cur_visual_row):
                self.list.scrollToItem(target_it, QAbstractItemView.PositionAtCenter)
            self._delegate.set_context(total_count=len(items), current_row=cur_visual_row)
            self.list.viewport().update()
            return
        self.refresh(preserve_scroll=not ensure_visible, ensure_visible=ensure_visible)

    def refresh(self, *_args, preserve_scroll: bool = True, ensure_visible: bool = False):
        self._sync_drag_state()
        sb = self.list.verticalScrollBar()
        old_val = sb.value()
        query = self.search.text().strip().casefold()
        with self._overlay_scroll.silent():
            selected = {it.data(ROLE_PATH) for it in self.list.selectedItems()}
            self.list.clear()
            shown = 0
            cur_visual_row = -1
            target_it: QListWidgetItem | None = None
            for i, p in enumerate(self._items):
                title, artist, album, display = format_track_entry(p, self._tags.get(p))
                if query and query not in f"{title}\n{artist}\n{album}\n{p.name}".casefold():
                    continue
                is_cur = i == self._current
                it = QListWidgetItem(display)
                it.setFlags((it.flags() | Qt.ItemIsDragEnabled) & ~Qt.ItemIsDropEnabled)
                it.setData(ROLE_INDEX, i)
                self._apply_item_roles(it, i, p, title, artist, display, is_cur)
                self.list.addItem(it)
                if p in selected:
                    it.setSelected(True)
                if is_cur:
                    cur_visual_row = shown
                    target_it = it
                shown += 1
            total = len(self._items)
            self._update_header_text(shown, total, bool(query))
            if not self.list.selectedItems():
                self._select_without_scroll(target_it)
            if preserve_scroll and not query:
                sb.setValue(old_val)
            if ensure_visible and target_it is not None and not self._row_fully_visible(cur_visual_row):
                self.list.scrollToItem(target_it, QAbstractItemView.PositionAtCenter)
            self._delegate.set_context(total_count=total, current_row=cur_visual_row)
            if not query:
                self._update_hover_from_cursor()
