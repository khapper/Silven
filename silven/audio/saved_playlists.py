"""Именованные подборки файлов и их страница в боковой панели."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QPoint,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QImageReader,
    QPixmap,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME
from ..audiotags import AudioTags
from ..cache import media_cache
from ..media import AUDIO_EXTS, PLAYLIST_EXTS, expand_audio_inputs, is_audio, is_playlist, read_m3u
from ..winintegration import reveal_in_explorer
from .common import (
    ROLE_ARTIST,
    ROLE_CURRENT,
    ROLE_DURATION,
    ROLE_MISSING,
    ROLE_PATH,
    ROLE_TITLE,
    AudioVectorButton,
    export_m3u_dialog,
    fmt_short_duration,
    format_track_entry,
    square_thumb_image,
)
from .favorites import FAVORITES_ID, Favorites, _norm_key, _unique_paths
from .playlist import index_text_tags
from .queue_delegate import MarqueeItemDelegate, visible_scrollbar
from .queue_widgets import OverlayScrollBarController, QueueScrollBar, TrackListBase
from .saved_playlists_store import SavedPlaylists
from .saved_playlists_widgets import (
    CARD_ROW_HEIGHT,
    CARD_THUMB_PX,
    MAX_CUSTOM_COVERS,
    ROLE_CARD_ACTIVE,
    ROLE_CARD_COUNT,
    ROLE_CARD_COVER,
    ROLE_CARD_TITLE,
    ROLE_CARD_TRACKS,
    ROLE_PLAYLIST_ID,
    SEARCH_THRESHOLD,
    _ConfirmDialog,
    _ElidedLabel,
    _NameDialog,
    _PlaylistCardDelegate,
    _PlaylistOverviewList,
    _TrackList,
)
from .tag_cache import TrackCache

__all__ = [
    "CARD_ROW_HEIGHT",
    "CARD_THUMB_PX",
    "FAVORITES_ID",
    "Favorites",
    "MAX_CUSTOM_COVERS",
    "QueueScrollBar",
    "ROLE_CARD_ACTIVE",
    "ROLE_CARD_COUNT",
    "ROLE_CARD_COVER",
    "ROLE_CARD_TITLE",
    "ROLE_CARD_TRACKS",
    "ROLE_PLAYLIST_ID",
    "SEARCH_THRESHOLD",
    "SavedPlaylists",
    "SavedPlaylistsPane",
    "TrackListBase",
    "_ConfirmDialog",
    "_ElidedLabel",
    "_NameDialog",
    "_PlaylistCardDelegate",
    "_PlaylistOverviewList",
    "_TrackList",
    "_norm_key",
    "_unique_paths",
    "visible_scrollbar",
]


class SavedPlaylistsPane(QWidget):
    """Полированная боковая страница сохранённых плейлистов."""

    play_requested = Signal(str, bool)
    track_requested = Signal(str, str)
    append_requested = Signal(str)
    append_tracks_requested = Signal(list)
    playlist_deleted = Signal(str)
    playlist_changed = Signal(str)

    def __init__(
        self,
        store: SavedPlaylists,
        queue_paths,
        preview,
        menu,
        parent=None,
        *,
        thumb_provider: Callable[[Path], QPixmap | None] | None = None,
        tag_provider: Callable[[Path], AudioTags | None] | None = None,
        current_path_provider: Callable[[], Path | None] | None = None,
        active_playlist_provider: Callable[[], str | None] | None = None,
        queue_export_paths: Callable[[], list[Path]] | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self._queue_paths = queue_paths
        self._queue_export_paths = queue_export_paths or queue_paths
        self._preview = preview
        self._menu = menu
        self._thumb_provider = thumb_provider
        self._tag_provider = tag_provider
        self._current_path_provider = current_path_provider
        self._active_playlist_provider = active_playlist_provider

        self.favorites_only = False
        self._favorites_dirty = False
        self._animations = True
        self._paused = True
        self._selected: str | None = None
        self._local_tags: dict[Path, AudioTags] = {}
        self._disk_tags = TrackCache(media_cache())
        self._cover_cache: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()
        self._tag_exec: ThreadPoolExecutor | None = None
        self._tag_gen = 0
        self._expand_exec: ThreadPoolExecutor | None = None
        self._closing = False
        self._show_refresh_timer = QTimer(self, singleShot=True, interval=0)
        self._show_refresh_timer.timeout.connect(self.refresh_overview)

        if parent is not None and hasattr(parent, "thumb_updated"):
            parent.thumb_updated.connect(self._on_thumb_ready)

        self._pages = QStackedWidget(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 8, 10, 4)
        root.setSpacing(0)
        root.addWidget(self._pages, 1)
        self._root_layout = root

        self._build_overview_page()
        self._build_detail_page()
        self._overview_scroll = OverlayScrollBarController(self._list, host=self)
        self._detail_scroll = OverlayScrollBarController(self._tracks, host=self)
        self._tracks_delegate.bind_favorites(store.favorites)
        store.favorites.changed.connect(self._favorites_changed)
        self.refresh()

    def set_autohide_scrollbar(self, enabled: bool, *, animations: bool | None = None):
        if animations is not None:
            self._animations = animations
            self._tracks_delegate.animations = animations
            self.set_paused(self._paused)
        right = 12 if enabled else 10
        self._root_layout.setContentsMargins(6, 8, right, 4)
        self._overview_scroll.set_enabled(enabled, animations=animations)
        self._detail_scroll.set_enabled(enabled, animations=animations)
        self._tracks_delegate.sync()

    def set_marquee_enabled(self, enabled: bool) -> None:
        self._tracks_delegate.set_marquee_enabled(enabled)

    # --- построение страниц -------------------------------------------------
    def _build_overview_page(self):
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 0, 0)
        hdr.setSpacing(4)
        self._overview_title = _ElidedLabel("Your library", self)
        self._search_btn = AudioVectorButton("search", fixed=(26, 24), parent=self)
        self._search_btn.setAccessibleName("Search playlists")
        self._search_btn.clicked.connect(self._toggle_search)
        self._overview_title.setObjectName("AudioPaneTitle")
        self._new_btn = AudioVectorButton("plus", fixed=(26, 24), parent=self)
        self._new_btn.setAccessibleName("New playlist")
        self._new_btn.clicked.connect(lambda: self._create())
        self._overview_more = AudioVectorButton("more", fixed=(26, 24), parent=self)
        self._overview_more.setAccessibleName("Playlist actions")
        self._overview_more.clicked.connect(self._overview_actions)
        hdr.addWidget(self._overview_title, 1)
        hdr.addWidget(self._search_btn)
        hdr.addWidget(self._new_btn)
        hdr.addWidget(self._overview_more)
        lay.addLayout(hdr)

        search_row = QHBoxLayout()
        search_row.setContentsMargins(2, 0, 0, 0)
        search_row.setSpacing(0)
        self._overview_search = QLineEdit(self)
        self._overview_search.setPlaceholderText("Search playlists…")
        self._overview_search.setClearButtonEnabled(True)
        self._overview_search.setFocusPolicy(Qt.ClickFocus)
        self._overview_search.installEventFilter(self)
        self._overview_search.textChanged.connect(lambda *_: self.refresh())
        search_row.addWidget(self._overview_search)
        lay.addLayout(search_row)

        self._overview_stack = QStackedWidget(self)
        self._list = _PlaylistOverviewList(self)
        self._card_delegate = _PlaylistCardDelegate(self._list, cover_provider=self._playlist_card_thumbs)
        self._list.setItemDelegate(self._card_delegate)
        self._list.open_requested.connect(self._show_playlist)
        self._list.play_requested.connect(lambda pid: self.play_requested.emit(pid, False))
        self._list.action_menu_requested.connect(self._show_playlist_menu)
        self._list.files_dropped.connect(self._on_overview_drop)
        self._list.verticalScrollBar().valueChanged.connect(lambda *_: self._sync_overview_hover())

        self._empty_box = QWidget(self)
        self._empty_box.setAcceptDrops(True)
        self._empty_box.installEventFilter(self)
        eb = QVBoxLayout(self._empty_box)
        eb.setContentsMargins(12, 24, 12, 24)
        eb.setSpacing(10)
        eb.addStretch(1)
        self._empty_lbl = QLabel("Nothing matches your search", self._empty_box)
        self._empty_lbl.setObjectName("AudioEmptyTitle")
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._empty_lbl.setWordWrap(True)
        self._empty_hint = QLabel("Try a different playlist name", self._empty_box)
        self._empty_hint.setObjectName("AudioEmptyHint")
        self._empty_hint.setAlignment(Qt.AlignCenter)
        self._empty_hint.setWordWrap(True)
        eb.addWidget(self._empty_lbl)
        eb.addWidget(self._empty_hint)
        eb.addStretch(2)

        self._overview_stack.addWidget(self._list)
        self._overview_stack.addWidget(self._empty_box)
        lay.addWidget(self._overview_stack, 1)
        self._pages.addWidget(page)

    def _build_detail_page(self):
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(2, 0, 0, 0)
        hdr.setSpacing(4)
        self._back_btn = AudioVectorButton("back", fixed=(26, 24), parent=self)
        self._back_btn.setAccessibleName("Back to playlists")
        self._back_btn.clicked.connect(self.refresh)
        self._detail_title = _ElidedLabel("", self)
        self._detail_title.setObjectName("AudioDetailTitle")
        self._play_btn = AudioVectorButton("play", fixed=(26, 24), parent=self)
        self._play_btn.setAccessibleName("Play playlist")
        self._play_btn.clicked.connect(lambda: self._play_selected(False))
        self._add_btn = AudioVectorButton("plus", fixed=(26, 24), parent=self)
        self._add_btn.setAccessibleName("Add tracks to playlist")
        self._add_btn.clicked.connect(self._show_add_menu)
        self._detail_more = AudioVectorButton("more", fixed=(26, 24), parent=self)
        self._detail_more.setAccessibleName("Playlist actions")
        self._detail_more.clicked.connect(self._detail_actions)
        for widget in (self._back_btn, self._detail_title, self._play_btn, self._add_btn, self._detail_more):
            hdr.addWidget(widget, int(widget is self._detail_title))
        lay.addLayout(hdr)

        search_row = QHBoxLayout()
        search_row.setContentsMargins(2, 0, 0, 0)
        search_row.setSpacing(0)
        self._track_search = QLineEdit(self)
        self._track_search.setPlaceholderText("Search title or artist…")
        self._track_search.setClearButtonEnabled(True)
        self._track_search.setFocusPolicy(Qt.ClickFocus)
        self._track_search.installEventFilter(self)
        self._track_search.textChanged.connect(lambda *_: self._refresh_detail_list(preserve_scroll=False))
        search_row.addWidget(self._track_search)
        lay.addLayout(search_row)

        self._tracks = _TrackList(self)
        self._tracks_delegate = MarqueeItemDelegate(
            self._tracks,
            thumb_provider=self._track_thumb,
            parent=self._tracks,
        )
        self._tracks.setItemDelegate(self._tracks_delegate)
        self._tracks.reordered.connect(self._save_order)
        self._tracks.drag_finished.connect(self._flush_tag_refresh)
        self._tag_refresh_pending = False
        self._tracks.track_activated.connect(self._activate_track)
        self._tracks.track_menu_requested.connect(self._show_track_menu)
        self._tracks.files_dropped.connect(self._on_detail_drop)
        self._tracks.verticalScrollBar().valueChanged.connect(lambda *_: self._sync_detail_hover())
        lay.addWidget(self._tracks, 1)
        self._pages.addWidget(page)

    def set_accent(self, accent: QColor, accent_hi: QColor) -> None:
        self._card_delegate.set_accent(accent, accent_hi)
        self._tracks_delegate.set_accent(accent, accent_hi)
        self._tracks.set_accent(accent, accent_hi)
        self._play_btn.set_accent(accent, accent_hi)

    # --- кэши обложек и тегов -----------------------------------------------
    def shutdown(self):
        self._closing = True
        self._card_delegate.set_playing(False)
        self._tag_gen += 1
        ex, self._tag_exec = self._tag_exec, None
        if ex is not None:
            ex.shutdown(wait=False, cancel_futures=True)
        ex_exp, self._expand_exec = self._expand_exec, None
        if ex_exp is not None:
            ex_exp.shutdown(wait=False, cancel_futures=True)

    def _expand_async(self, raw_paths: list[str | Path], on_done: Callable[[list[Path]], None]) -> None:
        """Развернуть папки и M3U в рабочем потоке, чтобы не блокировать UI на сетевых дисках."""
        paths = list(raw_paths)
        if not paths or self._closing:
            return
        if self._expand_exec is None:
            self._expand_exec = ThreadPoolExecutor(max_workers=1)

        fut: Future = self._expand_exec.submit(expand_audio_inputs, paths)

        def poll():
            if self._closing:
                return
            if not fut.done():
                QTimer.singleShot(20, self, poll)
                return
            try:
                tracks = fut.result()
            except Exception:
                return
            if not self._closing:
                on_done(tracks)

        QTimer.singleShot(10, self, poll)

    def _track_thumb(self, path: Path) -> QPixmap | None:
        if self._thumb_provider is not None:
            return self._thumb_provider(path)
        icon = self._preview(path)
        if icon.isNull():
            return None
        return icon.pixmap(64, 64)

    def _custom_cover_pixmap(self, cover: str | None) -> QPixmap | None:
        if not isinstance(cover, str) or not cover:
            return None
        path = Path(cover)
        try:
            st = path.stat()
        except OSError:
            return None
        key = (_norm_key(path), int(st.st_mtime_ns))
        cached = self._cover_cache.get(key)
        if cached is not None:
            self._cover_cache.move_to_end(key)
            return cached
        reader = QImageReader(str(path))
        size = reader.size()
        if size.isValid() and max(size.width(), size.height()) > 96:
            reader.setScaledSize(size.scaled(QSize(96, 96), Qt.KeepAspectRatio))
        img = reader.read()
        if img.isNull():
            return None
        sq = square_thumb_image(img, 80)
        if sq.isNull():
            return None
        pm = QPixmap.fromImage(sq)
        self._cover_cache[key] = pm
        while len(self._cover_cache) > MAX_CUSTOM_COVERS:
            self._cover_cache.popitem(last=False)
        return pm

    def _playlist_card_thumbs(self, cover: str | None, tracks: list[str]) -> list[QPixmap]:
        custom = self._custom_cover_pixmap(cover)
        if custom is not None:
            return [custom]
        out: list[QPixmap] = []
        seen_keys: set[int] = set()
        for raw in tracks[:16]:
            p = Path(raw)
            if not p.is_file():
                continue
            pm = self._track_thumb(p)
            if pm is not None and not pm.isNull():
                ck = int(pm.cacheKey())
                if ck not in seen_keys:
                    seen_keys.add(ck)
                    out.append(pm)
                    if len(out) >= 4:
                        break
        return out

    def _tags_for(self, path: Path) -> AudioTags | None:
        if self._tag_provider is not None:
            tags = self._tag_provider(path)
            if tags is not None:
                return tags
        return self._local_tags.get(path)

    def _index_playlist_tags(self, paths: list[Path]) -> None:
        self._tag_gen += 1
        gen = self._tag_gen
        missing = [p for p in paths if p.is_file() and self._tags_for(p) is None]
        if not missing or self._closing:
            return
        if self._tag_exec is None:
            self._tag_exec = ThreadPoolExecutor(max_workers=1)

        def apply_batch(batch):
            self._local_tags.update(batch)
            if self.isVisible():
                self.on_tags_updated(set(batch))
            else:
                self._tags_dirty = True

        index_text_tags(
            self._tag_exec,
            missing,
            schedule=lambda delay, fn: QTimer.singleShot(delay, self, fn),
            active=lambda: not self._closing and gen == self._tag_gen,
            apply_batch=apply_batch,
            disk=self._disk_tags,
        )

    def _on_thumb_ready(self, _path: Path):
        self._card_delegate.invalidate_thumbs()
        if self._pages.currentIndex() == 0:
            self._list.viewport().update()
        else:
            self._tracks.viewport().update()

    # --- обновление видов и подсветки ---------------------------------------
    def _active_playlist_id(self) -> str | None:
        return self._active_playlist_provider() if self._active_playlist_provider is not None else None

    def _current_track_key(self) -> str | None:
        cur = self._current_path_provider() if self._current_path_provider is not None else None
        return _norm_key(cur) if cur is not None else None

    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self._card_delegate.set_playing(self._animations and not paused and not self._closing)

    def set_playback_state(self) -> None:
        if self._pages.currentIndex() == 0:
            active_id = self._active_playlist_id()
            for r in range(self._list.count()):
                it = self._list.item(r)
                if it is not None:
                    it.setData(ROLE_CARD_ACTIVE, it.data(ROLE_PLAYLIST_ID) == active_id)
            self._list.viewport().update()
        elif self._selected:
            self._update_detail_current_row()

    def on_tags_updated(self, paths: set[Path] | None = None) -> None:
        if self._pages.currentIndex() == 1 and self._selected:
            if self._tracks.dragging_tracks:
                self._tag_refresh_pending = True
            elif paths and not self._track_search.text().strip():
                self._tracks.refresh_tag_rows(paths, self._tags_for)
                self._tracks_delegate.sync()
            else:
                self._refresh_detail_list(preserve_scroll=True)

    def _flush_tag_refresh(self):
        if self._tag_refresh_pending:
            self._tag_refresh_pending = False
            self.on_tags_updated()

    def visible_track_list(self):
        return self._tracks if self._tracks.isVisible() else None

    def set_favorites_only(self, enabled: bool):
        if self.favorites_only == enabled:
            return
        self.favorites_only = enabled
        self._back_btn.setVisible(not enabled)
        self.refresh()

    def _favorites_changed(self, _key: str):
        if self._pages.currentIndex() == 0:
            # Меняем только счётчик, сохраняя прокрутку и состояние наведения.
            if self._list.count() and self._list.item(0).data(ROLE_PLAYLIST_ID) == FAVORITES_ID:
                self._list.item(0).setData(ROLE_CARD_COUNT, self.store.favorites.count)
        elif self._selected == FAVORITES_ID:
            if self.isVisible():
                self.on_tags_updated()
            else:
                self._favorites_dirty = True

    def _toggle_search(self):
        field = self._overview_search
        if field.isHidden():
            field.show()
            field.setFocus()
        else:
            field.clear()
            field.hide()

    def refresh(self):
        if self.favorites_only:
            if self.isVisible():
                self._show_playlist(FAVORITES_ID)
            else:
                self._favorites_dirty = True
            return
        self._favorites_dirty = False
        self._pages.setCurrentIndex(0)
        all_items = self.store.all()
        query = self._overview_search.text().strip().casefold()
        shown = [item for item in all_items if not query or query in item["name"].casefold()]

        if not query or query in "favorites":
            shown.insert(0, self.store.favorites.playlist())
        total = len(all_items)
        if query:
            title = "1 result" if len(shown) == 1 else f"{len(shown)} results"
        elif total:
            title = "1 saved playlist" if total == 1 else f"{total} saved playlists"
        else:
            title = "Your library"
        self._overview_title.setText(title)
        compact = total < SEARCH_THRESHOLD
        self._search_btn.setVisible(compact)
        self._overview_search.setVisible(not compact or bool(query) or self._overview_search.hasFocus())

        active_id = self._active_playlist_id()
        sb = self._list.verticalScrollBar()
        old_val = sb.value()
        self._card_delegate.invalidate_thumbs()
        with self._overview_scroll.silent():
            self._list.clear()
            for item in shown:
                row = QListWidgetItem(item["name"])
                row.setData(ROLE_PLAYLIST_ID, item["id"])
                row.setData(ROLE_CARD_TITLE, item["name"])
                row.setData(ROLE_CARD_COUNT, len(item["tracks"]))
                row.setData(ROLE_CARD_ACTIVE, item["id"] == active_id)
                row.setData(ROLE_CARD_COVER, item.get("cover") or "")
                if item["id"] != FAVORITES_ID:
                    row.setData(ROLE_CARD_TRACKS, list(item["tracks"]))
                self._list.addItem(row)
            sb.setValue(old_val)

        self._overview_stack.setCurrentWidget(self._list if shown else self._empty_box)
        self._sync_overview_hover()

    def reload_data(self):
        """Обновить открытую страницу плейлистов/избранного после внешних изменений (например, импорта бэкапа)."""
        self._show_refresh_timer.stop()
        if self.favorites_only:
            self.refresh()
            return
        if self._pages.currentIndex() == 1 and self._selected:
            if self.store.get(self._selected) is not None:
                self._show_playlist(self._selected)
                return
        self.refresh()

    def refresh_overview(self):
        self._show_refresh_timer.stop()
        if self._favorites_dirty and self.isVisible():
            self._show_refresh_timer.stop()
            self._show_playlist(FAVORITES_ID)
        elif self._pages.currentIndex() == 0:
            self.refresh()
        else:
            self.set_playback_state()

    def _show_playlist(self, playlist_id: str | None):
        item = self.store.get(playlist_id)
        if item is None:
            self.refresh()
            return
        self._favorites_dirty = False
        changed_playlist = playlist_id != self._selected
        if changed_playlist:
            self._tag_refresh_pending = False
        self._selected = playlist_id
        self._detail_title.setText(item["name"])
        self._pages.setCurrentIndex(1)
        if changed_playlist and self._track_search.text():
            self._track_search.blockSignals(True)
            self._track_search.clear()
            self._track_search.blockSignals(False)
        self._refresh_detail_list(preserve_scroll=not changed_playlist)
        self._index_playlist_tags([Path(t) for t in item["tracks"]])

    def _refresh_detail_list(self, *, preserve_scroll: bool = True):
        item = self.store.get(self._selected)
        if item is None:
            self.refresh()
            return
        query = self._track_search.text().strip().casefold()
        self._tracks.empty_favorites = self._selected == FAVORITES_ID and not item["tracks"]
        self._tracks.setDragEnabled(not bool(query))
        self._play_btn.setEnabled(bool(item["tracks"]))

        cur_key = self._current_track_key()
        sb = self._tracks.verticalScrollBar()
        old_val = sb.value()
        selected = {r.data(ROLE_PATH) for r in self._tracks.selectedItems()} if preserve_scroll else set()
        current = self._tracks.currentItem() if preserve_scroll else None
        current_path = current.data(ROLE_PATH) if current is not None else None
        with self._detail_scroll.silent():
            self._tracks.clear()
            cur_visual_row = -1
            for raw in item["tracks"]:
                p = Path(raw)
                p_str = str(p)
                available = p.is_file()
                tags = self._tags_for(p)
                title, artist, album, display = format_track_entry(p, tags)
                if query and query not in f"{title}\n{artist}\n{album}\n{p.name}".casefold():
                    continue
                is_cur = cur_key is not None and _norm_key(p) == cur_key
                row = QListWidgetItem(display)
                row.setFlags((row.flags() | Qt.ItemIsDragEnabled) & ~Qt.ItemIsDropEnabled)
                row.setData(ROLE_PATH, p_str)
                row.setData(ROLE_TITLE, title)
                row.setData(ROLE_ARTIST, artist)
                row.setData(ROLE_CURRENT, is_cur)
                row.setData(ROLE_MISSING, not available)
                dur = (
                    fmt_short_duration(tags.duration)
                    if (available and tags is not None and tags.duration > 0.0)
                    else ""
                )
                row.setData(ROLE_DURATION, dur)
                if is_cur:
                    cur_visual_row = self._tracks.count()
                self._tracks.addItem(row)
                if p_str == current_path:
                    self._tracks.setCurrentItem(row, QItemSelectionModel.NoUpdate)
                row.setSelected(p_str in selected)
            if preserve_scroll and not query:
                sb.setValue(old_val)
        self._tracks_delegate.set_context(total_count=self._tracks.count(), current_row=cur_visual_row)
        self._sync_detail_hover()

    def _update_detail_current_row(self):
        cur_key = self._current_track_key()
        cur_visual_row = -1
        for r in range(self._tracks.count()):
            it = self._tracks.item(r)
            if it is None:
                continue
            raw = str(it.data(ROLE_PATH) or "")
            is_cur = bool(raw) and cur_key is not None and _norm_key(raw) == cur_key
            it.setData(ROLE_CURRENT, is_cur)
            if is_cur:
                cur_visual_row = r
        self._tracks_delegate.set_context(total_count=self._tracks.count(), current_row=cur_visual_row)
        self._tracks.viewport().update()

    def _sync_overview_hover(self):
        if not self.isVisible() or self._pages.currentIndex() != 0:
            self._card_delegate.set_hover(-1, "")
            return
        vp = self._list.viewport()
        pos = vp.mapFromGlobal(QCursor.pos())
        if vp.rect().contains(pos):
            row, action, _ = self._list._hit_action(pos)
            self._card_delegate.set_hover(row, action)
        else:
            self._card_delegate.set_hover(-1, "")

    def _sync_detail_hover(self):
        if not self.isVisible() or self._pages.currentIndex() != 1:
            self._tracks_delegate.set_hovered_row(-1)
            return
        vp = self._tracks.viewport()
        pos = vp.mapFromGlobal(QCursor.pos())
        if vp.rect().contains(pos):
            self._tracks._update_hover(pos)
        else:
            self._tracks_delegate.set_hovered_row(-1)
        self._tracks_delegate.sync()

    # --- события ввода ------------------------------------------------------
    def eventFilter(self, obj, e):
        if obj is getattr(self, "_empty_box", None):
            t = e.type()
            if t in (QEvent.DragEnter, QEvent.DragMove):
                if _PlaylistOverviewList._has_external_urls(e.mimeData()):
                    e.acceptProposedAction()
                    return True
            elif t == QEvent.Drop:
                paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
                if paths:
                    self._on_overview_drop("", paths)
                    e.acceptProposedAction()
                    return True
        if e.type() == QEvent.KeyPress:
            if (
                obj in (getattr(self, "_overview_search", None), getattr(self, "_track_search", None))
                and e.key() == Qt.Key_Escape
            ):
                if obj.text():
                    obj.clear()
                else:
                    obj.clearFocus()
                    if obj is self._overview_search and not self._search_btn.isHidden():
                        obj.hide()
                    win = self.window()
                    if win is not None:
                        win.activateWindow()
                        win.setFocus()
                return True
        return super().eventFilter(obj, e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.handle_delete_key(e.isAutoRepeat()):
            e.accept()
            return
        win = self.window()
        if (
            not self._overview_search.hasFocus()
            and not self._track_search.hasFocus()
            and win is not None
            and win is not self
        ):
            win.keyPressEvent(e)
            if e.isAccepted():
                return
        super().keyPressEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        if getattr(self, "_tags_dirty", False):
            self._tags_dirty = False
            QTimer.singleShot(0, self.on_tags_updated)
        self._show_refresh_timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._card_delegate.set_hover(-1, "")
        self._tracks_delegate.set_hovered_row(-1)
        self._tracks_delegate.sync()

    # --- действия над плейлистами и треками ---------------------------------
    def _dialog_dir(self, fallback: str | None = None) -> str:
        saved = self.store.settings.value("audio_playlist_dialog_dir")
        if saved and Path(str(saved)).is_dir():
            return str(saved)
        last = self.store.settings.value("audio_last_dir")
        if last and Path(str(last)).is_dir():
            return str(last)
        if fallback and Path(fallback).is_dir():
            return fallback
        music = Path.home() / "Music"
        return str(music if music.is_dir() else Path.home())

    def _remember_dialog_dir(self, path_str: str):
        p = Path(path_str)
        folder = p if p.is_dir() else p.parent
        if folder.is_dir():
            self.store.settings.setValue("audio_playlist_dialog_dir", str(folder))

    def _store_change(self, action, *args, **kwargs):
        try:
            return True, action(*args, **kwargs)
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, str(exc))
            return False, None

    def _create(self, tracks=(), *, open_after: bool = True) -> str:
        name = _NameDialog.ask(self, "New Playlist", ok_text="Create")
        if not name:
            return ""
        saved, pid = self._store_change(self.store.create, name, tracks)
        if not saved:
            return ""
        if open_after:
            self._show_playlist(pid)
        else:
            self.refresh()
        return pid

    def create_with_tracks(self, tracks) -> str:
        return self._create(tracks, open_after=False)

    def handle_delete_key(self, is_repeat: bool = False) -> bool:
        if self._pages.currentIndex() != 1:
            return False
        if self._track_search.hasFocus() or self._overview_search.hasFocus():
            return False
        if not is_repeat:
            paths = [r.data(ROLE_PATH) for r in self._tracks.selectedItems()]
            self._remove_paths(self._selected, paths)
        return True

    def add_to_playlist(self, paths):
        playlists = self.store.all()
        menu = self._menu(parent=self)
        for item in playlists:
            pid = item["id"]
            menu.addAction(item["name"].replace("&", "&&"), lambda p=pid: self._add_paths_to(p, paths))
        if playlists:
            menu.addSeparator()
        menu.addAction("New playlist…", lambda: self._create(paths))
        menu.exec(QCursor.pos())
        menu.deleteLater()

    def add_paths_to(self, playlist_id: str, paths):
        self._add_paths_to(playlist_id, paths)

    def _add_paths_to(self, playlist_id: str, paths):
        saved, _ = self._store_change(self.store.update, playlist_id, add=paths)
        if not saved:
            return
        self.playlist_changed.emit(playlist_id)
        if self._pages.currentIndex() == 1 and self._selected == playlist_id:
            self._show_playlist(playlist_id)
        elif self._pages.currentIndex() == 0:
            self.refresh()

    def _refresh_selected(self):
        if self._pages.currentIndex() == 0:
            self.refresh()
        else:
            self._show_playlist(self._selected)

    def _show_add_menu(self):
        if not self._selected:
            return
        m = self._menu(parent=self)
        m.addAction("Add audio files…", self._add_files)
        m.addAction("Add folder…", self._add_folder)
        m.addAction("Import M3U…", self._import_m3u_to_selected)
        cur = self._current_path_provider() if self._current_path_provider is not None else None
        qpaths = self._queue_paths()
        if cur is not None or qpaths:
            m.addSeparator()
        if cur is not None:
            m.addAction("Add current track", lambda: self._insert_and_refresh([cur]))
        if qpaths:
            m.addAction("Add entire queue", lambda: self._insert_and_refresh(qpaths))
        m.exec(self._add_btn.mapToGlobal(self._add_btn.rect().bottomLeft()))
        m.deleteLater()

    def _insert_and_refresh(self, paths, index: int | None = None):
        if not self._selected:
            return
        saved, added = self._store_change(self.store.insert_tracks, self._selected, paths, index=index)
        if not saved:
            return
        if added:
            self.playlist_changed.emit(self._selected)
        self._show_playlist(self._selected)

    def _insert_into_playlist(self, playlist_id: str, paths, index: int | None = None):
        """Вставить треки в конкретный playlist_id, защищаясь от смены или удаления плейлиста."""
        if not playlist_id or not paths or self.store.get(playlist_id) is None:
            return
        saved, added = self._store_change(self.store.insert_tracks, playlist_id, paths, index=index)
        if not saved:
            return
        if added:
            self.playlist_changed.emit(playlist_id)
        if self._pages.currentIndex() == 1 and self._selected == playlist_id:
            self._show_playlist(playlist_id)
        elif self._pages.currentIndex() == 0:
            self.refresh()

    def _add_files(self):
        playlist_id = self._selected
        if not playlist_id:
            return
        extensions = " ".join(f"*.{ext}" for ext in sorted(AUDIO_EXTS | PLAYLIST_EXTS))
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Add to Playlist",
            self._dialog_dir(),
            f"Audio and playlists ({extensions})",
        )
        if paths:
            self._remember_dialog_dir(paths[0])
            self._expand_async(
                paths,
                lambda tracks, pid=playlist_id: self._insert_into_playlist(pid, tracks),
            )

    def _add_folder(self):
        playlist_id = self._selected
        if not playlist_id:
            return
        folder = QFileDialog.getExistingDirectory(self, "Add Folder to Playlist", self._dialog_dir())
        if folder:
            self._remember_dialog_dir(folder)
            self._expand_async(
                [folder],
                lambda tracks, pid=playlist_id: self._insert_into_playlist(pid, tracks),
            )

    def _pick_m3u_tracks(self, title: str = "Import M3U Playlist") -> tuple[Path, list[Path]] | None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            title,
            self._dialog_dir(),
            "M3U playlists (*.m3u8 *.m3u)",
        )
        if not chosen:
            return None
        src = Path(chosen)
        if not is_playlist(src):
            QMessageBox.information(self, APP_NAME, "Choose an M3U or M3U8 playlist.")
            return None
        self._remember_dialog_dir(chosen)
        tracks = [path for path in read_m3u(src, include_missing=True) if is_audio(path)]
        if not tracks:
            QMessageBox.information(self, APP_NAME, "No local audio paths found in this M3U playlist.")
            return None
        return src, tracks

    def _import_m3u_to_new(self):
        picked = self._pick_m3u_tracks("Import M3U Playlist")
        if picked is None:
            return
        src, tracks = picked
        saved, pid = self._store_change(self.store.create, src.stem or "Imported playlist", tracks)
        if not saved:
            return
        self.refresh()
        self._show_playlist(pid)

    def _import_m3u_to_selected(self):
        playlist_id = self._selected
        if not playlist_id:
            return
        picked = self._pick_m3u_tracks("Import M3U into Playlist")
        if picked is None:
            return
        _src, tracks = picked
        self._add_paths_to(playlist_id, tracks)

    def _export_tracks_m3u(self, default_name: str, tracks: list[str | Path]):
        dst = export_m3u_dialog(self, self._dialog_dir(), default_name, tracks, self._tags_for)
        if dst is not None:
            self._remember_dialog_dir(str(dst))

    def _export_playlist_m3u(self, playlist_id: str):
        item = self.store.get(playlist_id)
        if item is None or not item["tracks"]:
            return
        self._export_tracks_m3u(item["name"], item["tracks"])

    def _export_queue_m3u(self):
        self._export_tracks_m3u("Queue", list(self._queue_export_paths()))

    def _remove_paths(self, playlist_id: str | None, paths):
        if not playlist_id:
            return
        saved, removed = self._store_change(self.store.remove_tracks, playlist_id, [p for p in paths if p])
        if not saved or not removed:
            return
        self.playlist_changed.emit(playlist_id)
        if self._selected == playlist_id and self._pages.currentIndex() == 1:
            self._refresh_detail_list(preserve_scroll=True)

    def _remove_missing_tracks(self, playlist_id: str):
        item = self.store.get(playlist_id)
        if item is None:
            return
        missing = [t for t in item["tracks"] if not Path(t).is_file()]
        saved, removed = self._store_change(self.store.remove_tracks, playlist_id, missing)
        if saved and removed:
            self.playlist_changed.emit(playlist_id)
            self._refresh_selected()

    def _activate_track(self, row: QListWidgetItem):
        self._activate_path(self._selected, row.data(ROLE_PATH))

    def _activate_path(self, playlist_id: str | None, raw: str):
        item = self.store.get(playlist_id)
        if not item or not raw:
            return
        raw_key = _norm_key(raw)
        if raw_key not in {_norm_key(t) for t in item["tracks"]}:
            return
        path = Path(raw)
        if path.is_file():
            self.track_requested.emit(playlist_id, raw)
            return
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Locate Missing Track",
            self._dialog_dir(str(path.parent)),
        )
        if chosen and is_audio(chosen) and Path(chosen).is_file():
            item = self.store.get(playlist_id)
            if item is not None and raw_key in {_norm_key(t) for t in item["tracks"]}:
                tracks = [chosen if _norm_key(t) == raw_key else t for t in item["tracks"]]
                try:
                    self.store.update(playlist_id, tracks=tracks)
                    res_id, res_path = self.store.resume()
                    if res_id == playlist_id and res_path and _norm_key(res_path) == raw_key:
                        self.store.remember(playlist_id, chosen)
                except OSError as exc:
                    QMessageBox.warning(self, APP_NAME, str(exc))
                    return
                self.playlist_changed.emit(playlist_id)
                if self._selected == playlist_id and self._pages.currentIndex() == 1:
                    self._show_playlist(playlist_id)

    def _save_order(self):
        if not self._selected or self._track_search.text().strip():
            return
        tracks = [str(self._tracks.item(i).data(ROLE_PATH) or "") for i in range(self._tracks.count())]
        item = self.store.get(self._selected)
        if item is None or sorted(_norm_key(t) for t in tracks) != sorted(_norm_key(t) for t in item["tracks"]):
            self._refresh_detail_list(preserve_scroll=True)
            return
        saved, _ = self._store_change(self.store.update, self._selected, tracks=tracks)
        if not saved:
            self._refresh_detail_list(preserve_scroll=True)
            return
        self.playlist_changed.emit(self._selected)
        self._play_btn.setEnabled(bool(tracks))

    def _on_overview_drop(self, playlist_id: str, raw_paths: list[str]):
        def apply(tracks: list[Path]) -> None:
            if not tracks:
                return
            if playlist_id:
                if self.store.get(playlist_id) is None:
                    return
                saved, added = self._store_change(self.store.insert_tracks, playlist_id, tracks)
                if saved and added:
                    self.playlist_changed.emit(playlist_id)
                    if self._pages.currentIndex() == 0:
                        self.refresh()
                    elif self._selected == playlist_id:
                        self._show_playlist(playlist_id)
            else:
                self._create(tracks, open_after=False)

        self._expand_async(raw_paths, apply)

    def _on_detail_drop(self, raw_paths: list[str], insert_at: int):
        playlist_id = self._selected
        if not playlist_id:
            return
        filtered = bool(self._track_search.text().strip())
        idx = None if filtered else insert_at

        def apply(tracks: list[Path]) -> None:
            if not tracks:
                return
            # Если пользователь переключился или включил поиск, добавляем в конец нужного плейлиста.
            effective_idx = idx if (self._selected == playlist_id and not self._track_search.text().strip()) else None
            self._insert_into_playlist(playlist_id, tracks, index=effective_idx)

        self._expand_async(raw_paths, apply)

    def _play_selected(self, shuffle: bool):
        if self._selected:
            self.play_requested.emit(self._selected, shuffle)

    def _overview_actions(self):
        m = self._menu(parent=self)
        m.addAction("New playlist…", lambda: self._create())
        save_q = m.addAction("Save queue as playlist…", lambda: self._create(self._queue_paths()))
        save_q.setEnabled(bool(self._queue_paths()))
        m.addSeparator()
        m.addAction("Import M3U playlist…", self._import_m3u_to_new)
        exp_q = m.addAction("Export queue as M3U…", self._export_queue_m3u)
        exp_q.setEnabled(bool(self._queue_export_paths()))
        m.exec(self._overview_more.mapToGlobal(self._overview_more.rect().bottomLeft()))
        m.deleteLater()

    def _detail_actions(self):
        if self._selected:
            self._show_playlist_menu(
                self._selected,
                self._detail_more.mapToGlobal(self._detail_more.rect().bottomLeft()),
            )

    def _show_playlist_menu(self, playlist_id: str, global_pos: QPoint):
        item = self.store.get(playlist_id)
        if item is None:
            return
        m = self._menu(parent=self)
        has_tracks = bool(item["tracks"])
        act_play = m.addAction("Play", lambda: self.play_requested.emit(playlist_id, False))
        act_play.setEnabled(has_tracks)
        act_shuf = m.addAction("Shuffle and play", lambda: self.play_requested.emit(playlist_id, True))
        act_shuf.setEnabled(has_tracks)
        act_add_q = m.addAction("Add to queue", lambda: self.append_requested.emit(playlist_id))
        act_add_q.setEnabled(has_tracks)
        m.addSeparator()
        if playlist_id != FAVORITES_ID:
            m.addAction("Rename…", lambda: self._rename(item))
            m.addAction("Choose cover…", lambda: self._choose_cover(playlist_id))
            if item.get("cover"):
                m.addAction("Reset cover", lambda: self._set_cover(playlist_id, ""))
        if any(not Path(t).is_file() for t in item["tracks"]):
            m.addAction("Remove missing tracks", lambda: self._remove_missing_tracks(playlist_id))
        exp_m3u = m.addAction("Export as M3U…", lambda: self._export_playlist_m3u(playlist_id))
        exp_m3u.setEnabled(has_tracks)
        m.addSeparator()
        if playlist_id == FAVORITES_ID:
            m.addAction("Clear Favorites…", self._clear_favorites).setEnabled(has_tracks)
        else:
            m.addAction("Delete playlist…", lambda: self._delete(item))
        m.exec(global_pos)
        m.deleteLater()

    def _clear_favorites(self):
        if _ConfirmDialog.ask(
            self,
            "Clear Favorites",
            "Remove all tracks from Favorites? Files will stay on disk.",
            ok_text="Clear",
        ):
            self._store_change(self.store.favorites.replace, [])

    def _show_track_menu(self, global_pos: QPoint, clicked_path: str):
        if not clicked_path:
            return
        playlist_id = self._selected
        rows = sorted(self._tracks.selectedItems(), key=self._tracks.row)
        paths = [str(r.data(ROLE_PATH)) for r in rows]
        if clicked_path not in paths:
            paths = [clicked_path]
        m = self._menu(parent=self)
        if len(paths) > 1:
            m.triggered.connect(lambda _action: self._tracks.clearSelection())
        self.store.favorites.populate_menu(m, paths)
        m.addSeparator()
        if len(paths) == 1:
            p = Path(paths[0])
            if p.is_file():
                m.addAction("Play", lambda: self._activate_path(playlist_id, paths[0]))
                m.addAction("Add to queue", lambda: self.append_tracks_requested.emit([str(p)]))
                m.addAction("Show in Explorer", lambda: reveal_in_explorer(p))
            else:
                m.addAction("Locate missing track…", lambda: self._activate_path(playlist_id, paths[0]))
            if playlist_id != FAVORITES_ID:
                m.addSeparator()
                m.addAction("Remove from playlist", lambda: self._remove_paths(playlist_id, paths))
        else:
            avail = [p for p in paths if Path(p).is_file()]
            if avail:
                m.addAction(f"Add {len(avail)} tracks to queue", lambda: self.append_tracks_requested.emit(avail))
            if playlist_id != FAVORITES_ID:
                m.addSeparator()
                m.addAction(f"Remove {len(paths)} tracks", lambda: self._remove_paths(playlist_id, paths))
        m.exec(global_pos)
        m.deleteLater()

    def _rename(self, item: dict):
        name = _NameDialog.ask(self, "Rename Playlist", initial=item["name"], ok_text="Rename")
        if name:
            try:
                self.store.update(item["id"], name=name)
            except OSError as exc:
                QMessageBox.warning(self, APP_NAME, str(exc))
                return
            self._refresh_selected()

    def _choose_cover(self, playlist_id: str):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose Playlist Cover",
            self._dialog_dir(),
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            self._remember_dialog_dir(path)
            self._set_cover(playlist_id, path)

    def _set_cover(self, playlist_id: str, path: str):
        try:
            self.store.update(playlist_id, cover=path)
        except OSError as exc:
            QMessageBox.warning(self, APP_NAME, str(exc))
            return
        self._refresh_selected()

    def _delete(self, item: dict):
        if _ConfirmDialog.ask(
            self,
            "Delete Playlist",
            f'Delete “{item["name"]}”? Tracks on disk will not be affected.',
        ):
            pid = item["id"]
            try:
                self.store.remove(pid)
            except OSError as exc:
                QMessageBox.warning(self, APP_NAME, str(exc))
                return
            self.playlist_deleted.emit(pid)
            self.refresh()
