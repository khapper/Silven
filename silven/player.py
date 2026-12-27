"""Обёртка над libmpv: команды + мост событий mpv -> сигналы Qt.

mpv вызывает колбэки из своего потока, поэтому всё, что касается
интерфейса, передаётся в главный поток через сигналы Qt.
"""
from __future__ import annotations

from pathlib import Path

import logging
import os
import sys
import tempfile
import time
from collections import deque

import mpv
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

log = logging.getLogger("silven.player")

OBSERVED = (
    "time-pos",
    "duration",
    "pause",
    "volume",
    "mute",
    "speed",
    "ab-loop-a",
    "ab-loop-b",
    "media-title",
    "idle-active",
    "video-params",
    "audio-params",
    "video-dec-params",
    "video-out-params",
    "path",
    "playlist-pos",
    "playlist-count",
    "track-list",
    "sid",
    "eof-reached",
    "chapter-list",
    "chapter",
)

# Мышь над видео обрабатывает mpv (это его окно), мы перехватываем события.
MOUSE_KEYS = (
    "MBTN_LEFT",
    "MBTN_LEFT_DBL",
    "MBTN_RIGHT",
    "MBTN_BACK",
    "MBTN_FORWARD",
    "WHEEL_UP",
    "WHEEL_DOWN",
    "MOUSE_MOVE",
)


class Player(QObject):
    prop_changed = Signal(str, object)
    file_loaded = Signal()
    mouse = Signal(str)
    error = Signal(str)

    def __init__(self, wid: int, config_dir: Path, screenshot_dir: Path,
                 screenshot_format: str = "png", parent=None, hwdec: str = "auto-safe"):
        super().__init__(parent)
        self.osd_enabled = True
        self._hwdec_pref = _norm_hwdec(hwdec)
        _mkdir(screenshot_dir)
        _mkdir(config_dir)
        osd_font = {"osd_font": "Segoe UI Semibold"} if sys.platform == "win32" else {}
        self.mpv = mpv.MPV(
            wid=str(int(wid)),
            log_handler=self._on_log,
            loglevel="error",
            # Клавиатуру обрабатывает Qt, стандартные бинды mpv выключены.
            input_default_bindings=False,
            input_vo_keyboard=False,
            input_cursor=True,
            # Иначе на Windows mpv считает нажатие на видео началом перетаскивания
            # окна: клик доходит с задержкой, а двойной клик теряется.
            window_dragging=False,
            osc=False,
            idle="yes",
            keep_open="yes",
            hwdec=self._hwdec_pref,
            # Малый аудиобуфер (по умолчанию в mpv 0.2 с) убирает рассинхрон и пропуск
            # начальных кадров при резком входе в замедление/ускорение предпросмотра.
            audio_buffer=0.04,
            # Умеренный кэш демуксера для локальных файлов (вместо дефолтных 150+50 МиБ).
            demuxer_max_bytes="48MiB",
            demuxer_max_back_bytes="16MiB",
            cursor_autohide=1000,
            osd_font_size=30,
            osd_duration=1200,
            osd_bar_h=2,
            osd_bar_w=60,
            osd_border_size=1.2,
            osd_border_color="#66000000",
            osd_shadow_offset=1.5,
            osd_shadow_color="#80000000",
            osd_margin_y=28,
            osd_align_x="center",
            **osd_font,
            screenshot_directory=str(screenshot_dir),
            screenshot_format=screenshot_format,
            screenshot_jpeg_quality=95,
            screenshot_template="%F_%wH-%wM-%wS-%wT",
            # Пользовательские настройки: config/mpv.conf
            config="yes",
            config_dir=str(config_dir),
        )
        self._hwdec_saved = ""
        self._vf_on: set[str] = set()  # метки наших фильтров mpv (см. _set_vf)
        self._alive = True  # после terminate() mpv уничтожен — к нему больше не обращаемся
        # последние перемотки: когда, что, откуда вызвано — для журнала, если позиция
        # начнёт скакать (см. JitterWatch в window/playback.py)
        self.recent_seeks: deque = deque(maxlen=16)
        for name in OBSERVED:
            self.mpv.observe_property(name, self._on_prop)
        for key in MOUSE_KEYS:
            self.mpv.register_key_binding(key, self._on_key)
        self.mpv.event_callback("file-loaded")(self._on_file_loaded)

    # --- мост в поток Qt ---------------------------------------------------
    # Колбэки приходят из потока mpv; при закрытии программы объект Qt может быть
    # уже удалён, а mpv ещё успевает прислать событие — его просто пропускаем.
    def _on_prop(self, name, value):
        try:
            self.prop_changed.emit(name, value)
        except RuntimeError:
            pass

    def _on_file_loaded(self, _event):
        if self._alive:
            try:
                self.file_loaded.emit()
            except RuntimeError:
                pass

    def _on_key(self, state, name, *_):
        if name == "MOUSE_MOVE" or (state and state[0] in "dp"):
            try:
                self.mouse.emit(name)
            except RuntimeError:
                pass

    def _on_log(self, level, component, message):
        if level in ("error", "fatal"):
            try:
                self.error.emit(f"{component}: {message.strip()}")
            except RuntimeError:
                pass

    # --- команды -----------------------------------------------------------
    # После terminate() обращение к mpv роняет весь процесс (python-mpv передаёт в libmpv
    # уже уничтоженный указатель). А события mpv, пришедшие раньше, ещё могут
    # обрабатываться после закрытия окна — поэтому все обращения проходят через _alive.
    def cmd(self, *args) -> bool:
        if not self._alive:
            return False
        if args and args[0] in ("seek", "osd-msg-bar", "frame-step", "frame-back-step"):
            f, chain = sys._getframe(1), []
            while f is not None and len(chain) < 4:
                chain.append(f.f_code.co_name)
                f = f.f_back
            self.recent_seeks.append((round(time.monotonic(), 3), args, "<".join(chain)))
        try:
            self.mpv.command(*[str(a) for a in args])
            return True
        except Exception as exc:  # например, seek без открытого файла — это нормально
            log.debug("command %s failed: %s", args, exc)
            return False

    def get(self, name, default=None):
        if not self._alive:
            return default
        try:
            value = getattr(self.mpv, name.replace("-", "_"))
        except Exception:
            return default
        return default if value is None else value

    def set(self, name, value):
        if not self._alive:
            return
        try:
            setattr(self.mpv, name.replace("-", "_"), value)
        except Exception as exc:
            log.warning("set %s=%r failed: %s", name, value, exc)

    def osd(self, text: str, ms: int = 1200):
        if not self.osd_enabled:
            return
        self.cmd("show-text", text, ms)

    def load(self, paths: list[str], append: bool = False):
        for i, p in enumerate(paths):
            mode = "append-play" if (append or i > 0) else "replace"
            self.cmd("loadfile", p, mode)

    def toggle_pause(self):
        self.cmd("cycle", "pause")

    def seek(self, seconds: float, exact: bool = True):
        # Всегда точно: «быстрая» перемотка mpv прыгает к ближайшему ключевому кадру,
        # а в записях игр они бывают раз в 5–10 с — шаг «1 с» превращался в 10 с.
        self.cmd("seek", seconds, "relative+exact" if exact else "relative")

    def seek_to(self, seconds: float, fast: bool = False) -> bool:
        return self.cmd("seek", seconds, "absolute+keyframes" if fast else "absolute+exact")

    def seek_percent(self, percent: float):
        self.cmd("osd-msg-bar", "seek", percent, "absolute-percent+exact")

    def frame_step(self, back: bool = False):
        self.cmd("frame-back-step" if back else "frame-step")

    def set_screenshots(self, folder: Path, fmt: str):
        _mkdir(folder)
        self.set("screenshot-directory", str(folder))
        self.set("screenshot-format", fmt)

    def set_crop_preview(self, crop: tuple[int, int, int, int] | None):
        """Показать кадрированную картинку (только просмотр, файл не меняется)."""
        if not self._alive:
            return
        value = f"{crop[2]}x{crop[3]}+{crop[0]}+{crop[1]}" if crop else ""
        try:
            self.mpv.video_crop = value
            return
        except Exception:
            pass
        # Старые mpv без video-crop — через фильтр.
        self.cmd("vf", "remove", "@silvencrop")
        if crop:
            self.cmd("vf", "add", f"@silvencrop:crop={crop[2]}:{crop[3]}:{crop[0]}:{crop[1]}")

    def set_transform(self, rotate: int, hflip: bool, meta_rotate: int = 0):
        """Предпросмотр поворота и отражения."""
        rot = int(rotate) % 360
        self.set("video-rotate", rot)
        if not hflip:
            flip = ""
        elif (int(meta_rotate or 0) + rot) % 180 == 90:
            # vf в mpv выполняется ДО autorotate и video-rotate, поэтому горизонтальное
            # отражение повёрнутого на 90°/270° кадра соответствует vflip исходника.
            flip = "vflip"
        else:
            flip = "hflip"
        self._set_vf("silvenflip", flip)

    def set_enhance_preview(self, chain: str):
        """Предпросмотр улучшений картинки (шумодав, резкость) — те же фильтры ffmpeg,
        что уйдут в файл; "" — выключить."""
        self._set_vf("silvenenh", f"lavfi=[{chain}]" if chain else "")

    def _set_vf(self, label: str, value: str):
        """Фильтр mpv с меткой. Фильтры работают с кадром в памяти: при аппаратном
        декодировании, пока есть хоть один фильтр, просим копию кадра."""
        if not self._alive:
            return
        self.cmd("vf", "remove", f"@{label}")
        if value:
            self._vf_on.add(label)
            if not self._hwdec_saved:
                # в новых mpv hwdec — список ['auto-safe'], в старых — строка
                cur = self.get("hwdec", "auto-safe")
                self._hwdec_saved = ",".join(cur) if isinstance(cur, (list, tuple)) else str(cur)
                if self._hwdec_saved not in ("no", "auto-copy-safe"):
                    self.set("hwdec", "auto-copy-safe")
            if self._alive and label in self._vf_on:
                self.cmd("vf", "add", f"@{label}:{value}")
        else:
            self._vf_on.discard(label)
            if not self._vf_on and self._hwdec_saved:
                self.set("hwdec", self._hwdec_saved)
                self._hwdec_saved = ""

    def set_hwdec_pref(self, mode: str) -> None:
        """Применить выбранный в настройках режим hwdec с учётом активных vf-фильтров."""
        pref = _norm_hwdec(mode)
        self._hwdec_pref = pref
        if not self._alive:
            return
        if self._vf_on:
            self._hwdec_saved = pref
            effective = pref if pref in ("no", "auto-copy-safe") else "auto-copy-safe"
            self.set("hwdec", effective)
        else:
            self._hwdec_saved = ""
            self.set("hwdec", pref)

    def reset_picture(self) -> None:
        """Сбросить временные настройки просмотра картинки к значениям по умолчанию."""
        if not self._alive:
            return
        self.set("video-aspect-override", -1)
        self.set("deinterlace", "no")
        for prop in ("brightness", "contrast", "gamma", "saturation"):
            self.set(prop, 0)

    def screenshot(self) -> bool:
        return self.cmd("screenshot", "video")

    def screenshot_image(self) -> QImage | None:
        """Вернуть чистый кадр видео (без субтитров и OSD) как QImage для буфера обмена."""
        if not self._alive:
            return None
        try:
            res = self.mpv.command("screenshot-raw", "video")
            if isinstance(res, dict):
                img = _qimage_from_mpv_raw(res)
                if img is not None and not img.isNull():
                    return img
        except Exception as exc:
            log.debug("screenshot-raw failed, falling back to temp file: %s", exc)
        # Fallback на временный PNG (если драйвер/mpv вернул неподдерживаемый формат).
        fd, tmp_name = tempfile.mkstemp(prefix="silven-clip-", suffix=".png")
        os.close(fd)
        try:
            if not self.cmd("screenshot-to-file", tmp_name, "video"):
                return None
            img = QImage(tmp_name)
            return None if img.isNull() else img.copy()
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

    def ab_loop(self):
        self.cmd("ab-loop")

    def terminate(self):
        if not self._alive:
            return
        self._alive = False
        try:
            self.mpv.terminate()
        except Exception:
            pass


def _norm_hwdec(mode: str | None) -> str:
    return mode if mode in ("auto-safe", "auto-copy-safe", "no") else "auto-safe"


def _qimage_from_mpv_raw(res: dict) -> QImage | None:
    fmt = res.get("format")
    w = int(res.get("w") or 0)
    h = int(res.get("h") or 0)
    stride = int(res.get("stride") or 0)
    data = res.get("data")
    if w <= 0 or h <= 0 or stride <= 0 or not data:
        return None
    raw = bytes(data)
    if fmt == "bgr0":
        return QImage(raw, w, h, stride, QImage.Format_RGB32).copy()
    if fmt == "bgra":
        return QImage(raw, w, h, stride, QImage.Format_ARGB32).copy()
    if fmt in ("rgb0", "rgba"):
        qt_fmt = QImage.Format_RGBX8888 if fmt == "rgb0" else QImage.Format_RGBA8888
        return QImage(raw, w, h, stride, qt_fmt).copy()
    return None


def _mkdir(path: Path):
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass  # например, отключённый диск — mpv сам сообщит об ошибке при скриншоте
