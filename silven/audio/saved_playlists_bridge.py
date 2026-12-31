"""Координация сохранённых плейлистов (SavedPlaylistsPane) с очередью и воспроизведением AudioWindow."""
from __future__ import annotations

import random
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtWidgets import QMessageBox

from .. import APP_NAME
from .favorites import FAVORITES_ID, _norm_key

if TYPE_CHECKING:
    from .ports import SavedPlaylistsHost


class SavedPlaylistsBridge:
    """Связывает AudioWindow с SavedPlaylists / SavedPlaylistsPane и меню добавления треков."""

    def __init__(self, host: SavedPlaylistsHost):
        from .saved_playlists import SavedPlaylists

        self.host = host
        self._store = SavedPlaylists(host.qsettings())
        self._store.favorites.changed.connect(self._on_favorites_changed)
        self._pane: Any = None
        self._active_id: str | None = None

    @property
    def pane(self) -> Any:
        return self._pane

    @pane.setter
    def pane(self, value: Any) -> None:
        self._pane = value

    @property
    def active_id(self) -> str | None:
        return self._active_id

    @active_id.setter
    def active_id(self, value: str | None) -> None:
        self._active_id = value

    def store(self):
        return self._store

    def apply_setting(self) -> None:
        enabled = self.host.cfg.audio_saved_playlists
        self._store.favorites.reload()
        created = False
        if self._pane is None:
            from .saved_playlists import SavedPlaylistsPane

            created = True
            self._pane = SavedPlaylistsPane(
                self.store(),
                self.host.ordered_queue,
                self.host.queue_panel.playlist_preview,
                self.host.audio_menu,
                self.host.queue_panel,
                thumb_provider=self.host.queue_panel.playlist_preview_pixmap,
                tag_provider=self.host.cached_tags,
                current_path_provider=lambda: self.host.current_path,
                active_playlist_provider=lambda: self._active_id,
                queue_export_paths=lambda: self.host.queue,
            )
            self._pane.play_requested.connect(self.start_playlist)
            self._pane.track_requested.connect(
                lambda playlist_id, path: self.start_playlist(playlist_id, resume=path, switch_tab=False)
            )
            self._pane.append_requested.connect(self.append_playlist)
            self._pane.append_tracks_requested.connect(self.append_tracks)
            self._pane.playlist_deleted.connect(self._on_playlist_deleted)
        self._pane.set_favorites_only(not enabled)
        if not created:
            self._pane.reload_data()
        self.host.queue_panel.set_playlists_pane(self._pane, True)
        self.set_paused(self.host.is_paused())

    def on_tags_updated(self, paths: set[Path] | None = None) -> None:
        if not self.host.is_closing() and self._pane is not None:
            self._pane.on_tags_updated(paths)

    def set_paused(self, paused: bool) -> None:
        if self._pane is not None:
            self._pane.set_paused(paused)

    def sync_playback_state(self) -> None:
        if self._pane is not None:
            self._pane.set_playback_state()

    def add_to_playlist(self, paths) -> None:
        if self._pane is not None and self.host.cfg.audio_saved_playlists:
            self._pane.add_to_playlist(paths)

    def populate_add_menu(self, parent_menu, paths) -> None:
        sub = self.host.audio_menu(parent=parent_menu)
        sub.setTitle("Add to playlist")
        store = self.store()
        playlists = store.all()
        norm_targets = {_norm_key(p) for p in paths}
        for item in playlists:
            pid = item["id"]
            existing = {_norm_key(t) for t in item["tracks"]}
            already = bool(norm_targets) and norm_targets.issubset(existing)
            label = f"✓  {item['name']}" if already else item["name"]
            act = sub.addAction(label.replace("&", "&&"), lambda p=pid: self._add_paths_to(p, paths))
            if already:
                act.setEnabled(False)
        if playlists:
            sub.addSeparator()
        sub.addAction("New playlist…", lambda: self._create_from_paths(paths))
        parent_menu.addMenu(sub)

    def _add_paths_to(self, playlist_id: str, paths) -> None:
        if self._pane is not None and self.host.cfg.audio_saved_playlists:
            self._pane.add_paths_to(playlist_id, paths)
        else:
            try:
                self.store().update(playlist_id, add=paths)
            except OSError as exc:
                QMessageBox.warning(self.host.as_widget(), APP_NAME, str(exc))

    def _create_from_paths(self, paths) -> None:
        if self._pane is not None and self.host.cfg.audio_saved_playlists:
            self._pane.create_with_tracks(paths)

    def _on_favorites_changed(self, _key: str) -> None:
        if not self._store.favorites.count:
            if self._store.resume()[0] == FAVORITES_ID:
                self._store.remember(None)
            self._on_playlist_deleted(FAVORITES_ID)

    def _on_playlist_deleted(self, playlist_id: str) -> None:
        if self._active_id == playlist_id:
            self._active_id = None
            if self._pane is not None:
                self._pane.set_playback_state()

    def _available_tracks(self, playlist_id) -> list[Path]:
        item = self.store().get(playlist_id)
        if item is None:
            return []
        return [path for value in item["tracks"] if (path := Path(value)).is_file()]

    def play_playlist(
        self,
        playlist_id,
        shuffle: bool = False,
        *,
        resume: str = "",
        paused: bool = False,
        switch_tab: bool = False,
        restore_shuffled: bool = False,
    ) -> bool:
        tracks = self._available_tracks(playlist_id)
        if not tracks:
            return False
        last = Path(resume) if resume else None
        if (
            self._active_id == playlist_id
            and not shuffle
            and last is not None
            and self.host.playlist.ordered_queue == tracks
            and last in self.host.queue
        ):
            return self.host.play_index(self.host.queue.index(last), paused=paused, ensure_visible=False)
        start = tracks.index(last) if last in tracks else (random.randrange(len(tracks)) if shuffle else 0)
        self.host.playlist.set_shuffle_for_load(shuffle)
        button = self.host.queue_panel.shuffle_btn
        blocked = button.blockSignals(True)
        button.setChecked(bool(shuffle))
        button.blockSignals(blocked)
        if switch_tab:
            self.host.queue_panel.show_queue()
        self.host.load_tracks(
            tracks,
            start,
            preserve_order=True,
            paused=paused,
            saved_playlist_id=playlist_id,
            restore_shuffled=restore_shuffled,
        )
        return True

    def start_playlist(self, playlist_id, shuffle: bool = False, *, resume: str = "", switch_tab: bool = False) -> None:
        if not self.play_playlist(playlist_id, shuffle, resume=resume, switch_tab=switch_tab):
            QMessageBox.information(self.host.as_widget(), APP_NAME, "This playlist has no available audio files.")

    def restore_last(self) -> bool:
        playlist_id, last = self.store().resume()
        if not self.host.cfg.audio_saved_playlists and playlist_id != FAVORITES_ID:
            return False
        saved_shuffle = str(self.host.qsettings().value("audio_shuffle", "false")).lower() in ("true", "1")
        return bool(
            playlist_id
            and self.play_playlist(
                playlist_id,
                shuffle=saved_shuffle,
                resume=last,
                paused=bool(self.host.cfg.audio_start_paused),
                restore_shuffled=True,
            )
        )

    def append_tracks(self, raw_paths) -> None:
        tracks = [p for value in raw_paths if (p := Path(value)).is_file()]
        if not tracks:
            return
        if not self.host.queue:
            self.host.load_tracks(tracks, preserve_order=True, paused=True)
            return
        added = self.host.playlist.append_tracks(tracks)
        if added:
            self.host.reset_removals()
            multi = len(self.host.queue) > 1
            self.host.prev_btn.setEnabled(multi or self.host.current_path is not None)
            self.host.next_btn.setEnabled(multi)
            self.host.mini_pane.set_nav_enabled(multi, has_track=self.host.current_path is not None)
            self.host.index_queue_tags(self.host.queue)
            self.host.sync_queue_sidebar(force_rebuild=True)

    def append_playlist(self, playlist_id) -> None:
        tracks = self._available_tracks(playlist_id)
        if not tracks:
            QMessageBox.information(self.host.as_widget(), APP_NAME, "This playlist has no available audio files.")
            return
        self.append_tracks(tracks)

    def set_active(self, playlist_id: str | None, remember_path: Path | None = None) -> None:
        self._active_id = playlist_id
        if self.host.cfg.audio_saved_playlists or playlist_id == FAVORITES_ID or self.store().resume()[0] == FAVORITES_ID:
            if playlist_id is None:
                self.store().remember(None)
            elif remember_path is not None:
                self.store().remember(playlist_id, remember_path)

    def remember_played_track(self, path: Path) -> None:
        if self._active_id == FAVORITES_ID:
            if self._store.favorites.contains(path):
                self._store.remember(FAVORITES_ID, path)
        elif self.host.cfg.audio_saved_playlists and self._active_id:
            store = self.store()
            active_item = store.get(self._active_id)
            if active_item is not None and _norm_key(path) in {_norm_key(t) for t in active_item["tracks"]}:
                store.remember(self._active_id, path)

    def handle_delete_key(self, is_auto_repeat: bool) -> bool:
        if self._pane is None:
            return False
        return bool(self._pane.handle_delete_key(is_auto_repeat))

    def shutdown(self) -> None:
        if self._pane is not None:
            self._pane.shutdown()
