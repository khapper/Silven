"""Property-based фаззинг (Hypothesis) для математики экспорта, бинарных парсеров тегов,
версий и загрузки кусков склейки.

Установка: .venv\\Scripts\\python.exe -m pip install hypothesis
Запуск отдельно: .venv\\Scripts\\python.exe -m pytest tests/test_fuzz_hypothesis.py -v
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest

hypothesis = pytest.importorskip("hypothesis", reason="Install hypothesis to run fuzz tests")
from hypothesis import given, settings as h_settings, strategies as st  # noqa: E402

from silven import audiotags, join, updater  # noqa: E402
from silven.export.model import (  # noqa: E402
    Job,
    Segment,
    output_duration,
    retry_scale,
    target_plan,
    timeline,
)

FUZZ_SETTINGS = h_settings(max_examples=80, deadline=None)


# ---------------------------------------------------------------------------
# 1. Экспорт: timeline(), output_duration(), target_plan(), retry_scale()
# ---------------------------------------------------------------------------
@FUZZ_SETTINGS
@given(
    start=st.floats(min_value=0.0, max_value=120.0, allow_nan=False, allow_infinity=False),
    length=st.floats(min_value=0.3, max_value=600.0, allow_nan=False, allow_infinity=False),
    cuts=st.lists(
        st.tuples(
            st.floats(min_value=0.0, max_value=720.0, allow_nan=False, allow_infinity=False),
            st.floats(min_value=0.0, max_value=720.0, allow_nan=False, allow_infinity=False),
        ),
        max_size=6,
    ),
    slows=st.lists(
        st.tuples(
            st.floats(min_value=0.0, max_value=720.0, allow_nan=False, allow_infinity=False),
            st.floats(min_value=0.0, max_value=720.0, allow_nan=False, allow_infinity=False),
            st.floats(min_value=0.1, max_value=4.0, allow_nan=False, allow_infinity=False),
        ),
        max_size=5,
    ),
    ramp=st.booleans(),
)
def test_fuzz_export_timeline_invariants(start, length, cuts, slows, ramp):
    """Любые комбинации вырезок, slow-сегментов и ramp не ломают timeline() и output_duration()."""
    end = start + length
    norm_cuts = [(min(a, b), max(a, b)) for a, b in cuts if abs(a - b) > 1e-4]
    norm_slows = [Segment(min(a, b), max(a, b), sp) for a, b, sp in slows if abs(a - b) > 1e-4]
    job = Job("in.mp4", "out.mp4", start, end, cuts=norm_cuts, slows=norm_slows, ramp=ramp)

    pieces = timeline(job)
    dur = output_duration(job)
    assert math.isfinite(dur) and dur >= 0.0
    for p in pieces:
        assert p.b > p.a
        assert p.a >= -1e-6 and p.b <= length + 1e-6
        assert p.s0 > 0.0 and p.s1 > 0.0 and math.isfinite(p.out) and p.out >= 0.0


@FUZZ_SETTINGS
@given(
    dur=st.floats(min_value=0.5, max_value=3600.0, allow_nan=False, allow_infinity=False),
    target_mb=st.floats(min_value=0.5, max_value=500.0, allow_nan=False, allow_infinity=False),
    actual_size=st.integers(min_value=1, max_value=800_000_000),
    codec=st.sampled_from(["h264", "hevc", "av1"]),
    priority=st.sampled_from(["motion", "detail"]),
)
def test_fuzz_target_plan_and_retry_scale(dur, target_mb, actual_size, codec, priority):
    """target_plan() либо возвращает валидный план, либо честный ValueError; retry_scale() всегда в (0, 1]."""
    job = Job(
        "in.mp4", "out.mp4", 0.0, dur,
        codec=codec, target_mb=target_mb, fit_priority=priority,
        fps=60.0, src_size=(1920, 1080),
    )
    try:
        h, fps, vbit, abps = target_plan(job)
    except ValueError:
        pass
    else:
        assert h > 0 and fps > 0 and vbit > 0 and abps >= 0
        assert all(math.isfinite(x) for x in (h, fps, vbit, abps))

    scale = retry_scale(job, actual_size)
    assert math.isfinite(scale) and 0.0 < scale <= 1.0


# ---------------------------------------------------------------------------
# 2. Бинарные парсеры тегов (MP3 / MP4 / FLAC / Ogg / Vorbis)
# ---------------------------------------------------------------------------
@FUZZ_SETTINGS
@given(
    encoding=st.integers(min_value=0, max_value=10),
    payload=st.binary(min_size=0, max_size=512),
)
def test_fuzz_id3_text_and_flac_picture(encoding, payload):
    """Случайные байты не роняют ID3-декодер, FLAC PICTURE и Vorbis-комментарии."""
    text = audiotags._decode_id3_text(encoding, payload)
    assert isinstance(text, str)

    head, tail = audiotags._split_id3_nul(encoding, payload)
    assert isinstance(head, bytes) and isinstance(tail, bytes)

    img, mime = audiotags._parse_flac_picture(payload)
    assert (img is None or isinstance(img, bytes)) and isinstance(mime, str)

    tags = audiotags.AudioTags()
    audiotags._read_vorbis_comments_block(tags, payload, include_cover=True)

    boxes = list(audiotags._iter_mp4_boxes(payload))
    assert isinstance(boxes, list)


@FUZZ_SETTINGS
@given(
    prefix=st.sampled_from([b"", b"ID3\x03\x00\x00", b"ID3\x04\x00\x00", b"fLaC", b"OggS", b"\x00\x00\x00\x18ftyp"]),
    body=st.binary(min_size=0, max_size=2048),
)
def test_fuzz_audio_container_readers(tmp_path_factory, prefix, body):
    """Чтение повреждённых/случайных MP3, MP4, FLAC, Ogg никогда не падает необработанным исключением."""
    tmp = tmp_path_factory.mktemp("fuzz_audio")
    data = prefix + body
    for ext, reader in (
        (".mp3", audiotags._read_mp3),
        (".m4a", audiotags._read_mp4),
        (".flac", audiotags._read_flac),
        (".ogg", audiotags._read_ogg),
    ):
        p = Path(tmp) / f"sample{ext}"
        p.write_bytes(data)
        res = reader(p, include_cover=True)
        assert isinstance(res, audiotags.AudioTags)


# ---------------------------------------------------------------------------
# 3. Парсинг версий апдейтера и защита JoinPiece.from_dict()
# ---------------------------------------------------------------------------
@FUZZ_SETTINGS
@given(a=st.text(max_size=60), b=st.text(max_size=60))
def test_fuzz_updater_version_comparison(a, b):
    """is_newer() антисимметрична и никогда не падает на произвольных строках."""
    assert not updater.is_newer(a, a)
    if updater.is_newer(a, b):
        assert not updater.is_newer(b, a)


@FUZZ_SETTINGS
@given(
    raw=st.dictionaries(
        keys=st.sampled_from([
            "kind", "path", "id", "start", "end", "duration", "cuts", "slows",
            "crop", "size", "audio_volumes", "voice_clean", "audio_meta", "extra_garbage",
        ]),
        values=st.one_of(
            st.none(),
            st.booleans(),
            st.integers(-10, 1000),
            st.floats(-10.0, 1000.0, allow_nan=False, allow_infinity=False),
            st.text(max_size=30),
            st.lists(st.integers(-5, 50), max_size=5),
        ),
        max_size=10,
    )
)
def test_fuzz_join_piece_from_dict_never_crashes(raw):
    """JoinPiece.from_dict() безопасно переваривает битые поля из JSON."""
    data = dict(raw)
    data.setdefault("kind", "video")
    data.setdefault("path", "clip.mp4")
    piece = join.JoinPiece.from_dict(data)
    assert isinstance(piece, join.JoinPiece)
