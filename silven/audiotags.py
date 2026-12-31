"""Чтение и запись обложек и тегов аудиофайлов без перекодирования звука.

Поддерживает быстрое чтение встроенных обложек/тегов из MP4 (M4A/M4B), ID3v2 (MP3),
FLAC и OGG/Opus на чистом Python + резервный разбор и безопасную запись через ffmpeg (-c:a copy).
"""
from __future__ import annotations

import base64
import os
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

COVER_FILE_STEMS = ("cover", "folder", "front", "album", "artwork")
COVER_FILE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
PIC_ATTACHED_FORMATS = frozenset({"m4a", "m4b", "mp4", "mp3", "flac"})
VORBIS_PIC_FORMATS = frozenset({"ogg", "opus"})


@dataclass
class AudioTags:
    """Метаданные аудиотрека и его обложка."""

    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    date: str = ""
    track: str = ""
    genre: str = ""
    duration: float = 0.0
    cover_bytes: bytes | None = None
    cover_mime: str = ""
    cover_from_folder: bool = False


def detect_image_mime(data: bytes | None) -> str:
    """Определить MIME-тип картинки по сигнатуре байтов."""
    if not data:
        return ""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return "image/jpeg"


def supports_embedded_cover(path: str | Path) -> bool:
    """True, если контейнер позволяет безопасно вшить/удалить обложку через ffmpeg."""
    ext = Path(path).suffix.lower().lstrip(".")
    return ext in PIC_ATTACHED_FORMATS or ext in VORBIS_PIC_FORMATS


def supports_metadata_write(path: str | Path) -> bool:
    """True, если контейнер поддерживает перезапись тегов без перекодирования звука."""
    ext = Path(path).suffix.lower().lstrip(".")
    return ext in (PIC_ATTACHED_FORMATS | VORBIS_PIC_FORMATS | {"wav", "wma"})


def find_folder_cover(audio_path: str | Path) -> Path | None:
    """Найти файл обложки рядом с аудиотреком (cover.*, folder.*, <имя_трека>.*)."""
    p = Path(audio_path)
    parent = p.parent
    if not parent.is_dir():
        return None
    stems = (p.stem.casefold(), *COVER_FILE_STEMS)
    candidates: dict[str, Path] = {}
    try:
        for item in parent.iterdir():
            if item.is_file() and item.suffix.lower() in COVER_FILE_EXTS:
                candidates.setdefault(item.stem.casefold(), item)
    except OSError:
        return None
    for s in stems:
        if s in candidates:
            return candidates[s]
    return None


# ==========================================================================
# Быстрое чтение встроенных тегов и обложки без запуска подпроцессов
# ==========================================================================
def _iter_mp4_boxes(buf: bytes, start: int = 0, end: int | None = None):
    if end is None:
        end = len(buf)
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(buf[pos:pos + 4], "big")
        btype = buf[pos + 4:pos + 8]
        hdr = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = int.from_bytes(buf[pos + 8:pos + 16], "big")
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            break
        yield btype, pos + hdr, pos + size
        pos += size


def _parse_mp4_mvhd_duration(data: bytes) -> float:
    """Извлечь длительность трека (сек) из атома MP4 mvhd."""
    if len(data) < 20:
        return 0.0
    ver = data[0]
    if ver == 0:
        timescale = int.from_bytes(data[12:16], "big")
        dur = int.from_bytes(data[16:20], "big")
    elif ver == 1 and len(data) >= 32:
        timescale = int.from_bytes(data[20:24], "big")
        dur = int.from_bytes(data[24:32], "big")
    else:
        return 0.0
    return float(dur) / float(timescale) if timescale > 0 and dur > 0 else 0.0


def _read_mp4_moov_parts(path: Path) -> tuple[bytes | None, float]:
    """Прочитать атом moov/udta/meta/ilst и длительность из moov/mvhd, не загружая mdat."""
    size = path.stat().st_size
    duration = 0.0
    ilst: bytes | None = None
    with path.open("rb") as f:
        def iter_stream_boxes(start: int, end: int):
            pos = start
            while pos + 8 <= end:
                f.seek(pos)
                hdr_bytes = f.read(16)
                if len(hdr_bytes) < 8:
                    break
                box_sz = int.from_bytes(hdr_bytes[:4], "big")
                btype = hdr_bytes[4:8]
                hdr = 8
                if box_sz == 1:
                    if len(hdr_bytes) < 16:
                        break
                    box_sz = int.from_bytes(hdr_bytes[8:16], "big")
                    hdr = 16
                elif box_sz == 0:
                    box_sz = end - pos
                if box_sz < hdr or pos + box_sz > end:
                    break
                yield btype, pos + hdr, pos + box_sz
                pos += box_sz

        def walk_ilst(start: int, end: int, trail: tuple[bytes, ...]) -> bytes | None:
            for btype, dstart, dend in iter_stream_boxes(start, end):
                if btype == trail[0]:
                    inner = dstart + (4 if btype == b"meta" else 0)
                    if inner <= dend:
                        if len(trail) == 1:
                            if dend - inner <= 32 * 1024 * 1024:
                                f.seek(inner)
                                return f.read(dend - inner)
                            return None
                        found = walk_ilst(inner, dend, trail[1:])
                        if found is not None:
                            return found
            return None

        for btype, dstart, dend in iter_stream_boxes(0, size):
            if btype != b"moov":
                continue
            for sub_type, sstart, send in iter_stream_boxes(dstart, dend):
                if sub_type == b"mvhd" and duration <= 0.0 and send - sstart <= 256:
                    f.seek(sstart)
                    duration = _parse_mp4_mvhd_duration(f.read(send - sstart))
                elif sub_type == b"udta" and ilst is None:
                    ilst = walk_ilst(sstart, send, (b"meta", b"ilst"))
                if duration > 0.0 and ilst is not None:
                    break
            break
    return ilst, duration


def _read_mp4_ilst_stream(path: Path) -> bytes | None:
    """Прочитать только атом moov/udta/meta/ilst, не загружая mdat-поток в память."""
    return _read_mp4_moov_parts(path)[0]


_ID3V1_GENRES = (
    "Blues", "Classic Rock", "Country", "Dance", "Disco", "Funk", "Grunge", "Hip-Hop",
    "Jazz", "Metal", "New Age", "Oldies", "Other", "Pop", "R&B", "Rap", "Reggae", "Rock",
    "Techno", "Industrial", "Alternative", "Ska", "Death Metal", "Pranks", "Soundtrack",
    "Euro-Techno", "Ambient", "Trip-Hop", "Vocal", "Jazz+Funk", "Fusion", "Trance",
    "Classical", "Instrumental", "Acid", "House", "Game", "Sound Clip", "Gospel", "Noise",
    "AlternRock", "Bass", "Soul", "Punk", "Space", "Meditative", "Instrumental Pop",
    "Instrumental Rock", "Ethnic", "Gothic", "Darkwave", "Techno-Industrial", "Electronic",
    "Pop-Folk", "Eurodance", "Dream", "Southern Rock", "Comedy", "Cult", "Gangsta", "Top 40",
    "Christian Rap", "Pop/Funk", "Jungle", "Native American", "Cabaret", "New Wave",
    "Psychedelic", "Rave", "Showtunes", "Trailer", "Lo-Fi", "Tribal", "Acid Punk",
    "Acid Jazz", "Polka", "Retro", "Musical", "Rock & Roll", "Hard Rock",
)


def _read_mp4(path: Path, *, include_cover: bool = True) -> AudioTags:
    tags = AudioTags()
    buf, duration = _read_mp4_moov_parts(path)
    tags.duration = duration
    if not buf:
        return tags
    atom_map = {
        b"\xa9nam": "title",
        b"\xa9ART": "artist",
        b"\xa9alb": "album",
        b"aART": "album_artist",
        b"\xa9day": "date",
        b"\xa9gen": "genre",
    }
    numeric_genre = ""
    for btype, dstart, dend in _iter_mp4_boxes(buf, 0, len(buf)):
        if btype == b"covr" and not include_cover:
            continue
        for dtype, vs, ve in _iter_mp4_boxes(buf, dstart, dend):
            if dtype != b"data" or vs + 8 > ve:
                continue
            ind = int.from_bytes(buf[vs:vs + 4], "big")
            payload = buf[vs + 8:ve]
            if btype == b"covr" and include_cover and tags.cover_bytes is None and len(payload) > 8:
                tags.cover_bytes = payload
                tags.cover_mime = "image/png" if ind == 14 else detect_image_mime(payload)
            elif btype in atom_map and ind == 1:
                setattr(tags, atom_map[btype], payload.decode("utf-8", errors="replace").strip("\x00 "))
            elif btype == b"gnre" and len(payload) >= 2 and not numeric_genre:
                code = int.from_bytes(payload[:2], "big") - 1
                if 0 <= code < len(_ID3V1_GENRES):
                    numeric_genre = _ID3V1_GENRES[code]
            elif btype == b"trkn" and len(payload) >= 4:
                num = int.from_bytes(payload[2:4], "big")
                tot = int.from_bytes(payload[4:6], "big") if len(payload) >= 6 else 0
                if num:
                    tags.track = f"{num}/{tot}" if tot else str(num)
    if not tags.genre and numeric_genre:
        tags.genre = numeric_genre
    return tags


def _decode_id3_text(encoding: int, raw: bytes) -> str:
    if encoding == 0:
        return raw.split(b"\x00", 1)[0].decode("latin-1", errors="replace")
    if encoding in (1, 2):
        # UTF-16 с BOM (1) или BE (2): ищем NUL-разделитель строго на чётных границах 2-байтовых слов.
        for i in range(0, len(raw) - 1, 2):
            if raw[i] == 0 and raw[i + 1] == 0:
                raw = raw[:i]
                break
        codec = "utf-16" if encoding == 1 else "utf-16-be"
        return raw.decode(codec, errors="replace").strip("\x00")
    return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")


def _split_id3_nul(encoding: int, data: bytes) -> tuple[bytes, bytes]:
    if encoding in (1, 2):
        i = 0
        while i + 1 < len(data):
            if data[i] == 0 and data[i + 1] == 0:
                return data[:i], data[i + 2:]
            i += 2
        return data, b""
    idx = data.find(b"\x00")
    return (data[:idx], data[idx + 1:]) if idx != -1 else (data, b"")


def _synchsafe_int(raw: bytes) -> int:
    return ((raw[0] & 0x7F) << 21) | ((raw[1] & 0x7F) << 14) | ((raw[2] & 0x7F) << 7) | (raw[3] & 0x7F)


def _id3_deunsync(data: bytes) -> bytes:
    return data.replace(b"\xff\x00", b"\xff")


_MP3_BITRATES = {
    (3, 3): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),  # MPEG1 L1
    (3, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),     # MPEG1 L2
    (3, 1): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),      # MPEG1 L3
    (2, 3): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),     # MPEG2/2.5 L1
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),          # MPEG2/2.5 L2
    (2, 1): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),          # MPEG2/2.5 L3
}
_MP3_SAMPLERATES = {
    3: (44100, 48000, 32000),  # MPEG1
    2: (22050, 24000, 16000),  # MPEG2
    0: (11025, 12000, 8000),   # MPEG2.5
}


def _estimate_mp3_duration(path: Path, audio_start: int) -> float:
    """Быстро оценить длительность MP3 по первому MPEG-фрейму (Xing/Info/VBRI или CBR)."""
    try:
        file_size = path.stat().st_size
    except OSError:
        return 0.0
    if file_size <= audio_start + 4:
        return 0.0
    with path.open("rb") as f:
        f.seek(audio_start)
        buf = f.read(16384)
        has_id3v1 = False
        if file_size >= 128:
            f.seek(file_size - 128)
            has_id3v1 = f.read(3) == b"TAG"
    n = len(buf)
    pos = 0
    while pos + 4 <= n:
        if buf[pos] != 0xFF or (buf[pos + 1] & 0xE0) != 0xE0:
            pos += 1
            continue
        ver_bits = (buf[pos + 1] >> 3) & 0x03
        layer_bits = (buf[pos + 1] >> 1) & 0x03
        br_idx = (buf[pos + 2] >> 4) & 0x0F
        sr_idx = (buf[pos + 2] >> 2) & 0x03
        pad = (buf[pos + 2] >> 1) & 0x01
        chan_mode = (buf[pos + 3] >> 6) & 0x03
        if ver_bits == 1 or layer_bits == 0 or br_idx in (0, 15) or sr_idx == 3:
            pos += 1
            continue
        ver_key = 3 if ver_bits == 3 else 2
        bitrate = _MP3_BITRATES[(ver_key, layer_bits)][br_idx]
        sr = _MP3_SAMPLERATES[ver_bits][sr_idx]
        if layer_bits == 3:  # Layer I
            spf = 384
            frame_len = (12 * bitrate * 1000 // sr + pad) * 4
        elif layer_bits == 2:  # Layer II
            spf = 1152
            frame_len = 144 * bitrate * 1000 // sr + pad
        else:  # Layer III
            spf = 1152 if ver_bits == 3 else 576
            frame_len = (144 if ver_bits == 3 else 72) * bitrate * 1000 // sr + pad
        if frame_len < 16:
            pos += 1
            continue
        # Проверяем наличие следующего синхро-фрейма, если хватает буфера (отсекаем ложные 0xFFEx)
        if pos + frame_len + 2 <= n and not (buf[pos + frame_len] == 0xFF and (buf[pos + frame_len + 1] & 0xE0) == 0xE0):
            pos += 1
            continue
        # Xing / Info (VBR)
        side = (17 if chan_mode == 3 else 32) if ver_bits == 3 else (9 if chan_mode == 3 else 17)
        xoff = pos + 4 + side
        if xoff + 12 <= n and buf[xoff:xoff + 4] in (b"Xing", b"Info"):
            flags = int.from_bytes(buf[xoff + 4:xoff + 8], "big")
            if flags & 0x01:
                frames = int.from_bytes(buf[xoff + 8:xoff + 12], "big")
                if frames > 0:
                    return frames * spf / float(sr)
        # VBRI (Fraunhofer VBR)
        voff = pos + 4 + 32
        if voff + 18 <= n and buf[voff:voff + 4] == b"VBRI":
            frames = int.from_bytes(buf[voff + 14:voff + 18], "big")
            if frames > 0:
                return frames * spf / float(sr)
        # CBR оценка по размеру аудиоданных
        audio_bytes = max(0, file_size - (audio_start + pos) - (128 if has_id3v1 else 0))
        if bitrate > 0 and audio_bytes > 0:
            return (audio_bytes * 8.0) / (bitrate * 1000.0)
        return 0.0
    return 0.0


def _read_mp3(path: Path, *, include_cover: bool = True) -> AudioTags:
    tags = AudioTags()
    audio_start = 0
    body = b""
    ver = 0
    hdr_flags = 0
    tag_unsync = False
    with path.open("rb") as f:
        hdr = f.read(10)
        if len(hdr) >= 10 and hdr[:3] == b"ID3":
            ver = hdr[3]
            hdr_flags = hdr[5]
            tag_unsync = bool(hdr_flags & 0x80)
            tag_size = _synchsafe_int(hdr[6:10])
            audio_start = 10 + tag_size + (10 if (ver == 4 and (hdr_flags & 0x10)) else 0)
            body = f.read(min(tag_size, 32 * 1024 * 1024))
    if not body:
        tags.duration = _estimate_mp3_duration(path, audio_start)
        return tags
    # В ID3v2.2/2.3 флаг 0x80 применяется ко всему телу тега до разбора фреймов;
    # в ID3v2.4 — на уровне отдельных фреймов (размеры в заголовках уже с учётом unsync).
    if tag_unsync and ver != 4:
        body = _id3_deunsync(body)
    pos = 0
    if hdr_flags & 0x40 and len(body) >= 4:  # extended header
        if ver == 4:
            ext_sz = _synchsafe_int(body[:4])
            pos = ext_sz
        else:
            ext_sz = int.from_bytes(body[:4], "big")
            pos = ext_sz + 4
        if pos < 0 or pos > len(body):
            return tags
    text_map = {
        "TIT2": "title", "TT2": "title",
        "TPE1": "artist", "TP1": "artist",
        "TALB": "album", "TAL": "album",
        "TPE2": "album_artist", "TP2": "album_artist",
        "TDRC": "date", "TYER": "date", "TYE": "date",
        "TRCK": "track", "TRK": "track",
        "TCON": "genre", "TCO": "genre",
    }
    while pos < len(body):
        flags2 = 0
        if ver == 2:
            if pos + 6 > len(body):
                break
            fid = body[pos:pos + 3].decode("latin-1", errors="ignore")
            fsz = int.from_bytes(body[pos + 3:pos + 6], "big")
            fhdr = 6
        else:
            if pos + 10 > len(body):
                break
            fid = body[pos:pos + 4].decode("latin-1", errors="ignore")
            raw_fsz = body[pos + 4:pos + 8]
            fsz = _synchsafe_int(raw_fsz) if ver == 4 else int.from_bytes(raw_fsz, "big")
            flags2 = body[pos + 9]
            fhdr = 10
        if not fid.strip("\x00") or fsz <= 0 or pos + fhdr + fsz > len(body):
            break
        payload = body[pos + fhdr:pos + fhdr + fsz]
        pos += fhdr + fsz

        if ver == 3 and flags2:
            compressed = bool(flags2 & 0x80)
            encrypted = bool(flags2 & 0x40)
            grouped = bool(flags2 & 0x20)
            if compressed:
                if len(payload) < 4:
                    continue
                payload = payload[4:]
            if encrypted:
                continue
            if grouped:
                if len(payload) < 1:
                    continue
                payload = payload[1:]
            if compressed:
                try:
                    payload = zlib.decompress(payload)
                except zlib.error:
                    continue
        elif ver == 4:
            frame_unsync = bool(flags2 & 0x02)
            if tag_unsync or frame_unsync:
                payload = _id3_deunsync(payload)
            if flags2:
                grouped = bool(flags2 & 0x40)
                compressed = bool(flags2 & 0x08)
                encrypted = bool(flags2 & 0x04)
                has_dli = bool(flags2 & 0x01)
                if grouped:
                    if len(payload) < 1:
                        continue
                    payload = payload[1:]
                if encrypted:
                    continue
                if has_dli:
                    if len(payload) < 4:
                        continue
                    payload = payload[4:]
                if compressed:
                    try:
                        payload = zlib.decompress(payload)
                    except zlib.error:
                        continue

        if fid in text_map and payload:
            val = _decode_id3_text(payload[0], payload[1:]).strip()
            field = text_map[fid]
            if val and not getattr(tags, field):
                setattr(tags, field, val)
        elif fid in ("TLEN", "TLE") and payload and tags.duration <= 0.0:
            raw_ms = _decode_id3_text(payload[0], payload[1:]).strip()
            try:
                ms = float(raw_ms)
                if ms > 0:
                    tags.duration = ms / 1000.0
            except ValueError:
                pass
        elif include_cover and fid == "APIC" and len(payload) > 4 and tags.cover_bytes is None:
            enc = payload[0]
            mime_raw, rest = payload[1:].split(b"\x00", 1) if b"\x00" in payload[1:] else (b"image/jpeg", b"")
            if rest:
                _pic_type = rest[0]
                _, img_data = _split_id3_nul(enc, rest[1:])
                if img_data:
                    tags.cover_bytes = img_data
                    mime = mime_raw.decode("latin-1", errors="ignore").strip().lower()
                    tags.cover_mime = mime if "/" in mime else detect_image_mime(img_data)
        elif include_cover and fid == "PIC" and len(payload) > 6 and tags.cover_bytes is None:
            enc = payload[0]
            _, img_data = _split_id3_nul(enc, payload[5:])
            if img_data:
                tags.cover_bytes = img_data
                tags.cover_mime = detect_image_mime(img_data)
    if tags.duration <= 0.0:
        tags.duration = _estimate_mp3_duration(path, audio_start)
    return tags


def _parse_flac_picture(block: bytes) -> tuple[bytes | None, str]:
    if len(block) < 32:
        return None, ""
    pos = 4  # picture type
    mime_len = int.from_bytes(block[pos:pos + 4], "big")
    pos += 4
    if pos + mime_len + 4 > len(block):
        return None, ""
    mime = block[pos:pos + mime_len].decode("latin-1", errors="ignore").lower()
    pos += mime_len
    desc_len = int.from_bytes(block[pos:pos + 4], "big")
    pos += 4 + desc_len + 16  # skip width, height, depth, colors
    if pos + 4 > len(block):
        return None, ""
    data_len = int.from_bytes(block[pos:pos + 4], "big")
    pos += 4
    if data_len <= 0 or pos + data_len > len(block):
        return None, ""
    img = block[pos:pos + data_len]
    return img, mime if "/" in mime else detect_image_mime(img)


def _apply_vorbis_comment(tags: AudioTags, comment: str, *, include_cover: bool = True) -> None:
    if "=" not in comment:
        return
    k, v = comment.split("=", 1)
    ku = k.strip().upper()
    if ku == "METADATA_BLOCK_PICTURE":
        if include_cover and tags.cover_bytes is None:
            try:
                raw_pic = base64.b64decode(v.strip())
                img, mime = _parse_flac_picture(raw_pic)
                if img:
                    tags.cover_bytes = img
                    tags.cover_mime = mime
            except Exception:
                pass
        return
    mapping = {
        "TITLE": "title",
        "ARTIST": "artist",
        "ALBUM": "album",
        "ALBUMARTIST": "album_artist",
        "ALBUM_ARTIST": "album_artist",
        "DATE": "date",
        "YEAR": "date",
        "TRACKNUMBER": "track",
        "TRACK": "track",
        "GENRE": "genre",
    }
    if ku in mapping and not getattr(tags, mapping[ku]):
        setattr(tags, mapping[ku], v.strip())


def _read_vorbis_comments_block(tags: AudioTags, data: bytes, *, include_cover: bool = True) -> None:
    if len(data) < 8:
        return
    vlen = int.from_bytes(data[:4], "little")
    pos = 4 + vlen
    if pos + 4 > len(data):
        return
    count = int.from_bytes(data[pos:pos + 4], "little")
    pos += 4
    for _ in range(min(count, 512)):
        if pos + 4 > len(data):
            break
        clen = int.from_bytes(data[pos:pos + 4], "little")
        pos += 4
        if clen < 0 or pos + clen > len(data):
            break
        _apply_vorbis_comment(tags, data[pos:pos + clen].decode("utf-8", errors="replace"), include_cover=include_cover)
        pos += clen


def _read_flac(path: Path, *, include_cover: bool = True) -> AudioTags:
    tags = AudioTags()
    with path.open("rb") as f:
        if f.read(4) != b"fLaC":
            return tags
        while True:
            hdr = f.read(4)
            if len(hdr) < 4:
                break
            is_last = bool(hdr[0] & 0x80)
            btype = hdr[0] & 0x7F
            length = int.from_bytes(hdr[1:4], "big")
            if length > 32 * 1024 * 1024:
                break
            if btype == 6 and not include_cover:
                f.seek(length, os.SEEK_CUR)
                if is_last:
                    break
                continue
            data = f.read(length)
            if len(data) < length:
                break
            if btype == 0 and len(data) >= 18:
                packed = int.from_bytes(data[10:18], "big")
                sr = (packed >> 44) & 0xFFFFF
                total_samples = packed & 0xFFFFFFFFF
                if sr > 0 and total_samples > 0:
                    tags.duration = total_samples / float(sr)
            elif btype == 4:
                _read_vorbis_comments_block(tags, data, include_cover=include_cover)
            elif btype == 6 and include_cover and tags.cover_bytes is None:
                img, mime = _parse_flac_picture(data)
                if img:
                    tags.cover_bytes = img
                    tags.cover_mime = mime
            if is_last:
                break
    return tags


def _parse_ogg_comment_block(block: bytes) -> tuple[bytes, list[str]]:
    raw: list[str] = []
    if len(block) >= 8:
        vlen = struct.unpack_from("<I", block, 0)[0]
        cpos = 4 + vlen
        if cpos + 4 <= len(block):
            count = struct.unpack_from("<I", block, cpos)[0]
            cpos += 4
            for _ in range(min(count, 4096)):
                if cpos + 4 > len(block):
                    break
                clen = struct.unpack_from("<I", block, cpos)[0]
                cpos += 4
                if cpos + clen > len(block):
                    break
                raw.append(block[cpos:cpos + clen].decode("utf-8", errors="replace"))
                cpos += clen
    return block, raw


def _extract_ogg_comments_raw(path: Path, *, max_bytes: int) -> tuple[bytes, list[str]]:
    """Собрать Ogg-пакеты по серийному номеру и таблице сегментов; вернуть (блок_тегов, строки)."""
    with path.open("rb") as f:
        head = f.read(max_bytes)

    cur_packet: dict[int, bytearray] = {}
    stream_kind: dict[int, str] = {}
    audio_serial: int | None = None
    fallback_comment: bytes | None = None

    pos = 0
    total = len(head)
    while pos + 27 <= total:
        if head[pos:pos + 4] != b"OggS":
            break
        header_type = head[pos + 5]
        serial = struct.unpack_from("<I", head, pos + 14)[0]
        nsegs = head[pos + 26]
        body_start = pos + 27 + nsegs
        if body_start > total:
            break
        seg_table = head[pos + 27:body_start]
        page_end = body_start + sum(seg_table)
        pos = page_end

        # Игнорируем нецелевые логические потоки (Skeleton/Theora/субтитры/второй аудиопоток)
        if stream_kind.get(serial) == "other":
            continue
        if audio_serial is not None and serial != audio_serial:
            continue

        if header_type & 0x02:  # BOS
            cur_packet[serial] = bytearray()
        elif not (header_type & 0x01):  # не продолжение предыдущего пакета
            cur_packet[serial] = bytearray()
        buf = cur_packet.setdefault(serial, bytearray())

        offset = body_start
        for lace in seg_table:
            seg_end = offset + lace
            if seg_end > total:
                # Достигнут лимит max_bytes внутри пакета — дальше только частичные данные.
                buf.extend(head[offset:total])
                offset = total
                break
            buf.extend(head[offset:seg_end])
            offset = seg_end
            if lace < 255:
                pkt = bytes(buf)
                buf.clear()
                kind = stream_kind.get(serial)
                if kind is None:
                    if pkt.startswith(b"OpusHead"):
                        stream_kind[serial] = "opus"
                        audio_serial = serial
                    elif pkt.startswith(b"\x01vorbis"):
                        stream_kind[serial] = "vorbis"
                        audio_serial = serial
                    elif fallback_comment is None and pkt.startswith((b"OpusTags", b"\x03vorbis")):
                        sig = b"OpusTags" if pkt.startswith(b"OpusTags") else b"\x03vorbis"
                        fallback_comment = pkt[len(sig):]
                    else:
                        stream_kind[serial] = "other"
                        cur_packet.pop(serial, None)
                        break
                elif serial == audio_serial:
                    sig = b"OpusTags" if kind == "opus" else b"\x03vorbis"
                    if pkt.startswith(sig):
                        return _parse_ogg_comment_block(pkt[len(sig):])
        if (header_type & 0x04) and serial == audio_serial:  # EOS первого аудиопотока
            break

    # Если пакет комментариев не завершился в пределах max_bytes (например, огромная обложка при include_cover=False),
    # всё равно пробуем разобрать текстовую часть заголовка первого аудиопотока.
    if audio_serial is not None and audio_serial in cur_packet:
        kind = stream_kind.get(audio_serial)
        sig = b"OpusTags" if kind == "opus" else b"\x03vorbis"
        partial = bytes(cur_packet[audio_serial])
        if partial.startswith(sig):
            return _parse_ogg_comment_block(partial[len(sig):])
    if fallback_comment is not None:
        return _parse_ogg_comment_block(fallback_comment)
    return b"", []


def _read_ogg_tail_duration(path: Path, serial: int, sample_rate: int, pre_skip: int = 0) -> float:
    """Найти последний granule_pos аудиопотока в хвосте Ogg-файла и вычислить длительность."""
    if sample_rate <= 0:
        return 0.0
    try:
        file_size = path.stat().st_size
    except OSError:
        return 0.0
    read_sz = min(file_size, 65536)
    if read_sz < 27:
        return 0.0
    with path.open("rb") as f:
        f.seek(file_size - read_sz)
        tail = f.read(read_sz)
    best_granule = -1
    idx = tail.find(b"OggS")
    while idx != -1 and idx + 27 <= len(tail):
        page_serial = struct.unpack_from("<I", tail, idx + 14)[0]
        if page_serial == serial:
            granule = struct.unpack_from("<q", tail, idx + 6)[0]
            if granule > best_granule:
                best_granule = granule
        idx = tail.find(b"OggS", idx + 4)
    if best_granule > pre_skip:
        return (best_granule - pre_skip) / float(sample_rate)
    return 0.0


def _read_ogg(path: Path, *, include_cover: bool = True) -> AudioTags:
    """Считать Vorbis/Opus-комментарии (включая METADATA_BLOCK_PICTURE) и длительность из Ogg."""
    tags = AudioTags()
    limit = 16 * 1024 * 1024 if include_cover else 512 * 1024
    block, _ = _extract_ogg_comments_raw(path, max_bytes=limit)
    if block:
        _read_vorbis_comments_block(tags, block, include_cover=include_cover)
    # Быстро считываем sample_rate и serial первого аудиопотока из BOS-страницы
    try:
        with path.open("rb") as f:
            head = f.read(4096)
        pos = 0
        while pos + 27 <= len(head) and head[pos:pos + 4] == b"OggS":
            serial = struct.unpack_from("<I", head, pos + 14)[0]
            nsegs = head[pos + 26]
            body_start = pos + 27 + nsegs
            if body_start > len(head):
                break
            body_len = sum(head[pos + 27:body_start])
            pkt = head[body_start:body_start + body_len]
            if pkt.startswith(b"OpusHead") and len(pkt) >= 12:
                pre_skip = struct.unpack_from("<H", pkt, 10)[0]
                tags.duration = _read_ogg_tail_duration(path, serial, 48000, pre_skip=pre_skip)
                break
            if pkt.startswith(b"\x01vorbis") and len(pkt) >= 16:
                sr = struct.unpack_from("<I", pkt, 12)[0]
                tags.duration = _read_ogg_tail_duration(path, serial, sr)
                break
            pos = body_start + body_len
    except OSError:
        pass
    return tags


def _read_wav(path: Path) -> AudioTags:
    """Прочитать длительность WAV по чанкам fmt и data без загрузки всего файла."""
    tags = AudioTags()
    with path.open("rb") as f:
        hdr = f.read(12)
        if len(hdr) < 12 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
            return tags
        byte_rate = 0
        data_size = 0
        for _ in range(64):
            ch = f.read(8)
            if len(ch) < 8:
                break
            cid = ch[:4]
            csz = struct.unpack_from("<I", ch, 4)[0]
            if cid == b"fmt " and csz >= 16:
                fmt_body = f.read(16)
                if len(fmt_body) == 16:
                    byte_rate = struct.unpack_from("<I", fmt_body, 8)[0]
                rem = csz - 16 + (csz & 1)
                if rem > 0:
                    f.seek(rem, os.SEEK_CUR)
            elif cid == b"data":
                data_size = csz
                break
            else:
                f.seek(csz + (csz & 1), os.SEEK_CUR)
        if byte_rate > 0 and data_size > 0:
            tags.duration = data_size / float(byte_rate)
    return tags


def _unescape_ffmetadata(val: str) -> str:
    """Снять экранирование формата ffmetadata (\\=, \\;, \\#, \\\\, \\n)."""
    out: list[str] = []
    i = 0
    n = len(val)
    while i < n:
        ch = val[i]
        if ch == "\\" and i + 1 < n:
            nxt = val[i + 1]
            out.append("\n" if nxt == "n" else nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _escape_ffmetadata(val: str) -> str:
    return (
        val.replace("\\", "\\\\")
        .replace("=", "\\=")
        .replace(";", "\\;")
        .replace("#", "\\#")
        .replace("\n", "\\\n")
    )


def _read_tags_via_ffmpeg(path: Path, ffmpeg: str, *, include_cover: bool = True) -> AudioTags:
    """Резервное чтение текстовых тегов и встроенной обложки через ffmpeg."""
    tags = AudioTags()
    flags = 0x08000000 if sys.platform == "win32" else 0
    try:
        meta = subprocess.run(
            [ffmpeg, "-v", "error", "-i", str(path), "-f", "ffmetadata", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, creationflags=flags,
        )
    except (OSError, subprocess.SubprocessError):
        return tags
    key_map = {
        "title": "title",
        "artist": "artist",
        "album": "album",
        "album_artist": "album_artist",
        "date": "date",
        "track": "track",
        "genre": "genre",
    }
    # Склеиваем логические строки с экранированным переносом ('\' в конце строки)
    logical_lines: list[str] = []
    buf_line = ""
    for raw_line in meta.stdout.splitlines():
        if buf_line:
            buf_line += "\n" + raw_line
        else:
            buf_line = raw_line
        # Считаем число подряд идущих '\' в конце строки: нечётное — перенос экранирован
        bs = len(buf_line) - len(buf_line.rstrip("\\"))
        if bs % 2 == 1:
            buf_line = buf_line[:-1]
            continue
        logical_lines.append(buf_line)
        buf_line = ""
    if buf_line:
        logical_lines.append(buf_line)

    for line in logical_lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            # Началась секция [CHAPTER] или [STREAM] — глобальные теги трека закончились
            break
        if "=" in line and not line.startswith((";", "#")):
            k, v = line.split("=", 1)
            field = key_map.get(k.strip().lower())
            val = _unescape_ffmetadata(v).strip()
            if field and val:
                setattr(tags, field, val)
    # Пробуем вытащить attached picture, если она нужна и есть
    if include_cover:
        try:
            pic = subprocess.run(
                [ffmpeg, "-v", "error", "-i", str(path), "-map", "0:v:0", "-c:v", "copy", "-f", "image2pipe", "-"],
                capture_output=True, timeout=15, creationflags=flags,
            )
            if pic.returncode == 0 and len(pic.stdout) > 16:
                tags.cover_bytes = pic.stdout
                tags.cover_mime = detect_image_mime(pic.stdout)
        except (OSError, subprocess.SubprocessError):
            pass
    return tags


def read_audio_tags(
    path: str | Path,
    ffmpeg: str | None = None,
    *,
    include_folder_cover: bool = True,
    include_cover: bool = True,
) -> AudioTags:
    """Прочитать теги и обложку аудиотрека (с быстрым парсером + резервом ffmpeg)."""
    p = Path(path)
    ext = p.suffix.lower().lstrip(".")
    tags = AudioTags()
    try:
        if ext in ("m4a", "m4b", "mp4"):
            tags = _read_mp4(p, include_cover=include_cover)
        elif ext == "mp3":
            tags = _read_mp3(p, include_cover=include_cover)
        elif ext == "flac":
            tags = _read_flac(p, include_cover=include_cover)
        elif ext in ("ogg", "opus"):
            tags = _read_ogg(p, include_cover=include_cover)
        elif ext == "wav":
            tags = _read_wav(p)
    except OSError:
        tags = AudioTags()

    has_any_text = any((tags.title, tags.artist, tags.album, tags.date, tags.track, tags.genre))
    if ffmpeg and not has_any_text and (not include_cover or tags.cover_bytes is None):
        fast_duration = tags.duration
        tags = _read_tags_via_ffmpeg(p, ffmpeg, include_cover=include_cover)
        if tags.duration <= 0.0 and fast_duration > 0.0:
            tags.duration = fast_duration

    if include_cover and include_folder_cover and tags.cover_bytes is None:
        cov = find_folder_cover(p)
        if cov is not None:
            try:
                data = cov.read_bytes()
                if data:
                    tags.cover_bytes = data
                    tags.cover_mime = detect_image_mime(data)
                    tags.cover_from_folder = True
            except OSError:
                pass
    return tags


# ==========================================================================
# Запись тегов и обложки без перекодирования звука
# ==========================================================================
def encode_flac_picture(img_bytes: bytes, mime: str | None = None, width: int = 0, height: int = 0) -> str:
    """Собрать Base64-блок METADATA_BLOCK_PICTURE по спецификации FLAC (тип 3 = Front Cover)."""
    mime_b = (mime or detect_image_mime(img_bytes) or "image/jpeg").encode("ascii", errors="ignore")
    block = (
        struct.pack(">II", 3, len(mime_b))
        + mime_b
        + struct.pack(">IIIII", 0, width, height, 24, 0)
        + struct.pack(">I", len(img_bytes))
        + img_bytes
    )
    return base64.b64encode(block).decode("ascii")


def _atomic_replace(src_tmp: Path, dst: Path, *, orig_sig: tuple[int, int] | None = None) -> None:
    """Атомарная замена файла с коротким ожиданием, если Windows ещё держит дескриптор."""
    for attempt in range(10):
        if orig_sig is not None:
            cur_stat = dst.stat()
            if (cur_stat.st_size, cur_stat.st_mtime_ns) != orig_sig:
                raise OSError("Audio file was modified externally while saving tags.")
        try:
            os.replace(src_tmp, dst)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.06)


def write_audio_tags(
    path: str | Path,
    tags: AudioTags,
    *,
    ffmpeg: str,
    cover_action: str = "keep",
    cover_bytes: bytes | None = None,
    before_replace: Callable[[], None] | None = None,
    fields: set[str] | None = None,
) -> None:
    """Сохранить теги и обложку в файл с копированием аудиопотока (-c:a copy).

    cover_action:
      - 'keep': сохранить прежнюю встроенную обложку файла;
      - 'set': вшить cover_bytes как основную обложку;
      - 'remove': удалить встроенную обложку из файла.
    before_replace: опциональный хук (освободить файл в плеере перед os.replace).
    """
    p = Path(path)
    ext = p.suffix.lower().lstrip(".")
    if not p.is_file():
        raise FileNotFoundError(f"Audio file not found: {p}")
    orig_stat = p.stat()
    orig_sig = (orig_stat.st_size, orig_stat.st_mtime_ns)
    if cover_action not in ("keep", "set", "remove"):
        raise ValueError(f"Unknown cover_action: {cover_action}")
    if not supports_metadata_write(p):
        raise ValueError(f"Editing tags for .{ext} files is not supported yet.")
    if cover_action == "set":
        if not cover_bytes:
            raise ValueError("No cover image provided.")
        if not supports_embedded_cover(p):
            raise ValueError(f".{ext} container does not support embedded cover art.")

    workdir = tempfile.mkdtemp(prefix="silven-tags-")
    tmp_out = p.with_name(f".{p.stem}.{os.getpid()}.silven-tagtmp{p.suffix}")
    flags = 0x08000000 if sys.platform == "win32" else 0
    try:
        cmd: list[str] = [ffmpeg, "-v", "error", "-y", "-i", str(p)]
        if ext in VORBIS_PIC_FORMATS:
            keep_cover: tuple[bytes | None, str] = (None, "")
            _, raw_comments = _extract_ogg_comments_raw(p, max_bytes=16 * 1024 * 1024)
            if cover_action == "keep":
                existing = _read_ogg(p, include_cover=True)
                keep_cover = (existing.cover_bytes, existing.cover_mime)
            b64: str | None = None
            if cover_action == "set" and cover_bytes:
                b64 = encode_flac_picture(cover_bytes)
            elif cover_action == "keep" and keep_cover[0]:
                b64 = encode_flac_picture(keep_cover[0], keep_cover[1])
            if b64 is not None:
                # Передаём все исходные комментарии (REPLAYGAIN, DESCRIPTION…) + новую обложку через ffmetadata.
                lines = [";FFMETADATA1"]
                for entry in raw_comments:
                    if "=" not in entry:
                        continue
                    ck, cv = entry.split("=", 1)
                    if ck.strip().upper() == "METADATA_BLOCK_PICTURE":
                        continue
                    lines.append(f"{_escape_ffmetadata(ck)}={_escape_ffmetadata(cv)}")
                lines.append(f"METADATA_BLOCK_PICTURE={_escape_ffmetadata(b64)}")
                meta_path = Path(workdir) / "vorbis.ffmetadata"
                meta_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
                cmd += ["-i", str(meta_path), "-map", "0:a", "-map_metadata", "0", "-map_metadata:s:a:0", "1:g", "-c:a", "copy"]
            else:
                cmd += ["-map", "0:a", "-c:a", "copy"]
                if cover_action == "remove":
                    cmd += ["-metadata", "METADATA_BLOCK_PICTURE=", "-metadata:s:a:0", "METADATA_BLOCK_PICTURE="]
        elif ext in PIC_ATTACHED_FORMATS:
            if cover_action == "set":
                cov_ext = {
                    "image/png": ".png",
                    "image/webp": ".webp",
                    "image/bmp": ".bmp",
                    "image/gif": ".gif",
                }.get(detect_image_mime(cover_bytes), ".jpg")
                cov_path = Path(workdir) / f"cover{cov_ext}"
                cov_path.write_bytes(cover_bytes or b"")
                cmd += [
                    "-i", str(cov_path),
                    "-map", "0:a", "-map", "1:0",
                    "-c:a", "copy", "-c:v", "mjpeg", "-disposition:v:0", "attached_pic",
                ]
                if ext == "mp3":
                    cmd += ["-id3v2_version", "3",
                            "-metadata:s:v", "title=Album cover",
                            "-metadata:s:v", "comment=Cover (front)"]
            elif cover_action == "remove":
                cmd += ["-map", "0:a", "-c:a", "copy"]
                if ext == "mp3":
                    cmd += ["-id3v2_version", "3"]
            else:
                cmd += ["-map", "0:a", "-map", "0:v?", "-c", "copy"]
                if ext == "mp3":
                    cmd += ["-id3v2_version", "3"]
        else:  # wav / wma
            cmd += ["-map", "0:a", "-c:a", "copy"]

        # Очищаем или записываем каждое редактируемое поле (пустая строка стирает старый тег в ffmpeg)
        meta_pairs = (
            ("title", tags.title),
            ("artist", tags.artist),
            ("album", tags.album),
            ("album_artist", tags.album_artist),
            ("date", tags.date),
            ("track", tags.track),
            ("genre", tags.genre),
        )
        for key, val in meta_pairs:
            if fields is not None and key not in fields:
                continue
            cmd += ["-metadata", f"{key}={val.strip()}"]
            if ext in VORBIS_PIC_FORMATS:
                cmd += ["-metadata:s:a:0", f"{key}={val.strip()}"]
        cmd.append(str(tmp_out))

        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, creationflags=flags
        )
        if res.returncode != 0 or not tmp_out.is_file() or tmp_out.stat().st_size == 0:
            err = (res.stderr or "").strip() or f"ffmpeg exited with code {res.returncode}"
            raise RuntimeError(err)

        if before_replace is not None:
            before_replace()
        _atomic_replace(tmp_out, p, orig_sig=orig_sig)
    finally:
        try:
            if tmp_out.exists():
                tmp_out.unlink()
        except OSError:
            pass
        for item in Path(workdir).glob("*"):
            try:
                item.unlink()
            except OSError:
                pass
        try:
            Path(workdir).rmdir()
        except OSError:
            pass
