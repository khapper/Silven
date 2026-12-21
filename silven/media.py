"""Какие файлы — фото и звук. Отдельный лёгкий модуль без Qt и libmpv: нужен плееру,
просмотру фото, аудиоплееру и точке входа программы при выборе режима запуска."""
from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

# Анимированные GIF остаются видео (их играет основной видеоплеер).
PHOTO_EXTS = frozenset(
    {"jpg", "jpeg", "jfif", "png", "webp", "bmp", "tif", "tiff", "ico", "avif", "heic", "heif"}
)

AUDIO_EXTS = frozenset({"m4a", "m4b", "aac", "mp3", "flac", "ogg", "opus", "wav", "wma"})
PLAYLIST_EXTS = frozenset({"m3u", "m3u8"})
VIDEO_ONLY_EXTS = frozenset({
    "mp4", "mkv", "m4v", "avi", "mov", "webm", "wmv", "flv",
    "ts", "m2ts", "mts", "mpg", "mpeg", "ogv", "3gp", "vob", "gif",
})

VIDEO_AND_AUDIO_EXTS = frozenset(VIDEO_ONLY_EXTS | AUDIO_EXTS)

PHOTO_EXTS_DOT = frozenset(f".{e}" for e in PHOTO_EXTS)
# При регистрации ассоциаций Windows .ico исключён, чтобы не перехватывать системные иконки.
PHOTO_ASSOCIATION_EXTS_DOT = frozenset(PHOTO_EXTS_DOT - {".ico"})
AUDIO_EXTS_DOT = frozenset(f".{e}" for e in AUDIO_EXTS)
PLAYLIST_EXTS_DOT = frozenset(f".{e}" for e in PLAYLIST_EXTS)
VIDEO_EXTS_DOT = frozenset(f".{e}" for e in VIDEO_ONLY_EXTS)
# В экспорте и регистрации Windows GIF не считается видео (он бывает анимацией / открывается отдельно).
VIDEO_EXPORT_EXTS_DOT = frozenset(VIDEO_EXTS_DOT - {".gif"})
SUB_EXTS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx", ".sup", ".smi", ".lrc"})


def is_photo(path: str | Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in PHOTO_EXTS


def is_audio(path: str | Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in AUDIO_EXTS


def is_playlist(path: str | Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in PLAYLIST_EXTS


def is_audio_or_playlist(path: str | Path) -> bool:
    return is_audio(path) or is_playlist(path)


def is_video(path: str | Path) -> bool:
    return Path(path).suffix.lower().lstrip(".") in VIDEO_ONLY_EXTS


def is_audio_folder(path: str | Path) -> bool:
    """True, если path — папка, содержащая аудио/плейлисты и не содержащая видеофайлов."""
    p = Path(path)
    if not p.is_dir():
        return False
    has_audio = False
    try:
        for item in p.iterdir():
            if not item.is_file():
                continue
            if is_audio_or_playlist(item):
                has_audio = True
            elif is_video(item):
                return False
    except OSError:
        return False
    return has_audio


def natural_key(name: str):
    """«2.mp4» раньше «12.mp4», как в Проводнике."""
    return [(0, int(part), "") if part.isdecimal() else (1, 0, part)
            for part in re.split(r"(\d+)", name.casefold()) if part]


def _decode_playlist_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "utf-8", "cp1251", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_m3u_text(text: str, base: Path, *, include_missing: bool = False) -> list[Path]:
    out: list[Path] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith('"') and line.endswith('"'):
            line = line[1:-1]
        if not line or "\x00" in line:
            continue
        if line.lower().startswith("file://"):
            try:
                parsed = urlparse(line)
            except ValueError:
                continue
            file_part = unquote(parsed.path)
            if not file_part or "\x00" in file_part:
                continue
            if os.name == "nt" and parsed.netloc and parsed.netloc.lower() != "localhost":
                unc = file_part.replace("/", "\\")
                candidate = Path(f"\\\\{parsed.netloc}{unc}")
            else:
                if os.name == "nt" and len(file_part) >= 3 and file_part[0] == "/" and file_part[2] == ":":
                    file_part = file_part[1:]
                candidate = Path(file_part)
        else:
            if "://" in line:
                continue
            candidate = Path(line)
            if not candidate.is_absolute():
                candidate = base / candidate
        try:
            resolved = candidate.resolve()
        except OSError:
            if not include_missing:
                continue
            resolved = Path(os.path.abspath(candidate))
        except ValueError:
            continue
        if resolved.is_file() or (include_missing and not resolved.exists()):
            out.append(resolved)
    return out


def _read_m3u_entries(raw: bytes, base: Path, *, include_missing: bool = False) -> list[Path]:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return _parse_m3u_text(raw.decode("utf-16"), base, include_missing=include_missing)
        except UnicodeDecodeError:
            pass
    try:
        return _parse_m3u_text(raw.decode("utf-8-sig"), base, include_missing=include_missing)
    except UnicodeDecodeError:
        pass

    # Для однобайтовых M3U без BOM выбираем кодировку по числу реально существующих файлов.
    # При равенстве (например, все пути отсутствуют) побеждает cp1251 как приоритетная.
    best_text: str | None = None
    best_existing: list[Path] | None = None
    best_count = -1
    for enc in ("cp1251", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        existing = _parse_m3u_text(text, base, include_missing=False)
        if len(existing) > best_count:
            best_text = text
            best_existing = existing
            best_count = len(existing)
    if best_text is None:
        return _parse_m3u_text(raw.decode("utf-8", errors="replace"), base, include_missing=include_missing)
    if include_missing:
        return _parse_m3u_text(best_text, base, include_missing=True)
    return best_existing if best_existing is not None else []


def read_m3u(path: str | Path, *, include_missing: bool = False) -> list[Path]:
    """Прочитать локальные пути; для сохранённых подборок оставить отсутствующие файлы."""
    pl = Path(path)
    try:
        raw = pl.read_bytes()
    except OSError:
        return []
    return _read_m3u_entries(raw, pl.parent, include_missing=include_missing)


def write_m3u(
    path: str | Path,
    tracks: list[str | Path],
    titles: dict[str, str] | None = None,
    *,
    overwrite: bool = True,
) -> Path:
    """Сохранить список аудиофайлов в формат M3U8/M3U (UTF-8, с #EXTM3U и #EXTINF)."""
    dst = Path(path).absolute()
    base = dst.parent.resolve()
    title_map = titles or {}
    lines = ["#EXTM3U"]
    for raw in tracks:
        p = Path(raw)
        key = str(p)
        label = title_map.get(key) or title_map.get(os.path.normcase(os.path.abspath(key))) or p.stem
        clean_label = " ".join(str(label).splitlines()).strip() or "Track"
        lines.append(f"#EXTINF:-1,{clean_label}")
        try:
            absolute = p.resolve()
        except OSError:
            absolute = p.absolute()
        entry = str(absolute.relative_to(base)) if absolute.is_relative_to(base) else str(absolute)
        if entry != entry.rstrip() or len(entry.splitlines()) != 1:
            entry = absolute.as_uri()
        elif entry.startswith("#") or entry[0].isspace():
            entry = f".{os.sep}{entry}"
        lines.append(entry)
    dst.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", prefix=".silven-m3u-", suffix=".tmp",
            dir=dst.parent, delete=False,
        ) as stream:
            temp = Path(stream.name)
            stream.write("\n".join(lines) + "\n")
        if overwrite:
            os.replace(temp, dst)
        elif os.name == "nt":
            os.rename(temp, dst)
        else:
            os.link(temp, dst)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return Path(path)


def expand_audio_inputs(paths: list[str | Path]) -> list[Path]:
    """Развернуть папки и плейлисты .m3u/.m3u8 в плоский список аудиофайлов без дублей."""
    out: list[Path] = []
    seen: set[str] = set()

    def add(p: Path) -> None:
        try:
            resolved = p.resolve()
        except OSError:
            return
        if not resolved.is_file() or not is_audio(resolved):
            return
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            out.append(resolved)

    for raw in paths:
        if not raw:
            continue
        p = Path(raw)
        if p.is_dir():
            try:
                entries = sorted(p.iterdir(), key=lambda x: natural_key(x.name))
            except OSError:
                continue
            audio_files = [f for f in entries if is_audio(f) and f.is_file()]
            if audio_files:
                for f in audio_files:
                    add(f)
            else:
                for f in entries:
                    if is_playlist(f) and f.is_file():
                        for entry in read_m3u(f):
                            add(entry)
        elif is_playlist(p):
            for entry in read_m3u(p):
                add(entry)
        else:
            add(p)
    return out


def find_ffmpeg(lib_dir: Path) -> str | None:
    """Найти ffmpeg.exe рядом с установленной программой, в lib/ или PATH."""
    exe = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    installed = Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Silven\_internal")) / exe
    for c in (installed, lib_dir / exe):
        if c.exists():
            return str(c)
    return shutil.which("ffmpeg")

