"""Миниатюры кадров (для точек начала/конца и превью кадрирования).

ffmpeg достаёт один кадр в фоне и отдаёт его PNG-картинкой. Запросы идут по одному;
если пока ffmpeg работал пришли новые запросы для того же «места» (например,
пользователь жмёт ‹ › по кадру), выполняется только последний.
"""
from __future__ import annotations

import subprocess
import sys
import threading
from collections import OrderedDict

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

THUMB_WIDTH = 240  # с запасом для экранов с увеличением


class Thumbnailer(QObject):
    ready = Signal(str, QImage)  # слот («in», «out», «crop»), картинка
    preview_ready = Signal(str, float, QImage)  # путь и время для проверки после доставки в GUI

    def __init__(self, parent=None):
        super().__init__(parent)
        self.ffmpeg: str | None = None
        self._cache: OrderedDict[tuple, QImage] = OrderedDict()
        self._pending: dict[str, tuple] = {}
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None  # ffmpeg, который сейчас достаёт кадр
        self._latest_key: dict[str, tuple] = {}
        self._generation = 0
        self._active_gen: int | None = None
        self._stop = False
        self._event = threading.Event()
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def request(self, slot: str, path: str, seconds: float):
        key = (path, round(max(seconds, 0.0), 3))
        with self._lock:  # кэш пополняется из фонового потока
            self._latest_key[slot] = key
            img = self._cache.get(key)
            if img is None:
                self._pending[slot] = key
                self._event.set()
            else:
                self._pending.pop(slot, None)
        if img is not None:
            self._deliver(slot, key, img)

    def _deliver(self, slot: str, key: tuple, img: QImage | None):
        if slot == "hover":
            # Пустой результат тоже снимает ожидание следующего кадра.
            self.preview_ready.emit(*key, img if img is not None else QImage())
        elif img is not None:
            self.ready.emit(slot, img)

    def cancel_running(self):
        """Забыть очередь и остановить ffmpeg, который сейчас достаёт кадр: он держит
        видеофайл открытым (мешает замене оригинала). Возвращается, когда воркер
        освободил текущий файл."""
        with self._lock:
            self._generation += 1
            self._pending.clear()
            proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        self._idle_event.wait(timeout=2.0)

    def clear(self):
        with self._lock:
            self._generation += 1
            self._pending.clear()
            self._latest_key.clear()
            self._cache.clear()

    def shutdown(self):
        self._stop = True
        self.cancel_running()
        self._event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _worker(self):
        while not self._stop:
            self._event.wait()
            if self._stop:
                return
            with self._lock:
                if not self._pending:
                    self._event.clear()
                    continue
                # Превью под мышью не должно задерживать очередь монтажных карточек.
                slot = next((s for s in self._pending if s != "hover"), "hover")
                key = self._pending.pop(slot)
                generation = self._generation
                cached = self._cache.get(key)
                if cached is None:
                    self._active_gen = generation
                    self._idle_event.clear()
            if cached is None:
                try:
                    img = self._extract(*key)
                finally:
                    with self._lock:
                        self._active_gen = None
                    self._idle_event.set()
            else:
                img = cached
            if self._stop:
                continue
            with self._lock:
                if generation != self._generation:
                    continue
                if cached is None and img is not None:
                    self._cache[key] = img
                    while len(self._cache) > 64:
                        self._cache.popitem(last=False)
                is_current = self._latest_key.get(slot) == key
            if not is_current:
                continue
            try:
                self._deliver(slot, key, img)
            except RuntimeError:  # программа закрывается
                return

    def _extract(self, path: str, seconds: float) -> QImage | None:
        if not self.ffmpeg:
            return None
        with self._lock:
            expected_gen = self._active_gen
            if self._stop or (expected_gen is not None and self._generation != expected_gen):
                return None
        cmd = [self.ffmpeg, "-v", "error", "-nostdin", "-threads", "1",
               "-skip_loop_filter", "all", "-flags2", "+fast",
               "-ss", f"{seconds:.3f}", "-i", path,
               "-an", "-sn", "-dn", "-frames:v", "1", "-vf", f"scale={THUMB_WIDTH}:-2",
               "-f", "image2pipe", "-c:v", "png", "-"]
        flags = 0x08000000 if sys.platform == "win32" else 0  # без окна консоли
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, creationflags=flags)
        except OSError:
            return None
        canceled = False
        with self._lock:
            if self._stop or (expected_gen is not None and self._generation != expected_gen):
                canceled = True
            else:
                self._proc = proc  # чтобы cancel_running() мог его остановить
        if canceled:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            return None
        try:
            out, _ = proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return None
        finally:
            with self._lock:
                self._proc = None
        if proc.returncode != 0:  # остановлен cancel_running() или ошибка
            return None
        img = QImage.fromData(out, "PNG")
        return None if img.isNull() else img
