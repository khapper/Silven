"""Сохранение клипов через ffmpeg.

Таймлайн клипа — это отрезок [начало, конец] исходника, разбитый на куски:
  * keep — остаётся; у куска есть скорость (s0 → s1: если они разные, это плавный
    переход скорости, «разгон»/«торможение»);
  * drop — вырезан.

Видео: setpts=PTS-STARTPTS → select (выкидывает вырезанное) → setpts с кусочной
функцией времени (каждый кусок растягивается/сжимается по своей скорости) →
кадр/поворот/масштаб → fps (постоянная частота кадров).
Звук: asegment режет дорожку по границам кусков, каждый оставленный кусок
меняет темп через atempo (высота голоса сохраняется), вырезанные уходят в
anullsink, всё склеивается concat. Плавный переход для звука делится на
несколько ступенек с точно такой же суммарной длительностью, как у видео.

Несколько звуковых дорожек (например, запись OBS: игра + микрофон): сохранить
только ту, что слушаете (one), все по отдельности (all) или свести в одну (mix).
"""
from __future__ import annotations

import logging

from .ffmpeg_graph import (  # noqa: F401
    Plan,
    _audio_meta,
    _audio_parts,
    _audio_source,
    _time_expr,
    _volumes,
    atempo_chain,
    audio_graph,
    available_encoders,
    available_filters,
    even,
    out_fps,
    out_height,
    output_dims,
    output_ext,
    pick_encoder,
    pix_fmt,
    plan,
    tempo_chain,
    video_chain,
    video_codec,
)
from .model import (  # noqa: F401
    CODEC_NAMES,
    CODEC_SIZE,
    CODECS,
    CRF_BPP,
    CRF_FACTOR,
    DENOISE,
    ENCODERS,
    FIT_BPP,
    FIT_SPEEDS,
    LOUDNORM,
    MIN_AUDIO_BPS,
    MIN_SPEED_PIECE,
    MIN_VIDEO_BPS,
    PASS_SYNC,
    RAMP,
    RAMP_AUDIO_STEPS,
    SHARPEN,
    SPEED_PRESET,
    STAB_LOG,
    VOICE_CLEAN,
    Job,
    Piece,
    Segment,
    _ENC_MPXS,
    _PRESET_SPEED,
    _SPEED,
    _add_ramps,
    audio_kbps_for_retry,
    audio_outputs,
    base_dims,
    bits_per_pixel,
    codec_crf,
    copy_blocker,
    estimate_bytes,
    estimate_seconds,
    has_enhancements,
    needs_reencode,
    output_duration,
    retry_scale,
    target_plan,
    timeline,
)
from .naming import (  # noqa: F401
    fmt_bytes,
    fmt_duration,
    fmt_mb,
    next_numbered_name,
    next_suffixed_name,
)

log = logging.getLogger("silven.export")


def __getattr__(name: str):
    """Ленивый импорт Exporter без загрузки PySide6."""
    if name == "Exporter":
        from .runner import Exporter

        globals()["Exporter"] = Exporter
        return Exporter
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
