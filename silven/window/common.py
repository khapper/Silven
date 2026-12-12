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


def calc_pip_size(
    width: int,
    height: int,
    aspect: float,
    *,
    min_w: int,
    min_h: int,
    max_w: int,
    max_h: int,
    pad: int = 0,
    by_height: bool = False,
) -> tuple[int, int]:
    """Подогнать размер PiP-окна под aspect видео в пределах [min, max]."""
    asp = aspect if aspect and aspect > 0.05 else 16.0 / 9.0
    if by_height:
        h = max(min_h, min(max_h, round(height)))
        w_raw = round(max(h - pad, 1) * asp) + pad
        w = max(min_w, min(max_w, w_raw))
        if w != w_raw:
            h = max(min_h, min(max_h, round(max(w - pad, 1) / asp) + pad))
    else:
        w = max(min_w, min(max_w, round(width)))
        h_raw = round(max(w - pad, 1) / asp) + pad
        h = max(min_h, min(max_h, h_raw))
        if h != h_raw:
            w = max(min_w, min(max_w, round(max(h - pad, 1) * asp) + pad))
    return w, h


def snap_pip_sizing_rect(
    rect: tuple[int, int, int, int],
    edge: int,
    aspect: float,
    *,
    min_w: int,
    min_h: int,
    max_w: int,
    max_h: int,
    pad: int = 0,
) -> tuple[int, int, int, int]:
    """Сохранить пропорции видео при перетаскивании края/угла PiP-окна (WM_SIZING)."""
    left, top, right, bottom = rect
    by_height = edge in (3, 6)  # WMSZ_TOP / WMSZ_BOTTOM
    w, h = calc_pip_size(
        right - left,
        bottom - top,
        aspect,
        min_w=min_w,
        min_h=min_h,
        max_w=max_w,
        max_h=max_h,
        pad=pad,
        by_height=by_height,
    )
    if edge in (1, 4, 7):  # тянут левый край — правый остаётся на месте
        left = right - w
    else:
        right = left + w
    if edge in (3, 4, 5):  # тянут верхний край — нижний остаётся на месте
        top = bottom - h
    else:
        bottom = top + h
    return left, top, right, bottom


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
