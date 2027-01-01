import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from silven import join
from silven.export import Job, plan
from silven.export import ffmpeg_graph as graph

pytestmark = pytest.mark.no_qt


@pytest.mark.parametrize("encoder,quality", [
    ("h264_nvenc", "-qp"), ("h264_amf", "-qp_i"), ("h264_qsv", "-global_quality"),
])
def test_hardware_h264_commands_and_size_limit(encoder, quality):
    job = Job("source.mp4", "out.mp4", 0, 5, h264_encoder=encoder, src_size=(640, 360))
    software = plan("ffmpeg", job)
    assert graph.hardware_candidates(job, software) == (encoder,)

    hardware = replace(job, encoder=encoder)
    (cmd,) = plan("ffmpeg", hardware).commands
    assert cmd[cmd.index("-c:v") + 1] == encoder
    assert cmd[cmd.index(quality) + 1] == str(job.crf)
    assert "format=nv12" in cmd[cmd.index("-filter_complex") + 1]
    assert "-pass" not in cmd and "-crf" not in cmd

    job.target_mb = hardware.target_mb = 1
    candidates = graph.hardware_candidates(job, plan("ffmpeg", job))
    (cmd,) = plan("ffmpeg", hardware).commands
    bitrate = int(graph.target_plan(hardware)[2])
    expected_hw = int(bitrate * graph.HW_BITRATE_SCALE)
    assert candidates == (encoder,)
    assert cmd[cmd.index("-c:v") + 1] == encoder
    assert cmd[cmd.index("-b:v") + 1] == str(expected_hw)
    assert int(cmd[cmd.index("-maxrate") + 1]) > expected_hw
    assert int(cmd[cmd.index("-bufsize") + 1]) > bitrate
    assert "format=nv12" in cmd[cmd.index("-filter_complex") + 1]
    assert "-pass" not in cmd and quality not in cmd
    if encoder == "h264_amf":
        assert cmd[cmd.index("-rc") + 1] == "vbr_peak"
        assert cmd[cmd.index("-frame_skipping") + 1] == "0"
    elif encoder == "h264_nvenc":
        assert cmd[cmd.index("-rc") + 1] == "vbr"
    else:
        assert "-rc" not in cmd


@pytest.mark.parametrize("encoder", graph.H264_HARDWARE)
def test_hardware_limited_join_uses_budget_for_all_output_tracks(tmp_path, encoder):
    src = tmp_path / "in.mp4"
    src.touch()
    pieces = [join.JoinPiece("video", str(src), end=5, duration=5, size=[640, 360],
                             audio_count=3, audio_mode="all")]
    job = Job("", str(tmp_path / "out.mp4"), 0, 0, target_mb=1, h264_encoder="auto")
    opts = join.JoinOptions(audio="separate")
    software = join.plan("ffmpeg", pieces, opts, job, str(tmp_path))
    assert graph.hardware_candidates(job, software) == tuple(graph.H264_HARDWARE)
    selected = replace(job, encoder=encoder)
    (cmd,) = join.plan("ffmpeg", pieces, opts, selected, str(tmp_path)).commands
    output_job, tracks = join.output_job(pieces, opts, selected)
    _, _, video, audio = graph.target_plan(output_job)
    assert tracks == 3 and sum(arg.startswith("[ao") for arg in cmd) == 3
    assert cmd[cmd.index("-c:v") + 1] == encoder
    assert cmd[cmd.index("-b:v") + 1] == str(int(int(video) * graph.HW_BITRATE_SCALE))
    assert cmd[cmd.index("-b:a") + 1] == f"{int(audio / 1000)}k"
    assert "-pass" not in cmd


def test_h264_hardware_does_not_probe_stream_copy_or_cpu():
    job = Job("source.mp4", "out.mp4", 0, 5, h264_encoder="auto", copy=True)
    assert not graph.hardware_candidates(job, plan("ffmpeg", job))
    job.copy = False
    software = plan("ffmpeg", job)
    assert graph.hardware_candidates(job, software) == tuple(graph.H264_HARDWARE)
    job.h264_encoder = "cpu"
    assert not graph.hardware_candidates(job, software)


@pytest.mark.parametrize("result", [0, 1, None])
@pytest.mark.parametrize("fit_speed", [None, "quality"])
@pytest.mark.parametrize("encoder", ["h264_nvenc", "h264_qsv", "av1_amf"])
def test_hardware_probe_requires_a_successful_encode(monkeypatch, result, fit_speed, encoder):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs["timeout"] == 5
        if result is None:
            raise graph.subprocess.TimeoutExpired(cmd, 5)
        return SimpleNamespace(returncode=result, stderr="Cannot initialize device" if result else "")

    monkeypatch.setattr(graph, "available_encoders", lambda _: {encoder})
    monkeypatch.setattr(graph.subprocess, "run", run)
    graph.probe_hardware_encoder.cache_clear()
    try:
        for _ in range(2):
            assert graph.probe_hardware_encoder("ffmpeg", encoder, 18, "veryfast",
                                                fit_speed, True) == (result == 0)
    finally:
        graph.probe_hardware_encoder.cache_clear()
    (cmd,) = calls
    assert cmd[cmd.index("-c:v") + 1] == encoder
    assert ("-b:v" in cmd) == (fit_speed is not None)
    assert cmd[cmd.index("-frames:v") + 1] == "8"
    assert cmd[cmd.index("-abort_on") + 1] == "empty_output"
    assert cmd[cmd.index("-vf") + 1] == ("format=p010le" if encoder == "av1_amf" else "format=nv12")


@pytest.mark.parametrize("codec", ["h264", "hevc", "av1"])
@pytest.mark.parametrize("backend", ["cpu", *graph.H264_HARDWARE])
def test_trim_budget_preserves_dimensions_and_fps(codec, backend):
    from silven.export.model import limit_trim_to_source

    job = Job("source.mp4", "out.part", 0, 204.283, src_size=(1920, 1080), fps=60,
              codec=codec, h264_encoder=backend, ten_bit=True)
    limit_trim_to_source(job, 420_121_906, 240.016)
    assert job.size_limit_bytes == 357_575_175
    software = plan("ffmpeg", job)
    candidates = graph.hardware_candidates(job, software)
    if backend != "cpu":
        assert candidates == (f"{codec}_{backend.split('_', 1)[1]}",)
        job = replace(job, encoder=candidates[0])
    (cmd,) = plan("ffmpeg", job).commands
    video = int(cmd[cmd.index("-b:v") + 1])
    assert (video + 192_000) * 204.283 / 8 < job.size_limit_bytes
    assert (graph.out_height(job), graph.out_fps(job)) == (1080, 60)
    assert "-crf" not in cmd and "-pass" not in cmd
    assert cmd[-3:-1] == ["-f", "mp4"]


def test_limit_trim_to_source_skips_ultra_short_or_tiny_budget():
    from silven.export.model import limit_trim_to_source

    # Клип 0.116 с из 3-минутного видео (пропорциональный бюджет ~66 КБ) не должен получать жёсткий авто-лимит.
    short_job = Job("source.mp4", "out.mp4", 179.033, 179.149, src_size=(388, 140), fps=60)
    limit_trim_to_source(short_job, 104_000_000, 180.0)
    assert short_job.source_limit_bytes == 0

    # Клип длиннее 1 с, но с долей меньше 256 КБ — тоже без жёсткого авто-лимита.
    tiny_job = Job("source.mp4", "out.mp4", 0.0, 2.0, src_size=(640, 360), fps=30)
    limit_trim_to_source(tiny_job, 10_000_000, 200.0)
    assert tiny_job.source_limit_bytes == 0


@pytest.mark.parametrize(
    "mode,audio_indices,copy,source_audio",
    [
        ("mix", [0, 0], False, False),
        ("separate", [0, 0], True, True),
        ("mix", [None, None], True, False),
        ("separate", [None, 0], False, False),
    ],
)
def test_join_copy_respects_audio(mode, audio_indices, copy, source_audio, tmp_path):
    pieces = []
    for i, index in enumerate(audio_indices):
        path = tmp_path / f"{i}.mp4"
        path.touch()
        pieces.append(join.JoinPiece("video", str(path), end=5, duration=5, size=[640, 360],
                                     audio_count=2, audio_index=index, audio_mode="all"))
    out = Job(src="", dst=str(tmp_path / "joined.mp4"), start=0, end=0)

    cmd = join.plan("ffmpeg", pieces, join.JoinOptions(audio=mode), out,
                    str(tmp_path), signatures=["same", "same"]).commands[-1]

    assert ("copy" in cmd) == copy
    assert ("0:a?" in cmd) == source_audio


@pytest.mark.parametrize("mode", ["mix", "all"])
def test_mp3_rejects_all_muted_tracks(mode, tmp_path):
    job = Job(src=str(tmp_path / "in.mp4"), dst=str(tmp_path / "out.mp3"), start=0, end=5,
              fmt="mp3", audio_count=2, audio_mode=mode, audio_volumes=[0, 0])
    with pytest.raises(ValueError, match="All audio tracks in the mix are muted"):
        plan("ffmpeg", job)


@pytest.mark.parametrize("join_export", [False, True])
def test_single_pass_h264_with_size_limit(join_export, tmp_path):
    src = tmp_path / "in.mp4"
    src.touch()
    job = Job(src=str(src), dst=str(tmp_path / "out.mp4"), start=0, end=5,
              target_mb=1, src_size=(640, 360), fps=30)
    if join_export:
        pieces = [join.JoinPiece("video", str(src), end=5, duration=5, size=[640, 360])]

        def commands():
            return join.plan("ffmpeg", pieces, join.JoinOptions(), job, str(tmp_path)).commands
    else:
        def commands():
            return plan("ffmpeg", job, str(tmp_path)).commands

    analyse, encode = commands()
    assert analyse[analyse.index("-pass") + 1] == "1"
    assert encode[encode.index("-pass") + 1] == "2"

    job.fit_single_pass = True
    (single_pass,) = commands()
    assert "-pass" not in single_pass and "-passlogfile" not in single_pass
    for arg in ("-c:v", "-b:v", "-b:a", "-filter_complex"):
        assert single_pass[single_pass.index(arg) + 1] == encode[encode.index(arg) + 1]

    job.codec = "av1"
    assert len(commands()) == 2
    job.target_mb = None
    (quality_export,) = commands()
    assert "-crf" in quality_export


def test_join_load_skips_broken_rows_and_keeps_old_entries(tmp_path):
    path = tmp_path / "join.json"
    path.write_text(json.dumps({
        "pieces": [
            {"kind": "video", "path": "bad-time.mp4", "start": "bad", "end": 5},
            {"kind": "video", "path": "bad-cut.mp4", "cuts": [[1]], "end": 5},
            {"kind": "video", "path": "bad-speed.mp4", "slows": [[0, 5, 0]], "end": 5},
            {"kind": "video", "path": "good.mp4", "end": 5},
        ],
        "options": {"trans_dur": None, "fill": "black"},
    }), encoding="utf-8")

    pieces, options = join.load(path)

    assert [piece.path for piece in pieces] == ["good.mp4"]
    assert pieces[0].out_duration() == 5
    assert options.trans_dur == join.JoinOptions().trans_dur
    assert options.fill == "black"


def test_time_expr_uses_balanced_tree_depth():
    """120 вырезок дают логарифмическую глубину if(), а не 120 уровней вложенности."""
    cuts = [(i + 0.2, i + 0.4) for i in range(120)]
    job = Job(src="in.mp4", dst="out.mp4", start=0.0, end=125.0, cuts=cuts)
    expr = graph._time_expr(graph.timeline(job))
    depth = max_depth = 0
    for ch in expr:
        if ch == "(":
            depth += 1
            if depth > max_depth:
                max_depth = depth
        elif ch == ")":
            depth -= 1
    assert max_depth <= 12


def test_join_probe_signature_includes_extra_streams(monkeypatch):
    """Второй видеопоток меняет подпись probe(), чтобы concat copy не сломал порядок дорожек."""
    from types import SimpleNamespace

    err_normal = (
        "Duration: 00:00:10.00, start: 0.000000\n"
        "  Stream #0:0: Video: h264, yuv420p, 1920x1080, 30 fps\n"
        "  Stream #0:1: Audio: aac, 48000 Hz, stereo\n"
    )
    err_extra_video = (
        "Duration: 00:00:10.00, start: 0.000000\n"
        "  Stream #0:0: Video: h264, yuv420p, 1920x1080, 30 fps\n"
        "  Stream #0:1: Video: h264, yuv420p, 640x360, 30 fps\n"
        "  Stream #0:2: Audio: aac, 48000 Hz, stereo\n"
    )
    monkeypatch.setattr(join.subprocess, "run", lambda *a, **kw: SimpleNamespace(stderr=err_normal))
    sig1 = join.probe("ffmpeg", "a.mkv")["signature"]
    monkeypatch.setattr(join.subprocess, "run", lambda *a, **kw: SimpleNamespace(stderr=err_extra_video))
    sig2 = join.probe("ffmpeg", "b.mkv")["signature"]
    assert sig1 != sig2


def test_join_single_fps_and_ten_bit_pipeline(tmp_path):
    """Join применяет fps= один раз на кусок и сохраняет 10-bit (yuv420p10le) до конца графа."""
    p1 = tmp_path / "a.mp4"
    p2 = tmp_path / "b.mp4"
    p1.write_bytes(b"a")
    p2.write_bytes(b"b")
    pieces = [
        join.JoinPiece(kind="video", path=str(p1), start=0, end=4, duration=4, fps=60.0, size=[1920, 1080]),
        join.JoinPiece(kind="video", path=str(p2), start=0, end=4, duration=4, fps=30.0, size=[1920, 1080],
                       slows=[[0.0, 4.0, 2.0]]),
    ]
    opts = join.JoinOptions(transition="fade", trans_dur=0.5)
    out = Job(src="", dst=str(tmp_path / "out.mp4"), start=0, end=6, codec="hevc", ten_bit=True)
    pl = join.plan("ffmpeg", pieces, opts, out, str(tmp_path))
    cmd = pl.commands[-1]
    fc = cmd[cmd.index("-filter_complex") + 1]
    # У второго куска (30 fps ускоренного 2x) нет лишнего fps=30.000000 перед fps=60.000000
    assert "fps=30.000000" not in fc
    assert "fps=60.000000" in fc
    # В 10-битном HEVC граф не даунгрейдится в 8-битный yuv420p
    assert "format=yuv420p," not in fc
    assert "format=yuv420p10le" in fc
