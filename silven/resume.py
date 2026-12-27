"""Восстановление позиции последнего файла в аудио- и видеоплеере."""
from __future__ import annotations

import os
from pathlib import Path

MIN_RESUME_SECONDS = 3.0
MIN_DURATION_FOR_RESUME = 8.0
END_CLEAR_SECONDS = 4.0


def normalize_resume_position(pos: float | None, duration: float | None = None) -> float:
    """Нормализовать секунду остановки: отсекает самое начало, короткие ролики и конец."""
    if pos is None or isinstance(pos, bool):
        return 0.0
    try:
        t = float(pos)
    except (TypeError, ValueError):
        return 0.0
    if t < MIN_RESUME_SECONDS:
        return 0.0
    if duration is not None and not isinstance(duration, bool):
        try:
            d = float(duration)
        except (TypeError, ValueError):
            d = 0.0
        if d > 0.0:
            if d < MIN_DURATION_FOR_RESUME or t >= d - END_CLEAR_SECONDS:
                return 0.0
    return round(t, 1)


def same_path(a: str | Path | None, b: str | Path | None) -> bool:
    if not a or not b:
        return False
    try:
        return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))
    except OSError:
        return str(a) == str(b)


def save_last_position(
    settings,
    prefix: str,
    path: str | Path | None,
    pos: float | None,
    duration: float | None = None,
) -> float:
    """Запомнить последний воспроизведённый файл и секунду (перезаписывает предыдущий)."""
    norm = normalize_resume_position(pos, duration)
    if not path:
        return 0.0
    try:
        resolved = str(Path(path).resolve())
    except OSError:
        resolved = str(path)
    settings.setValue(f"last_{prefix}_path", resolved)
    settings.setValue(f"last_{prefix}_pos", norm)
    return norm


def load_last_position(settings, prefix: str, path: str | Path | None) -> float:
    """Вернуть сохранённую секунду, только если открывается тот же последний файл."""
    if not path:
        return 0.0
    saved_path = settings.value(f"last_{prefix}_path", "", type=str)
    if not same_path(saved_path, path):
        return 0.0
    try:
        val = float(settings.value(f"last_{prefix}_pos", 0.0))
    except (TypeError, ValueError):
        return 0.0
    return val if val >= MIN_RESUME_SECONDS else 0.0
