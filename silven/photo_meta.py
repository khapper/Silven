"""Чтение и перенос метаданных фото (EXIF / GPS / геометрия) на чистом Python + struct.

Модуль не импортирует PySide6 и Pillow.
Поддерживает чтение EXIF/GPS из JPEG (APP1), WebP (EXIF chunk), TIFF и PNG (eXIf chunk),
а также нормализацию Orientation=1 и вставку EXIF в JPEG и WebP при экспорте копии.
"""
from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

# Типы TIFF IFD: (размер одного элемента в байтах)
_TIFF_TYPE_SIZES: dict[int, int] = {
    1: 1,   # BYTE
    2: 1,   # ASCII
    3: 2,   # SHORT
    4: 4,   # LONG
    5: 8,   # RATIONAL
    6: 1,   # SBYTE
    7: 1,   # UNDEFINED
    8: 2,   # SSHORT
    9: 4,   # SLONG
    10: 8,  # SRATIONAL
    11: 4,  # FLOAT
    12: 8,  # DOUBLE
}

_ORIENTATION_LABELS: dict[int, str] = {
    1: "Normal",
    2: "Flipped horizontally",
    3: "Rotated 180°",
    4: "Flipped vertically",
    5: "Rotated 90° CCW + flipped",
    6: "Rotated 90° CW",
    7: "Rotated 90° CW + flipped",
    8: "Rotated 90° CCW",
}

_EXT_FORMAT_NAMES: dict[str, str] = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".jpe": "JPEG",
    ".png": "PNG",
    ".webp": "WebP",
    ".bmp": "BMP",
    ".gif": "GIF",
    ".tif": "TIFF",
    ".tiff": "TIFF",
    ".avif": "AVIF",
    ".heic": "HEIC",
    ".heif": "HEIF",
    ".ico": "ICO",
}

_MAX_EXIF_BYTES = 2 * 1024 * 1024
_MAX_IFD_ENTRIES = 512


@dataclass(frozen=True)
class PhotoMeta:
    """Сводная информация о файле изображения, камере (EXIF) и геолокации (GPS)."""

    path: Path
    file_name: str
    folder: str
    format_name: str
    file_size: int
    modified_at: str
    width: int = 0
    height: int = 0
    has_alpha: bool | None = None

    has_exif: bool = False
    make: str = ""
    model: str = ""
    lens_model: str = ""
    date_taken: str = ""
    exposure_time: str = ""
    f_number: str = ""
    iso: str = ""
    focal_length: str = ""
    orientation: int | None = None
    software: str = ""

    has_gps: bool = False
    gps_lat: float | None = None
    gps_lon: float | None = None
    gps_altitude: float | None = None

    @property
    def dimensions_text(self) -> str:
        if self.width > 0 and self.height > 0:
            return f"{self.width} × {self.height} px"
        return "Unknown"

    @property
    def megapixels_text(self) -> str:
        if self.width <= 0 or self.height <= 0:
            return ""
        mp = (self.width * self.height) / 1_000_000.0
        if mp >= 10.0:
            return f"{mp:.1f} MP"
        if mp >= 0.1:
            return f"{mp:.2f} MP"
        return f"{self.width * self.height:,} px"

    @property
    def aspect_ratio_text(self) -> str:
        if self.width <= 0 or self.height <= 0:
            return ""
        g = math.gcd(self.width, self.height)
        rw, rh = self.width // g, self.height // g
        if rw <= 32 and rh <= 32:
            return f"{rw}:{rh}"
        ratio = self.width / self.height
        if ratio >= 1.0:
            return f"{ratio:.2f}:1"
        return f"1:{(1.0 / ratio):.2f}"

    @property
    def file_size_text(self) -> str:
        return format_file_size(self.file_size)

    @property
    def camera_display(self) -> str:
        make = self.make.strip()
        model = self.model.strip()
        if make and model:
            if model.casefold().startswith(make.casefold()):
                return model
            return f"{make} {model}"
        return model or make

    @property
    def exposure_summary(self) -> str:
        parts = [p for p in (self.exposure_time, self.f_number, self.iso, self.focal_length) if p]
        return "  ·  ".join(parts)

    @property
    def orientation_text(self) -> str:
        if self.orientation is None:
            return ""
        return _ORIENTATION_LABELS.get(self.orientation, str(self.orientation))

    @property
    def has_camera_info(self) -> bool:
        return bool(
            self.camera_display
            or self.lens_model
            or self.date_taken
            or self.exposure_summary
            or self.software
        )

    @property
    def gps_text(self) -> str:
        if not self.has_gps or self.gps_lat is None or self.gps_lon is None:
            return ""
        lat_dir = "N" if self.gps_lat >= 0 else "S"
        lon_dir = "E" if self.gps_lon >= 0 else "W"
        base = f"{abs(self.gps_lat):.6f}° {lat_dir}, {abs(self.gps_lon):.6f}° {lon_dir}"
        if self.gps_altitude is not None:
            base += f" ({self.gps_altitude:.0f} m)"
        return base

    def to_clipboard_text(self) -> str:
        lines = [
            f"File: {self.file_name}",
            f"Folder: {self.folder}",
            f"Format: {self.format_name}",
            f"Size: {self.file_size_text}",
        ]
        if self.modified_at:
            lines.append(f"Modified: {self.modified_at}")
        if self.width > 0 and self.height > 0:
            dim = f"{self.dimensions_text} ({self.megapixels_text}, {self.aspect_ratio_text})"
            lines.append(f"Image: {dim}")
        if self.has_alpha is not None:
            lines.append(f"Transparency: {'Alpha channel' if self.has_alpha else 'Opaque'}")
        if self.camera_display:
            lines.append(f"Camera: {self.camera_display}")
        if self.lens_model:
            lines.append(f"Lens: {self.lens_model}")
        if self.date_taken:
            lines.append(f"Date taken: {self.date_taken}")
        if self.exposure_summary:
            lines.append(f"Exposure: {self.exposure_summary}")
        if self.software:
            lines.append(f"Software: {self.software}")
        if self.gps_text:
            lines.append(f"GPS: {self.gps_text}")
        return "\n".join(lines)


def format_file_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    return f"{size / (1024 * 1024 * 1024):.2f} GB"


def detect_format(header: bytes, path: Path) -> str:
    if header.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "WebP"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if header.startswith(b"BM"):
        return "BMP"
    if header.startswith((b"II\x2a\x00", b"MM\x00\x2a")):
        return "TIFF"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12]
        if brand in (b"avif", b"avis"):
            return "AVIF"
        if brand in (b"heic", b"heix", b"hevc", b"mif1", b"msf1"):
            return "HEIC"
    return _EXT_FORMAT_NAMES.get(path.suffix.lower(), path.suffix.lstrip(".").upper() or "Image")


def _extract_exif_from_jpeg_stream(fh) -> bytes | None:
    if fh.read(2) != b"\xff\xd8":
        return None
    while True:
        b = fh.read(1)
        if not b:
            return None
        while b != b"\xff":
            b = fh.read(1)
            if not b:
                return None
        marker = fh.read(1)
        while marker == b"\xff":
            marker = fh.read(1)
        if not marker:
            return None
        m = marker[0]
        # SOS (0xDA) или EOI (0xD9) — дальше данные изображения, метаданные кончились.
        if m in (0xDA, 0xD9):
            return None
        # Маркеры без длины (RST0..RST7, TEM)
        if 0xD0 <= m <= 0xD7 or m == 0x01:
            continue
        raw_len = fh.read(2)
        if len(raw_len) < 2:
            return None
        seg_len = struct.unpack(">H", raw_len)[0]
        if seg_len < 2:
            return None
        body_len = seg_len - 2
        if m == 0xE1 and body_len >= 14:
            prefix = fh.read(6)
            if prefix == b"Exif\x00\x00":
                rem = body_len - 6
                if rem > _MAX_EXIF_BYTES:
                    return None
                data = fh.read(rem)
                if len(data) == rem and data[:4] in (b"II\x2a\x00", b"MM\x00\x2a"):
                    return data
                return None
            fh.seek(body_len - len(prefix), 1)
        else:
            fh.seek(body_len, 1)


def _extract_exif_from_webp_stream(fh) -> bytes | None:
    head = fh.read(12)
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WEBP":
        return None
    while True:
        chunk_hdr = fh.read(8)
        if len(chunk_hdr) < 8:
            return None
        fourcc = chunk_hdr[:4]
        size = struct.unpack("<I", chunk_hdr[4:8])[0]
        pad = size & 1
        if fourcc == b"EXIF":
            if size > _MAX_EXIF_BYTES:
                return None
            data = fh.read(size)
            if len(data) != size:
                return None
            if data.startswith(b"Exif\x00\x00"):
                data = data[6:]
            if data[:4] in (b"II\x2a\x00", b"MM\x00\x2a"):
                return data
            return None
        fh.seek(size + pad, 1)


def _extract_exif_from_png_stream(fh) -> bytes | None:
    if fh.read(8) != b"\x89PNG\r\n\x1a\n":
        return None
    while True:
        hdr = fh.read(8)
        if len(hdr) < 8:
            return None
        length = struct.unpack(">I", hdr[:4])[0]
        ctype = hdr[4:8]
        if ctype == b"eXIf":
            if length > _MAX_EXIF_BYTES:
                return None
            data = fh.read(length)
            if len(data) == length and data[:4] in (b"II\x2a\x00", b"MM\x00\x2a"):
                return data
            return None
        if ctype == b"IEND":
            return None
        fh.seek(length + 4, 1)  # data + CRC


def extract_exif_bytes(path: Path) -> bytes | None:
    """Извлечь сырой TIFF-блок EXIF (без 'Exif\\0\\0') из JPEG, WebP, TIFF или PNG."""
    path = Path(path)
    try:
        with path.open("rb") as fh:
            head = fh.read(12)
            fh.seek(0)
            if head.startswith(b"\xff\xd8"):
                return _extract_exif_from_jpeg_stream(fh)
            if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                return _extract_exif_from_webp_stream(fh)
            if head.startswith(b"\x89PNG\r\n\x1a\n"):
                return _extract_exif_from_png_stream(fh)
            if head.startswith((b"II\x2a\x00", b"MM\x00\x2a")):
                data = fh.read(_MAX_EXIF_BYTES + 1)
                return data if len(data) <= _MAX_EXIF_BYTES else None
    except OSError:
        return None
    return None


def _parse_ifd(buf: bytes, offset: int, endian: str) -> dict[int, tuple[int, int, Any]]:
    """Разобрать один TIFF IFD: вернуть {tag: (type_id, count, decoded_value)}."""
    if offset < 0 or offset + 2 > len(buf):
        return {}
    count = struct.unpack_from(f"{endian}H", buf, offset)[0]
    if count > _MAX_IFD_ENTRIES:
        count = _MAX_IFD_ENTRIES
    out: dict[int, tuple[int, int, Any]] = {}
    pos = offset + 2
    for _ in range(count):
        if pos + 12 > len(buf):
            break
        tag, dtype, n, val_field = struct.unpack_from(f"{endian}HHII", buf, pos)
        type_size = _TIFF_TYPE_SIZES.get(dtype)
        if type_size is not None and n > 0:
            total = type_size * n
            if total <= 4:
                val_off = pos + 8
            else:
                val_off = val_field
            if 0 <= val_off and val_off + total <= len(buf) and total <= 65536:
                val = _decode_tiff_value(buf, val_off, dtype, n, endian)
                out[tag] = (dtype, n, val)
        pos += 12
    return out


def _decode_tiff_value(buf: bytes, offset: int, dtype: int, count: int, endian: str) -> Any:
    if dtype == 2:  # ASCII
        raw = buf[offset : offset + count]
        return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
    if dtype in (1, 7):  # BYTE / UNDEFINED
        return buf[offset : offset + count]
    if dtype == 3:  # SHORT
        vals = struct.unpack_from(f"{endian}{count}H", buf, offset)
        return vals[0] if count == 1 else vals
    if dtype == 4:  # LONG
        vals = struct.unpack_from(f"{endian}{count}I", buf, offset)
        return vals[0] if count == 1 else vals
    if dtype == 5:  # RATIONAL
        pairs = []
        for i in range(count):
            num, den = struct.unpack_from(f"{endian}II", buf, offset + i * 8)
            pairs.append((num, den))
        return pairs[0] if count == 1 else pairs
    if dtype == 8:  # SSHORT
        vals = struct.unpack_from(f"{endian}{count}h", buf, offset)
        return vals[0] if count == 1 else vals
    if dtype == 9:  # SLONG
        vals = struct.unpack_from(f"{endian}{count}i", buf, offset)
        return vals[0] if count == 1 else vals
    if dtype == 10:  # SRATIONAL
        pairs = []
        for i in range(count):
            num, den = struct.unpack_from(f"{endian}ii", buf, offset + i * 8)
            pairs.append((num, den))
        return pairs[0] if count == 1 else pairs
    return None


def _rational_to_float(val: Any) -> float | None:
    if isinstance(val, tuple) and len(val) == 2:
        num, den = val
        if den:
            return num / den
    if isinstance(val, (int, float)):
        return float(val)
    return None


def _format_exposure(val: Any) -> str:
    sec = _rational_to_float(val)
    if sec is None or sec <= 0:
        return ""
    if sec < 0.5:
        denom = round(1.0 / sec)
        if denom > 0:
            return f"1/{denom} s"
    if abs(sec - round(sec)) < 0.05:
        return f"{round(sec)} s"
    return f"{sec:.1f} s"


def _format_fnumber(val: Any) -> str:
    fnum = _rational_to_float(val)
    if fnum is None or fnum <= 0:
        return ""
    if abs(fnum - round(fnum)) < 0.05:
        return f"f/{round(fnum)}"
    return f"f/{fnum:.1f}"


def _format_focal(val: Any) -> str:
    mm = _rational_to_float(val)
    if mm is None or mm <= 0:
        return ""
    if abs(mm - round(mm)) < 0.05:
        return f"{round(mm)} mm"
    return f"{mm:.1f} mm"


def _format_exif_date(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if len(text) >= 19 and text[4] == ":" and text[7] == ":":
        return f"{text[0:4]}-{text[5:7]}-{text[8:10]} {text[11:19]}"
    return text


def _dms_to_decimal(dms: Any, ref: str) -> float | None:
    if not isinstance(dms, list) or len(dms) != 3:
        return None
    deg = _rational_to_float(dms[0])
    mins = _rational_to_float(dms[1])
    secs = _rational_to_float(dms[2])
    if deg is None or mins is None or secs is None:
        return None
    val = deg + mins / 60.0 + secs / 3600.0
    if ref.upper() in ("S", "W"):
        val = -val
    if not math.isfinite(val):
        return None
    return val


def parse_exif_tiff(tiff_bytes: bytes) -> dict[str, Any]:
    """Разобрать сырой TIFF-блок EXIF в словарь полей PhotoMeta."""
    if len(tiff_bytes) < 8:
        return {}
    if tiff_bytes[:2] == b"II":
        endian = "<"
    elif tiff_bytes[:2] == b"MM":
        endian = ">"
    else:
        return {}
    magic, ifd0_off = struct.unpack_from(f"{endian}HI", tiff_bytes, 2)
    if magic != 42:
        return {}

    ifd0 = _parse_ifd(tiff_bytes, ifd0_off, endian)
    if not ifd0:
        return {}

    def get_str(ifd: dict, tag: int) -> str:
        entry = ifd.get(tag)
        return entry[2].strip() if entry and isinstance(entry[2], str) else ""

    def get_int(ifd: dict, tag: int) -> int | None:
        entry = ifd.get(tag)
        if not entry:
            return None
        v = entry[2]
        if isinstance(v, int):
            return v
        if isinstance(v, tuple) and v and isinstance(v[0], int):
            return v[0]
        return None

    result: dict[str, Any] = {
        "has_exif": True,
        "make": get_str(ifd0, 0x010F),
        "model": get_str(ifd0, 0x0110),
        "software": get_str(ifd0, 0x0131),
        "date_taken": _format_exif_date(get_str(ifd0, 0x0132)),
        "orientation": get_int(ifd0, 0x0112),
    }

    exif_ptr = get_int(ifd0, 0x8769)
    if exif_ptr is not None and exif_ptr != ifd0_off:
        exif_ifd = _parse_ifd(tiff_bytes, exif_ptr, endian)
        dt_orig = _format_exif_date(get_str(exif_ifd, 0x9003))
        if dt_orig:
            result["date_taken"] = dt_orig
        lens = get_str(exif_ifd, 0xA434)
        if lens:
            result["lens_model"] = lens
        exp = exif_ifd.get(0x829A)
        if exp:
            result["exposure_time"] = _format_exposure(exp[2])
        fnum = exif_ifd.get(0x829D)
        if fnum:
            result["f_number"] = _format_fnumber(fnum[2])
        iso_val = get_int(exif_ifd, 0x8827)
        if iso_val and iso_val > 0:
            result["iso"] = f"ISO {iso_val}"
        focal = exif_ifd.get(0x920A)
        if focal:
            result["focal_length"] = _format_focal(focal[2])

    gps_ptr = get_int(ifd0, 0x8825)
    if gps_ptr is not None and gps_ptr != ifd0_off:
        gps_ifd = _parse_ifd(tiff_bytes, gps_ptr, endian)
        lat_ref = get_str(gps_ifd, 0x0001) or "N"
        lon_ref = get_str(gps_ifd, 0x0003) or "E"
        lat_raw = gps_ifd.get(0x0002)
        lon_raw = gps_ifd.get(0x0004)
        lat = _dms_to_decimal(lat_raw[2], lat_ref) if lat_raw else None
        lon = _dms_to_decimal(lon_raw[2], lon_ref) if lon_raw else None
        if lat is not None and lon is not None and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            result["has_gps"] = True
            result["gps_lat"] = lat
            result["gps_lon"] = lon
            alt_raw = gps_ifd.get(0x0006)
            if alt_raw:
                alt = _rational_to_float(alt_raw[2])
                if alt is not None:
                    alt_ref_entry = gps_ifd.get(0x0005)
                    below = (
                        alt_ref_entry is not None
                        and isinstance(alt_ref_entry[2], bytes)
                        and len(alt_ref_entry[2]) >= 1
                        and alt_ref_entry[2][0] == 1
                    )
                    result["gps_altitude"] = -alt if below else alt

    return result


def read_photo_meta(
    path: Path,
    *,
    width: int = 0,
    height: int = 0,
    has_alpha: bool | None = None,
) -> PhotoMeta:
    """Собрать полную сводку метаданных файла изображения без декодирования пикселей."""
    path = Path(path)
    file_size = 0
    modified_at = ""
    header = b""
    try:
        st = path.stat()
        file_size = st.st_size
        modified_at = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        with path.open("rb") as fh:
            header = fh.read(16)
    except OSError:
        pass

    fmt = detect_format(header, path)
    tiff = extract_exif_bytes(path)
    exif_fields = parse_exif_tiff(tiff) if tiff else {}

    return PhotoMeta(
        path=path,
        file_name=path.name,
        folder=str(path.parent),
        format_name=fmt,
        file_size=file_size,
        modified_at=modified_at,
        width=width,
        height=height,
        has_alpha=has_alpha,
        has_exif=bool(exif_fields.get("has_exif", False)),
        make=str(exif_fields.get("make", "")),
        model=str(exif_fields.get("model", "")),
        lens_model=str(exif_fields.get("lens_model", "")),
        date_taken=str(exif_fields.get("date_taken", "")),
        exposure_time=str(exif_fields.get("exposure_time", "")),
        f_number=str(exif_fields.get("f_number", "")),
        iso=str(exif_fields.get("iso", "")),
        focal_length=str(exif_fields.get("focal_length", "")),
        orientation=exif_fields.get("orientation"),
        software=str(exif_fields.get("software", "")),
        has_gps=bool(exif_fields.get("has_gps", False)),
        gps_lat=exif_fields.get("gps_lat"),
        gps_lon=exif_fields.get("gps_lon"),
        gps_altitude=exif_fields.get("gps_altitude"),
    )


# --- Подготовка и вставка EXIF в сохранённые копии (JPEG / WebP) ----------------
def normalize_exif_orientation(tiff_bytes: bytes) -> bytes:
    """Выставить EXIF-тег Orientation (0x0112) в 1, чтобы избежать двойного поворота."""
    if len(tiff_bytes) < 8:
        return tiff_bytes
    if tiff_bytes[:2] == b"II":
        endian = "<"
    elif tiff_bytes[:2] == b"MM":
        endian = ">"
    else:
        return tiff_bytes
    magic, ifd0_off = struct.unpack_from(f"{endian}HI", tiff_bytes, 2)
    if magic != 42 or ifd0_off + 2 > len(tiff_bytes):
        return tiff_bytes

    buf = bytearray(tiff_bytes)
    count = min(struct.unpack_from(f"{endian}H", buf, ifd0_off)[0], _MAX_IFD_ENTRIES)
    pos = ifd0_off + 2
    for _ in range(count):
        if pos + 12 > len(buf):
            break
        tag, dtype, n = struct.unpack_from(f"{endian}HHI", buf, pos)
        if tag == 0x0112 and dtype == 3 and n == 1:
            struct.pack_into(f"{endian}HH", buf, pos + 8, 1, 0)
            break
        pos += 12
    return bytes(buf)


def strip_exif_jpeg(jpeg_bytes: bytes) -> bytes:
    """Удалить APP1-сегменты EXIF из JPEG, сохранив сам поток изображения."""
    if not jpeg_bytes.startswith(b"\xff\xd8"):
        return jpeg_bytes
    out = bytearray(b"\xff\xd8")
    pos = 2
    n = len(jpeg_bytes)
    while pos < n:
        if jpeg_bytes[pos] != 0xFF:
            out.extend(jpeg_bytes[pos:])
            break
        mpos = pos
        while mpos < n and jpeg_bytes[mpos] == 0xFF:
            mpos += 1
        if mpos >= n:
            out.extend(jpeg_bytes[pos:])
            break
        marker = jpeg_bytes[mpos]
        if marker in (0xDA, 0xD9):
            out.extend(jpeg_bytes[pos:])
            break
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            out.extend(jpeg_bytes[pos : mpos + 1])
            pos = mpos + 1
            continue
        if mpos + 3 > n:
            out.extend(jpeg_bytes[pos:])
            break
        seg_len = struct.unpack_from(">H", jpeg_bytes, mpos + 1)[0]
        seg_end = mpos + 1 + seg_len
        if seg_len < 2 or seg_end > n:
            out.extend(jpeg_bytes[pos:])
            break
        body = jpeg_bytes[mpos + 3 : seg_end]
        if marker == 0xE1 and body.startswith(b"Exif\x00\x00"):
            pos = seg_end
            continue
        out.extend(jpeg_bytes[pos:seg_end])
        pos = seg_end
    return bytes(out)


def inject_exif_jpeg(
    jpeg_bytes: bytes,
    tiff_bytes: bytes,
    *,
    normalize_orientation: bool = True,
) -> bytes:
    """Вставить EXIF APP1 сегмент в JPEG (при необходимости нормализуя Orientation=1)."""
    if not jpeg_bytes.startswith(b"\xff\xd8") or not tiff_bytes:
        return jpeg_bytes
    tiff = normalize_exif_orientation(tiff_bytes) if normalize_orientation else tiff_bytes
    payload = b"Exif\x00\x00" + tiff
    if len(payload) + 2 > 0xFFFF:
        return jpeg_bytes
    clean = strip_exif_jpeg(jpeg_bytes)
    app1 = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    # Если сразу после SOI идёт APP0 (JFIF), вставляем EXIF сразу после APP0.
    insert_at = 2
    if len(clean) >= 6 and clean[2:4] == b"\xff\xe0":
        app0_len = struct.unpack_from(">H", clean, 4)[0]
        if app0_len >= 2 and 4 + app0_len <= len(clean):
            insert_at = 4 + app0_len
    return clean[:insert_at] + app1 + clean[insert_at:]


def _webp_canvas_info(fourcc: bytes, payload: bytes) -> tuple[int, int, bool] | None:
    """Определить (width, height, has_alpha) из чанка VP8 или VP8L для сборки VP8X."""
    if fourcc == b"VP8 " and len(payload) >= 10:
        if payload[3:6] != b"\x9d\x01\x2a":
            return None
        w_raw, h_raw = struct.unpack_from("<HH", payload, 6)
        return (w_raw & 0x3FFF), (h_raw & 0x3FFF), False
    if fourcc == b"VP8L" and len(payload) >= 5 and payload[0] == 0x2F:
        bits = struct.unpack_from("<I", payload, 1)[0]
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        has_alpha = bool((bits >> 28) & 1)
        return w, h, has_alpha
    return None


def _pack_riff_chunk(fourcc: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if (len(payload) & 1) else b""
    return fourcc + struct.pack("<I", len(payload)) + payload + pad


def inject_exif_webp(
    webp_bytes: bytes,
    tiff_bytes: bytes,
    *,
    normalize_orientation: bool = True,
) -> bytes:
    """Вставить EXIF-чанк в WebP (формируя/обновляя VP8X по спецификации RIFF/WebP)."""
    if len(webp_bytes) < 12 or webp_bytes[:4] != b"RIFF" or webp_bytes[8:12] != b"WEBP" or not tiff_bytes:
        return webp_bytes
    tiff = normalize_exif_orientation(tiff_bytes) if normalize_orientation else tiff_bytes

    chunks: list[tuple[bytes, bytes]] = []
    pos = 12
    n = len(webp_bytes)
    while pos + 8 <= n:
        fourcc = webp_bytes[pos : pos + 4]
        size = struct.unpack_from("<I", webp_bytes, pos + 4)[0]
        end = pos + 8 + size
        if end > n:
            return webp_bytes
        if fourcc != b"EXIF":
            chunks.append((fourcc, webp_bytes[pos + 8 : end]))
        pos = end + (size & 1)

    if not chunks:
        return webp_bytes

    if chunks[0][0] == b"VP8X" and len(chunks[0][1]) >= 10:
        vp8x = bytearray(chunks[0][1])
        vp8x[0] |= 0x08  # EXIF flag
        chunks[0] = (b"VP8X", bytes(vp8x))
    else:
        info = _webp_canvas_info(chunks[0][0], chunks[0][1])
        if info is None:
            return webp_bytes
        w, h, has_alpha = info
        if w <= 0 or h <= 0 or w > 0x1000000 or h > 0x1000000:
            return webp_bytes
        flags = 0x08 | (0x10 if has_alpha else 0)
        w1 = w - 1
        h1 = h - 1
        vp8x_payload = bytes([
            flags, 0, 0, 0,
            w1 & 0xFF, (w1 >> 8) & 0xFF, (w1 >> 16) & 0xFF,
            h1 & 0xFF, (h1 >> 8) & 0xFF, (h1 >> 16) & 0xFF,
        ])
        chunks.insert(0, (b"VP8X", vp8x_payload))

    chunks.append((b"EXIF", tiff))
    body = b"WEBP" + b"".join(_pack_riff_chunk(fc, pl) for fc, pl in chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body
