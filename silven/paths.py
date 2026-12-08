"""Пути запуска, расположение ресурсов и каталоги журналов Silven."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import APP_NAME

FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    # Собранный Silven.exe (PyInstaller): всё, кроме самого exe, лежит в скрытой
    # внутренней папке _internal — библиотеки, ffmpeg, шрифты и config/mpv.conf.
    ROOT = Path(sys.executable).resolve().parent
    BUNDLE = Path(getattr(sys, "_MEIPASS", ROOT))
    LIB_DIR = BUNDLE
    CONFIG_DIR = BUNDLE / "config"
    if (ROOT / "config" / "mpv.conf").exists():  # старая установка: config рядом с exe
        CONFIG_DIR = ROOT / "config"
else:
    ROOT = Path(__file__).resolve().parent.parent
    BUNDLE = ROOT
    LIB_DIR = ROOT / "lib"
    CONFIG_DIR = ROOT / "config"
ASSETS_DIR = Path(__file__).resolve().parent / "assets"


def log_dir() -> Path:
    """Каталог для журналов ошибок и зависаний в профиле пользователя."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path
