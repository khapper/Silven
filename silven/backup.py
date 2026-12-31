"""Экспорт и импорт резервных копий Silven (.silvenbackup ZIP и совместимый .json).

Модуль не зависит от QtWidgets/QtGui и работает через QSettings/Settings.
Формат .silvenbackup (ZIP, schema=1):
  - manifest.json  — версия схемы, метаданные, список секций, карта ресурсов, счётчики
  - settings.json  — переносимые настройки из DEFAULTS (включая цветовые профили)
  - shortcuts.json — переопределения горячих клавиш для video / audio / photo
  - library.json   — Favorites и Saved playlists (без аудиофайлов)
  - assets/...     — пользовательский фон стартового экрана и обложки плейлистов
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable
from uuid import uuid4

from . import APP_NAME, __version__, shortcuts
from .audio.settings_io import sync_setting_value
from .settings import (
    BACKGROUND_DEFAULT,
    BACKGROUND_NONE,
    DEFAULTS,
    Settings,
    data_dir,
)

BACKUP_SCHEMA = 1
BACKUP_EXT = ".silvenbackup"
BACKUP_SECTIONS = ("settings", "shortcuts", "favorites", "saved_playlists")

FAVORITES_KEY = "audio_favorites_v1"
SAVED_PLAYLISTS_KEY = "audio_saved_playlists_v1"
FAVORITES_ID = "favorites"

# Машинно-специфичные, системные и эфемерные ключи, не переносимые между ПК.
EXCLUDED_SETTINGS = frozenset({
    "update_last_check",
    "update_notified_version",
    "background_warmup",
    "audio_device",
    "video_audio_device",
    "clips_dir",
    "screenshots_dir",
})
PORTABLE_SETTINGS = tuple(k for k in DEFAULTS if k not in EXCLUDED_SETTINGS)

MAX_ZIP_ENTRIES = 512
MAX_JSON_BYTES = 32 * 1024 * 1024
MAX_ASSET_BYTES = 25 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED = 128 * 1024 * 1024
MAX_SAFETY_SNAPSHOTS = 5
ALLOWED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp"})

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_VALID_ENUMS: dict[str, frozenset[str]] = {
    "window_frame_mode": frozenset({"legacy", "native_1px", "system"}),
    "audio_replaygain": frozenset({"no", "track", "album"}),
    "video_sound": frozenset({"original", "voice", "night", "bass", "bright"}),
    "video_hwdec": frozenset({"auto-safe", "auto-copy-safe", "no"}),
    "photo_sort": frozenset({"name", "date", "size"}),
    "screenshot_format": frozenset({"png", "jpg", "webp"}),
    "export_format": frozenset({"mp4", "mkv", "webm", "gif"}),
    "codec": frozenset({"h264", "hevc", "av1"}),
    "h264_encoder": frozenset({"cpu", "gpu", "nvenc", "qsv", "amf"}),
    "fit_priority": frozenset({"motion", "detail"}),
    "fit_speed": frozenset({"fast", "balanced", "quality", "best"}),
    "export_audio": frozenset({"one", "all", "mix"}),
    "slow_audio": frozenset({"stretch", "pitch", "mute"}),
    "preset": frozenset({"ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower"}),
}
_ALPHA_KEYS = frozenset({
    "tint_alpha",
    "panel_alpha",
    "audio_tint_alpha",
    "audio_panel_alpha",
    "photo_tint_alpha",
    "photo_panel_alpha",
})
_COLOR_KEYS = frozenset({"accent", "tint", "panel"})


class BackupError(ValueError):
    """Ошибка формата, безопасности или чтения/записи резервной копии."""


@dataclass(frozen=True)
class BackupCounts:
    settings: int = 0
    shortcuts: int = 0
    favorites: int = 0
    saved_playlists: int = 0
    playlist_tracks: int = 0


@dataclass(frozen=True)
class BackupSummary:
    path: Path
    schema: int
    app_version: str
    exported_at: str
    sections: tuple[str, ...]
    counts: BackupCounts
    has_start_background: bool = False
    playlist_cover_count: int = 0
    empty_sections: tuple[str, ...] = ()


@dataclass
class BackupData:
    summary: BackupSummary
    settings: dict[str, Any] | None = None
    shortcuts: dict[str, dict[str, list[str]]] | None = None
    favorites: list[str] | None = None
    saved_playlists: list[dict[str, Any]] | None = None
    start_background_asset: tuple[str, bytes] | None = None
    cover_assets: dict[str, tuple[str, bytes]] = field(default_factory=dict)


@dataclass(frozen=True)
class ImportResult:
    mode: str
    applied_sections: tuple[str, ...]
    settings_applied: int = 0
    shortcuts_applied: int = 0
    favorites_total: int = 0
    favorites_added: int = 0
    playlists_total: int = 0
    playlists_added: int = 0
    playlists_updated: int = 0
    remapped_paths: int = 0
    safety_snapshot: Path | None = None


def _norm_key(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _unique_paths(paths: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for raw in paths:
        if not isinstance(raw, str) or not raw:
            continue
        norm = os.path.abspath(raw)
        key = os.path.normcase(norm)
        if key not in seen:
            seen.add(key)
            result.append(norm)
    return result


def _split_windows_like(path: str) -> tuple[str, list[str]]:
    """Разбить путь на (root_norm, segments) без обращений к ФС."""
    cleaned = path.replace("/", "\\").strip()
    if not cleaned:
        return "", []
    if cleaned.startswith("\\\\"):
        # UNC: \\server\share\rest
        parts = [p for p in cleaned[2:].split("\\") if p]
        if len(parts) < 2:
            return cleaned.lower(), []
        root = f"\\\\{parts[0].lower()}\\{parts[1].lower()}"
        return root, parts[2:]
    if len(cleaned) >= 2 and cleaned[1] == ":":
        drive = cleaned[:2].lower()
        rest = [p for p in cleaned[2:].split("\\") if p]
        return drive, rest
    if cleaned.startswith("\\"):
        return "\\", [p for p in cleaned.split("\\") if p]
    return "", [p for p in cleaned.split("\\") if p]


def remap_path_prefix(path: str, old_root: str, new_root: str) -> str:
    """Перепривязать путь по компонентам: D:\\Music → E:\\Audio не задевает D:\\Music2."""
    old_clean = old_root.strip()
    new_clean = new_root.strip()
    if not path or not old_clean or not new_clean:
        return path
    p_root, p_segs = _split_windows_like(path)
    o_root, o_segs = _split_windows_like(old_clean)
    if not o_root and not o_segs:
        return path
    if p_root != o_root:
        return path
    if len(p_segs) < len(o_segs):
        return path
    if [s.lower() for s in p_segs[: len(o_segs)]] != [s.lower() for s in o_segs]:
        return path
    tail = p_segs[len(o_segs) :]
    base = new_clean.rstrip("\\/")
    # Корень диска вида "E:" -> "E:\"
    if len(base) == 2 and base[1] == ":":
        base += "\\"
    if not tail:
        return base
    sep = "\\" if "\\" in base or (len(base) >= 2 and base[1] == ":") else "/"
    return base.rstrip("\\/") + sep + sep.join(tail)


def _coerce_setting(key: str, value: Any) -> tuple[bool, Any]:
    """Проверить и привести значение настройки из архива к допустимому типу/диапазону."""
    if key not in DEFAULTS or key in EXCLUDED_SETTINGS:
        return False, None
    default = DEFAULTS[key]
    if isinstance(default, bool):
        if not isinstance(value, bool):
            return False, None
        return True, value
    if isinstance(default, int):
        if not isinstance(value, int) or isinstance(value, bool):
            return False, None
        if key == "photo_jpeg_quality" and not (1 <= value <= 100):
            return False, None
        if key in ("wheel_volume_step", "key_volume_step") and not (1 <= value <= 50):
            return False, None
        if key == "cache_limit_mb" and value < 0:
            return False, None
        return True, value
    if isinstance(default, float):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False, None
        fval = float(value)
        if not math.isfinite(fval):
            return False, None
        if key in _ALPHA_KEYS and not (0.0 <= fval <= 1.0):
            return False, None
        if key == "target_mb" and fval < 0.0:
            return False, None
        return True, fval
    # str
    if not isinstance(value, str):
        return False, None
    if key in _COLOR_KEYS:
        if not _HEX_COLOR_RE.match(value):
            return False, None
        return True, value.lower()
    if key == "start_background":
        if value in (BACKGROUND_DEFAULT, BACKGROUND_NONE):
            return True, value
        return False, None
    if key in _VALID_ENUMS:
        if value not in _VALID_ENUMS[key]:
            return False, None
        if key == "audio_replaygain" and value == "album":
            return True, "track"
        return True, value
    return True, value


def _mode_specs() -> dict[str, tuple[list[shortcuts.Action], str, int]]:
    return {
        "video": (shortcuts.ACTIONS, "shortcuts", shortcuts.MAX_KEYS),
        "audio": (shortcuts.AUDIO_ACTIONS, "audio_shortcuts", 3),
        "photo": (shortcuts.PHOTO_ACTIONS, "photo_shortcuts", 4),
    }


def _read_shortcuts_overrides(q) -> dict[str, dict[str, list[str]]]:
    """Считать только переопределённые хоткеи, различая отсутствие ключа и пустой список."""
    out: dict[str, dict[str, list[str]]] = {}
    for mode_name, (actions, prefix, cap) in _mode_specs().items():
        overrides: dict[str, list[str]] = {}
        for act in actions:
            raw = q.value(f"{prefix}/{act.id}")
            if raw is None:
                continue
            keys = [k for k in str(raw).split("|") if k][:cap]
            if keys != list(act.default):
                overrides[act.id] = keys
        out[mode_name] = overrides
    return out


def _read_favorites_raw(q) -> list[str]:
    raw_val = q.value(FAVORITES_KEY, "[]")
    if raw_val is None or raw_val == "":
        return []
    if isinstance(raw_val, list):
        items = raw_val
    else:
        try:
            items = json.loads(str(raw_val))
        except (ValueError, TypeError):
            return []
    if not isinstance(items, list):
        return []
    return _unique_paths(p for p in items if isinstance(p, str))


def _read_playlists_raw(q) -> list[dict[str, Any]]:
    raw_val = q.value(SAVED_PLAYLISTS_KEY, "[]")
    if raw_val is None or raw_val == "":
        return []
    try:
        items = json.loads(str(raw_val)) if not isinstance(raw_val, list) else raw_val
    except (ValueError, TypeError):
        return []
    if not isinstance(items, list):
        return []
    valid: list[dict[str, Any]] = []
    for item in items:
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"]
            and isinstance(item.get("name"), str)
            and isinstance(item.get("tracks"), list)
            and all(isinstance(t, str) and t for t in item["tracks"])
        ):
            valid.append(dict(item))
    return valid


def current_counts(settings: Settings) -> BackupCounts:
    """Подсчитать объём текущих данных пользователя для диалога экспорта."""
    q = settings.q
    sc = _read_shortcuts_overrides(q)
    sc_count = sum(len(v) for v in sc.values())
    favs = _read_favorites_raw(q)
    playlists = _read_playlists_raw(q)
    pl_tracks = sum(len(p["tracks"]) for p in playlists)
    return BackupCounts(
        settings=len(PORTABLE_SETTINGS),
        shortcuts=sc_count,
        favorites=len(favs),
        saved_playlists=len(playlists),
        playlist_tracks=pl_tracks,
    )


def _read_asset_bytes(path: Path) -> tuple[str, bytes] | None:
    ext = path.suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTS:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    if st.st_size <= 0 or st.st_size > MAX_ASSET_BYTES:
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) > MAX_ASSET_BYTES:
        return None
    return ext, data


def export_backup(
    settings: Settings,
    dst: Path,
    *,
    sections: Iterable[str] = BACKUP_SECTIONS,
) -> BackupSummary:
    """Сохранить резервную копию выбранных секций в .silvenbackup (атомарно через temp)."""
    selected = tuple(s for s in BACKUP_SECTIONS if s in set(sections))
    if not selected:
        raise BackupError("Select at least one section to export.")

    q = settings.q
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)

    resources: dict[str, Any] = {}
    assets: dict[str, bytes] = {}
    settings_payload: dict[str, Any] | None = None
    shortcuts_payload: dict[str, dict[str, list[str]]] | None = None
    library_payload: dict[str, Any] | None = None

    settings_count = 0
    shortcuts_count = 0
    favorites_count = 0
    playlists_count = 0
    playlist_tracks_count = 0

    if "settings" in selected:
        settings_payload = {}
        for key in PORTABLE_SETTINGS:
            val = getattr(settings, key)
            if key == "start_background":
                if val in (BACKGROUND_DEFAULT, BACKGROUND_NONE):
                    settings_payload[key] = val
                else:
                    loaded = _read_asset_bytes(Path(val))
                    if loaded is not None:
                        ext, raw = loaded
                        asset_name = f"assets/start-background{ext}"
                        assets[asset_name] = raw
                        resources["start_background"] = asset_name
                        settings_payload[key] = BACKGROUND_DEFAULT
                    else:
                        settings_payload[key] = BACKGROUND_DEFAULT
            else:
                settings_payload[key] = val
        settings_count = len(settings_payload)

    if "shortcuts" in selected:
        shortcuts_payload = _read_shortcuts_overrides(q)
        shortcuts_count = sum(len(v) for v in shortcuts_payload.values())

    if "favorites" in selected or "saved_playlists" in selected:
        library_payload = {}
        if "favorites" in selected:
            favs = _read_favorites_raw(q)
            library_payload["favorites"] = favs
            favorites_count = len(favs)
        if "saved_playlists" in selected:
            playlists_raw = _read_playlists_raw(q)
            exported_playlists: list[dict[str, Any]] = []
            cover_map: dict[str, str] = {}
            for pl in playlists_raw:
                entry = dict(pl)
                cover = entry.get("cover")
                if isinstance(cover, str) and cover:
                    loaded = _read_asset_bytes(Path(cover))
                    if loaded is not None:
                        ext, raw = loaded
                        digest = hashlib.sha256(raw).hexdigest()[:16]
                        asset_name = f"assets/covers/{digest}{ext}"
                        assets.setdefault(asset_name, raw)
                        cover_map[entry["id"]] = asset_name
                        entry.pop("cover", None)
                        entry["cover_asset"] = asset_name
                exported_playlists.append(entry)
            if cover_map:
                resources["playlist_covers"] = cover_map
            library_payload["saved_playlists"] = exported_playlists
            playlists_count = len(exported_playlists)
            playlist_tracks_count = sum(len(p["tracks"]) for p in exported_playlists)

    exported_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = {
        "app": APP_NAME,
        "schema": BACKUP_SCHEMA,
        "app_version": __version__,
        "exported_at": exported_at,
        "sections": list(selected),
        "resources": resources,
        "counts": {
            "settings": settings_count,
            "shortcuts": shortcuts_count,
            "favorites": favorites_count,
            "saved_playlists": playlists_count,
            "playlist_tracks": playlist_tracks_count,
        },
    }

    tmp_fd, tmp_name = tempfile.mkstemp(prefix=".silven-backup-", suffix=".tmp", dir=str(dst.parent))
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            if settings_payload is not None:
                zf.writestr("settings.json", json.dumps(settings_payload, ensure_ascii=False, indent=2))
            if shortcuts_payload is not None:
                zf.writestr("shortcuts.json", json.dumps(shortcuts_payload, ensure_ascii=False, indent=2))
            if library_payload is not None:
                zf.writestr("library.json", json.dumps(library_payload, ensure_ascii=False, indent=2))
            for asset_name, raw in assets.items():
                # Готовые картинки (JPG/PNG/WebP) уже сжаты — кладём без повторного сжатия.
                zf.writestr(asset_name, raw, compress_type=zipfile.ZIP_STORED)
        # Быстрая проверка валидности собранного архива перед публикацией.
        summary = inspect_backup(tmp_path).summary
        os.replace(tmp_path, dst)
        return BackupSummary(
            path=dst,
            schema=summary.schema,
            app_version=summary.app_version,
            exported_at=summary.exported_at,
            sections=summary.sections,
            counts=summary.counts,
            has_start_background=summary.has_start_background,
            playlist_cover_count=summary.playlist_cover_count,
            empty_sections=summary.empty_sections,
        )
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _validate_zip_member(info: zipfile.ZipInfo) -> str:
    name = info.filename
    if not name or name.startswith(("/", "\\")) or "\\" in name or ":" in name:
        raise BackupError(f"Invalid archive entry path: {name!r}")
    # Отклоняем символические ссылки внутри ZIP.
    mode = (info.external_attr >> 16) & 0o170000
    if mode == 0o120000:
        raise BackupError(f"Symbolic links are not allowed in backup archive: {name!r}")
    parts = PurePosixPath(name).parts
    if any(p in ("..", "") for p in parts):
        raise BackupError(f"Unsafe archive entry path: {name!r}")
    return name


def _read_zip_limited(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes:
    with zf.open(info, "r") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise BackupError(f"Archive entry {info.filename!r} exceeds the size limit.")
    return data


def _parse_json_bytes(raw: bytes, label: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise BackupError(f"Corrupted {label} in backup file.") from exc


def _validate_shortcuts_payload(raw: Any) -> dict[str, dict[str, list[str]]]:
    if not isinstance(raw, dict):
        raise BackupError("Invalid shortcuts section in backup file.")
    specs = _mode_specs()
    parsed: dict[str, dict[str, list[str]]] = {}
    for mode_name, (actions, _prefix, cap) in specs.items():
        if mode_name not in raw:
            continue
        mode_map = raw[mode_name]
        if not isinstance(mode_map, dict):
            raise BackupError(f"Invalid shortcuts map for mode {mode_name!r}.")
        known = {a.id for a in actions}
        clean: dict[str, list[str]] = {}
        for act_id, keys in mode_map.items():
            if not isinstance(act_id, str) or act_id not in known:
                continue
            if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
                raise BackupError(f"Invalid key list for shortcut {mode_name}.{act_id}.")
            clean[act_id] = list(keys[:cap])
        parsed[mode_name] = clean
    return parsed


def _validate_favorites_payload(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(p, str) and p for p in raw):
        raise BackupError("Invalid favorites section in backup file.")
    return list(raw)


def _validate_playlists_payload(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise BackupError("Invalid saved playlists section in backup file.")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise BackupError("Invalid playlist entry in backup file.")
        pid = item.get("id")
        name = item.get("name")
        tracks = item.get("tracks")
        if (
            not isinstance(pid, str)
            or not pid.strip()
            or not isinstance(name, str)
            or not isinstance(tracks, list)
            or not all(isinstance(t, str) and t for t in tracks)
        ):
            raise BackupError("Invalid playlist fields in backup file.")
        out.append(dict(item))
    return out


def _validate_settings_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise BackupError("Invalid settings section in backup file.")
    cleaned: dict[str, Any] = {}
    for k, v in raw.items():
        if not isinstance(k, str):
            continue
        ok, coerced = _coerce_setting(k, v)
        if ok:
            cleaned[k] = coerced
    return cleaned


def _inspect_plain_json(path: Path) -> BackupData:
    try:
        st = path.stat()
    except OSError as exc:
        raise BackupError(f"Could not read backup file: {exc}") from exc
    if st.st_size > MAX_JSON_BYTES:
        raise BackupError("Backup JSON file is too large.")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise BackupError(f"Could not read backup file: {exc}") from exc
    doc = _parse_json_bytes(raw, "backup JSON")
    if not isinstance(doc, dict):
        raise BackupError("This file is not a valid Silven backup.")
    if doc.get("app") != APP_NAME:
        raise BackupError("This file is not a Silven backup.")
    schema = doc.get("schema")
    if schema != BACKUP_SCHEMA:
        raise BackupError(f"Unsupported backup schema version: {schema!r}.")

    settings_data = _validate_settings_payload(doc["settings"]) if "settings" in doc else None
    shortcuts_data = _validate_shortcuts_payload(doc["shortcuts"]) if "shortcuts" in doc else None
    favorites_data = _validate_favorites_payload(doc["favorites"]) if "favorites" in doc else None
    playlists_data = _validate_playlists_payload(doc["saved_playlists"]) if "saved_playlists" in doc else None

    return _build_backup_data(
        path=path,
        schema=schema,
        app_version=str(doc.get("app_version") or ""),
        exported_at=str(doc.get("exported_at") or ""),
        settings_data=settings_data,
        shortcuts_data=shortcuts_data,
        favorites_data=favorites_data,
        playlists_data=playlists_data,
        start_bg=None,
        cover_assets={},
    )


def _build_backup_data(
    *,
    path: Path,
    schema: int,
    app_version: str,
    exported_at: str,
    settings_data: dict[str, Any] | None,
    shortcuts_data: dict[str, dict[str, list[str]]] | None,
    favorites_data: list[str] | None,
    playlists_data: list[dict[str, Any]] | None,
    start_bg: tuple[str, bytes] | None,
    cover_assets: dict[str, tuple[str, bytes]],
) -> BackupData:
    present: list[str] = []
    empty: list[str] = []
    if settings_data is not None:
        present.append("settings")
        if not settings_data and start_bg is None:
            empty.append("settings")
    if shortcuts_data is not None:
        present.append("shortcuts")
        if sum(len(v) for v in shortcuts_data.values()) == 0:
            empty.append("shortcuts")
    if favorites_data is not None:
        present.append("favorites")
        if len(favorites_data) == 0:
            empty.append("favorites")
    if playlists_data is not None:
        present.append("saved_playlists")
        if len(playlists_data) == 0:
            empty.append("saved_playlists")
    if not present:
        raise BackupError("Backup file contains no importable sections.")

    counts = BackupCounts(
        settings=len(settings_data) if settings_data is not None else 0,
        shortcuts=sum(len(v) for v in shortcuts_data.values()) if shortcuts_data is not None else 0,
        favorites=len(favorites_data) if favorites_data is not None else 0,
        saved_playlists=len(playlists_data) if playlists_data is not None else 0,
        playlist_tracks=sum(len(p["tracks"]) for p in playlists_data) if playlists_data is not None else 0,
    )
    summary = BackupSummary(
        path=path,
        schema=schema,
        app_version=app_version,
        exported_at=exported_at,
        sections=tuple(present),
        counts=counts,
        has_start_background=start_bg is not None,
        playlist_cover_count=len(cover_assets),
        empty_sections=tuple(empty),
    )
    return BackupData(
        summary=summary,
        settings=settings_data,
        shortcuts=shortcuts_data,
        favorites=favorites_data,
        saved_playlists=playlists_data,
        start_background_asset=start_bg,
        cover_assets=cover_assets,
    )


def inspect_backup(path: Path) -> BackupData:
    """Проверить и загрузить .silvenbackup (ZIP) или совместимый .json без изменений в системе."""
    path = Path(path)
    if not path.is_file():
        raise BackupError("Backup file does not exist.")

    if not zipfile.is_zipfile(path):
        return _inspect_plain_json(path)

    try:
        zf = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise BackupError(f"Could not open backup archive: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise BackupError("Backup archive contains too many entries.")
        by_name: dict[str, zipfile.ZipInfo] = {}
        total_uncompressed = 0
        for info in infos:
            name = _validate_zip_member(info)
            if name in by_name:
                raise BackupError(f"Duplicate entry in backup archive: {name!r}")
            by_name[name] = info
            total_uncompressed += max(0, info.file_size)
            if total_uncompressed > MAX_TOTAL_UNCOMPRESSED:
                raise BackupError("Backup archive exceeds the maximum allowed size.")

        if "manifest.json" not in by_name:
            raise BackupError("Backup archive is missing manifest.json.")

        manifest = _parse_json_bytes(
            _read_zip_limited(zf, by_name["manifest.json"], MAX_JSON_BYTES),
            "manifest.json",
        )
        if not isinstance(manifest, dict):
            raise BackupError("Invalid manifest.json in backup archive.")
        if manifest.get("app") != APP_NAME:
            raise BackupError("This archive is not a Silven backup.")
        schema = manifest.get("schema")
        if schema != BACKUP_SCHEMA:
            raise BackupError(f"Unsupported backup schema version: {schema!r}.")

        declared_sections = manifest.get("sections")
        if declared_sections is not None and not isinstance(declared_sections, list):
            raise BackupError("Invalid sections list in manifest.json.")
        section_set = set(declared_sections) if isinstance(declared_sections, list) else None

        settings_data: dict[str, Any] | None = None
        shortcuts_data: dict[str, dict[str, list[str]]] | None = None
        favorites_data: list[str] | None = None
        playlists_data: list[dict[str, Any]] | None = None
        start_bg: tuple[str, bytes] | None = None
        cover_assets: dict[str, tuple[str, bytes]] = {}
        total_read = 0

        def read_checked(member_name: str, limit: int) -> bytes:
            nonlocal total_read
            if member_name not in by_name:
                raise BackupError(f"Missing archive entry: {member_name!r}")
            raw = _read_zip_limited(zf, by_name[member_name], limit)
            total_read += len(raw)
            if total_read > MAX_TOTAL_UNCOMPRESSED:
                raise BackupError("Backup archive exceeds the maximum allowed size.")
            return raw

        if "settings.json" in by_name and (section_set is None or "settings" in section_set):
            settings_data = _validate_settings_payload(
                _parse_json_bytes(read_checked("settings.json", MAX_JSON_BYTES), "settings.json")
            )
        if "shortcuts.json" in by_name and (section_set is None or "shortcuts" in section_set):
            shortcuts_data = _validate_shortcuts_payload(
                _parse_json_bytes(read_checked("shortcuts.json", MAX_JSON_BYTES), "shortcuts.json")
            )
        if "library.json" in by_name:
            lib = _parse_json_bytes(read_checked("library.json", MAX_JSON_BYTES), "library.json")
            if not isinstance(lib, dict):
                raise BackupError("Invalid library.json in backup archive.")
            if "favorites" in lib and (section_set is None or "favorites" in section_set):
                favorites_data = _validate_favorites_payload(lib["favorites"])
            if "saved_playlists" in lib and (section_set is None or "saved_playlists" in section_set):
                playlists_data = _validate_playlists_payload(lib["saved_playlists"])

        resources = manifest.get("resources")
        if isinstance(resources, dict):
            bg_ref = resources.get("start_background")
            if isinstance(bg_ref, str) and bg_ref in by_name and settings_data is not None:
                ext = PurePosixPath(bg_ref).suffix.lower()
                if ext in ALLOWED_IMAGE_EXTS:
                    start_bg = (ext, read_checked(bg_ref, MAX_ASSET_BYTES))

            if playlists_data is not None:
                referenced_assets: set[str] = set()
                for pl in playlists_data:
                    ref = pl.get("cover_asset")
                    if isinstance(ref, str) and ref:
                        referenced_assets.add(ref)
                cov_map = resources.get("playlist_covers")
                if isinstance(cov_map, dict):
                    for ref in cov_map.values():
                        if isinstance(ref, str) and ref:
                            referenced_assets.add(ref)
                for ref in sorted(referenced_assets):
                    if ref not in by_name:
                        continue
                    ext = PurePosixPath(ref).suffix.lower()
                    if ext in ALLOWED_IMAGE_EXTS:
                        cover_assets[ref] = (ext, read_checked(ref, MAX_ASSET_BYTES))

        return _build_backup_data(
            path=path,
            schema=schema,
            app_version=str(manifest.get("app_version") or ""),
            exported_at=str(manifest.get("exported_at") or ""),
            settings_data=settings_data,
            shortcuts_data=shortcuts_data,
            favorites_data=favorites_data,
            playlists_data=playlists_data,
            start_bg=start_bg,
            cover_assets=cover_assets,
        )


def _write_safety_snapshot(settings: Settings, base_dir: Path) -> Path | None:
    folder = base_dir / "backups"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        target = folder / f"before-import-{stamp}{BACKUP_EXT}"
        idx = 1
        while target.exists():
            target = folder / f"before-import-{stamp}-{idx}{BACKUP_EXT}"
            idx += 1
        export_backup(settings, target, sections=BACKUP_SECTIONS)
        existing = sorted(folder.glob(f"before-import-*{BACKUP_EXT}"), key=lambda p: p.stat().st_mtime)
        for old in existing[:-MAX_SAFETY_SNAPSHOTS]:
            try:
                old.unlink()
            except OSError:
                pass
        return target
    except Exception:
        return None


def _materialize_cover_asset(asset_ref: str, cover_assets: dict[str, tuple[str, bytes]], base_dir: Path) -> str:
    pair = cover_assets.get(asset_ref)
    if pair is None:
        return ""
    ext, raw = pair
    digest = hashlib.sha256(raw).hexdigest()[:16]
    folder = base_dir / "playlist_covers"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{digest}{ext}"
    if not target.is_file():
        tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, target)
    return str(target)


def apply_backup(
    settings: Settings,
    data: BackupData,
    *,
    mode: str = "merge",
    sections: Iterable[str] | None = None,
    remap_from: str = "",
    remap_to: str = "",
    create_snapshot: bool = True,
    base_data_dir: Path | None = None,
) -> ImportResult:
    """Применить проверенный BackupData к текущему профилю (merge или replace)."""
    if mode not in ("merge", "replace"):
        raise BackupError(f"Unsupported import mode: {mode!r}")

    available = set(data.summary.sections)
    chosen = tuple(s for s in BACKUP_SECTIONS if s in available and (sections is None or s in set(sections)))
    if not chosen:
        raise BackupError("No available sections selected for import.")

    storage_dir = Path(base_data_dir) if base_data_dir is not None else data_dir()
    snapshot_path = _write_safety_snapshot(settings, storage_dir) if create_snapshot else None

    q = settings.q
    settings_applied = 0
    shortcuts_applied = 0
    favorites_total = 0
    favorites_added = 0
    playlists_total = 0
    playlists_added = 0
    playlists_updated = 0
    remapped_count = 0

    def maybe_remap(raw_path: str) -> str:
        nonlocal remapped_count
        if not remap_from or not remap_to:
            return raw_path
        updated = remap_path_prefix(raw_path, remap_from, remap_to)
        if updated != raw_path:
            remapped_count += 1
        return updated

    if "settings" in chosen and data.settings is not None:
        if mode == "replace":
            for key in PORTABLE_SETTINGS:
                if key == "start_background":
                    if data.start_background_asset is None:
                        settings.set_background(BACKGROUND_DEFAULT)
                else:
                    settings.set(key, DEFAULTS[key])
        for key, value in data.settings.items():
            if key == "start_background":
                if data.start_background_asset is None:
                    settings.set_background(value)
                    settings_applied += 1
            else:
                settings.set(key, value)
                settings_applied += 1
        if data.start_background_asset is not None:
            ext, raw = data.start_background_asset
            storage_dir.mkdir(parents=True, exist_ok=True)
            tmp_fd, tmp_bg = tempfile.mkstemp(prefix=".silven-bg-", suffix=ext, dir=str(storage_dir))
            os.close(tmp_fd)
            tmp_bg_path = Path(tmp_bg)
            try:
                tmp_bg_path.write_bytes(raw)
                settings.set_background(tmp_bg_path)
                settings_applied += 1
            finally:
                tmp_bg_path.unlink(missing_ok=True)

    if "shortcuts" in chosen and data.shortcuts is not None:
        specs = _mode_specs()
        for mode_name, (actions, prefix, cap) in specs.items():
            if mode_name not in data.shortcuts:
                continue
            by_id = {a.id: a for a in actions}
            if mode == "replace":
                for act in actions:
                    q.remove(f"{prefix}/{act.id}")
            for act_id, keys in data.shortcuts[mode_name].items():
                act = by_id.get(act_id)
                if act is None:
                    continue
                trimmed = list(keys[:cap])
                if trimmed == list(act.default):
                    q.remove(f"{prefix}/{act_id}")
                else:
                    q.setValue(f"{prefix}/{act_id}", "|".join(trimmed))
                shortcuts_applied += 1

    if "favorites" in chosen and data.favorites is not None:
        incoming = _unique_paths(maybe_remap(p) for p in data.favorites)
        if mode == "replace":
            final_favs = incoming
            favorites_added = len(final_favs)
        else:
            existing = _read_favorites_raw(q)
            seen = {_norm_key(p) for p in existing}
            added = [p for p in incoming if _norm_key(p) not in seen]
            final_favs = [*existing, *added]
            favorites_added = len(added)
        sync_setting_value(
            q,
            FAVORITES_KEY,
            json.dumps(final_favs, ensure_ascii=False),
            default="[]",
            error_message="Could not save imported Favorites.",
        )
        favorites_total = len(final_favs)

    if "saved_playlists" in chosen and data.saved_playlists is not None:
        prepared: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        for src_pl in data.saved_playlists:
            item = dict(src_pl)
            pid = str(item.get("id") or "").strip()
            if not pid or pid == FAVORITES_ID or pid in used_ids:
                pid = uuid4().hex
            used_ids.add(pid)
            item["id"] = pid
            item["name"] = str(item.get("name") or "").strip() or "Playlist"
            item["tracks"] = _unique_paths(maybe_remap(t) for t in item["tracks"])
            cover_ref = item.pop("cover_asset", None)
            if isinstance(cover_ref, str) and cover_ref in data.cover_assets:
                restored_cover = _materialize_cover_asset(cover_ref, data.cover_assets, storage_dir)
                if restored_cover:
                    item["cover"] = restored_cover
            elif "cover" in item and isinstance(item["cover"], str):
                item["cover"] = maybe_remap(item["cover"])
            prepared.append(item)

        if mode == "replace":
            final_playlists = prepared
            playlists_added = len(final_playlists)
        else:
            existing_playlists = _read_playlists_raw(q)
            by_pid = {pl["id"]: pl for pl in existing_playlists}
            final_playlists = [dict(pl) for pl in existing_playlists]
            pos_by_pid = {pl["id"]: idx for idx, pl in enumerate(final_playlists)}
            for inc in prepared:
                pid = inc["id"]
                if pid in by_pid:
                    idx = pos_by_pid[pid]
                    cur = final_playlists[idx]
                    seen = {_norm_key(t) for t in cur["tracks"]}
                    extra = [t for t in inc["tracks"] if _norm_key(t) not in seen]
                    changed = False
                    if extra:
                        cur["tracks"] = [*cur["tracks"], *extra]
                        changed = True
                    if not cur.get("cover") and inc.get("cover"):
                        cur["cover"] = inc["cover"]
                        changed = True
                    if changed:
                        playlists_updated += 1
                else:
                    final_playlists.append(inc)
                    pos_by_pid[pid] = len(final_playlists) - 1
                    by_pid[pid] = inc
                    playlists_added += 1

        sync_setting_value(
            q,
            SAVED_PLAYLISTS_KEY,
            json.dumps(final_playlists, ensure_ascii=False),
            default="[]",
            error_message="Could not save imported playlists.",
        )
        playlists_total = len(final_playlists)

    q.sync()
    return ImportResult(
        mode=mode,
        applied_sections=chosen,
        settings_applied=settings_applied,
        shortcuts_applied=shortcuts_applied,
        favorites_total=favorites_total,
        favorites_added=favorites_added,
        playlists_total=playlists_total,
        playlists_added=playlists_added,
        playlists_updated=playlists_updated,
        remapped_paths=remapped_count,
        safety_snapshot=snapshot_path,
    )
