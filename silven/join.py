"""Склейка: несколько кусков — видео со своими правками, целые файлы, фото на N секунд —
в один MP4. Без Qt: модель, сохранение списка и команды ffmpeg.

Каждый кусок собирается тем же кодом, что и обычный клип (обрезка, вырезы, скорость,
кадрирование, звук), затем приводится к общему виду — размер и частота кадров первого
куска; другие пропорции — с размытым фоном или чёрными полями — и куски сшиваются
встык (concat) или с переходом (xfade / acrossfade). Если куски — одинаковые файлы без
правок, склеиваем без перекодирования (concat demuxer, -c copy)."""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .media import is_photo
from .export.ffmpeg_graph import (
    Plan,
    audio_graph,
    even,
    out_fps,
    out_height,
    pix_fmt,
    video_chain,
    video_codec,
)
from .export.model import (
    DENOISE,
    LOUDNORM,
    PASS_SYNC,
    SHARPEN,
    STAB_LOG,
    Job,
    Piece,
    Segment,
    audio_outputs,
    base_dims,
    copy_blocker,
    output_duration,
    slice_timeline,
    target_plan,
    timeline,
)

TRANSITIONS = [  # (название, фильтр xfade)
    ("Cut — no transition", "cut"),
    ("Fade", "fade"),
    ("Dissolve", "dissolve"),
    ("Fade through black", "fadeblack"),
    ("Slide left", "slideleft"),
    ("Wipe left", "wipeleft"),
    ("Circle open", "circleopen"),
]
TRANSITION_SECONDS = [(f"{s:g} s", s) for s in (0.3, 0.5, 1.0, 1.5)]
FILLS = [("Blurred background", "blur"), ("Black bars", "black")]
JOIN_AUDIO = [("Mix into one track", "mix"), ("Keep tracks separately", "separate")]
PHOTO_MAX = (1920, 1080)  # склейка, начатая с фото, — не крупнее Full HD


# --------------------------------------------------------------------------
# Куски
# --------------------------------------------------------------------------
@dataclass
class JoinPiece:
    kind: str                   # "video" / "photo"
    path: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    # видео: правки — как у обычного клипа
    start: float = 0.0
    end: float = 0.0
    duration: float = 0.0       # длина всего файла
    cuts: list = field(default_factory=list)         # [(a, b)]
    slows: list = field(default_factory=list)        # [(start, end, speed)]
    ramp: bool = True
    slow_audio: str = "stretch"
    crop: list | None = None    # [x, y, w, h]
    rotate: int = 0
    hflip: bool = False
    audio_index: int | None = 0  # None — звука нет
    audio_count: int = 1
    audio_mode: str = "one"
    audio_volumes: list = field(default_factory=list)
    voice_clean: list = field(default_factory=list)
    audio_meta: list = field(default_factory=list)   # [(язык, название)]
    fps: float = 30.0
    size: list = field(default_factory=lambda: [0, 0])  # ширина, высота (с учётом поворота файла)
    # фото
    seconds: float = 3.0
    # своё оформление куска (вставки): "" — как в общих настройках склейки
    trans: str = ""             # переход с обеих сторон куска ("cut" — встык)
    trans_dur: float = 0.0
    fill: str = ""              # поля при другой форме кадра: blur / black
    # Предрассчитанный таймлайн (при разрезании куска с ramp под вставку): [[a, b, keep, s0, s1], ...]
    timeline_override: list | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "JoinPiece":
        known = {f for f in cls.__dataclass_fields__}
        clean = {k: v for k, v in d.items() if k in known}
        for list_key in ("slows", "cuts", "audio_volumes", "voice_clean", "audio_meta"):
            if list_key in clean and not isinstance(clean[list_key], list):
                clean.pop(list_key)
        if "timeline_override" in clean and clean["timeline_override"] is not None:
            if not isinstance(clean["timeline_override"], list):
                clean["timeline_override"] = None
        if "size" in clean and not (isinstance(clean["size"], (list, tuple)) and len(clean["size"]) == 2):
            clean.pop("size")
        if "crop" in clean and clean["crop"] is not None and not (isinstance(clean["crop"], (list, tuple)) and len(clean["crop"]) == 4):
            clean["crop"] = None
        return cls(**clean)

    def job(self, **kw) -> Job:
        """Кусок как обычная задача экспорта (для расчёта длины и цепочек ffmpeg)."""
        tl_pieces = (
            [Piece(float(a), float(b), bool(keep), float(s0), float(s1))
             for a, b, keep, s0, s1 in self.timeline_override]
            if self.timeline_override is not None else None
        )
        args = dict(src=self.path, dst="", start=self.start, end=self.end,
                    slows=[Segment(a, b, sp) for a, b, sp in self.slows],
                    cuts=[tuple(c) for c in self.cuts], ramp=self.ramp, slow_audio=self.slow_audio,
                    audio_index=self.audio_index, audio_count=self.audio_count,
                    audio_mode=self.audio_mode, audio_volumes=list(self.audio_volumes),
                    voice_clean=list(self.voice_clean),
                    audio_meta=[tuple(m) for m in self.audio_meta], fps=self.fps,
                    crop=tuple(self.crop) if self.crop else None, rotate=self.rotate,
                    hflip=self.hflip, src_size=tuple(self.size),
                    timeline_pieces=tl_pieces)
        args.update(kw)
        return Job(**args)

    def out_duration(self) -> float:
        if self.kind == "photo":
            return float(self.seconds)
        return output_duration(self.job())

    def dims(self) -> tuple[int, int]:
        """Размер кадра куска после его правок (кадрирование, поворот)."""
        if self.kind == "photo":
            return int(self.size[0]), int(self.size[1])
        return base_dims(self.job())

    def is_whole(self) -> bool:
        """Целый файл без правок — такие можно склеить без перекодирования."""
        return (self.kind == "video" and self.start <= 1e-3 and self.end >= self.duration - 0.05
                and not self.cuts and not self.slows and not self.timeline_override
                and not self.crop and not self.rotate
                and not self.hflip and not any(self.voice_clean)
                and (self.audio_count <= 1 or self.audio_mode == "all"))

    def has_audio(self) -> bool:
        return (self.kind == "video" and self.audio_index is not None
                and bool(audio_outputs(self.job(fmt="mp4"))))

    def missing(self) -> bool:
        return not Path(self.path).is_file()


@dataclass
class JoinOptions:
    transition: str = "cut"
    trans_dur: float = 0.5
    fill: str = "blur"
    audio: str = "mix"


def same_tracks(pieces: list[JoinPiece]) -> int:
    """Число дорожек, если у всех видеокусков их одинаково больше одной (тогда их можно
    оставить раздельными), иначе 0. У фото звука нет — они не мешают."""
    video = [p for p in pieces if p.kind == "video" and p.audio_index is not None]
    if not video:
        return 0
    # Учитываем p.audio_mode: если выбран "one" или "mix", эффективное число дорожек куска = 1
    counts = {p.audio_count if getattr(p, "audio_mode", "all") == "all" else 1 for p in video}
    return counts.pop() if len(counts) == 1 and next(iter(counts)) > 1 else 0


def _encode_timeline(pieces: list[Piece]) -> list:
    return [[p.a, p.b, p.keep, p.s0, p.s1] for p in pieces]


def clips_within(piece: JoinPiece, a: float, b: float) -> JoinPiece:
    """Кусок, обрезанный до отрезка [a, b]: вырезанные части уходят только внутрь него.

    Вырезки живут на всём файле, а In / Out сужают клип. Если поставить In / Out уже,
    чем были вырезки (или вырезать кусок, потом вынести его за In), в куске остаются
    «дыры» вне отрезка — в сводке их не видно, зато клип становится короче на них.
    Такие вырезки отбрасываем; пересёкшиеся с краем — обрезаем по краю."""
    a, b = (max(a, 0.0), b) if b > a else (piece.start, piece.end)
    cuts = []
    for x, y in piece.cuts:
        x, y = max(x, a), min(y, b)
        if y - x > 1e-3:
            cuts.append([x, y])
    tl = None
    if piece.timeline_override is not None:
        full = [Piece(float(pa), float(pb), bool(k), float(s0), float(s1))
                for pa, pb, k, s0, s1 in piece.timeline_override]
        tl = _encode_timeline(slice_timeline(full, piece.start, a, b))
    return replace(piece, start=a, end=b, cuts=cuts, timeline_override=tl)


MIN_SPLIT_PART = 1.0  # сек результата: половинка короче — не режем (обрезок не нужен)


def split_piece(piece: JoinPiece, t: float) -> tuple[JoinPiece, JoinPiece] | None:
    """Кусок → два в точке t (секунды исходника), чтобы вклеить между ними другой.
    Таймлайн с участками скорости и ramp рассчитывается один раз на исходном куске
    и режется в точке t с сохранением точной скорости на границе. None — точка вне
    куска или так близко к краю (или к вырезке), что одна из половинок короче MIN_SPLIT_PART."""
    if piece.kind != "video" or not (piece.start < t < piece.end):
        return None
    preserve_tl = bool(piece.slows) or piece.timeline_override is not None
    first_tl = second_tl = None
    if preserve_tl:
        full_tl = timeline(piece.job())
        first_tl = _encode_timeline(slice_timeline(full_tl, piece.start, piece.start, t))
        second_tl = _encode_timeline(slice_timeline(full_tl, piece.start, t, piece.end))
    first = clips_within(replace(piece, timeline_override=None), piece.start, t)
    second = clips_within(replace(piece, timeline_override=None), t, piece.end)
    first = replace(first, slows=[list(s) for s in piece.slows], timeline_override=first_tl)
    second = replace(second, id=uuid.uuid4().hex[:10], slows=[list(s) for s in piece.slows],
                     timeline_override=second_tl)
    if min(first.out_duration(), second.out_duration()) < MIN_SPLIT_PART:
        return None
    return first, second


@dataclass(frozen=True)
class Insert:
    """Вставка в клип (Insert в плеере): в точке at (секунды исходника) — файл целиком
    (фото — на seconds секунд) или кусок из списка Join со всеми его правками (piece —
    его копия на момент вставки: дальнейшая правка списка вставку не меняет)."""
    at: float
    path: str
    seconds: float = 0.0
    piece: dict | None = None
    # оформление этой вставки (запоминается при вставке, меняется в её меню)
    transition: str = "cut"
    trans_dur: float = 0.5
    fill: str = "blur"

    def label(self) -> str:
        name = Path(self.path).name
        if self.piece:
            name += f" · Join piece, {JoinPiece.from_dict(self.piece).out_duration():.1f} s"
        elif self.seconds:
            name += f" · {self.seconds:g} s"
        if self.transition != "cut":
            title = next((t for t, v in TRANSITIONS if v == self.transition), self.transition)
            name += f" · {title} {self.trans_dur:g} s"
        return name

    def make_piece(self, ffmpeg: str, read_image) -> JoinPiece:
        """Кусок склейки для этой вставки (у каждого — свой id). ValueError — файла нет
        или он не читается."""
        if not Path(self.path).is_file():
            raise ValueError(f"Inserted file not found: {Path(self.path).name}")
        if self.piece:
            p = JoinPiece.from_dict(dict(self.piece, id=uuid.uuid4().hex[:10]))
        elif is_photo(self.path):
            img, err = read_image(Path(self.path))
            if img.isNull():
                raise ValueError(f"{Path(self.path).name}: {err or 'can’t read the picture'}")
            p = JoinPiece(kind="photo", path=self.path, size=[img.width(), img.height()],
                          seconds=self.seconds or 3.0)
        else:
            p = piece_from_file(ffmpeg, self.path)
        p.trans, p.trans_dur, p.fill = self.transition, self.trans_dur, self.fill
        return p


def with_inserts(main: JoinPiece, inserts: list[tuple[float, JoinPiece]]) -> list[JoinPiece]:
    """Клип со вставками (Insert в плеере): main режется в точках вставок (секунды
    исходника), между половинками — вставленные куски. Точка у края клипа (половинка
    вышла бы короче MIN_SPLIT_PART) или за ним — вставка перед клипом / после него."""
    head, tail = [], []
    rest = main
    for at, piece in sorted(inserts, key=lambda x: x[0]):
        halves = split_piece(rest, at)
        if halves is not None:
            head += [halves[0], piece]
            rest = halves[1]
        elif at <= rest.start or (
            at < rest.end
            and clips_within(rest, rest.start, at).out_duration()
            <= clips_within(rest, at, rest.end).out_duration()
        ):
            head.append(piece)
        else:
            tail.append(piece)
    return head + [rest] + tail


# --------------------------------------------------------------------------
# Сохранение списка (переживает перезапуск программы)
# --------------------------------------------------------------------------
def load(path: Path) -> tuple[list[JoinPiece], JoinOptions]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return [], JoinOptions()
    if not isinstance(data, dict):
        return [], JoinOptions()
    pieces = []
    entries = data.get("pieces")
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("kind") not in ("video", "photo"):
                continue
            if not isinstance(entry.get("path"), str) or not entry["path"]:
                continue
            piece = JoinPiece.from_dict(entry)
            if _valid_saved_piece(piece):
                pieces.append(piece)
    options = data.get("options")
    known = JoinOptions.__dataclass_fields__
    opts = JoinOptions(**{k: v for k, v in options.items() if k in known}) if isinstance(options, dict) else JoinOptions()
    if opts.transition not in [v for _, v in TRANSITIONS]:
        opts.transition = "cut"
    if not _finite_number(opts.trans_dur) or opts.trans_dur < 0:
        opts.trans_dur = JoinOptions.trans_dur
    if opts.fill not in ("blur", "black"):
        opts.fill = JoinOptions.fill
    if opts.audio not in ("mix", "separate"):
        opts.audio = JoinOptions.audio
    return pieces, opts


def _finite_number(value) -> bool:
    return type(value) in (int, float) and abs(value) <= sys.float_info.max and math.isfinite(value)


def _valid_saved_piece(piece: JoinPiece) -> bool:
    if not isinstance(piece.id, str) or not piece.id:
        return False
    if not all(_finite_number(v) for v in (
        piece.start, piece.end, piece.duration, piece.fps, piece.seconds,
        piece.rotate, piece.trans_dur, *piece.size, *(piece.crop or ()), *piece.audio_volumes,
    )):
        return False
    if type(piece.audio_count) is not int or piece.audio_count < 1:
        return False
    if piece.audio_index is not None and (
        type(piece.audio_index) is not int or not 0 <= piece.audio_index < piece.audio_count
    ):
        return False
    if any(not isinstance(m, (tuple, list)) or len(m) != 2 or
           not all(isinstance(v, str) for v in m) for m in piece.audio_meta):
        return False
    for entries, size in ((piece.cuts, 2), (piece.slows, 3)):
        if any(not isinstance(entry, (tuple, list)) or len(entry) != size or
               not all(_finite_number(v) for v in entry) for entry in entries):
            return False
    if any(speed <= 0 for _, _, speed in piece.slows):
        return False
    if piece.timeline_override is not None:
        if not isinstance(piece.timeline_override, list):
            return False
        for row in piece.timeline_override:
            if not isinstance(row, (tuple, list)) or len(row) != 5:
                return False
            a, b, keep, s0, s1 = row
            if not isinstance(keep, bool) or not all(_finite_number(v) for v in (a, b, s0, s1)):
                return False
            if b <= a or s0 <= 0 or s1 <= 0:
                return False
    return (piece.slow_audio in ("stretch", "mute", "normal")
            and piece.audio_mode in ("one", "mix", "all")
            and piece.fill in ("", "blur", "black")
            and (piece.trans == "" or piece.trans in [v for _, v in TRANSITIONS]))


def saved_version(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return -1


def save(path: Path, pieces: list[JoinPiece], opts: JoinOptions, *, expected_mtime_ns: int | None = None) -> int:
    import tempfile

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"pieces": [asdict(p) for p in pieces], "options": asdict(opts)},
        ensure_ascii=False,
        indent=1,
    )
    fd, tmp_name = tempfile.mkstemp(prefix=".join-", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        with path.with_suffix(".lock").open("a+b") as lock:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if expected_mtime_ns is not None and saved_version(path) != expected_mtime_ns:
                raise FileExistsError("Join list was modified in another window.")
            os.replace(tmp, path)
            return saved_version(path)
    finally:
        tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# Что за файл (для целых файлов, добавленных без плеера)
# --------------------------------------------------------------------------
def probe(ffmpeg: str, path: str, *, cancel_event=None) -> dict:
    """Длительность, размер (с учётом поворота), частота кадров, звуковые дорожки и
    «подпись» потоков (для склейки без перекодирования). ValueError — не видео."""
    import math
    import time

    flags = 0x08000000 if sys.platform == "win32" else 0
    if cancel_event is not None and cancel_event.is_set():
        raise ValueError("Cancelled")
    try:
        if cancel_event is None:
            err = subprocess.run(
                [ffmpeg, "-hide_banner", "-i", path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                creationflags=flags,
            ).stderr
        else:
            proc = subprocess.Popen(
                [ffmpeg, "-hide_banner", "-i", path],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=flags,
            )
            deadline = time.monotonic() + 30.0
            while True:
                if cancel_event.is_set():
                    proc.kill()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.SubprocessError:
                        pass
                    raise ValueError("Cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    proc.kill()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.SubprocessError:
                        pass
                    raise ValueError("Timed out probing file")
                try:
                    _, err = proc.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
    except ValueError:
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(str(exc)) from exc
    info = {"duration": 0.0, "size": [0, 0], "fps": 30.0, "audio": [], "signature": ""}
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", err)
    if m:
        info["duration"] = int(m[1]) * 3600 + int(m[2]) * 60 + float(m[3])
    sig, video, current = [], None, None
    for line in err.splitlines():
        s = line.strip()
        stream = re.match(r"Stream #\d+:\d+(?:\[\w+\])?(?:\((\w+)\))?: (Video|Audio|Subtitle|Data|Attachment): (.*)", s)
        if stream:
            lang, kind, rest = stream.groups()
            current = None
            if kind == "Video" and video is None and "attached pic" not in rest:
                size = re.search(r"\b(\d{2,5})x(\d{2,5})\b", rest)
                fps = re.search(r"([\d.]+) fps", rest) or re.search(r"([\d.]+) tbr", rest)
                video = {"size": [int(size[1]), int(size[2])] if size else [0, 0],
                         "fps": float(fps[1]) if fps else 30.0}
                current = video
                sig.append("v:" + re.sub(r"\s*\d+ kb/s|\(default\)|\[SAR[^]]*\]", "", rest).strip())
            elif kind == "Video":
                sig.append("vx:" + re.sub(r"\s*\d+ kb/s|\(default\)|\[SAR[^]]*\]", "", rest).strip())
            elif kind == "Audio":
                current = {"lang": lang if lang and lang != "und" else "", "title": ""}
                info["audio"].append(current)
                sig.append("a:" + re.sub(r"\s*\d+ kb/s|\(default\)", "", rest).strip())
            else:
                sig.append(f"{kind[0].lower()}:" + re.sub(r"\s*\d+ kb/s|\(default\)", "", rest).strip())
            continue
        if current is not None:
            title = re.match(r"(title|handler_name)\s*:\s*(.*)", s)
            # в MP4 название дорожки — в handler_name (так пишет и наш экспорт);
            # «SoundHandler» и подобные — не название
            if title and "title" in current and not (title[1] == "handler_name" and (
                    current["title"] or title[2].endswith("Handler") or title[2].startswith("Core Media"))):
                current["title"] = title[2]
            rot = re.search(r"rotation of (-?[\d.]+) degrees", s) or re.match(r"rotate\s*:\s*(-?\d+)", s)
            if rot and current is video and round(abs(float(rot[1]))) % 180 == 90:
                video["size"] = video["size"][::-1]
                sig.append("rot90")
    if video is None:
        raise ValueError("No video in this file")
    if not math.isfinite(info["duration"]) or info["duration"] <= 0:
        raise ValueError("Could not determine video duration")
    info["size"], info["fps"] = video["size"], video["fps"]
    info["signature"] = "|".join(sig)
    return info


def piece_from_file(ffmpeg: str, path: str, *, cancel_event=None) -> JoinPiece:
    """Целый файл кусочком склейки: звук — первая дорожка (обычно в записях OBS это общий
    звук); другую выбрать — открыть кусок в плеере."""
    info = probe(ffmpeg, path, cancel_event=cancel_event)
    n = len(info["audio"])
    return JoinPiece(kind="video", path=str(path), start=0.0, end=info["duration"],
                     duration=info["duration"], fps=min(info["fps"], 240.0), size=info["size"],
                     audio_index=0 if n else None, audio_count=max(n, 1) if n else 1,
                     audio_mode="all" if n > 1 else "one",
                     audio_meta=[[a["lang"], a["title"]] for a in info["audio"]])


# --------------------------------------------------------------------------
# Команды ffmpeg
# --------------------------------------------------------------------------
def boundaries(pieces: list[JoinPiece], opts: JoinOptions) -> list[tuple[str, float]]:
    """Переход на каждом стыке: (xfade-переход, секунды); ("cut", 0) — встык. Кусок со
    своим переходом (вставка) задаёт оба своих стыка; остальные — общий из настроек."""
    out = []
    for a, b in zip(pieces, pieces[1:]):
        own = b if b.trans else a if a.trans else None
        name, dur = (own.trans, own.trans_dur) if own else (opts.transition, opts.trans_dur)
        out.append(("cut", 0.0) if name == "cut" or dur <= 0 else (name, dur))
    return out


def total_duration(pieces: list[JoinPiece], opts: JoinOptions) -> float:
    total = sum(p.out_duration() for p in pieces)
    total -= sum(t for _, t in boundaries(pieces, opts))
    return max(total, 0.0)


def base_size(pieces: list[JoinPiece], main_id: str | None = None) -> tuple[int, int, float]:
    """Размер и частота кадров результата — по куску main_id, иначе по первому видео
    (фото в начале не должно превращать ролик в «квадрат» скриншота). Только фото —
    по первому, не крупнее Full HD; частота — того же видео (не выше 60), без видео — 30."""
    ref = next((p for p in pieces if p.id == main_id), None) or \
        next((p for p in pieces if p.kind == "video"), pieces[0])
    w, h = ref.dims()
    if ref.kind == "photo" and (w > PHOTO_MAX[0] or h > PHOTO_MAX[1]):
        k = min(PHOTO_MAX[0] / w, PHOTO_MAX[1] / h)
        w, h = w * k, h * k
    fps = ref.fps if ref.kind == "video" else next(
        (p.fps for p in pieces if p.kind == "video"), 30.0)
    return even(w), even(h), min(fps, 60.0)


def output_job(pieces: list[JoinPiece], opts: JoinOptions, out: Job,
               main_id: str | None = None) -> tuple[Job, int]:
    """Задача «как один клип» для расчёта размера, частоты и битрейта (как у обычного
    сохранения: сжатие под размер, Custom). И сколько звуковых дорожек на выходе."""
    w, h, fps = base_size(pieces, main_id)
    k = same_tracks(pieces) if opts.audio == "separate" else 0
    tracks = 0 if out.mute else (k or (1 if any(p.has_audio() for p in pieces) else 0))
    pj = replace(out, src="", start=0.0, end=total_duration(pieces, opts), slows=[], cuts=[],
                 crop=None, rotate=0, hflip=False, src_size=(w, h), fps=fps, fmt="mp4",
                 audio_index=0 if tracks else None, audio_count=max(tracks, 1),
                 audio_mode="all" if tracks > 1 else "one", audio_volumes=[], voice_clean=[])
    return pj, tracks


def can_copy(pieces: list[JoinPiece], opts: JoinOptions, out: Job, signatures: list[str]) -> bool:
    """Склеить без перекодирования можно, если все куски — целые одинаковые файлы
    (кодек, размер, частота, звук), без переходов и без того, что требует перекодирования."""
    if not (len(pieces) > 1 and all(p.is_whole() for p in pieces)
            and all(t == 0 for _, t in boundaries(pieces, opts))
            and not out.target_mb and not out.mute and not copy_blocker(out)
            and len(signatures) == len(pieces) and len(set(signatures)) == 1 and signatures[0]):
        return False
    if all(p.audio_index is None for p in pieces):
        return True
    if any(p.audio_index is None for p in pieces):
        return False
    return all(p.audio_count == 1 for p in pieces) or (
        opts.audio == "separate" and same_tracks(pieces) > 1
    )


def _validate_pieces(pieces: list[JoinPiece]) -> None:
    if not pieces:
        raise ValueError("Add some clips to join first.")
    for n, p in enumerate(pieces, 1):
        if p.missing():
            raise ValueError(f"Piece {n}: file not found — {Path(p.path).name}")
        if p.out_duration() <= 0.05:
            raise ValueError(f"Piece {n}: nothing is left after the cuts.")


def _copy_plan(head: list[str], pieces: list[JoinPiece], out: Job, tmpdir: str, total: float) -> Plan:
    listing = Path(tmpdir) / "join.txt"
    listing.write_text(
        "".join("file '{}'\n".format(os.path.abspath(p.path).replace("'", "'\\''")) for p in pieces),
        encoding="utf-8",
    )
    cmd = head + ["-f", "concat", "-safe", "0", "-i", str(listing), "-map", "0:v:0"]
    if pieces[0].audio_index is not None:
        cmd += ["-map", "0:a?"]
    cmd += ["-c", "copy"]
    ext = (Path(out.dst).suffix or Path(pieces[0].path).suffix or ".mp4").lower()
    if ext in (".mp4", ".mov", ".m4v"):
        cmd += ["-movflags", "+faststart"]
    cmd += [out.dst]
    return Plan([cmd], total, Path(pieces[0].path).suffix or ".mp4")


def _validate_transitions(pieces: list[JoinPiece], bounds: list[tuple[str, float]]) -> None:
    for n, p in enumerate(pieces, 1):
        need = (bounds[n - 2][1] if n > 1 else 0.0) + (bounds[n - 1][1] if n < len(pieces) else 0.0)
        if need and p.out_duration() < need + 0.1:
            raise ValueError(f"Piece {n} is shorter than its transitions ({need:g} s) — "
                             "make them shorter or choose Cut.")


def _prepare_piece_streams(
    pieces: list[JoinPiece],
    opts: JoinOptions,
    width: int,
    height: int,
    fps: float,
    tracks: int,
    photos: dict[str, str],
    work_fmt: str = "yuv420p",
) -> tuple[list[str], list[str], list[str], list[float]]:
    inputs, vgraph, agraph, durs = [], [], [], []
    for i, p in enumerate(pieces):
        d = p.out_duration()
        durs.append(d)
        tail = f"fps={fps:.6f},format={work_fmt},settb=AVTB,trim=duration={d:.6f},setpts=PTS-STARTPTS"
        if p.kind == "photo":
            inputs += ["-loop", "1", "-framerate", f"{fps:.6f}", "-t", f"{d:.6f}",
                       "-i", photos.get(p.id, p.path)]
            src = f"[{i}:v:0]format={work_fmt}"
        else:
            job = p.job()
            inputs += ["-ss", f"{p.start:.3f}", "-t", f"{p.end - p.start:.3f}", "-i", p.path]
            src = f"[{i}:v:0]{video_chain(job, timeline(job), normalize_fps=False)}"
        vgraph.append(_fit(src, p.dims(), width, height, p.fill or opts.fill, i, tail))
        for k in range(tracks):
            agraph += _piece_audio(p, i, k, tracks, d)
    return inputs, vgraph, agraph, durs


def _stitch_streams(
    pieces: list[JoinPiece],
    bounds: list[tuple[str, float]],
    durs: list[float],
    tracks: int,
    vgraph: list[str],
    agraph: list[str],
) -> None:
    if any(t for _, t in bounds):
        # стык за стыком: с переходом — xfade / acrossfade, встык — concat двух потоков
        prev, length = "[v0]", durs[0]
        for i in range(1, len(pieces)):
            name, T = bounds[i - 1]
            label = "[vj]" if i == len(pieces) - 1 else f"[x{i}]"
            if T:
                vgraph.append(f"{prev}[v{i}]xfade=transition={name}:duration={T:.3f}:"
                              f"offset={length - T:.6f}{label}")
            else:
                vgraph.append(f"{prev}[v{i}]concat=n=2:v=1:a=0{label}")
            length += durs[i] - T
            prev = label
        for k in range(tracks):
            prev = f"[a0_{k}]"
            for i in range(1, len(pieces)):
                T = bounds[i - 1][1]
                label = f"[aj{k}]" if i == len(pieces) - 1 else f"[ax{i}_{k}]"
                join_a = (f"acrossfade=d={T:.3f}:c1=tri:c2=tri" if T
                          else "concat=n=2:v=0:a=1")
                agraph.append(f"{prev}[a{i}_{k}]{join_a}{label}")
                prev = label
        return
    n = len(pieces)
    vgraph.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vj]")
    for k in range(tracks):
        agraph.append("".join(f"[a{i}_{k}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[aj{k}]")


def _encode_plan(
    head: list[str],
    inputs: list[str],
    vgraph: list[str],
    agraph: list[str],
    pieces: list[JoinPiece],
    pj: Job,
    tracks: int,
    vbit: float,
    abps: int,
    total: float,
    tmpdir: str,
    out: Job,
) -> Plan:
    post = []
    if pj.stabilize:
        post.append(f"vidstabtransform=input={STAB_LOG}:smoothing=20:optzoom=1:interpol=bicubic")
    if pj.denoise in DENOISE:
        post.append(DENOISE[pj.denoise])
    if pj.sharpen:
        post.append(SHARPEN)
    post.append(f"format={pix_fmt(pj)}")
    final_v = vgraph + [f"[vj]{','.join(post)}[v]"]
    maps = ["-map", "[v]"]
    for k in range(tracks):
        agraph.append(f"[aj{k}]{LOUDNORM if pj.loudnorm else 'anull'}[ao{k}]")
        maps += ["-map", f"[ao{k}]"] + _track_meta(pieces, k, tracks)
    tail = ["-movflags", "+faststart", "-sn", "-dn"]
    stab = []
    if pj.stabilize:
        detect = vgraph + [f"[vj]vidstabdetect=shakiness=5:accuracy=15:result={STAB_LOG}[v]"]
        stab = [head + inputs + ["-filter_complex", ";".join(detect), "-map", "[v]",
                                 "-an", "-f", "null", os.devnull]]
    fc = ["-filter_complex", ";".join(final_v + agraph)]
    if not pj.target_mb:
        audio = ["-c:a", "aac", "-b:a", f"{pj.quality_audio_kbps}k"] if tracks else []
        return Plan(stab + [head + inputs + fc + maps + audio + video_codec(pj) + tail + [out.dst]],
                    total, ".mp4")
    audio = ["-c:a", "aac", "-b:a", f"{int(abps / 1000)}k"] if tracks else []
    pass_no = 0 if pj.single_pass_for_limit else 2
    encode = (head + inputs + fc + maps + video_codec(pj, int(vbit), pass_no, tmpdir) + PASS_SYNC
              + audio + tail + ["-f", "mp4", out.dst])
    if pj.single_pass_for_limit:
        return Plan(stab + [encode], total, ".mp4")
    analyse = (head + inputs + ["-filter_complex", ";".join(final_v), "-map", "[v]"]
               + video_codec(pj, int(vbit), 1, tmpdir) + PASS_SYNC + ["-an", "-f", "null", os.devnull])
    return Plan(stab + [analyse, encode], total, ".mp4")


def plan(ffmpeg: str, pieces: list[JoinPiece], opts: JoinOptions, out: Job, tmpdir: str,
         photos: dict[str, str] | None = None, signatures: list[str] | None = None,
         main_id: str | None = None) -> Plan:
    """Команды ffmpeg для склейки в out.dst. photos — подготовленные картинки (id куска →
    PNG с учётом поворота по EXIF); tmpdir — сюда пишется список для склейки без
    перекодирования. ValueError — понятный текст, почему нельзя."""
    _validate_pieces(pieces)
    photos = photos or {}
    out.dst = os.path.abspath(out.dst)
    head = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-progress", "pipe:1", "-nostats"]
    total = total_duration(pieces, opts)

    if can_copy(pieces, opts, out, signatures or []):
        return _copy_plan(head, pieces, out, tmpdir, total)

    bounds = boundaries(pieces, opts)
    _validate_transitions(pieces, bounds)
    pj, tracks = output_job(pieces, opts, out, main_id)
    th, fo = out_height(pj), out_fps(pj)
    W, H = even(pj.src_size[0] * th / pj.src_size[1]), th
    vbit, abps = 0, pj.audio_kbps * 1000
    if pj.target_mb:  # звук на дорожку тоже из плана: с несколькими дорожками он ужат
        _, _, vbit, abps = target_plan(pj)

    work_fmt = "yuv420p10le" if (pj.ten_bit and pj.codec in ("hevc", "av1")) else "yuv420p"
    inputs, vgraph, agraph, durs = _prepare_piece_streams(
        pieces, opts, W, H, fo, tracks, photos, work_fmt=work_fmt,
    )
    _stitch_streams(pieces, bounds, durs, tracks, vgraph, agraph)
    return _encode_plan(head, inputs, vgraph, agraph, pieces, pj, tracks, vbit, abps, total, tmpdir, out)


def _fit(src: str, dims: tuple[int, int], W: int, H: int, fill: str, i: int, tail: str) -> str:
    """Кусок → кадр W×H: те же пропорции — просто масштаб; другие — вписать по центру,
    а по краям размытая увеличенная копия того же кадра (или чёрные поля)."""
    w, h = dims
    if not w or not h or abs(w / h - W / H) < 0.01:
        return f"{src},scale={W}:{H}:flags=lanczos,setsar=1,{tail}[v{i}]"
    fg = f"scale={W}:{H}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos"
    if fill == "black":
        return f"{src},{fg},pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,{tail}[v{i}]"
    sw, sh = max(2, W // 8 // 2 * 2), max(2, H // 8 // 2 * 2)  # размываем маленькую копию — быстро
    return (f"{src},split[p{i}a][p{i}b];"
            f"[p{i}a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"scale={sw}:{sh},gblur=sigma=4,scale={W}:{H},eq=brightness=-0.08[p{i}bg];"
            f"[p{i}b]{fg}[p{i}fg];"
            f"[p{i}bg][p{i}fg]overlay=(W-w)/2:(H-h)/2,setsar=1,{tail}[v{i}]")


def _piece_audio(p: JoinPiece, i: int, k: int, tracks: int, d: float) -> list[str]:
    """Звук куска для дорожки k результата: тишина, если у куска звука нет."""
    label = f"[a{i}_{k}]"
    silence = [f"anullsrc=r=48000:cl=stereo,atrim=duration={d:.6f}{label}"]
    if p.kind != "video" or p.audio_index is None:
        return silence
    job = p.job(fmt="mp4")
    if tracks > 1:
        track = k
    else:
        outs = audio_outputs(replace(job, audio_mode="mix" if job.audio_mode == "all" else job.audio_mode))
        if not outs:
            return silence
        track = outs[0]
    graph = audio_graph(job, timeline(job), track, label=f"r{i}_{k}", tag=f"p{i}k{k}", inp=i)
    graph.append(f"[r{i}_{k}]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                 f"apad,atrim=duration={d:.6f},asetpts=PTS-STARTPTS{label}")
    return graph


def _track_meta(pieces: list[JoinPiece], k: int, tracks: int) -> list[str]:
    """Раздельные дорожки — с названиями, как у первого куска с этими дорожками."""
    if tracks < 2:
        return []
    meta = next((p.audio_meta for p in pieces if p.kind == "video" and len(p.audio_meta) > k), [])
    if not meta:
        return []
    lang, title = meta[k]
    out = []
    if lang:
        out += [f"-metadata:s:a:{k}", f"language={lang}"]
    if title:
        out += [f"-metadata:s:a:{k}", f"title={title}", f"-metadata:s:a:{k}", f"handler_name={title}"]
    return out
