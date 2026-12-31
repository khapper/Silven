"""Настройки (реестр Windows через QSettings) и константы параметров Silven."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths

from . import APP_NAME
from .media import is_photo
from .theme import DEFAULT_LOOK

SLOW_SPEEDS = [0.75, 0.5, 0.33, 0.25, 0.2, 0.1]
FAST_SPEEDS = [1.5, 2.0, 4.0, 8.0]
SEGMENT_SPEEDS = SLOW_SPEEDS + FAST_SPEEDS

QUALITY = [  # (название, CRF)
    ("Maximum", 16),
    ("High", 18),
    ("Medium", 22),
    ("Compact", 26),
]
PRESETS = [  # (название, пресет x264)
    ("Fast", "veryfast"),
    ("Balanced", "medium"),
    ("Slow, smaller file", "slow"),
    ("Slowest, smallest file", "slower"),
]
# Пояснения под пунктами «Quality» и «Encoding speed»: что именно меняется в ffmpeg.
QUALITY_HINTS = {
    16: "CRF 16 — visually lossless, largest files (≈1.5× of High)",
    18: "CRF 18 — looks the same as the source for almost any video",
    22: "CRF 22 — slight loss of fine detail, ≈half the size of High",
    26: "CRF 26 — visible softening in motion, ≈¼ the size of High",
}
PRESET_HINTS = {
    "veryfast": "Encodes ≈3–4× faster than Balanced; same quality, file ≈15–25% larger",
    "medium": "The usual trade-off between time and size",
    "slow": "≈2× slower than Balanced; same quality, file ≈5–10% smaller",
    "slower": "≈2× slower than Slow; same quality, file a few % smaller",
}
SIZE_LIMIT_NOTE = " · With a size limit (10 / 30 / 50 MB…) quality is set by the limit instead"

CODEC_CHOICES = [  # (название, кодек)
    ("H.264 — plays everywhere", "h264"),
    ("H.265 — smaller files", "hevc"),
    ("AV1 — smallest files", "av1"),
]
CODEC_HINTS = {
    "h264": "Plays on any device, in Discord, Telegram and browsers",
    "hevc": "≈35% smaller at the same quality. Telegram and phones play it; "
            "Discord and Chrome in the browser don’t",
    "av1": "≈45% smaller at the same quality. Playback depends on the device and app. "
           "CPU encoding can be slow",
}
FIT_PRIORITY = [  # (название, значение)
    ("Smooth motion", "motion"),
    ("Sharp picture", "detail"),
]
FIT_PRIORITY_HINTS = {
    "motion": "Keeps the frame rate (60 fps): the picture gets smaller first, 30 fps only "
              "if even 540p doesn’t fit. Best for games and fast action",
    "detail": "Keeps the resolution: drops to half the frame rate (60 → 30 fps) "
              "before making the picture smaller",
}
FIT_FPS = [("Same as the video, up to 60 fps", 60), ("30 fps at most", 30)]
FIT_SPEED = [  # (название, скорость)
    ("Fast", "fast"),
    ("Balanced", "balanced"),
    ("Better quality", "quality"),
    ("Best quality, slowest", "best"),
]
FIT_SPEED_HINTS = {
    "fast": "The size is fixed, so faster encoding means a worse picture: "
            "noticeably blockier in motion",
    "balanced": "≈2× slower than Fast, clearly cleaner picture",
    "quality": "≈2× slower than Balanced: cleaner dark and busy scenes. Recommended",
    "best": "≈2× slower than Better quality for a small extra gain",
}
FIT_AUDIO = [
    ("64 kbps — voice", 64),
    ("96 kbps", 96),
    ("128 kbps", 128),
    ("160 kbps", 160),
    ("192 kbps", 192),
    ("256 kbps — music", 256),
]

HWDEC_CHOICES = [  # (название, значение mpv hwdec)
    ("Auto (recommended)", "auto-safe"),
    ("Auto copy-back (safer with filters)", "auto-copy-safe"),
    ("Off (CPU software decode)", "no"),
]

DEFAULTS = {
    "wheel_volume_step": 5,
    "key_volume_step": 5,
    "seek_step": 5.0,
    "clips_dir": "",
    "auto_number": True,
    "crf": 18,
    "preset": "veryfast",
    "fast_trim": False,
    "slow_audio": "stretch",
    "slow_speed": 0.5,
    "confirm_replace": True,
    "confirm_delete_to_trash": True,
    "reveal_after_save": False,
    "screenshots_dir": "",
    "screenshot_format": "png",
    "single_instance": True,
    "background_warmup": False,
    "check_updates": True,
    "update_last_check": 0.0,
    "update_notified_version": "",
    "window_frame_mode": "legacy",
    "glass": True,
    "animations": True,
    "show_tooltips": True,
    "show_osd": True,
    "audio_folder_cover": True,
    "audio_large_cover": True,
    "cache_limit_mb": 0,
    "audio_dynamic_accent": True,
    "audio_show_album": False,
    "audio_saved_playlists": True,
    "audio_autohide_scrollbar": False,
    "audio_windows_media_controls": False,
    "audio_marquee": True,
    "audio_queue_marquee": True,
    "audio_marquee_speed": 24,
    "audio_marquee_fps": 0,
    "audio_live_bitrate": False,
    "audio_replaygain": "no",
    "audio_device": "auto",
    "audio_exclusive": False,
    "video_sound": "original",
    "video_audio_device": "auto",
    "video_audio_exclusive": False,
    "video_hwdec": "auto-safe",
    "video_fit_window": False,
    "video_lock_aspect": False,
    "video_autohide_bar": False,
    "video_resume_playback": True,
    "audio_start_paused": False,
    "audio_resume_playback": False,
    "audio_glass": True,
    "audio_tint_alpha": DEFAULT_LOOK["tint_alpha"],
    "audio_panel_alpha": DEFAULT_LOOK["panel_alpha"],
    "photo_loop": True,
    "photo_fit_window": False,
    "photo_lock_aspect": False,
    "photo_drag_window": False,
    "photo_autohide_bar": False,
    "photo_sort": "name",
    "photo_jpeg_quality": 95,
    "photo_pure_fullscreen": True,
    "photo_drop_as_layer": False,
    "photo_glass": True,
    "photo_tint_alpha": DEFAULT_LOOK["tint_alpha"],
    "photo_panel_alpha": DEFAULT_LOOK["panel_alpha"],
    "accent": DEFAULT_LOOK["accent"],
    "tint": DEFAULT_LOOK["tint"],
    "tint_alpha": DEFAULT_LOOK["tint_alpha"],
    "panel": DEFAULT_LOOK["panel"],
    "panel_alpha": DEFAULT_LOOK["panel_alpha"],
    "export_format": "mp4",
    "target_mb": 0.0,
    "codec": "h264",           # кодек MP4: h264 / hevc / av1
    "h264_encoder": "cpu",      # общий выбор CPU/GPU для MP4; прежний ключ настроек
    "export_ten_bit": True,
    "fit_priority": "motion",  # сжатие под размер: motion — беречь кадры, detail — разрешение
    "fit_fps": 60,             # сжатие под размер: потолок частоты кадров
    "fit_speed": "quality",    # сжатие под размер: fast / balanced / quality / best
    "fit_single_pass": False,  # быстрый экспорт H.264 с лимитом
    "fit_audio_kbps": 128,     # сжатие под размер: звук на дорожку
    "ramp": True,
    "export_audio": "one",     # несколько звуковых дорожек: one — слышимая, all — все, mix — свести
    "start_background": "default",  # фон стартового экрана: default / none / путь к картинке
}

BACKGROUND_DEFAULT, BACKGROUND_NONE = "default", "none"
BACKGROUND_FILTER = "Images (*.jpg *.jpeg *.png *.webp *.bmp)"


def builtin_background() -> Path | None:
    return None


def data_dir() -> Path:
    """Папка данных программы (для своей картинки фона). У автотестов — своя."""
    return Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))


def default_screenshots_dir() -> Path:
    pictures = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
    return Path(pictures or Path.home()) / APP_NAME


class Settings:
    _instances = None

    def __init__(self):
        import weakref

        self.q = QSettings()
        self._cache: dict = {}  # прочитанные значения: реестр не дёргаем каждый кадр
        if Settings._instances is None:
            Settings._instances = weakref.WeakSet()
        Settings._instances.add(self)

    def __getattr__(self, key):
        if key not in DEFAULTS:
            raise AttributeError(key)
        if key in self._cache:
            return self._cache[key]
        value = self._read(key)
        self._cache[key] = value
        return value

    def _read(self, key):
        default = DEFAULTS[key]
        value = self.q.value(f"settings/{key}", default)
        # В реестре всё хранится строками — возвращаем нужный тип.
        if isinstance(default, bool):
            return value in (True, "true", "1", 1)
        if isinstance(default, int):
            try:
                return int(value)
            except (TypeError, ValueError):
                return default
        if isinstance(default, float):
            try:
                return float(value)
            except (TypeError, ValueError):
                return default
        if key == "audio_replaygain":
            # Сохранённый Album переводим в единственный режим нормализации.
            return "track" if value in ("track", "album") else "no"
        return str(value)

    # --- фон стартового экрана -------------------------------------------------
    def background_path(self) -> Path | None:
        """Картинка фона стартового экрана; None — без фона. Если своя картинка
        пропала (её копию удалили), возвращаемся к встроенной."""
        value = self.start_background
        if value == BACKGROUND_NONE:
            return None
        if value != BACKGROUND_DEFAULT and Path(value).is_file():
            return Path(value)
        return builtin_background()

    def set_background(self, choice) -> None:
        """choice: BACKGROUND_DEFAULT, BACKGROUND_NONE или путь к своей картинке.
        Свою картинку копируем в папку программы: тогда фон не пропадёт, если
        исходный файл переместят или удалят. OSError — не удалось скопировать."""
        folder = data_dir()
        old = sorted(folder.glob("start-background.*")) if folder.is_dir() else []
        if choice in (BACKGROUND_DEFAULT, BACKGROUND_NONE):
            self.set("start_background", choice)
            keep = None
        else:
            src = Path(choice)
            folder.mkdir(parents=True, exist_ok=True)
            keep = folder / f"start-background{src.suffix.lower()}"
            if src.resolve() != keep.resolve():
                tmp = keep.with_name(keep.name + ".tmp")
                shutil.copyfile(src, tmp)
                os.replace(tmp, keep)
            self.set("start_background", str(keep))
        for f in old:  # прежние свои картинки больше не нужны
            if keep is None or f.resolve() != keep.resolve():
                try:
                    f.unlink()
                except OSError:
                    pass

    def set(self, key, value):
        self.q.setValue(f"settings/{key}", value)
        scope = (self.q.organizationName(), self.q.applicationName())
        for inst in list(Settings._instances or ()):
            if (inst.q.organizationName(), inst.q.applicationName()) == scope:
                inst._cache.pop(key, None)

    @staticmethod
    def glass_key(mode: str = "video") -> str:
        return {"audio": "audio_glass", "photo": "photo_glass"}.get(mode, "glass")

    def is_glass(self, mode: str = "video") -> bool:
        return bool(getattr(self, self.glass_key(mode)))

    def set_glass(self, mode: str, value: bool) -> None:
        self.set(self.glass_key(mode), bool(value))

    @staticmethod
    def look_keys(mode: str = "video") -> tuple[str, str]:
        return {
            "audio": ("audio_tint_alpha", "audio_panel_alpha"),
            "photo": ("photo_tint_alpha", "photo_panel_alpha"),
        }.get(mode, ("tint_alpha", "panel_alpha"))

    def look(self, mode: str = "video") -> dict:
        """Настраиваемые цвета и прозрачность — для theme.customize()."""
        ta_key, pa_key = self.look_keys(mode)
        return {
            "accent": self.accent,
            "tint": self.tint,
            "panel": self.panel,
            "tint_alpha": getattr(self, ta_key),
            "panel_alpha": getattr(self, pa_key),
        }

    def clips_path(self) -> Path | None:
        p = self.clips_dir
        return Path(p) if p and Path(p).is_dir() else None

    def screenshots_path(self) -> Path:
        p = self.screenshots_dir
        return Path(p) if p else default_screenshots_dir()

    # --- недавние файлы ---
    def recent(self) -> list[str]:
        """Недавние видео. Фото раньше тоже попадали сюда, но теперь их открывает
        отдельный просмотр фото — такие записи убираем из настроек насовсем."""
        value = self.q.value("recent", [])
        if isinstance(value, str):
            value = [value]
        elif not isinstance(value, list):
            value = []
        value = [p for p in value if isinstance(p, str) and p]
        videos = [p for p in value if not is_photo(p)]
        if len(videos) != len(value):
            self.q.setValue("recent", videos)
        return [p for p in videos if Path(p).exists()]

    def add_recent(self, path: str):
        items = [p for p in self.recent() if os.path.normcase(p) != os.path.normcase(path)]
        self.q.setValue("recent", [path] + items[:9])

    def recent_photos(self) -> list[str]:
        value = self.q.value("recent_photos", [])
        if isinstance(value, str):
            value = [value]
        elif not isinstance(value, list):
            value = []
        items = [p for p in value if isinstance(p, str) and p and is_photo(p)]
        return [p for p in items if Path(p).is_file()]

    def add_recent_photo(self, path: str):
        items = [p for p in self.recent_photos() if os.path.normcase(p) != os.path.normcase(path)]
        self.q.setValue("recent_photos", [path] + items[:9])

    def recent_media(self, limit: int = 4) -> list[tuple[str, str]]:
        """Смешанный список недавних файлов (video / audio / photo) для стартового хаба."""
        seen: set[str] = set()
        out: list[tuple[str, str]] = []

        def add(kind: str, path: str | None) -> bool:
            if not path or not isinstance(path, str):
                return False
            key = os.path.normcase(path)
            if key in seen or not Path(path).is_file():
                return False
            seen.add(key)
            out.append((kind, path))
            return len(out) >= limit

        videos = self.recent()
        photos = self.recent_photos()
        audio_candidates: list[str] = []
        for key in ("audio_last_file", "audio_playlist_track", "audio_playlist_file_track"):
            val = self.q.value(key, "")
            if isinstance(val, str) and val:
                audio_candidates.append(val)
        resume = self.q.value("audio_saved_playlist_resume", [])
        if isinstance(resume, (list, tuple)) and len(resume) == 2 and isinstance(resume[1], str) and resume[1]:
            audio_candidates.append(resume[1])
        audio_last = next((p for p in audio_candidates if Path(p).is_file()), "")

        # Сначала по одному самому свежему каждого типа, затем добиваем оставшимися
        if videos and add("video", videos[0]):
            return out
        if audio_last and add("audio", audio_last):
            return out
        if photos and add("photo", photos[0]):
            return out
        for p in videos[1:]:
            if add("video", p):
                return out
        for p in photos[1:]:
            if add("photo", p):
                return out
        return out
