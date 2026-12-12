"""Чистое хранилище именованных веток видео-очереди в QSettings-совместимом объекте."""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

_SETTINGS_KEY = "video_queues"
_LEGACY_KEY = "video_queue"

MIN_RESUME_SECONDS = 3.0
MIN_DURATION_FOR_RESUME = 8.0
END_CLEAR_SECONDS = 4.0


def normalize_resume_position(pos: float | None, duration: float | None = None) -> float:
    """Нормализовать секунду остановки: отсекает самое начало, короткие ролики и конец."""
    if pos is None or isinstance(pos, bool):
        return 0.0
    try:
        t = float(pos)
    except (TypeError, ValueError):
        return 0.0
    if t < MIN_RESUME_SECONDS:
        return 0.0
    if duration is not None and not isinstance(duration, bool):
        try:
            d = float(duration)
        except (TypeError, ValueError):
            d = 0.0
        if d > 0.0:
            if d < MIN_DURATION_FOR_RESUME or t >= d - END_CLEAR_SECONDS:
                return 0.0
    return round(t, 1)


def _same_path(a: str | Path | None, b: str | Path | None) -> bool:
    if not a or not b:
        return False
    try:
        return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))
    except OSError:
        return str(a) == str(b)


def save_last_position(
    settings,
    prefix: str,
    path: str | Path | None,
    pos: float | None,
    duration: float | None = None,
) -> float:
    """Запомнить последний воспроизведённый файл и секунду (перезаписывает предыдущий)."""
    norm = normalize_resume_position(pos, duration)
    if not path:
        return 0.0
    try:
        resolved = str(Path(path).resolve())
    except OSError:
        resolved = str(path)
    settings.setValue(f"last_{prefix}_path", resolved)
    settings.setValue(f"last_{prefix}_pos", norm)
    return norm


def load_last_position(settings, prefix: str, path: str | Path | None) -> float:
    """Вернуть сохранённую секунду, только если открывается тот же последний файл."""
    if not path:
        return 0.0
    saved_path = settings.value(f"last_{prefix}_path", "", type=str)
    if not _same_path(saved_path, path):
        return 0.0
    try:
        val = float(settings.value(f"last_{prefix}_pos", 0.0))
    except (TypeError, ValueError):
        return 0.0
    return val if val >= MIN_RESUME_SECONDS else 0.0


class VideoQueueStore:
    """Хранилище именованных веток очереди в QSettings."""

    def __init__(self, settings) -> None:
        self.settings = settings
        self._active_id: str | None = None
        self._branches: list[dict] = []
        self.load()

    def load(self) -> None:
        raw = self.settings.value(_SETTINGS_KEY, "", type=str)
        data: dict | None = None
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    data = parsed
            except (ValueError, TypeError):
                data = None

        branches: list[dict] = []
        active_id: str | None = None
        if data is not None:
            raw_active = data.get("active_id")
            active_id = str(raw_active) if isinstance(raw_active, str) and raw_active else None
            raw_branches = data.get("branches")
            if isinstance(raw_branches, list):
                for entry in raw_branches:
                    norm = self._normalize_branch(entry)
                    if norm is not None:
                        branches.append(norm)
        else:
            legacy = self.settings.value(_LEGACY_KEY, [], type=list)
            legacy_items = [p for p in legacy if isinstance(p, str) and p]
            if legacy_items:
                branches.append(self._make_branch("Watch Later", legacy_items))

        if active_id and not any(b["id"] == active_id for b in branches):
            active_id = None
        self._branches = branches
        self._active_id = active_id

    def save(self) -> None:
        payload = {
            "active_id": self._active_id,
            "branches": [
                {
                    "id": b["id"],
                    "name": b["name"],
                    "items": list(b["items"]),
                    "current_index": int(b["current_index"]),
                    "position": round(max(0.0, float(b.get("position", 0.0) or 0.0)), 1),
                }
                for b in self._branches
            ],
        }
        self.settings.setValue(_SETTINGS_KEY, json.dumps(payload, ensure_ascii=False))
        self.settings.sync()

    @staticmethod
    def _make_branch(
        name: str,
        items: list[str] | None = None,
        current_index: int = 0,
        position: float = 0.0,
    ) -> dict:
        clean_items = [p for p in (items or []) if isinstance(p, str) and p]
        idx = max(0, min(int(current_index), len(clean_items) - 1)) if clean_items else 0
        pos = round(max(0.0, float(position or 0.0)), 1) if clean_items else 0.0
        return {
            "id": uuid.uuid4().hex[:12],
            "name": name.strip() or "Queue",
            "items": clean_items,
            "current_index": idx,
            "position": pos,
        }

    @classmethod
    def _normalize_branch(cls, entry) -> dict | None:
        if not isinstance(entry, dict):
            return None
        bid = entry.get("id")
        name = entry.get("name")
        if not isinstance(bid, str) or not bid:
            bid = uuid.uuid4().hex[:12]
        if not isinstance(name, str) or not name.strip():
            name = "Queue"
        raw_items = entry.get("items")
        items = [p for p in raw_items if isinstance(p, str) and p] if isinstance(raw_items, list) else []
        raw_idx = entry.get("current_index", 0)
        idx = raw_idx if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) else 0
        idx = max(0, min(idx, len(items) - 1)) if items else 0
        raw_pos = entry.get("position", 0.0)
        try:
            pos = round(max(0.0, float(raw_pos)), 1) if items and not isinstance(raw_pos, bool) else 0.0
        except (TypeError, ValueError):
            pos = 0.0
        return {"id": bid, "name": name.strip(), "items": items, "current_index": idx, "position": pos}

    def branches(self) -> list[dict]:
        return self._branches

    def active_id(self) -> str | None:
        return self._active_id

    def get_branch(self, branch_id: str | None) -> dict | None:
        if not branch_id:
            return None
        for b in self._branches:
            if b["id"] == branch_id:
                return b
        return None

    def active_branch(self) -> dict | None:
        return self.get_branch(self._active_id)

    def create_branch(self, name: str, items: list[str] | None = None) -> dict:
        branch = self._make_branch(name, items)
        self._branches.append(branch)
        self.save()
        return branch

    def rename_branch(self, branch_id: str, name: str) -> bool:
        b = self.get_branch(branch_id)
        clean = name.strip()
        if b is None or not clean:
            return False
        b["name"] = clean
        self.save()
        return True

    def delete_branch(self, branch_id: str) -> bool:
        before = len(self._branches)
        self._branches = [b for b in self._branches if b["id"] != branch_id]
        if len(self._branches) == before:
            return False
        if self._active_id == branch_id:
            self._active_id = None
        self.save()
        return True

    def set_items(self, branch_id: str, items: list[str], current_index: int | None = None) -> None:
        b = self.get_branch(branch_id)
        if b is None:
            return
        old_cur = b["items"][b["current_index"]] if 0 <= b["current_index"] < len(b["items"]) else None
        clean = [p for p in items if isinstance(p, str) and p]
        b["items"] = clean
        idx = b["current_index"] if current_index is None else int(current_index)
        new_idx = max(0, min(idx, len(clean) - 1)) if clean else 0
        b["current_index"] = new_idx
        new_cur = clean[new_idx] if clean else None
        if not _same_path(old_cur, new_cur):
            b["position"] = 0.0
        self.save()

    def add_items(self, branch_id: str, paths: list[str]) -> int:
        b = self.get_branch(branch_id)
        if b is None:
            return 0
        added = [p for p in paths if isinstance(p, str) and p]
        if not added:
            return 0
        b["items"].extend(added)
        if b["current_index"] >= len(b["items"]):
            b["current_index"] = max(0, len(b["items"]) - 1)
        self.save()
        return len(added)

    def set_active(
        self,
        branch_id: str | None,
        current_index: int | None = None,
        *,
        position: float | None = None,
    ) -> None:
        if branch_id is None:
            self._active_id = None
            self.save()
            return
        b = self.get_branch(branch_id)
        if b is None:
            self._active_id = None
            self.save()
            return
        self._active_id = branch_id
        if current_index is not None and b["items"]:
            new_idx = max(0, min(int(current_index), len(b["items"]) - 1))
            if b["current_index"] != new_idx:
                b["current_index"] = new_idx
                b["position"] = 0.0
        if position is not None:
            b["position"] = round(max(0.0, float(position)), 1)
        self.save()

    def update_active_index(self, index: int) -> None:
        b = self.active_branch()
        if b is None or not b["items"]:
            return
        clamped = max(0, min(int(index), len(b["items"]) - 1))
        if b["current_index"] != clamped:
            b["current_index"] = clamped
            b["position"] = 0.0
            self.save()

    def update_active_position(self, position: float) -> None:
        b = self.active_branch()
        if b is None or not b["items"]:
            return
        clamped = round(max(0.0, float(position)), 1)
        if b.get("position", 0.0) != clamped:
            b["position"] = clamped
            self.save()

    def leave_active(self) -> bool:
        if self._active_id is None:
            return False
        self._active_id = None
        self.save()
        return True
