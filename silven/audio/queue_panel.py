"""Встроенная правая выдвижная панель очереди: миниатюрные обложки, бегущая строка, поиск и сортировка."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QPoint,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QIcon,
    QImage,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..audiotags import AudioTags, find_folder_cover, read_audio_tags
from .aurora import aurora_thumb, cover_seed
from .common import (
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
    decode_square_thumb,
    fmt_short_duration,
    format_track_entry,
    load_cached_thumb,
    save_cached_thumb,
    square_thumb_image,
    thumb_cache_key,
)
from .favorites import Favorites
from .queue_delegate import THUMB_DISPLAY_PX, MarqueeItemDelegate, visible_scrollbar
from .queue_widgets import (
    OverlayScrollBarController,
    QueueListWidget,
    QueueScrollBar,
    TrackListBase,
    _SidebarPages,
    _SidebarTabs,
)

THUMB_DECODE_PX = 64
MAX_CACHED_THUMBS = 200
MAX_CACHED_FOLDER_THUMBS = 24

__all__ = [
    "MAX_CACHED_FOLDER_THUMBS",
    "MAX_CACHED_THUMBS",
    "THUMB_DECODE_PX",
    "THUMB_DISPLAY_PX",
    "MarqueeItemDelegate",
    "OverlayScrollBarController",
    "QueueListWidget",
    "QueueScrollBar",
    "QueueSidebar",
    "TrackListBase",
    "_SidebarTabs",
    "visible_scrollbar",
]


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
        self._folder_covers_enabled = True
        self._pending_thumbs: dict[Path, object] = {}
        self._queued_thumb_reqs: list[tuple[Path, object]] = []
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
        self._sidebar_pages = _SidebarPages(self)
        self._tabs.currentChanged.connect(self._select_sidebar_page)
        sidebar.addWidget(self._tabs_wrap)
        sidebar.addWidget(self._sidebar_pages, 1)
        queue_page = self._sidebar_pages.queue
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
                self._autohide_scrollbar,
                animations=self._animations_enabled,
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
        self._sidebar_pages.set_library(pane if enabled else None)
        self._tabs_wrap.setVisible(enabled)
        self._sync_margins()
        self._update_header_text(*self._last_counts)
        if not enabled:
            self.show_queue()

    def show_queue(self):
        self._tabs.setCurrentIndex(0)

    def show_playlists(self):
        if self._tabs_enabled:
            self._tabs.setCurrentIndex(1)

    def is_queue_tab(self) -> bool:
        return self._tabs.currentIndex() == 0

    def is_playlists_tab(self) -> bool:
        return self._tabs.currentIndex() == 1

    def visible_track_list(self) -> TrackListBase | None:
        if self.is_queue_tab():
            return self.list if self.list.isVisible() else None
        if self._playlists_pane is not None:
            return self._playlists_pane.visible_track_list()
        return None

    def sync_delegate(self) -> None:
        self._delegate.sync()

    def _select_sidebar_page(self, index):
        self._sidebar_pages.select(index)
        if index == 1 and self._playlists_pane is not None:
            self._playlists_pane.refresh_overview()

    @staticmethod
    def _file_sig(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def set_folder_covers_enabled(self, enabled: bool) -> None:
        if self._folder_covers_enabled != enabled:
            self._folder_covers_enabled = enabled
            self.clear_thumbs()
            self.list.viewport().update()
            if self._playlists_pane is not None:
                self._playlists_pane.refresh_overview()

    def invalidate_thumb(self, path: Path) -> None:
        """После правки тегов старый рисунок и запоздалый результат чтения не нужны."""
        self._pending_thumbs.pop(path, None)
        self._evict_thumb_path(path)
        self._repaint_path_row(path)
        self.thumb_updated.emit(path)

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
        self._pending_thumbs.pop(path, None)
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
        ticket = object()
        self._pending_thumbs[path] = ticket
        self._queued_thumb_reqs.append((path, ticket))
        if not self._thumb_flush_scheduled:
            self._thumb_flush_scheduled = True
            QTimer.singleShot(15, self._flush_thumb_requests)

    def _flush_thumb_requests(self):
        self._thumb_flush_scheduled = False
        if self._closing or not self._queued_thumb_reqs:
            return
        batch = {p: ticket for p, ticket in self._queued_thumb_reqs[:24]
                 if self._pending_thumbs.get(p) is ticket}
        del self._queued_thumb_reqs[:24]
        if self._queued_thumb_reqs:
            self._thumb_flush_scheduled = True
            QTimer.singleShot(25, self._flush_thumb_requests)

        if not batch:
            return
        if self._thumb_exec is None:
            self._thumb_exec = ThreadPoolExecutor(max_workers=2)
        gen = self._thumb_gen
        cached_folders = set(self._folder_thumbs.keys())
        allow_folder = self._folder_covers_enabled
        seeds = {p: cover_seed(p, self._tags[p]) for p in batch if p in self._tags}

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
                elif allow_folder:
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
                if img is None and folder_key not in cached_folders and p_sig is not None:
                    # Нельзя сохранять заглушку под ключом папки или исходного файла.
                    folder_key = None
                    seed = seeds[p] if p in seeds else cover_seed(p, t)
                    img = aurora_thumb(seed, THUMB_DECODE_PX)
                res.append((p, img, folder_key, p_sig))
            return res

        fut = self._thumb_exec.submit(worker)

        def poll():
            if self._closing or gen != self._thumb_gen:
                return
            if not fut.done():
                QTimer.singleShot(25, poll)
                return
            # За время чтения основной плеер мог уже передать более свежую картинку.
            ready = {p for p, ticket in batch.items() if self._pending_thumbs.get(p) is ticket}
            for p in ready:
                del self._pending_thumbs[p]
            try:
                rows = fut.result()
            except Exception:
                return
            changed = False
            updated_paths: list[Path] = []
            for p, img, folder_key, p_sig in rows:
                if p not in ready:
                    continue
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
        alpha = 28 if TRANSLUCENT else 22
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, alpha))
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

    def _apply_item_roles(
        self,
        it: QListWidgetItem,
        q_idx: int,
        path: Path,
        title: str,
        artist: str,
        display: str,
        is_cur: bool,
    ):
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
