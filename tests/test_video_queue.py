"""Тесты именованных веток видео-очереди и их переключения."""
from __future__ import annotations

import pytest

from silven.window.queue_store import VideoQueueStore
from silven.resume import (
    load_last_position,
    normalize_resume_position,
    save_last_position,
)

pytestmark = pytest.mark.no_qt


class _MemorySettings:
    def __init__(self, initial: dict | None = None):
        self._data = dict(initial or {})

    def value(self, key: str, default=None, type=None):
        val = self._data.get(key, default)
        if type is not None and val is not None and not isinstance(val, type):
            return default
        return val

    def setValue(self, key: str, val) -> None:
        self._data[key] = val

    def sync(self) -> None:
        pass


def test_video_queue_store_branches_resume_and_leave():
    """Ветки сохраняют свой current_index, выход из очереди не удаляет ветки."""
    s = _MemorySettings()
    store = VideoQueueStore(s)
    b1 = store.create_branch("Anime", ["ep1.mp4", "ep2.mp4", "ep3.mp4"])
    b2 = store.create_branch("Movies", ["m1.mp4", "m2.mp4"])

    store.set_active(b1["id"], 1)
    assert store.active_id() == b1["id"]
    assert store.active_branch()["current_index"] == 1

    store.update_active_index(2)
    assert store.get_branch(b1["id"])["current_index"] == 2

    # Выход из очереди сбрасывает active_id, но сохраняет обе ветки и прогресс в них
    assert store.leave_active() is True
    assert store.active_id() is None
    assert store.get_branch(b1["id"])["current_index"] == 2
    assert len(store.branches()) == 2

    # Перезагрузка из настроек сохраняет всё
    reloaded = VideoQueueStore(s)
    assert reloaded.active_id() is None
    assert reloaded.get_branch(b1["id"])["current_index"] == 2
    assert reloaded.rename_branch(b2["id"], "Sci-Fi") is True
    assert reloaded.get_branch(b2["id"])["name"] == "Sci-Fi"


def test_video_queue_store_migrates_legacy_list():
    """Старый плоский ключ video_queue мигрирует в ветку Watch Later."""
    s = _MemorySettings({"video_queue": ["a.mp4", "b.mp4"]})
    store = VideoQueueStore(s)
    branches = store.branches()
    assert len(branches) == 1
    assert branches[0]["name"] == "Watch Later"
    assert branches[0]["items"] == ["a.mp4", "b.mp4"]
    assert branches[0]["current_index"] == 0


def test_video_queue_store_handles_corrupted_json_shapes():
    """Повреждённые структуры (branches: null, items: null, bool index) не роняют загрузку."""
    s = _MemorySettings(
        {
            "video_queues": '{"active_id": "x", "branches": null}',
        }
    )
    store = VideoQueueStore(s)
    assert store.branches() == []
    assert store.active_id() is None

    s2 = _MemorySettings(
        {
            "video_queues": '{"active_id": "b1", "branches": [{"id": "b1", "name": "S", "items": null, "current_index": true}, "bad"]}',
        }
    )
    store2 = VideoQueueStore(s2)
    assert len(store2.branches()) == 1
    assert store2.branches()[0]["items"] == []
    assert store2.branches()[0]["current_index"] == 0


def test_video_queue_branch_position_resume_and_reset():
    """Ветка сохраняет секунду остановки, сбрасывает при смене трека и восстанавливает после перезагрузки."""
    s = _MemorySettings()
    store = VideoQueueStore(s)
    b1 = store.create_branch("Series", ["ep1.mp4", "ep2.mp4", "ep3.mp4"])
    store.set_active(b1["id"], 1)
    store.update_active_position(142.4)
    assert store.get_branch(b1["id"])["position"] == 142.4

    # Выход из очереди сохраняет секунду в ветке
    store.leave_active()
    reloaded = VideoQueueStore(s)
    assert reloaded.get_branch(b1["id"])["position"] == 142.4

    # Возврат на тот же индекс не затирает позицию, а переключение на другую серию сбрасывает
    reloaded.set_active(b1["id"], 1)
    assert reloaded.active_branch()["position"] == 142.4
    reloaded.update_active_index(2)
    assert reloaded.active_branch()["position"] == 0.0


def test_last_file_position_keeps_only_last_file_with_thresholds(tmp_path):
    """Запоминается только последний файл, начало/конец/короткие ролики сбрасываются."""
    assert normalize_resume_position(1.5, 120.0) == 0.0
    assert normalize_resume_position(5.0, 6.0) == 0.0
    assert normalize_resume_position(97.0, 100.0) == 0.0
    assert normalize_resume_position(45.26, 120.0) == 45.3

    s = _MemorySettings()
    f1 = tmp_path / "movie1.mp4"
    f2 = tmp_path / "movie2.mp4"
    save_last_position(s, "video", f1, 83.4, 300.0)
    assert load_last_position(s, "video", f1) == 83.4
    assert load_last_position(s, "video", f2) == 0.0

    # Открыли другой файл — старый перезаписался
    save_last_position(s, "video", f2, 12.0, 120.0)
    assert load_last_position(s, "video", f1) == 0.0
    assert load_last_position(s, "video", f2) == 12.0


def test_pip_sizing_preserves_aspect_and_anchors():
    """PiP-ресайз сохраняет пропорции 16:9 и удерживает противоположный край на месте."""
    from silven.window.common import calc_pip_size, snap_pip_sizing_rect

    w, h = calc_pip_size(560, 200, 16 / 9, min_w=280, min_h=160, max_w=1200, max_h=800, pad=12)
    assert (w, h) == (560, round((560 - 12) * 9 / 16) + 12)

    # Тянем левый верхний угол (edge=4): правый нижний угол (500, 400) остаётся неподвижным
    nl, nt, nr, nb = snap_pip_sizing_rect(
        (0, 100, 500, 400), 4, 16 / 9, min_w=280, min_h=160, max_w=1200, max_h=800, pad=12,
    )
    assert (nr, nb) == (500, 400)
    assert nr - nl == 500
    assert nb - nt == round((500 - 12) * 9 / 16) + 12

    # Тянем нижний край (edge=6): верхний левый угол (100, 50) остаётся неподвижным
    nl2, nt2, nr2, nb2 = snap_pip_sizing_rect(
        (100, 50, 400, 350), 6, 16 / 9, min_w=280, min_h=160, max_w=1200, max_h=800, pad=12,
    )
    assert (nl2, nt2) == (100, 50)
    assert nb2 - nt2 == 300
    assert nr2 - nl2 == round((300 - 12) * 16 / 9) + 12
