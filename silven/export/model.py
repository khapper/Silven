"""Модель задачи экспорта, таймлайн клипа, расчёт битрейта под размер и оценки (без Qt)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .naming import fmt_mb

RAMP = 0.5          # длительность плавного перехода скорости (сек исходника)
# Участок скорости короче этого (сек исходника) — обычная скорость: замедление там
# не видно, а на кусочках в десятки мс ffmpeg не справляется со звуком.
# Такие обрезки остаются, когда In / Out или вырез почти совпадают с краем участка.
MIN_SPEED_PIECE = 0.25
RAMP_AUDIO_STEPS = 2

# --- кодеки видео (MP4) -----------------------------------------------------
# Для AV1 берём тот кодировщик, что есть в ffmpeg: быстрый SVT-AV1 или медленный
# libaom (в маленькой «essentials»-сборке ffmpeg есть только он).
CODECS = ("h264", "hevc", "av1")
CODEC_NAMES = {"h264": "H.264", "hevc": "H.265", "av1": "AV1"}
ENCODERS = {"h264": ("libx264",), "hevc": ("libx265",), "av1": ("libsvtav1", "libaom-av1")}
H264_HARDWARE = {"h264_nvenc": "NVIDIA NVENC", "h264_amf": "AMD AMF", "h264_qsv": "Intel Quick Sync"}
HARDWARE_ENCODERS = {
    f"{codec}_{encoder.split('_', 1)[1]}": label
    for codec in CODECS for encoder, label in H264_HARDWARE.items()
}
ENCODER_CHOICES = (
    ("CPU", "cpu"), ("Auto (GPU only)", "auto"),
    *((label, encoder) for encoder, label in H264_HARDWARE.items()),
)
# Сжатие под размер: минимум «бит на пиксель» — ниже кадр уменьшается или
# становится реже. H.265 и AV1 той же картинке нужно меньше бит, чем H.264.
FIT_BPP = {"h264": 0.06, "hevc": 0.042, "av1": 0.035}
MIN_VIDEO_BPS = 120_000  # меньше — уже не видео; лимит не выполнить
MIN_AUDIO_BPS = 48_000   # на дорожку: под лимит со многими дорожками звук ужимается до этого
FIT_SPEEDS = ("fast", "balanced", "quality", "best")
_SPEED = {  # скорость кодирования → настройка кодировщика
    "libx264": {"fast": "veryfast", "balanced": "medium", "quality": "slow", "best": "slower"},
    "libx265": {"fast": "veryfast", "balanced": "medium", "quality": "slow", "best": "slower"},
    "libsvtav1": {"fast": "10", "balanced": "8", "quality": "6", "best": "4"},
    "libaom-av1": {"fast": "8", "balanced": "6", "quality": "5", "best": "4"},
}
# обычное сохранение: пресет x264 из настроек → скорость (для других кодировщиков)
_PRESET_SPEED = {"veryfast": "fast", "medium": "balanced", "slow": "quality", "slower": "best"}

# Улучшения картинки и звука (окно Custom)
DENOISE = {"light": "hqdn3d=3:2:4:3",           # быстрый, мягкий
           "strong": "nlmeans=s=2.5:p=7:r=9"}  # заметно чище, но медленно
SHARPEN = "cas=0.4"                             # адаптивная резкость (мягко)
STAB_LOG = "silven-stab.trf"  # журнал тряски: путь относительный (ffmpeg запущен во временной папке),
#                            в фильтрах «:» — разделитель, «C:\» туда не передать
VOICE_CLEAN = "highpass=f=80,afftdn=nf=-25"     # убрать гул и фоновый шум микрофона
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000"  # громкость как на YouTube/Discord
SPEED_PRESET = {"fast": "veryfast", "balanced": "medium", "quality": "slow", "best": "slower"}

# Два прохода: кадры отдаём кодировщику как есть (их уже выровнял фильтр fps).
# Иначе ffmpeg выравнивает их по-разному для null (1-й проход) и mp4 (2-й) — во втором
# появляется лишний кадр, x264 падает («Incomplete MB-tree stats file») или зависает.
PASS_SYNC = ["-fps_mode", "passthrough"]

# Оценка результата (для сводки)
CRF_FACTOR = {16: 1.45, 18: 1.0, 22: 0.6, 26: 0.38}
CRF_BPP = {16: 0.14, 18: 0.1, 22: 0.06, 26: 0.035}  # типичные «бит на пиксель» x264
CODEC_SIZE = {"h264": 1.0, "hevc": 0.65, "av1": 0.55}  # та же картинка — во столько раз меньше
# Скорость кодировщиков, мегапикселей в секунду на обычном 8-ядерном процессоре —
# только для грубой оценки времени в окне Custom (порядок величины, не точнее).
_ENC_MPXS = {
    "libx264": {"fast": 300, "balanced": 120, "quality": 60, "best": 25},
    "libx265": {"fast": 120, "balanced": 40, "quality": 16, "best": 6},
    "libsvtav1": {"fast": 200, "balanced": 100, "quality": 40, "best": 10},
    "libaom-av1": {"fast": 30, "balanced": 12, "quality": 6, "best": 3},
}


def codec_crf(codec: str, crf: int) -> int:
    """«Качество» из настроек задано в шкале H.264 (CRF 16…26); у H.265 и AV1
    шкалы свои — переводим в примерно ту же картинку."""
    if codec == "hevc":
        return crf + 5
    if codec == "av1":
        return round(crf * 1.5 + 1)
    return crf


def has_enhancements(job: "Job") -> bool:
    return (job.denoise != "off" or job.sharpen or job.stabilize or job.loudnorm
            or any(job.voice_clean))


@dataclass
class Segment:
    start: float
    end: float
    speed: float


@dataclass
class Job:
    src: str
    dst: str
    start: float
    end: float
    slows: list[Segment] = field(default_factory=list)   # участки со своей скоростью (0.1…8)
    cuts: list[tuple[float, float]] = field(default_factory=list)  # вырезанные куски
    ramp: bool = True             # плавный переход скорости
    audio_index: int | None = 0   # номер аудиодорожки (0 — первая), None — звука нет
    audio_count: int = 1          # сколько звуковых дорожек в файле
    audio_mode: str = "one"       # one — дорожка audio_index, all — все, mix — свести в одну
    audio_meta: list[tuple[str, str]] = field(default_factory=list)  # (язык, название) дорожек
    audio_volumes: list[float] = field(default_factory=list)  # громкость дорожек при сведении (0 — без неё)
    fps: float | None = None      # частота кадров исходника
    crf: int = 18
    preset: str = "veryfast"
    slow_audio: str = "stretch"   # "stretch" — замедлять звук, "mute" — тишина в замедлениях
    copy: bool = False            # без перекодирования (только обрезка)
    crop: tuple[int, int, int, int] | None = None  # x, y, w, h (пиксели исходника)
    rotate: int = 0               # поворот по часовой: 0 / 90 / 180 / 270
    hflip: bool = False           # отражение по горизонтали
    fmt: str = "mp4"              # mp4 / gif / mp3
    mute: bool = False            # без звука
    target_mb: float | None = None  # сжать под размер (МБ)
    codec: str = "h264"           # h264 / hevc / av1 (для MP4)
    codec_forced: bool = False    # кодек выбран в окне Custom (а не просто в настройках)
    encoder: str = ""             # кодировщик ffmpeg; "" — основной для кодека
    # сжатие под размер (см. target_plan):
    fit_priority: str = "motion"  # motion — беречь частоту кадров, detail — разрешение
    fit_fps: float = 60.0         # потолок частоты кадров
    fit_speed: str = "quality"    # fast / balanced / quality / best — дольше = лучше картинка
    audio_kbps: int = 128         # звук, на каждую дорожку
    bitrate_scale: float = 1.0    # меньше 1 — повтор: файл вышел больше лимита
    # окно Custom: всё, что задано вручную (0 / False / "off" — как обычно)
    height: int = 0               # высота кадра; 0 — как в исходнике (или по лимиту)
    out_fps: float = 0.0          # частота кадров; 0 — как в исходнике (или по лимиту)
    ten_bit: bool = False         # 10 бит (AV1 / H.265): нет полос на градиентах
    denoise: str = "off"          # off / light / strong — шумодав картинки
    sharpen: bool = False         # лёгкая резкость
    stabilize: bool = False       # стабилизация (дрожание камеры), лишний проход
    loudnorm: bool = False        # выровнять громкость результата
    voice_clean: list[bool] = field(default_factory=list)  # очистка голоса по дорожкам
    quality_audio_kbps: int = 192  # звук без лимита размера, на дорожку
    mp3_kbps: int = 0             # MP3: 0 — VBR высокого качества (-q:a 2)
    src_size: tuple[int, int] = (0, 0)  # ширина/высота исходника (с учётом поворота файла)
    gif_width: int = 480
    gif_fps: int = 15
    fit_single_pass: bool = False  # быстрый экспорт H.264 с лимитом размера
    h264_encoder: str = "cpu"      # предпочтение для MP4, пока не проверено пробой

    source_limit_bytes: int = 0
    # Готовый таймлайн (если клип уже разрезан из более крупного куска с ramp —
    # чтобы вставка/split не пересчитывали форму разгона заново).
    timeline_pieces: list["Piece"] | None = None

    @property
    def wants_hardware_size_limit(self) -> bool:
        return (bool(self.target_mb) and self.fmt == "mp4"
                and (self.h264_encoder == "auto" or self.h264_encoder in H264_HARDWARE))

    @property
    def size_limit_bytes(self) -> int:
        return int(self.target_mb * 1024 * 1024) if self.target_mb else self.source_limit_bytes

    @property
    def single_pass_for_limit(self) -> bool:
        return self.encoder in HARDWARE_ENCODERS or (
            self.fit_single_pass and self.codec == "h264" and self.encoder in ("", "libx264")
        )


@dataclass
class Piece:
    a: float      # секунды от начала клипа (до изменения скорости)
    b: float
    keep: bool
    s0: float = 1.0
    s1: float = 1.0

    @property
    def out(self) -> float:
        """Длительность куска в результате."""
        if not self.keep:
            return 0.0
        d = self.b - self.a
        if abs(self.s1 - self.s0) < 1e-9:
            return d / self.s0
        return d * math.log(self.s1 / self.s0) / (self.s1 - self.s0)

    def speed_at(self, tau: float) -> float:
        """Мгновенная скорость через tau секунд исходника от начала куска."""
        d = self.b - self.a
        if abs(self.s1 - self.s0) < 1e-9 or d <= 0:
            return self.s0
        return self.s0 + (self.s1 - self.s0) * (tau / d)

    def out_at(self, tau: float) -> float:
        """Сколько прошло времени в результате через tau секунд исходника от начала куска."""
        d = self.b - self.a
        if abs(self.s1 - self.s0) < 1e-9:
            return tau / self.s0
        k = (self.s1 - self.s0) / d
        return math.log((self.s0 + k * tau) / self.s0) / k


def slice_timeline(pieces: list[Piece], clip_start: float, a: float, b: float) -> list[Piece]:
    """Вырезать подотрезок [a, b] (секунды исходника) из готового таймлайна,
    пересчитав координаты от a и сохранив точную скорость на границах разгона."""
    if b <= a:
        return []
    out: list[Piece] = []
    for p in pieces:
        pa = clip_start + p.a
        pb = clip_start + p.b
        lo = max(pa, a)
        hi = min(pb, b)
        if hi - lo < 1e-4:
            continue
        if not p.keep:
            out.append(Piece(lo - a, hi - a, False, 1.0, 1.0))
        else:
            s0 = p.speed_at(lo - pa)
            s1 = p.speed_at(hi - pa)
            out.append(Piece(lo - a, hi - a, True, s0, s1))
    return out


def timeline(job: Job) -> list[Piece]:
    if job.timeline_pieces is not None:
        return [Piece(p.a, p.b, p.keep, p.s0, p.s1) for p in job.timeline_pieces]
    S, E = job.start, job.end
    points = {S, E}
    for s in job.slows:
        points |= {s.start, s.end}
    for a, b in job.cuts:
        points |= {a, b}
    points = sorted(p for p in points if S <= p <= E)

    items: list[Piece] = []
    for x, y in zip(points, points[1:]):
        if y - x < 1e-4:
            continue
        m = (x + y) / 2
        if any(a <= m < b for a, b in job.cuts):
            piece = Piece(x, y, False)
        else:
            sp = next((s.speed for s in job.slows if s.start <= m < s.end), 1.0)
            if y - x < MIN_SPEED_PIECE:
                sp = 1.0
            piece = Piece(x, y, True, sp, sp)
        prev = items[-1] if items else None
        if prev and prev.keep == piece.keep and (not piece.keep or prev.s0 == piece.s0):
            prev.b = y  # склеиваем соседей с одинаковой скоростью
        else:
            items.append(piece)

    if job.ramp:
        items = _add_ramps(items)
    return [Piece(p.a - S, p.b - S, p.keep, p.s0, p.s1) for p in items]


def _add_ramps(items: list[Piece]) -> list[Piece]:
    """Плавный разгон/торможение внутри участков, граничащих с обычной скоростью.
    При определении границ разгона смотрим на ближайший сохраняемый (keep=True) кусок
    слева и справа, пропуская вырезки (keep=False)."""
    out: list[Piece] = []
    for i, p in enumerate(items):
        if not p.keep or p.s0 == 1.0:
            out.append(p)
            continue
        # Ищем ближайший сохраняемый кусок слева и справа, пропуская вырезки (keep=False)
        prev = None
        for j in range(i - 1, -1, -1):
            if items[j].keep:
                prev = items[j]
                break
        nxt = None
        for j in range(i + 1, len(items)):
            if items[j].keep:
                nxt = items[j]
                break
        ramp_in = prev is not None and prev.s0 == 1.0
        ramp_out = nxt is not None and nxt.s0 == 1.0
        r = min(RAMP, (p.b - p.a) / 3)
        a, b, s = p.a, p.b, p.s0
        if ramp_in:
            out.append(Piece(a, a + r, True, 1.0, s))
            a += r
        if ramp_out:
            out.append(Piece(a, b - r, True, s, s))
            out.append(Piece(b - r, b, True, s, 1.0))
        else:
            out.append(Piece(a, b, True, s, s))
    return out


def output_duration(job: Job) -> float:
    return sum(p.out for p in timeline(job))


MIN_SOURCE_LIMIT_DURATION = 1.0
MIN_SOURCE_LIMIT_BYTES = 256 * 1024


def limit_trim_to_source(job: Job, source_bytes: int, source_duration: float) -> None:
    """Бюджет обрезки по средней скорости потока исходного файла."""
    if job.fmt != "mp4" or job.target_mb or source_bytes <= 0 or source_duration <= 0:
        return
    if job.copy and not needs_reencode(job):
        return
    duration = output_duration(job)
    if duration < MIN_SOURCE_LIMIT_DURATION or duration >= source_duration - 0.001:
        return
    budget = int(source_bytes * duration / source_duration)
    # На сверхкоротких/микро-клипах вес одного I-кадра и заголовка MP4 больше пропорциональной доли.
    if budget < MIN_SOURCE_LIMIT_BYTES:
        return
    job.source_limit_bytes = budget


def source_budget_rates(job: Job, duration: float) -> tuple[int, int]:
    # Запас на MP4 и отклонения кодировщика от среднего битрейта.
    budget = int(job.source_limit_bytes * 8 / duration * 0.95 * job.bitrate_scale)
    tracks = len(audio_outputs(job))
    audio = min(job.quality_audio_kbps, max(8, budget // (4000 * tracks))) if tracks else 0
    video = budget - audio * 1000 * tracks
    if video < 16_000:
        raise ValueError("The source bitrate is too low for this trim. Set a larger file size in Custom.")
    return video, audio * 1000


def _volumes(job: Job) -> list[float]:
    """Громкость каждой дорожки при сведении (по умолчанию все — как есть)."""
    vols = list(job.audio_volumes[:job.audio_count])
    return vols + [1.0] * (job.audio_count - len(vols))


def even(v: float) -> int:
    return max(2, int(round(v)) // 2 * 2)


def out_height(job: Job) -> int:
    """Высота кадра MP4 на выходе (без увеличения: не больше исходной)."""
    h = base_dims(job)[1]
    if job.target_mb:
        try:
            return min(target_plan(job)[0], h)
        except ValueError:
            return h
    return min(even(job.height), h) if job.height else h


def out_fps(job: Job) -> float:
    """Частота кадров MP4 на выходе (не выше исходной)."""
    src = job.fps or 30.0
    if job.target_mb:
        try:
            return target_plan(job)[1]
        except ValueError:
            return src
    return min(job.out_fps, src) if job.out_fps else src


def output_dims(job: Job) -> tuple[int, int] | None:
    if job.fmt == "mp3":
        return None
    w, h = base_dims(job)
    if not w or not h:
        return None
    if job.fmt == "gif":
        gw = min(job.gif_width, w)
        return even(gw), even(h * gw / w)
    th = out_height(job)
    if th < h:
        return even(w * th / h), th
    return w, h


def audio_outputs(job: Job) -> list[int | None]:
    """Звуковые дорожки результата: номер дорожки исходника или None — сведённая.
    Пустой список — без звука."""
    # «Без звука» — переключатель MP4; у MP3, кроме звука, ничего нет
    if job.audio_index is None or (job.mute and job.fmt != "mp3") or job.fmt == "gif":
        return []
    many = job.audio_count > 1
    mixing = job.audio_mode == "mix" or (job.audio_mode == "all" and job.fmt == "mp3")
    if many and mixing and job.audio_volumes and not any(_volumes(job)):
        return []  # в микшере выключены все дорожки
    if many and job.audio_mode == "all" and job.fmt == "mp4":
        return list(range(job.audio_count))
    if many and job.audio_mode in ("mix", "all"):  # в MP3 только одна дорожка — сводим
        return [None]
    return [job.audio_index]


def needs_reencode(job: Job) -> bool:
    if job.fmt != "mp4" or job.target_mb or job.crop or job.rotate or job.hflip:
        return True
    if copy_blocker(job):
        return True
    if None in audio_outputs(job):  # свести дорожки без перекодирования нельзя
        return True
    return any(not p.keep or p.s0 != 1.0 or p.s1 != 1.0 for p in timeline(job))


def copy_blocker(job: Job) -> str:
    """Почему «обрезка без перекодирования» здесь невозможна (выбрано в Custom или
    в настройках); "" — ничего не мешает. Кодек из настроек не мешает: он нужен, только
    когда без перекодирования не обойтись, а простая обрезка оставляет кодек исходника."""
    if job.codec_forced and job.codec != "h264":
        return f"{CODEC_NAMES.get(job.codec, job.codec)} codec"
    if job.height or job.out_fps:
        return "new size or frame rate"
    if has_enhancements(job):
        return "enhancements"
    return ""


def encoder_selection_label(job: Job) -> str:
    if job.fmt != "mp4":
        return ""
    if job.copy and not needs_reencode(job):
        return "Stream copy"
    if job.h264_encoder == "auto":
        return "Auto (GPU only)"
    if job.h264_encoder in H264_HARDWARE:
        encoder = f"{job.codec}_{job.h264_encoder.split('_', 1)[1]}"
        return f"{HARDWARE_ENCODERS[encoder]} ({encoder})"
    return f"CPU ({job.encoder or ENCODERS[job.codec][0]})"


def base_dims(job: Job) -> tuple[int, int]:
    w, h = job.src_size
    if job.crop:
        w, h = job.crop[2], job.crop[3]
    if job.rotate % 180 == 90:
        w, h = h, w
    return w, h


def target_plan(job: Job) -> tuple[int, float, float, int]:
    """Для «сжать под размер»: (высота кадра, fps, битрейт видео бит/с, битрейт звука бит/с).
    ValueError — если клип слишком длинный для такого размера.

    Бюджет = лимит − 5 % на контейнер − звук. Битрейт звука здесь — НА КАЖДУЮ дорожку:
    ffmpeg получает -b:a один раз, но применяет его к каждой выходной дорожке
    (см. _audio_parts), поэтому в сумму входит audio × число дорожек. Раньше это
    не учитывалось и клип «все дорожки» под лимитом выходил на десятки процентов больше.
    Кадр и частоту подбираем так, чтобы на пиксель приходилось не меньше FIT_BPP бит:
    иначе картинка развалится на квадраты. Что уступать первым, задаёт job.fit_priority:
    motion — сначала уменьшать кадр, а 60 → 30 к/с только если не хватает даже на 540p;
    detail — наоборот."""
    dur = max(output_duration(job), 0.1)
    scale = max(job.bitrate_scale, 0.01)  # 0 бывает после нескольких перелётов подряд
    per_track = job.audio_kbps * 1000
    audio = per_track * len(audio_outputs(job))
    total_bits = job.target_mb * 1024 * 1024 * 8 * 0.95
    video = (total_bits / dur - audio) * scale
    if video < MIN_VIDEO_BPS:
        # звук не должен съесть лимит: с несколькими дорожками снижаем его вниз
        # до MIN_AUDIO_BPS, а если и это не спасает видео — честно говорим «не влезает»
        n = len(audio_outputs(job))
        audio = min(audio,
                    max(MIN_AUDIO_BPS * n,
                        (total_bits / dur - MIN_VIDEO_BPS / scale) * 0.9))
        video = (total_bits / dur - audio) * scale
        per_track = audio / n if n else job.audio_kbps * 1000
    if video < MIN_VIDEO_BPS:
        max_dur = total_bits / (MIN_VIDEO_BPS / scale + audio)
        raise ValueError(
            f"Too long for {fmt_mb(job.target_mb)}: about {max_dur:.0f} s will fit. "
            "Trim the clip or pick a larger size."
        )
    w, h = base_dims(job)
    h = max(h, 2)
    src_fps = job.fps or 30.0
    if job.out_fps:  # частота задана вручную — её и держим
        cap = low = min(job.out_fps, src_fps)
    else:
        cap = min(src_fps, job.fit_fps)
        low = cap / 2 if cap > 30.5 else cap  # 60 → 30, 50 → 25
    rates = list(dict.fromkeys((cap, low)))
    if job.height:  # размер задан вручную — тоже держим, даже если бит мало
        heights = [min(job.height, h)]
    else:
        heights = [h] + [c for c in (1080, 720, 540, 480, 360, 240) if c < h]
    if job.fit_priority == "detail":
        order = [(c, f) for c in heights for f in rates]
    else:
        floor = min(540, h)
        order = ([(c, cap) for c in heights if c >= floor] + [(c, low) for c in heights]
                 + [(c, cap) for c in heights if c < floor])
    need = FIT_BPP.get(job.codec, FIT_BPP["h264"])

    def enough(c, f):
        return video / max(w * c / h * c * f, 1) >= need

    height, fps = next((c for c in dict.fromkeys(order) if enough(*c)), (heights[-1], low))
    return even(height), fps, video, per_track


def retry_scale(job: Job, size: int) -> float:
    """Во сколько раз урезать видео после перелёта: ровно на отношение «лимит к тому,
    что реально вышло» (с запасом 3 %). Считается от ТЕКУЩЕГО bitrate_scale, поэтому
    второй повтор урезает уже урезанное, а не одно и то же.

    Звук здесь не участвует: под лимитом с несколькими дорожками лишние мегабайты даёт
    именно он, и его ужимает audio_kbps_for_retry — та же доля, снятая с видео, привела бы
    повтор к нулевому битрейту и вечному перелёту."""
    if not job.target_mb or size <= 0:
        return job.bitrate_scale
    ratio = job.target_mb * 1024 * 1024 * 0.97 / size
    return min(max(job.bitrate_scale * ratio, 0.35), 1.0)


def audio_kbps_for_retry(job: Job, size: int) -> int:
    """Битрейт звука на дорожку после перелёта, в КБИТ/С (как job.audio_kbps): при
    нескольких дорожках делим их бюджет (пополам при заметном перелёте)."""
    n = len(audio_outputs(job))
    if n <= 1:
        return job.audio_kbps
    factor = 0.5 if size > job.target_mb * 1024 * 1024 * 1.1 else 0.8
    return max(int(job.audio_kbps * factor), MIN_AUDIO_BPS // 1000)


def bits_per_pixel(job: Job) -> tuple[float, float]:
    """(сколько бит на пиксель выйдет, сколько нужно кодеку для приличной картинки) —
    для предупреждения в окне Custom. ValueError — лимит не выполнить."""
    height, fps, video, _ = target_plan(job)
    w, h = base_dims(job)
    width = w * height / max(h, 1)
    return video / max(width * height * fps, 1), FIT_BPP.get(job.codec, FIT_BPP["h264"])


def estimate_bytes(job: Job, src_bytes: int, src_duration: float) -> tuple[int | None, bool]:
    """(примерный размер, точный ли он). None — оценить нельзя."""
    dur = output_duration(job)
    if dur <= 0:
        return 0, True
    if job.fmt == "mp3":
        return int(190_000 / 8 * dur), False
    if job.target_mb:
        return int(job.target_mb * 1024 * 1024), True
    if job.source_limit_bytes:
        return job.source_limit_bytes, True
    dims = output_dims(job)
    if job.fmt == "gif":
        if not dims:
            return None, False
        return int(dims[0] * dims[1] * job.gif_fps * dur * 0.12), False
    if src_bytes <= 0 or src_duration <= 0:
        return None, False
    rate = src_bytes / src_duration  # байт/с исходника
    if job.copy and not needs_reencode(job):
        return int(rate * (job.end - job.start)), False
    sw, sh = job.src_size
    px = (dims[0] * dims[1]) / (sw * sh) if dims and sw and sh else 1.0
    k = CODEC_SIZE.get(job.codec, 1.0)
    by_source = rate * dur * px * CRF_FACTOR.get(job.crf, 1.0) * k
    audio = job.quality_audio_kbps * 1000 / 8 * dur * len(audio_outputs(job))
    if dims and job.fps:
        fps = out_fps(job)
        by_source *= fps / job.fps
        by_pixels = dims[0] * dims[1] * fps * CRF_BPP.get(job.crf, 0.1) * k / 8 * dur + audio
        return int(min(by_source, by_pixels)), False
    return int(by_source), False


def estimate_seconds(job: Job) -> float:
    """Грубая оценка времени сохранения, секунд."""
    dur = output_duration(job)
    if dur <= 0:
        return 0.0
    if job.fmt == "mp3":
        return dur / 60
    w, h = base_dims(job)
    src_mpx = w * h * (job.fps or 30) * dur / 1e6
    dims = output_dims(job) or (w, h)
    if job.fmt == "gif":
        return src_mpx / 400 + dims[0] * dims[1] * job.gif_fps * dur / 1e6 / 20
    fps = out_fps(job)
    mpx = dims[0] * dims[1] * fps * dur / 1e6
    enc = job.encoder or ENCODERS[job.codec][0]
    speed = job.fit_speed if job.target_mb else _PRESET_SPEED.get(job.preset, "fast")
    t = mpx / _ENC_MPXS.get(enc, _ENC_MPXS["libx264"]).get(speed, 60)
    if job.ten_bit and job.codec in ("hevc", "av1"):
        t *= 1.15
    if job.target_mb and not job.single_pass_for_limit:
        t *= 1.5           # первый проход быстрее второго
    t += src_mpx / 500     # чтение исходника
    if job.denoise == "strong":
        t += mpx / 12
    elif job.denoise == "light":
        t += mpx / 400
    if job.stabilize:
        t += src_mpx / 60  # отдельный проход анализа + выравнивание
    return t
