"""Избранные аудиофайлы. Порядок хранения не зависит от текущей очереди."""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QMessageBox

from .. import APP_NAME
from .settings_io import sync_setting_value

FAVORITES_ID = "favorites"


def _norm_key(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _unique_paths(paths) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in paths:
        if not raw:
            continue
        norm = os.path.abspath(str(raw))
        key = os.path.normcase(norm)
        if key not in seen:
            seen.add(key)
            result.append(norm)
    return result


class Favorites(QObject):
    KEY = "audio_favorites_v1"
    changed = Signal(str)  # Ключ добавленного трека для анимации, иначе пустая строка.

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self._tracks, self._keys = self._load_from_settings()

    def _load_from_settings(self) -> tuple[list[str], set[str]]:
        try:
            raw = json.loads(self.settings.value(self.KEY, "[]"))
        except (ValueError, TypeError):
            raw = []
        tracks = _unique_paths(p for p in raw if isinstance(p, str)) if isinstance(raw, list) else []
        return tracks, {_norm_key(p) for p in tracks}

    def reload(self) -> bool:
        """Перечитать избранное из QSettings (например, после импорта бэкапа)."""
        tracks, keys = self._load_from_settings()
        if tracks == self._tracks:
            return False
        self._tracks, self._keys = tracks, keys
        self.changed.emit("")
        return True

    def contains(self, path: str | Path | None) -> bool:
        return bool(path and _norm_key(path) in self._keys)

    @property
    def count(self) -> int:
        return len(self._tracks)

    def playlist(self) -> dict:
        return {"id": FAVORITES_ID, "name": "Favorites", "tracks": self._tracks.copy()}

    def replace(self, paths) -> None:
        tracks = _unique_paths(paths)
        if tracks == self._tracks:
            return
        sync_setting_value(
            self.settings,
            self.KEY,
            json.dumps(tracks, ensure_ascii=False),
            default="[]",
            error_message="Could not save Favorites.",
        )
        keys = {_norm_key(p) for p in tracks}
        added = keys - self._keys
        self._tracks, self._keys = tracks, keys
        self.changed.emit(added.pop() if len(added) == 1 else "")

    def add(self, paths) -> list[str]:
        fresh = [p for p in _unique_paths(paths) if not self.contains(p)]
        if fresh:
            self.replace([*fresh, *self._tracks])
        return fresh

    def remove(self, paths) -> int:
        drop = {_norm_key(p) for p in paths}
        before = len(self._tracks)
        self.replace(p for p in self._tracks if _norm_key(p) not in drop)
        return before - len(self._tracks)

    def change(self, parent, paths, *, add: bool) -> None:
        try:
            if add:
                self.add(paths)
            else:
                self.remove(paths)
        except OSError as exc:
            QMessageBox.warning(parent, APP_NAME, str(exc))

    def toggle(self, parent, path) -> None:
        if path:
            self.change(parent, [path], add=not self.contains(path))

    def populate_menu(self, menu, paths) -> None:
        targets = tuple(paths)
        if any(not self.contains(p) for p in targets):
            menu.addAction("Add to Favorites", lambda: self.change(menu.parentWidget(), targets, add=True))
        if any(self.contains(p) for p in targets):
            menu.addAction("Remove from Favorites", lambda: self.change(menu.parentWidget(), targets, add=False))
