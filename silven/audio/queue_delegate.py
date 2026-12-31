"""Делегат отрисовки карточек треков с миниатюрой обложки, длительностью и бегущей строкой."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QAbstractAnimation,
    QEvent,
    QModelIndex,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from .. import theme
from ..marquee import marquee_position, measure_text_width
from .common import (
    MARQUEE_CUR_PAUSE_S,
    MARQUEE_GAP,
    MARQUEE_HOVER_PAUSE_S,
    ROLE_ARTIST,
    ROLE_CURRENT,
    ROLE_DURATION,
    ROLE_MISSING,
    ROLE_PATH,
    ROLE_TITLE,
    MarqueeTickHandle,
    alpha_color,
    draw_heart,
    draw_marquee_text,
    heart_animation,
)
from .favorites import Favorites, _norm_key

THUMB_DISPLAY_PX = 32


def visible_scrollbar(view: QAbstractItemView | None) -> bool:
    """Показывать ли отступ под штатный скроллбар (в режиме автоскрытия карточки тянутся вправо)."""
    if view is None or view.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff:
        return False
    sb = view.verticalScrollBar()
    return sb is not None and sb.maximum() > sb.minimum()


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
        self._timer = MarqueeTickHandle(self, self._on_tick, surface=view)
        self._current_key = self._hover_key = None
        self._frames: dict[int, tuple[int | None, int | None]] = {}
        self._viewport = view.viewport()
        self._viewport.installEventFilter(self)

    def eventFilter(self, obj, e):
        if obj is self._viewport:
            if e.type() == QEvent.Hide:
                self._timer.stop()
                self._frames.clear()
            elif e.type() in (QEvent.Show, QEvent.Resize):
                # В том числе после возврата на вкладку без движения мыши.
                QTimer.singleShot(0, self, self.sync)
            return False
        return super().eventFilter(obj, e)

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
        self._current_row = current_row
        self.sync()

    def set_hovered_row(self, row: int):
        if row == self._hovered_row:
            return
        old = self._hovered_row
        self._hovered_row = row
        self._hover_key = None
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

    def _row_key(self, row: int):
        item = self._view.item(row) if row >= 0 else None
        if item is None:
            return None
        return item.data(ROLE_PATH), item.data(ROLE_TITLE), item.data(ROLE_ARTIST)

    @staticmethod
    def _row_text(index: QModelIndex, missing: bool) -> tuple[str, str, bool]:
        title = str(index.data(ROLE_TITLE) or index.data(Qt.DisplayRole) or "")
        raw_artist = str(index.data(ROLE_ARTIST) or "")
        if missing:
            artist = f"{raw_artist} · Missing" if raw_artist else "Missing file · Click to locate"
            return title, artist, False
        if raw_artist:
            return title, raw_artist, False
        return title, "Unknown artist", True

    def _row_frame(self, row: int) -> tuple[int | None, int | None] | None:
        if not (0 <= row < self._view.count()):
            return None
        vp = self._view.viewport()
        idx = self._view.model().index(row, 0)
        vr = self._view.visualRect(idx)
        if not vr.intersects(vp.rect()):
            return None
        f_title, f_artist, f_dur = self._fonts(self._view.font())
        missing = bool(idx.data(ROLE_MISSING))
        dur_text = "" if missing else str(idx.data(ROLE_DURATION) or "")
        dur_w = self._duration_width(dur_text, f_dur)
        _box, _, title_w, artist_w = self._columns(vr, dur_w=dur_w)
        title, artist, _ = self._row_text(idx, missing)
        start, pause = (
            (self._cur_t0, self.CUR_PAUSE_S)
            if row == self._current_row
            else (self._hover_t0, self.HOVER_PAUSE_S)
        )
        dpr = vp.devicePixelRatioF()
        tx = marquee_position(title, f_title, title_w, 18, dpr, start, pause)
        ax = marquee_position(artist, f_artist, artist_w, 15, dpr, start, pause) if artist else None
        return None if tx is None and ax is None else (tx, ax)

    def _needs_animation(self) -> bool:
        return (
            self._marquee_enabled
            and self._view.isVisible()
            and not self._view.window().isMinimized()
            and any(self._row_frame(r) is not None for r in {self._current_row, self._hovered_row})
        )

    def sync(self):
        # Один и тот же индекс после фильтрации, замены очереди или чтения тегов
        # может указывать уже на другой трек. Наведение не сбрасывает ход текущего.
        current = self._row_key(self._current_row)
        hover = self._row_key(self._hovered_row)
        if current != self._current_key:
            self._current_key = current
            self._cur_t0 = time.monotonic()
        if hover != self._hover_key:
            self._hover_key = hover
            self._hover_t0 = time.monotonic()
        self._frames.clear()
        if self._needs_animation():
            self._timer.start()
        else:
            self._timer.stop()

    def _on_tick(self):
        if not self._view.isVisible() or self._view.window().isMinimized():
            self._timer.stop()
            return
        vp = self._view.viewport()
        active = False
        for row in {self._current_row, self._hovered_row}:
            frame = self._row_frame(row)
            if frame is None:
                self._frames.pop(row, None)
                continue
            active = True
            if self._frames.get(row) == frame:
                continue
            self._frames[row] = frame
            vr = self._view.visualRect(self._view.model().index(row, 0))
            _, thumb, width, _ = self._columns(vr)
            vp.update(QRect(thumb.right() + 10, vr.top() + 1, width, vr.height() - 2))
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
        pm = (
            None
            if is_missing
            else (self._thumb_provider(path) if (path is not None and self._thumb_provider is not None) else None)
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

        title, artist, is_placeholder_artist = self._row_text(index, is_missing)
        tx, ax = self._frames.get(row, (None, None))
        animate = self._marquee_enabled and (is_current or (row == self._hovered_row))
        t0 = self._cur_t0 if is_current else self._hover_t0
        pause_s = self.CUR_PAUSE_S if is_current else self.HOVER_PAUSE_S

        if is_missing:
            title_col = alpha_color(theme.TEXT, 145)
            artist_col = alpha_color(theme.DANGER, 195)
        else:
            title_col = QColor("#ffffff") if (is_sel or is_current) else QColor(theme.TEXT)
            if is_placeholder_artist:
                artist_col = QColor(255, 255, 255, 145) if is_sel else QColor(theme.TERTIARY)
            else:
                artist_col = QColor(255, 255, 255, 200) if is_sel else QColor(theme.SECONDARY)

        # Всегда ровная двухстрочная сетка: название сверху на полную ширину,
        # артист (или «Unknown artist») и длительность — в нижней строке.
        draw_marquee_text(
            painter,
            QRect(text_x, box.top() + 5, title_w, 18),
            f_title,
            title_col,
            title,
            animate=animate,
            t0=t0,
            pause_s=pause_s,
            frame_x=tx,
        )
        if artist and artist_w > 0:
            draw_marquee_text(
                painter,
                QRect(text_x, box.top() + 24, artist_w, 15),
                f_artist,
                artist_col,
                artist,
                animate=animate,
                t0=t0,
                pause_s=pause_s,
                frame_x=ax,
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
