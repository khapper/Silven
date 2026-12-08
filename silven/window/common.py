"""Общее для главного окна: константы HUD, соседние файлы папки и диалоги выбора."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from ..media import AUDIO_EXTS, VIDEO_AND_AUDIO_EXTS, natural_key

HUD_ZONE = 110      # px от нижнего края экрана, где всплывает панель
HUD_HIDE_MS = 1200  # через сколько панель прячется, когда курсор ушёл


def same_file(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def timer_ctx_of(obj: Any) -> Any:
    """QObject-контекст для QTimer/QVariantAnimation либо None в SimpleNamespace-тестах."""
    from PySide6.QtCore import QObject

    return obj if isinstance(obj, QObject) else None


def resolve_dialog_dir(start_dir: str | Path | None) -> str:
    """Существующий каталог start_dir или домашняя папка пользователя."""
    if start_dir:
        path = Path(str(start_dir))
        if path.is_dir():
            return str(path)
    return str(Path.home())


def _run_open_dialog(
    win: Any,
    dialog_fn: Callable[..., Any],
    caption: str,
    start_dir: str | Path | None,
    file_filter: str,
    empty: Any,
) -> Any:
    """Общий запуск файлового диалога с защитой _file_dialog_open от повторного открытия."""
    if win._file_dialog_open:
        return empty
    directory = resolve_dialog_dir(start_dir)
    win._file_dialog_open = True
    try:
        selected, _ = dialog_fn(win, caption, directory, file_filter)
    finally:
        win._file_dialog_open = False
    return selected or empty


def pick_open_file(
    win: Any,
    caption: str,
    start_dir: str | Path | None,
    file_filter: str,
) -> str:
    """Выбрать один файл через QFileDialog с защитой _file_dialog_open и fallback на Path.home()."""
    from PySide6.QtWidgets import QFileDialog

    return _run_open_dialog(win, QFileDialog.getOpenFileName, caption, start_dir, file_filter, "")


def pick_open_files(
    win: Any,
    caption: str,
    start_dir: str | Path | None,
    file_filter: str,
) -> list[str]:
    """Выбрать один или несколько файлов через QFileDialog с защитой _file_dialog_open и fallback на Path.home()."""
    from PySide6.QtWidgets import QFileDialog

    return list(_run_open_dialog(win, QFileDialog.getOpenFileNames, caption, start_dir, file_filter, []))


def folder_media(path: Path) -> list[Path]:
    """Файлы того же рода (видео или звук) в папке файла, в естественном порядке."""
    audio = path.suffix.lower().lstrip(".") in AUDIO_EXTS
    try:
        files = [f for f in path.parent.iterdir()
                 if f.suffix.lower().lstrip(".") in VIDEO_AND_AUDIO_EXTS
                 and (f.suffix.lower().lstrip(".") in AUDIO_EXTS) == audio and f.is_file()]
    except OSError:
        return []
    return sorted(files, key=lambda f: natural_key(f.name))
