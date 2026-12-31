"""Хранилище именованных плейлистов в QSettings (без зависимости от QtWidgets)."""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from .favorites import FAVORITES_ID, Favorites, _norm_key, _unique_paths
from .settings_io import sync_setting_value


class SavedPlaylists:
    """Хранилище именованных плейлистов в QSettings."""

    KEY = "audio_saved_playlists_v1"
    RESUME = "audio_saved_playlist_resume"

    def __init__(self, settings):
        self.settings = settings
        self.favorites = Favorites(settings)

    def all(self) -> list[dict]:
        try:
            items = json.loads(self.settings.value(self.KEY, "[]"))
        except (ValueError, TypeError):
            return []
        if not isinstance(items, list):
            return []
        return [
            item
            for item in items
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and isinstance(item.get("name"), str)
            and isinstance(item.get("tracks"), list)
            and all(isinstance(track, str) and track for track in item["tracks"])
        ]

    def get(self, playlist_id: str | None) -> dict | None:
        if playlist_id == FAVORITES_ID:
            return self.favorites.playlist()
        if not playlist_id:
            return None
        return next((item for item in self.all() if item["id"] == playlist_id), None)

    def _save(self, items: list[dict]) -> None:
        sync_setting_value(
            self.settings,
            self.KEY,
            json.dumps(items, ensure_ascii=False),
            default="[]",
            error_message="Could not save playlists to settings.",
        )

    def create(self, name: str, tracks=()) -> str:
        item = {"id": uuid4().hex, "name": name.strip(), "tracks": _unique_paths(tracks)}
        self._save([*self.all(), item])
        return item["id"]

    def update(self, playlist_id: str, *, add=(), tracks=None, **changes) -> None:
        if playlist_id == FAVORITES_ID:
            if tracks is not None:
                self.favorites.replace(tracks)
            if add:
                self.favorites.add(add)
            return
        items = self.all()
        for item in items:
            if item["id"] == playlist_id:
                item.update(changes)
                base = item["tracks"] if tracks is None else tracks
                item["tracks"] = _unique_paths([*base, *add])
                self._save(items)
                return

    def insert_tracks(self, playlist_id: str, paths, index: int | None = None) -> list[str]:
        if playlist_id == FAVORITES_ID:
            return self.favorites.add(paths)
        items = self.all()
        for item in items:
            if item["id"] == playlist_id:
                existing = list(item["tracks"])
                seen = {_norm_key(p) for p in existing}
                fresh: list[str] = []
                for p in _unique_paths(paths):
                    if _norm_key(p) not in seen:
                        seen.add(_norm_key(p))
                        fresh.append(p)
                if not fresh:
                    return []
                if index is None or not (0 <= index <= len(existing)):
                    item["tracks"] = existing + fresh
                else:
                    item["tracks"] = existing[:index] + fresh + existing[index:]
                self._save(items)
                return fresh
        return []

    def remove_tracks(self, playlist_id: str, paths) -> int:
        if playlist_id == FAVORITES_ID:
            return self.favorites.remove(paths)
        drop_keys = {_norm_key(p) for p in paths}
        if not drop_keys:
            return 0
        items = self.all()
        for item in items:
            if item["id"] == playlist_id:
                before = len(item["tracks"])
                item["tracks"] = [t for t in item["tracks"] if _norm_key(t) not in drop_keys]
                removed = before - len(item["tracks"])
                if removed:
                    self._save(items)
                return removed
        return 0

    def remove(self, playlist_id: str) -> None:
        if playlist_id == FAVORITES_ID:
            return
        self._save([item for item in self.all() if item["id"] != playlist_id])
        if self.resume()[0] == playlist_id:
            self.remember(None)

    def remember(self, playlist_id: str | None, path: str | Path | None = None) -> None:
        self.settings.setValue(self.RESUME, [playlist_id, str(path) if path else ""] if playlist_id else [])

    def resume(self) -> tuple[str | None, str]:
        saved = self.settings.value(self.RESUME, [])
        return tuple(saved) if isinstance(saved, (list, tuple)) and len(saved) == 2 else (None, "")
