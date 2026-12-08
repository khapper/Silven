"""Форматирование размеров и длительности, подбор имён файлов при экспорте."""
from __future__ import annotations

import re
from pathlib import Path


def fmt_duration(sec: float) -> str:
    if sec < 60:
        return f"{max(5, round(sec / 5) * 5):.0f} s"
    if sec < 3600:
        return f"{round(sec / 60):.0f} min"
    return f"{sec / 3600:.1f} h"


def fmt_mb(mb: float) -> str:
    return f"{mb / 1000:g} GB" if mb >= 1000 else f"{mb:g} MB"


def fmt_bytes(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.0f} MB" if n >= 10 * 1024 ** 2 else f"{n / 1024 ** 2:.1f} MB"
    return f"{max(n, 1) / 1024:.0f} KB"


def next_numbered_name(folder: Path, ext: str) -> Path:
    """1.mp4, 2.mp4 … — берём самое большое число в папке и прибавляем 1."""
    biggest = 0
    if folder.is_dir():
        for f in folder.iterdir():
            # isdecimal, а не isdigit: «²» — «цифра» для isdigit, но int() её не понимает
            if f.is_file() and f.stem.isdecimal():
                biggest = max(biggest, int(f.stem))
    n = biggest + 1
    while (folder / f"{n}{ext}").exists():
        n += 1
    return folder / f"{n}{ext}"


def next_suffixed_name(folder: Path, stem: str, ext: str) -> Path:
    """name_clip.mp4, name_clip 2.mp4 …"""
    stem = re.sub(r'[<>:"/\\|?*]', "_", stem)
    candidate = folder / f"{stem}_clip{ext}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem}_clip {n}{ext}"
        n += 1
    return candidate
