"""Мгновенное GPU-превью кадров для полосы перемотки через второй легковесный libmpv.

Без фонового storyboard и без спавна ffmpeg.exe:
- Второй экземпляр libmpv создаётся лениво при первом наведении на полосу перемотки
  и рендерит напрямую в нативный HWND окна SeekPreview (ноль копий GPU->CPU).
- По умолчанию перематывает только по ключевым кадрам (absolute+keyframes, ~3–15 мс,
  минимальная нагрузка на GPU Video Decode и 0% раскрутки кулеров CPU).
- При остановке курсора в режиме зума (или на коротких клипах с редкими keyframes)
  дотягивает точный кадр (absolute+exact).
- Через 15 секунд после ухода мыши с таймлайна автоматически выгружает файл (stop),
  освобождая ОЗУ и файловые дескрипторы; при Replace Original / Delete / закрытии
  освобождает файл синхронно.
"""
from __future__ import annotations

import logging
import time

import mpv
from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .player import _norm_hwdec

log = logging.getLogger("silven.preview")

IDLE_UNLOAD_MS = 15_000  # выгружать файл через 15 с после ухода мыши с таймлайна
SEEK_THROTTLE_MS = 16  # до ~60 обновлений в секунду при ведении мышкой
ZOOM_EXACT_DELAY_MS = 150  # пауза курсора перед точным кадром в зуме
PREVIEW_MAX_SIZE = (192, 132)


class SeekPreviewPlayer(QObject):
    """Легковесный in-process экземпляр libmpv для предпросмотра на таймлайне."""

    frame_ready = Signal(str, float)  # путь и фактическая позиция показанного кадра
    video_size_ready = Signal(str, int, int)  # путь и ориентированный размер (dw, dh)

    # Внутренние сигналы: маршалинг событий из потока libmpv в поток Qt GUI.
    _mpv_file_loaded = Signal(int)
    _mpv_frame_rendered = Signal(int)
    _mpv_video_params = Signal(int, object)

    def __init__(self, wid: int, hwdec: str = "auto-safe", parent: QObject | None = None):
        super().__init__(parent)
        self._wid = int(wid)
        self._hwdec_pref = _norm_hwdec(hwdec)
        self._mpv: mpv.MPV | None = None
        self._alive = False
        self._generation = 0

        self._current_path = ""
        self._loaded = False
        self._has_frame = False
        self._pending_seek: tuple[float, bool] | None = None
        self._last_target: tuple[float, bool] | None = None
        self._last_pos: float | None = None

        self._idle_timer = QTimer(self, singleShot=True)
        self._idle_timer.setInterval(IDLE_UNLOAD_MS)
        self._idle_timer.timeout.connect(self.unload)

        self._mpv_file_loaded.connect(self._on_file_loaded)
        self._mpv_frame_rendered.connect(self._on_frame_rendered)
        self._mpv_video_params.connect(self._on_video_params)

    @property
    def wid(self) -> int:
        return self._wid

    @property
    def started(self) -> bool:
        return self._alive and self._mpv is not None

    @property
    def current_path(self) -> str:
        return self._current_path

    def has_frame_for(self, path: str) -> bool:
        return bool(path and path == self._current_path and self._has_frame)

    def is_idle(self) -> bool:
        if not self._alive or self._mpv is None:
            return True
        try:
            return bool(self._mpv.idle_active)
        except Exception:
            return True

    def position(self) -> float | None:
        if not self._alive or self._mpv is None:
            return self._last_pos
        try:
            val = self._mpv.time_pos
            return None if val is None else float(val)
        except Exception:
            return self._last_pos

    def ensure_started(self) -> bool:
        """Лениво создать легковесный экземпляр libmpv при первом ховере."""
        if self._alive and self._mpv is not None:
            return True
        try:
            instance = mpv.MPV(
                wid=str(self._wid),
                loglevel="error",
                # Без звука, субтитров, OSD, Lua-скриптов и конфига пользователя.
                ao="null",
                aid="no",
                sid="no",
                sub_auto="no",
                audio_display="no",
                osc=False,
                osd_level=0,
                ytdl=False,
                load_scripts=False,
                load_stats_overlay=False,
                load_auto_profiles=False,
                input_default_bindings=False,
                input_vo_keyboard=False,
                input_cursor=False,
                window_dragging=False,
                config="no",
                # Всегда на паузе, держит последний кадр, в простое уходит в idle.
                pause=True,
                idle="yes",
                keep_open="yes",
                # Быстрое и тихое декодирование: GPU или 1 поток CPU без loop-filter.
                hwdec=self._hwdec_pref,
                hr_seek="no",
                vd_lavc_fast=True,
                vd_lavc_skiploopfilter="all",
                vd_lavc_threads=1,
                # Минимальный кэш демуксера: не читаем десятки мегабайт вперёд.
                cache="no",
                demuxer_max_bytes="4MiB",
                demuxer_max_back_bytes="1MiB",
                demuxer_readahead_secs=0.0,
                # Лёгкий рендер без тяжёлых шейдеров для миниатюрного окна.
                correct_pts=True,
                video_sync="desync",
                scale="bilinear",
                dscale="bilinear",
                cscale="bilinear",
                dither_depth="no",
                deband="no",
                interpolation=False,
            )
        except Exception as exc:
            log.warning("Could not initialize seek preview mpv: %s", exc)
            return False

        self._mpv = instance
        self._alive = True

        def on_loaded(_event) -> None:
            if self._alive:
                try:
                    self._mpv_file_loaded.emit(self._generation)
                except RuntimeError:
                    pass

        def on_restart(_event) -> None:
            if self._alive:
                try:
                    self._mpv_frame_rendered.emit(self._generation)
                except RuntimeError:
                    pass

        def on_vparams(_name, value) -> None:
            if self._alive and isinstance(value, dict):
                try:
                    self._mpv_video_params.emit(self._generation, dict(value))
                except RuntimeError:
                    pass

        instance.event_callback("file-loaded")(on_loaded)
        instance.event_callback("playback-restart")(on_restart)
        instance.observe_property("video-out-params", on_vparams)
        return True

    def set_hwdec(self, pref: str) -> None:
        self._hwdec_pref = _norm_hwdec(pref)
        if self._alive and self._mpv is not None:
            try:
                self._mpv.hwdec = self._hwdec_pref
            except Exception as exc:
                log.debug("seek preview hwdec update failed: %s", exc)

    def seek_preview(self, path: str, seconds: float, *, exact: bool = False) -> None:
        """Открыть файл (если нужно) и мгновенно перемотать превью к seconds."""
        if not path:
            return
        self._idle_timer.stop()
        if not self.ensure_started() or self._mpv is None:
            return

        target = max(0.0, float(seconds))
        if path != self._current_path:
            self._generation += 1
            self._current_path = path
            self._loaded = False
            self._has_frame = False
            self._last_pos = None
            self._pending_seek = (target, exact)
            self._last_target = (target, exact)
            try:
                self._mpv.pause = True
                self._mpv.start = f"{target:.3f}"
                self._mpv.command("loadfile", path, "replace")
            except Exception as exc:
                log.debug("seek preview loadfile failed: %s", exc)
            return

        if not self._loaded:
            # Файл ещё открывается — сохраняем последнюю цель, применим сразу на file-loaded.
            self._pending_seek = (target, exact)
            self._last_target = (target, exact)
            return

        if self._last_target is not None:
            prev_t, prev_exact = self._last_target
            if abs(prev_t - target) < 0.005 and (prev_exact or not exact):
                if self._has_frame:
                    pos = self._last_pos if self._last_pos is not None else target
                    self.frame_ready.emit(path, pos)
                return

        self._last_target = (target, exact)
        self._issue_seek(target, exact=exact)

    def _issue_seek(self, target: float, *, exact: bool) -> None:
        if not self._alive or self._mpv is None:
            return
        mode = "absolute+exact" if exact else "absolute+keyframes"
        try:
            self._mpv.command("seek", f"{target:.3f}", mode)
        except Exception as exc:
            log.debug("seek preview seek(%s, %s) failed: %s", target, mode, exc)

    def schedule_idle_unload(self, delay_ms: int | None = None) -> None:
        """Запланировать выгрузку файла из памяти после ухода мыши с полосы."""
        if not self._current_path:
            return
        ms = IDLE_UNLOAD_MS if delay_ms is None else max(0, int(delay_ms))
        self._idle_timer.start(ms)

    def cancel_idle_unload(self) -> None:
        self._idle_timer.stop()

    def unload(self, *, wait_idle: bool = False) -> None:
        """Остановить превью-файл и освободить память/дескрипторы (без уничтожения mpv)."""
        self._idle_timer.stop()
        self._generation += 1
        self._current_path = ""
        self._loaded = False
        self._has_frame = False
        self._pending_seek = None
        self._last_target = None
        self._last_pos = None
        if not self._alive or self._mpv is None:
            return
        try:
            self._mpv.command("stop")
        except Exception as exc:
            log.debug("seek preview stop failed: %s", exc)
            return
        if wait_idle:
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                if self.is_idle():
                    break
                time.sleep(0.01)

    def release_media(self) -> None:
        """Синхронно освободить файл на диске (для Replace Original и Delete)."""
        self.unload(wait_idle=True)

    def shutdown(self) -> None:
        """Полностью завершить превью-экземпляр libmpv при закрытии окна."""
        self._idle_timer.stop()
        self._generation += 1
        self._current_path = ""
        self._loaded = False
        self._has_frame = False
        self._pending_seek = None
        self._last_target = None
        self._last_pos = None
        mpv_inst, self._mpv = self._mpv, None
        was_alive, self._alive = self._alive, False
        if was_alive and mpv_inst is not None:
            try:
                mpv_inst.command("stop")
            except Exception:
                pass
            try:
                mpv_inst.terminate()
            except Exception:
                pass

    # --- слоты событий mpv (в потоке Qt GUI) ------------------------------
    @Slot(int)
    def _on_file_loaded(self, gen: int) -> None:
        if not self._alive or gen != self._generation or not self._current_path:
            return
        self._loaded = True
        pending, self._pending_seek = self._pending_seek, None
        if pending is None:
            return
        target, exact = pending
        pos = self.position()
        # Если пользователь сдвинул мышь во время открытия или нужен точный кадр — дотягиваем.
        if exact or pos is None or abs(pos - target) > 0.25:
            self._last_target = (target, exact)
            self._issue_seek(target, exact=exact)

    @Slot(int)
    def _on_frame_rendered(self, gen: int) -> None:
        if not self._alive or gen != self._generation or not self._current_path:
            return
        self._loaded = True
        self._has_frame = True
        pos = self.position()
        if pos is None:
            pos = self._last_target[0] if self._last_target is not None else 0.0
        self._last_pos = pos
        self.frame_ready.emit(self._current_path, pos)

    @Slot(int, object)
    def _on_video_params(self, gen: int, params: object) -> None:
        if not self._alive or gen != self._generation or not self._current_path:
            return
        if not isinstance(params, dict):
            return
        dw = params.get("dw")
        dh = params.get("dh")
        if not dw or not dh:
            return
        w, h = int(dw), int(dh)
        if int(params.get("rotate") or 0) % 180 == 90:
            w, h = h, w
        if w > 0 and h > 0:
            self.video_size_ready.emit(self._current_path, w, h)
