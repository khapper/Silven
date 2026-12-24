"""Фоновая очередь задач обработки областей и контракты запросов."""
from __future__ import annotations

import atexit
import logging
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event, Lock
from typing import Protocol

from PySide6.QtCore import QPoint, QPointF
from PySide6.QtGui import QImage

_WORKERS_LOCK = Lock()
_WORKERS: ThreadPoolExecutor | None = None


def _get_workers() -> ThreadPoolExecutor:
    """Лениво создать пул фоновых потоков для операций областей."""
    global _WORKERS
    with _WORKERS_LOCK:
        if _WORKERS is None:
            _WORKERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="photo-region")
        return _WORKERS


def shutdown_workers(*, wait: bool = False) -> None:
    """Аккуратно остановить пул фоновых потоков областей (вызывается при выходе процесса)."""
    global _WORKERS
    with _WORKERS_LOCK:
        pool, _WORKERS = _WORKERS, None
    if pool is not None:
        pool.shutdown(wait=wait, cancel_futures=True)


atexit.register(shutdown_workers)


class ColorEraseOperation(Protocol):
    def __call__(
        self, image: QImage, seed: QPoint, tolerance: int, *, cancel: Event | None = None,
    ) -> QImage: ...


@dataclass(frozen=True, eq=False)
class _RegionRequest:
    image_key: int
    tool: str
    layer: str
    segment: tuple[QPointF, QPointF] | None = None


class RegionJobRunner:
    """Управляет одной активной фоновой задачей для RegionTools с отменой и защитой от устаревания."""

    def __init__(self, owner) -> None:
        self._owner_ref = weakref.ref(owner)
        self.request: _RegionRequest | None = None
        self.job = None
        self._cancel: Event | None = None

    def cancel(self) -> None:
        self.request = None
        if self._cancel is not None:
            self._cancel.set()
            self._cancel = None
        if self.job is not None:
            self.job.cancel()
        self.job = None

    def submit(self, source: QImage, tool: str, layer: str, operation, *args, segment=None) -> _RegionRequest:
        self.cancel()
        request = _RegionRequest(source.cacheKey(), tool, layer, segment)
        self.request = request
        self._cancel = Event()
        self.job = _get_workers().submit(operation, QImage(source), *args, cancel=self._cancel)
        owner_ref = self._owner_ref

        def finish(future):
            if future.cancelled():
                return
            try:
                result = future.result()
            except Exception:
                logging.getLogger(__name__).exception("Photo region operation failed")
                result = QImage()
            controller = owner_ref()
            if controller is not None:
                try:
                    controller._finished.emit(request, result)
                except RuntimeError:
                    pass

        self.job.add_done_callback(finish)
        return request

    def accept(self, request: _RegionRequest) -> bool:
        if request is not self.request:
            return False
        self.request = None
        self.job = None
        self._cancel = None
        return True
