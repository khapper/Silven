"""Модель очереди/плейлиста, сохранение порядка папки и фоновый индексатор тегов аудиоплеера."""
from __future__ import annotations

import json
import os
import random
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any, Callable, Protocol

from ..audiotags import AudioTags, read_audio_tags
from ..media import find_ffmpeg
from ..paths import LIB_DIR
from .tag_cache import TrackCache, signature


def _norm_path_key(path: Path | str) -> str:
    """Нормализовать путь для сопоставления в шафле без падения на OSError."""
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except OSError:
        return os.path.normcase(str(path))


class SettingsStore(Protocol):
    """Минимальный интерфейс хранилища настроек (совместим с QSettings)."""

    def value(self, key: str, default: Any = None) -> Any: ...
    def setValue(self, key: str, value: Any) -> None: ...
    def sync(self) -> None: ...


def playlist_key(tracks: list[Path]) -> str | None:
    """Вернуть нормализованный путь общей папки треков или None для разнородного списка."""
    if not tracks:
        return None
    first_dir = os.path.normcase(str(tracks[0].parent.resolve()))
    if all(os.path.normcase(str(p.parent.resolve())) == first_dir for p in tracks):
        return first_dir
    return None


def load_orders_map(settings: SettingsStore | None) -> dict[str, list[str]]:
    """Прочитать карту сохранённых пользовательских порядков папок из настроек."""
    if settings is None:
        return {}
    raw = settings.value("audio_custom_orders", "")
    if not raw:
        return {}
    try:
        data = json.loads(str(raw))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def apply_saved_order(tracks: list[Path], settings: SettingsStore | None) -> list[Path]:
    """Упорядочить треки папки по сохранённому пользователем порядку (новые — в конец)."""
    key = playlist_key(tracks)
    if not key or len(tracks) <= 1:
        return list(tracks)
    saved = load_orders_map(settings).get(key)
    if not isinstance(saved, list) or not saved:
        return list(tracks)
    by_name = {os.path.normcase(p.name): p for p in tracks}
    ordered: list[Path] = []
    used: set[str] = set()
    for name in saved:
        nk = os.path.normcase(str(name))
        p = by_name.get(nk)
        if p is not None and nk not in used:
            ordered.append(p)
            used.add(nk)
    for p in tracks:
        nk = os.path.normcase(p.name)
        if nk not in used:
            ordered.append(p)
            used.add(nk)
    return ordered


def save_custom_order(tracks: list[Path], settings: SettingsStore | None) -> None:
    """Сохранить пользовательский порядок треков (до шафла) для текущей папки."""
    if settings is None:
        return
    key = playlist_key(tracks)
    if not key or not tracks:
        return
    data = load_orders_map(settings)
    data[key] = [p.name for p in tracks]
    settings.setValue("audio_custom_orders", json.dumps(data, ensure_ascii=False))
    settings.sync()


def index_text_tags(executor, paths, *, schedule, active, apply_batch, disk: TrackCache | None = None) -> Future:
    """Передаём готовые теги в поток интерфейса, не дожидаясь последнего файла."""
    ready = SimpleQueue()

    generation = disk.manager.generation("tags") if disk else 0

    def worker():
        # Сначала отдаём попадания даже при медленном или новом файле в начале очереди.
        missing = []
        for offset in range(0, len(paths), 128):
            if not active():
                return
            group = paths[offset:offset + 128]
            hits = disk.lookup(group) if disk else {}
            for path in group:
                if path in hits:
                    ready.put((path, hits[path]))
                else:
                    missing.append(path)
        pending = []
        for path in missing:
            if not active():
                break
            stamp = signature(path) if disk else None
            try:
                tags = read_audio_tags(path, ffmpeg=None, include_folder_cover=False, include_cover=False)
            except (OSError, ValueError, OverflowError):
                continue
            ready.put((path, tags))
            if disk and stamp:
                pending.append((path, stamp, tags))
                if len(pending) >= 64:
                    disk.save(pending, generation)
                    pending.clear()
        if disk and pending:
            disk.save(pending, generation)

    future = executor.submit(worker)

    def poll():
        if not active():
            return
        done = future.done()
        batch = {}
        while True:
            try:
                path, tags = ready.get_nowait()
            except Empty:
                break
            batch[path] = tags
        if batch:
            apply_batch(batch)
        if not done and schedule is not None:
            schedule(180 if batch else 40, poll)

    if schedule is None:
        future.add_done_callback(lambda _: poll())
    else:
        schedule(8, poll)
    return future


class AudioPlaylist:
    """Очередь треков, шафл, ручная сортировка папки и фоновая индексация тегов/обложек."""

    def __init__(
        self,
        *,
        settings: SettingsStore | None = None,
        lib_dir: Path | None = None,
        schedule_fn: Callable[[int, Callable[[], None]], None] | None = None,
        executor: ThreadPoolExecutor | None = None,
        disk_tags: TrackCache | None = None,
    ):
        self._settings = settings
        self.disk_tags = disk_tags
        self._lib_dir = Path(lib_dir) if lib_dir is not None else LIB_DIR
        self._schedule = schedule_fn
        self._owns_executor = executor is None
        self._executor = executor if executor is not None else ThreadPoolExecutor(max_workers=2)

        self.ordered_queue: list[Path] = []
        self._preserve_order = False
        self._playlist_file: Path | None = None
        self._playlist_folder: Path | None = None
        self.queue: list[Path] = []
        self.shuffle_enabled = False
        self.index = -1
        self.current_path: Path | None = None
        self.tag_cache: dict[Path, AudioTags] = {}

        self._queued_request_id = 0
        self._index_gen = 0
        self._scan_gen = 0
        self._closing = False

    def has_tracks(self) -> bool:
        """Есть ли в очереди хотя бы один трек."""
        return bool(self.queue)

    def source_key(self) -> str:
        if self._playlist_file is not None:
            return f"m3u:{os.path.normcase(str(self._playlist_file))}"
        if self._playlist_folder is not None:
            return f"dir:{os.path.normcase(str(self._playlist_folder))}"
        return ""

    def load_tracks(self, tracks: list[Path], start_index: int = 0, *,
                    preserve_order: bool = False, playlist_file: Path | None = None,
                    playlist_folder: Path | None = None) -> int:
        """Загрузить список треков с учётом сохранённого порядка и шафла; вернуть стартовый индекс."""
        chosen_path = tracks[max(0, min(start_index, len(tracks) - 1))] if tracks else None
        ordered = list(tracks) if preserve_order else apply_saved_order(tracks, self._settings)
        self.ordered_queue = list(ordered)
        self._preserve_order = preserve_order
        self._playlist_file = playlist_file
        self._playlist_folder = playlist_folder
        self.queue = list(ordered)
        self._index_gen += 1
        self.tag_cache.clear()
        self.clear_current_track()
        if not self.queue:
            return -1
        chosen = self.queue.index(chosen_path) if chosen_path in self.queue else 0
        if self.shuffle_enabled and len(self.queue) > 1:
            self.rebuild_shuffled_queue(anchor=self.queue[chosen])
            chosen = 0
        return chosen

    def append_tracks(self, paths: list[Path]) -> list[Path]:
        in_ordered = set(self.ordered_queue)
        in_queue = set(self.queue)
        added = []
        for path in paths:
            if path not in in_ordered:
                in_ordered.add(path)
                self.ordered_queue.append(path)
            if path not in in_queue:
                in_queue.add(path)
                self.queue.append(path)
                added.append(path)
        if added:
            self._preserve_order = True
        return added

    def set_shuffle_for_load(self, enabled: bool) -> None:
        """Выбрать режим следующей загрузки, не перемешивая уходящую очередь."""
        self.shuffle_enabled = bool(enabled)

    def restore_shuffle_order(self, saved_paths: list, target_track: Path | None) -> int | None:
        """Вернуть сохранённый порядок, дописав новые треки в конец."""
        by_key = {_norm_path_key(p): p for p in self.ordered_queue}
        restored: list[Path] = []
        seen: set[str] = set()
        for item in saved_paths:
            if not isinstance(item, str) or not item:
                continue
            key = _norm_path_key(item)
            if key in by_key and key not in seen:
                seen.add(key)
                restored.append(by_key[key])
        if not restored:
            return None
        for p in self.ordered_queue:
            key = _norm_path_key(p)
            if key not in seen:
                seen.add(key)
                restored.append(p)
        self.queue = restored
        if target_track is not None:
            tkey = _norm_path_key(target_track)
            for idx, p in enumerate(restored):
                if _norm_path_key(p) == tkey:
                    return idx
        return 0

    def restore_removed_tracks(self, queue: list[Path], ordered: list[Path]) -> bool:
        """Восстановить очередь после удаления и сохранить текущий трек, если он ещё есть."""
        self.queue, self.ordered_queue = queue, ordered
        if self.current_path is None or self.current_path not in self.queue:
            return False
        self.index = self.queue.index(self.current_path)
        return True

    def rebuild_shuffled_queue(self, anchor: Path | None = None) -> None:
        """Перемешать очередь, оставив anchor первым (если передан и есть в очереди)."""
        if anchor is not None and anchor in self.ordered_queue:
            rest = [p for p in self.ordered_queue if p != anchor]
            random.shuffle(rest)
            self.queue = [anchor, *rest]
        else:
            self.queue = list(self.ordered_queue)
            random.shuffle(self.queue)

    def toggle_shuffle(self, on: bool) -> None:
        """Включить или выключить перемешивание с сохранением текущего трека."""
        self.shuffle_enabled = bool(on)
        cur = self.current_path
        if self.shuffle_enabled:
            self.rebuild_shuffled_queue(anchor=cur)
        else:
            self.queue = list(self.ordered_queue)
        if cur is not None and cur in self.queue:
            self.index = self.queue.index(cur)

    def reorder_from_indices(self, order: list[int]) -> bool:
        """Применить новый порядок треков после перетаскивания (в шафле временно, без правки дефолтного)."""
        if not self.queue or len(order) != len(self.queue):
            return False
        seen: set[int] = set()
        valid: list[int] = []
        for idx in order:
            if 0 <= idx < len(self.queue) and idx not in seen:
                seen.add(idx)
                valid.append(idx)
        for idx in range(len(self.queue)):
            if idx not in seen:
                valid.append(idx)
        reordered = [self.queue[i] for i in valid]
        if self.shuffle_enabled:
            self.queue = reordered
            if self.current_path is not None and self.current_path in self.queue:
                self.index = self.queue.index(self.current_path)
            return True
        self.ordered_queue = reordered
        self.queue = list(reordered)
        if self.current_path is not None and self.current_path in self.queue:
            self.index = self.queue.index(self.current_path)
        if not self._preserve_order:
            save_custom_order(self.ordered_queue, self._settings)
        return True

    def move_in_default_order(
        self,
        queue_idx: int,
        *,
        target_pos: int | None = None,
        delta: int | None = None,
    ) -> bool:
        """Переместить трек в дефолтном порядке (до шафла) и сохранить порядок папки на диск."""
        if not (0 <= queue_idx < len(self.queue)) or not self.ordered_queue:
            return False
        path = self.queue[queue_idx]
        if path not in self.ordered_queue:
            return False
        cur_pos = self.ordered_queue.index(path)
        if target_pos is not None:
            new_pos = (
                len(self.ordered_queue) - 1
                if target_pos < 0
                else max(0, min(target_pos, len(self.ordered_queue) - 1))
            )
        elif delta is not None:
            new_pos = max(0, min(cur_pos + delta, len(self.ordered_queue) - 1))
        else:
            return False
        if new_pos == cur_pos:
            return False
        self.ordered_queue.pop(cur_pos)
        self.ordered_queue.insert(new_pos, path)
        if not self.shuffle_enabled:
            self.queue = list(self.ordered_queue)
            if self.current_path is not None and self.current_path in self.queue:
                self.index = self.queue.index(self.current_path)
        if not self._preserve_order:
            save_custom_order(self.ordered_queue, self._settings)
        return True

    def play_next_in_queue(self, queue_idx: int) -> bool:
        """Поставить трек queue_idx сразу после текущего в активной очереди."""
        if not (0 <= queue_idx < len(self.queue)) or len(self.queue) <= 1:
            return False
        cur = self.index
        if not (0 <= cur < len(self.queue)):
            return False
        if queue_idx == cur or queue_idx == cur + 1:
            return False
        return self.play_next_many([queue_idx])

    def play_next_many(self, indices):
        if not 0 <= self.index < len(self.queue):
            return False
        selected = {i for i in indices if 0 <= i < len(self.queue) and i != self.index}
        rest = [i for i in range(len(self.queue)) if i not in selected]
        after = rest.index(self.index) + 1
        order = rest[:after] + sorted(selected) + rest[after:]
        if order == list(range(len(self.queue))):
            return False
        return self.reorder_from_indices(order)

    def remove_from_queue(self, queue_idx: int) -> tuple[bool, bool]:
        """Удалить трек из активной очереди и вернуть (удалён, был_ли_текущим)."""
        if not (0 <= queue_idx < len(self.queue)):
            return False, False
        return self.remove_rows({queue_idx})

    def remove_rows(self, indices):
        rows = set(indices).intersection(range(len(self.queue)))
        if not rows:
            return False, False
        was_current = self.index in rows
        next_index = self.index - sum(i < self.index for i in rows)
        remaining = [p for i, p in enumerate(self.queue) if i not in rows]
        # В перемешанной очереди исходный порядок и его теги сохраняются.
        if not self.shuffle_enabled:
            for path in set(self.queue).difference(remaining):
                self.tag_cache.pop(path, None)
            self.ordered_queue[:] = remaining
        self.queue[:] = remaining
        self.index = next_index % len(remaining) if remaining and next_index >= 0 else -1
        self.current_path = self.queue[self.index] if self.index >= 0 else None
        return True, was_current

    def select_index(self, idx: int) -> Path | None:
        """Выбрать трек по индексу текущей очереди и запомнить позицию папки-плейлиста."""
        if not (0 <= idx < len(self.queue)):
            return None
        self.index = idx
        self.current_path = self.queue[idx]
        self.remember_current_track()
        return self.current_path

    def step_index(self, delta: int) -> int | None:
        """Вычислить циклический индекс следующего/предыдущего трека."""
        if not self.queue:
            return None
        if self.index < 0:
            return 0 if delta >= 0 else len(self.queue) - 1
        return (self.index + delta) % len(self.queue)

    def clear_current_track(self) -> None:
        self.index = -1
        self.current_path = None
        self._queued_request_id += 1

    def remember_current_track(self) -> None:
        """Сохранить последний игравший трек (для RECENT хаба и восстановления папки-плейлиста)."""
        if self._settings is None or self.current_path is None:
            return
        if self.current_path.is_file():
            self._settings.setValue("audio_last_file", str(self.current_path))
        if self._playlist_file is not None:
            if str(self._playlist_file) == self._settings.value("audio_playlist_file"):
                self._settings.setValue("audio_playlist_file_track", str(self.current_path))
            return
        if self._preserve_order:
            return
        saved_dir = self._settings.value("audio_playlist_dir")
        if saved_dir and (self._playlist_folder or self.current_path.parent) == Path(str(saved_dir)):
            self._settings.setValue("audio_playlist_track", str(self.current_path))

    def _watch_future(self, fut: Future, delay_ms: int, poll_ms: int, on_done: Callable[[Future], None]) -> None:
        if self._schedule is None:
            fut.add_done_callback(on_done)
            return

        def poll() -> None:
            if self._closing:
                return
            if not fut.done():
                self._schedule(poll_ms, poll)
                return
            on_done(fut)

        self._schedule(delay_ms, poll)

    def check_files(self, paths, on_ready, *, explicit=False):
        paths = tuple(paths)
        self._scan_gen += 1
        gen = self._scan_gen

        def scan():
            missing = set()
            for path in paths:
                if self._closing or (not explicit and gen != self._scan_gen):
                    return None
                if not path.is_file():
                    missing.add(path)
            return missing

        def finish(done):
            if self._closing or done.cancelled():
                return
            missing = done.result()
            if missing is not None and (explicit or gen == self._scan_gen):
                on_ready(missing)

        self._watch_future(self._executor.submit(scan), 30, 80, finish)

    def index_queue_tags(
        self,
        paths: list[Path],
        *,
        on_ready: Callable[[set[Path]], None] | None = None,
    ) -> Future | None:
        """Быстро проиндексировать только текстовые теги всей очереди в фоне (0 байт обложек в кэше)."""
        self._index_gen += 1
        gen = self._index_gen
        missing = [p for p in paths if p not in self.tag_cache]
        if not missing:
            return None

        def apply_batch(batch):
            present = set(self.ordered_queue)
            added = (batch.keys() & present) - self.tag_cache.keys()
            for path in added:
                self.tag_cache[path] = batch[path]
            if added and on_ready is not None:
                on_ready(added)

        return index_text_tags(
            self._executor, missing, schedule=self._schedule,
            active=lambda: not self._closing and gen == self._index_gen,
            apply_batch=apply_batch, disk=self.disk_tags,
        )

    def update_tags(self, path: Path, tags: AudioTags) -> None:
        """Принять свежие теги и отменить ожидающий результат чтения текущего трека."""
        prev = self.tag_cache.get(path)
        if tags.duration <= 0.0 and prev is not None and prev.duration > 0.0:
            tags.duration = prev.duration
        if path == self.current_path:
            self._queued_request_id += 1
            # Полную обложку в кэше держим только для текущего трека.
            for previous_path, previous_tags in self.tag_cache.items():
                if previous_path != path:
                    previous_tags.cover_bytes = None
        self.tag_cache[path] = tags

    def request_tags_and_cover(
        self,
        path: Path,
        *,
        on_loaded: Callable[..., None] | None = None,
        transform: Callable[[AudioTags], Any] | None = None,
        known_tags: AudioTags | None = None,
    ) -> Future:
        """Прочитать полные теги и обложку текущего трека в фоне, освободив старые полные обложки.

        После правки ``known_tags`` позволяет подготовить обложку без повторного чтения файла.
        Необязательный ``transform(tags)`` выполняется в том же фоновом потоке (например,
        для декодирования QImage и расчёта акцентного цвета без нагрузки на GUI-поток).
        """
        self._queued_request_id += 1
        req_id = self._queued_request_id
        ff = find_ffmpeg(self._lib_dir) if known_tags is None else None

        def worker() -> tuple[AudioTags, Any]:
            if self._closing or req_id != self._queued_request_id:
                return AudioTags(), None
            tags = known_tags
            if tags is None:
                disk = self.disk_tags
                generation = disk.manager.generation("tags") if disk else 0
                stamp = signature(path) if disk else None
                tags = read_audio_tags(path, ffmpeg=ff)
                if disk and stamp:
                    disk.save([(path, stamp, tags)], generation, full=True)
            if self._closing or req_id != self._queued_request_id:
                return tags, None
            extra = transform(tags) if transform is not None else None
            return tags, extra

        def finish(done_fut: Future) -> None:
            if self._closing or req_id != self._queued_request_id or self.current_path != path:
                return
            try:
                tags, extra = done_fut.result()
            except Exception:
                tags, extra = known_tags or AudioTags(), None
            if known_tags is None:
                self.update_tags(path, tags)
            if on_loaded is not None:
                if transform is not None:
                    on_loaded(path, tags, extra)
                else:
                    on_loaded(path, tags)

        fut = self._executor.submit(worker)
        self._watch_future(fut, 0, 25, finish)
        return fut

    def shutdown(self) -> None:
        """Остановить фоновый индексатор тегов при закрытии окна."""
        self._closing = True
        if self._owns_executor:
            self._executor.shutdown(wait=False, cancel_futures=True)
