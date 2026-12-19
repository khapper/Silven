"""Обёртка headless libmpv для компактного аудиоплеера (без видео-вывода)."""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from .common import AUDIO_OBSERVED, log


class AudioEngine(QObject):
    """Лёгкая обёртка headless libmpv для аудиорежима (без видео-вывода и без лишнего кэша)."""

    prop_changed = Signal(str, object)
    error = Signal(str)

    def __init__(self, config_dir: Path, parent=None):
        super().__init__(parent)
        import mpv

        self.mpv = mpv.MPV(
            vo="null",
            vid="no",
            audio_display="no",
            replaygain="no",
            log_handler=self._on_log,
            loglevel="error",
            input_default_bindings=False,
            input_vo_keyboard=False,
            osc=False,
            idle="yes",
            keep_open="yes",
            audio_buffer=0.15,
            demuxer_max_bytes="8MiB",
            demuxer_max_back_bytes="2MiB",
            volume_max=100,
            config="no",
        )
        self._alive = True
        self._last_pos_emit_t = 0.0
        self._last_pos_val: float | None = None
        for name in AUDIO_OBSERVED:
            self.mpv.observe_property(name, self._on_prop)

    def _on_prop(self, name, value):
        if name == "time-pos" and value is not None:
            now = time.monotonic()
            pos = float(value)
            prev = self._last_pos_val
            if prev is not None and abs(pos - prev) < 0.35 and (now - self._last_pos_emit_t) < 0.10:
                return
            self._last_pos_emit_t = now
            self._last_pos_val = pos
        try:
            self.prop_changed.emit(name, value)
        except RuntimeError:
            pass

    def _on_log(self, level, component, message):
        if level in ("error", "fatal"):
            try:
                self.error.emit(f"{component}: {message.strip()}")
            except RuntimeError:
                pass

    def cmd(self, *args) -> bool:
        if not self._alive:
            return False
        try:
            self.mpv.command(*[str(a) for a in args])
            return True
        except Exception as exc:
            log.debug("audio cmd %s failed: %s", args, exc)
            return False

    def get(self, name: str, default=None):
        if not self._alive:
            return default
        try:
            val = getattr(self.mpv, name.replace("-", "_"))
        except Exception:
            return default
        return default if val is None else val

    def set(self, name: str, value):
        if not self._alive:
            return
        try:
            setattr(self.mpv, name.replace("-", "_"), value)
        except Exception as exc:
            log.warning("audio set %s=%r failed: %s", name, value, exc)

    def load_file(self, path: str | Path, start: float | None = None, paused: bool = False):
        self._last_pos_val = None
        self._last_pos_emit_t = 0.0
        self.set("pause", paused)
        if start and start > 0:
            self.cmd("loadfile", str(path), "replace", -1, f"start={start:.3f}")
        else:
            self.cmd("loadfile", str(path), "replace")

    def release_file(self, timeout_s: float = 1.2) -> None:
        """Остановить воспроизведение и дождаться освобождения файла на Windows."""
        if not self._alive:
            return
        self.cmd("stop")
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if bool(self.get("idle-active", False)) or not self.get("path"):
                break
            QApplication.processEvents()
            time.sleep(0.02)

    def seek_to(self, seconds: float):
        self.cmd("seek", seconds, "absolute+exact")

    def seek(self, seconds: float):
        self.cmd("seek", seconds, "relative+exact")

    def toggle_pause(self):
        self.cmd("cycle", "pause")

    def terminate(self):
        if not self._alive:
            return
        self._alive = False
        m, self.mpv = self.mpv, None
        if m is not None:
            try:
                m.terminate()
            except Exception:
                pass
            try:
                m._property_handlers.clear()
                m._event_callbacks.clear()
            except Exception:
                pass
