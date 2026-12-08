"""Построение графов фильтров и команд ffmpeg для экспорта (без Qt)."""
from __future__ import annotations

import functools
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .model import (
    DENOISE,
    ENCODERS,
    H264_HARDWARE,
    HARDWARE_ENCODERS,
    LOUDNORM,
    PASS_SYNC,
    RAMP_AUDIO_STEPS,
    SHARPEN,
    STAB_LOG,
    VOICE_CLEAN,
    Job,
    Piece,
    _PRESET_SPEED,
    _SPEED,
    _volumes,
    audio_outputs,
    base_dims,
    codec_crf,
    even,
    needs_reencode,
    source_budget_rates,
    out_fps,
    out_height,
    output_dims,  # noqa: F401 — re-exported via silven.export
    target_plan,
    timeline,
)

log = logging.getLogger("silven.export")


@functools.lru_cache(maxsize=8)
def available_filters(ffmpeg: str) -> frozenset[str]:
    """Какие фильтры есть в этом ffmpeg (vidstab — не во всех сборках)."""
    flags = 0x08000000 if sys.platform == "win32" else 0
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True,
                             text=True, timeout=20, creationflags=flags).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    return frozenset(parts[1] for line in out.splitlines()
                     if len(parts := line.split()) > 2 and "->" in parts[2])


_ENCODERS_CACHE: dict[str, frozenset[str]] = {}


def cached_available_encoders(ffmpeg: str) -> frozenset[str] | None:
    """Мгновенно вернуть уже опрошенные кодировщики без запуска ffmpeg."""
    if not hasattr(available_encoders, "cache_info") or available_encoders.cache_info().currsize == 0:
        return None
    return _ENCODERS_CACHE.get(ffmpeg)


@functools.lru_cache(maxsize=8)
def available_encoders(ffmpeg: str) -> frozenset[str]:
    """Какие кодировщики есть в этом ffmpeg (спрашиваем один раз)."""
    flags = 0x08000000 if sys.platform == "win32" else 0
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True,
                             text=True, encoding="utf-8", errors="replace",
                             timeout=20, creationflags=flags).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    result = frozenset(parts[1] for line in out.splitlines()
                       if len(parts := line.split()) > 1 and parts[0].startswith("V"))
    _ENCODERS_CACHE[ffmpeg] = result
    return result


def pick_encoder(codec: str, available) -> str | None:
    """Кодировщик для кодека из имеющихся; None — такого кодека в ffmpeg нет."""
    return next((e for e in ENCODERS.get(codec, ()) if e in available), None)


def _time_expr(pieces: list[Piece]) -> str:
    """Кусочная функция «время исходника → время результата» (T — время кадра, сек)."""
    kept = [p for p in pieces if p.keep]
    parts, offset = [], 0.0
    for p in kept:
        d = p.b - p.a
        tau = f"(T-{p.a:.6f})"
        if abs(p.s1 - p.s0) < 1e-9:
            ex = f"{offset:.6f}+{tau}/{p.s0:.6f}"
        else:
            k = (p.s1 - p.s0) / d
            ex = f"{offset:.6f}+log(({p.s0:.6f}+{k:.6f}*{tau})/{p.s0:.6f})/{k:.6f}"
        parts.append((p.b, ex))
        offset += p.out
    def _build_tree(items: list[tuple[float, str]]) -> str:
        if len(items) == 1:
            return items[0][1]
        mid = len(items) // 2
        split_b = items[mid - 1][0]
        return f"if(lt(T,{split_b:.6f}),{_build_tree(items[:mid])},{_build_tree(items[mid:])})"

    return _build_tree(parts)


def video_chain(job: Job, pieces: list[Piece], scale_h: int | None = None,
                fps: float | None = None, stab_detect: bool = False,
                normalize_fps: bool = True) -> str:
    """Цепочка видеофильтров. stab_detect — для прохода стабилизации: только анализ тряски
    (на тех же кадрах, что пойдут в клип), без масштаба и улучшений."""
    chain = ["setpts=PTS-STARTPTS"]
    drops = [p for p in pieces if not p.keep]
    if drops:
        cond = "+".join(f"gte(t,{p.a:.6f})*lt(t,{p.b:.6f})" for p in drops)
        chain.append(f"select='not({cond})'")
    chain.append(f"setpts='({_time_expr(pieces)})/TB'")
    if job.crop:
        x, y, w, h = job.crop
        chain.append(f"crop={w}:{h}:{x}:{y}")
    if job.rotate == 90:
        chain.append("transpose=1")
    elif job.rotate == 270:
        chain.append("transpose=2")
    elif job.rotate == 180:
        chain += ["hflip", "vflip"]
    if job.hflip:
        chain.append("hflip")
    if stab_detect:
        chain.append(f"vidstabdetect=shakiness=5:accuracy=15:result={STAB_LOG}")
        return ",".join(chain)
    if job.stabilize:  # края кадра чуть обрезаются (optzoom), чтобы не было чёрных углов
        chain.append(f"vidstabtransform=input={STAB_LOG}:smoothing=20:optzoom=1:interpol=bicubic")
    if scale_h:
        chain.append(f"scale=-2:{scale_h}:flags=lanczos")
    # шумодав после уменьшения кадра: на меньшей картинке он в разы быстрее,
    # а резкость — в самом конце, по итоговому кадру
    if job.denoise in DENOISE:
        chain.append(DENOISE[job.denoise])
    if job.sharpen:
        chain.append(SHARPEN)
    rate = (fps or job.fps) if normalize_fps else None
    if rate and rate > 0:
        chain.append(f"fps={rate:.6f}")
    # хвост клипа вырезан — fps тянул бы последний кадр до конца исходника
    chain.append(f"trim=end={sum(p.out for p in pieces):.6f}")
    return ",".join(chain)


AUDIO_SYNC = "aresample=async=1:first_pts=0"


def _audio_source(job: Job, track: int | None, inp: int = 0, tag: str = "") -> str:
    """Начало цепочки звука: дорожка track исходника или дорожки, сведённые в одну
    (каждая со своей громкостью из микшера; выключенные не участвуют). Дорожки
    с очисткой голоса сначала проходят через VOICE_CLEAN.

    Вместо asetpts=PTS-STARTPTS используем aresample=async=1:first_pts=0:
    положительный стартовый PTS звука (audio delay в MKV) заполняется тишиной
    от 0, а не сдвигается к началу видео."""
    def chain(i: int, vol: float = 1.0) -> list[str]:
        parts = [AUDIO_SYNC]
        if i < len(job.voice_clean) and job.voice_clean[i]:
            parts.append(VOICE_CLEAN)
        if abs(vol - 1.0) > 1e-9:
            parts.append(f"volume={vol:.3f}")
        return parts

    if track is None:
        used = [(i, v) for i, v in enumerate(_volumes(job)) if v > 0]
        if len(used) == 1:
            i, v = used[0]
            return f"[{inp}:a:{i}]" + ",".join(chain(i, v))
        pre, inputs = [], ""
        for i, v in used:
            c = chain(i, v)
            pre.append(f"[{inp}:a:{i}]{','.join(c)}[{tag}mx{i}]")
            inputs += f"[{tag}mx{i}]"
        mix = f"{inputs}amix=inputs={len(used)}:duration=longest:normalize=0"
        return ";".join(pre + [mix])
    return f"[{inp}:a:{track}]" + ",".join(chain(track))


def audio_graph(job: Job, pieces: list[Piece], track: int | None = -1,
                label: str = "a", tag: str = "", inp: int = 0) -> list[str]:
    """Части filter_complex для одной звуковой дорожки результата; итог — метка [label].
    track: номер дорожки исходника, None — сведённые дорожки (-1 — job.audio_index).
    tag — приставка к промежуточным меткам, чтобы у нескольких дорожек они не совпали."""
    src = _audio_source(job, job.audio_index if track == -1 else track, inp, tag)
    # ступеньки вместо плавного перехода: длительность каждой — как у видео
    steps: list[tuple[float, float, bool, float]] = []
    for p in pieces:
        if not p.keep or abs(p.s1 - p.s0) < 1e-9:
            steps.append((p.a, p.b, p.keep, p.s0))
            continue
        dur = p.b - p.a
        # Слишком короткий отрезок или выходная длительность ступеньки < 50 мс:
        # фильтр atempo даёт щелчки/пустой буфер — обрабатываем весь переход одной ступенькой со средней скоростью.
        if dur < 0.35 or (p.out / RAMP_AUDIO_STEPS) < 0.05:
            sp = dur / p.out if p.out > 1e-9 else p.s0
            steps.append((p.a, p.b, True, sp))
            continue
        d = dur / RAMP_AUDIO_STEPS
        for k in range(RAMP_AUDIO_STEPS):
            a, b = k * d, (k + 1) * d
            out = p.out_at(b) - p.out_at(a)
            steps.append((p.a + a, p.a + b, True, d / out))

    if len(steps) == 1 and steps[0][2] and steps[0][3] == 1.0:
        return [f"{src}[{label}]"]
    if len(steps) == 1 and steps[0][2]:
        # весь клип с одной скоростью: резать нечего (asegment с пустым списком точек
        # ffmpeg не принимает) — сразу цепочка темпа
        a, b, _, sp = steps[0]
        return [f"{src},{tempo_chain(job, a, b, sp)}[{label}]"]
    graph = []
    cuts = "|".join(f"{b:.6f}" for _, b, _, _ in steps[:-1])
    labels = "".join(f"[{tag}s{i}]" for i in range(len(steps)))
    graph.append(f"{src},asegment=timestamps='{cuts}'{labels}")
    kept = []
    for i, (a, b, keep, sp) in enumerate(steps):
        if not keep:
            graph.append(f"[{tag}s{i}]anullsink")
            continue
        graph.append(f"[{tag}s{i}]{tempo_chain(job, a, b, sp)}[{tag}a{i}]")
        kept.append(f"[{tag}a{i}]")
    graph.append(f"{''.join(kept)}concat=n={len(kept)}:v=0:a=1[{label}]")
    return graph


def tempo_chain(job: Job, a: float, b: float, sp: float) -> str:
    """Звук куска [a, b) исходника со скоростью sp."""
    chain = "asetpts=PTS-STARTPTS"
    if abs(sp - 1.0) > 1e-6:
        chain += "," + atempo_chain(sp)
        if job.slow_audio == "mute" and sp < 1.0:
            chain += ",volume=0"
        # atempo съедает хвост куска (десятки мс) — добиваем тишиной до точной
        # длины и обрезаем, чтобы звук не «уезжал» от видео на длинных клипах.
        exact = (b - a) / sp
        chain += f",apad=whole_dur={exact:.6f},atrim=end={exact:.6f}"
    return chain


def _audio_parts(job: Job, pieces: list[Piece]) -> tuple[list[str], list[str]]:
    """(части filter_complex, -map и подписи дорожек) для всех звуковых дорожек результата."""
    graph, maps = [], []
    outs = audio_outputs(job)
    for k, track in enumerate(outs):
        label = "a" if len(outs) == 1 else f"a{k}"
        tag = "" if len(outs) == 1 else f"t{k}"
        if job.loudnorm:  # громкость выравниваем уже у результата (после сведения)
            graph += audio_graph(job, pieces, track, label=f"{label}raw", tag=tag)
            graph.append(f"[{label}raw]{LOUDNORM}[{label}]")
        else:
            graph += audio_graph(job, pieces, track, label=label, tag=tag)
        maps += ["-map", f"[{label}]"] + _audio_meta(job, k, track)
    return graph, maps


def _audio_meta(job: Job, k: int, track: int | None) -> list[str]:
    """Язык и название дорожки — как в исходнике (у сведённой — «Mix»). Название пишем
    и в title, и в handler_name: в MP4 плееры показывают именно handler_name."""
    if track is None:
        return [f"-metadata:s:a:{k}", "title=Mix", f"-metadata:s:a:{k}", "handler_name=Mix"]
    if track >= len(job.audio_meta):
        return []
    lang, title = job.audio_meta[track]
    meta = []
    if lang:
        meta += [f"-metadata:s:a:{k}", f"language={lang}"]
    if title:
        meta += [f"-metadata:s:a:{k}", f"title={title}", f"-metadata:s:a:{k}", f"handler_name={title}"]
    return meta


def atempo_chain(speed: float) -> str:
    """atempo принимает 0.5…2, поэтому сильные изменения собираем цепочкой."""
    factors, x = [], speed
    while x < 0.5:
        factors.append(0.5)
        x /= 0.5
    while x > 2.0:
        factors.append(2.0)
        x /= 2.0
    factors.append(x)
    return ",".join(f"atempo={f:.6f}" for f in factors)


@dataclass
class Plan:
    commands: list[list[str]]
    duration: float
    ext: str


def output_ext(job: Job) -> str:
    if job.fmt == "gif":
        return ".gif"
    if job.fmt == "mp3":
        return ".mp3"
    if job.copy and not needs_reencode(job):
        return Path(job.src).suffix or ".mp4"
    return ".mp4"


def pix_fmt(job: Job) -> str:
    """10 бит — только для H.265 и AV1: 10-битный H.264 мало что проигрывает."""
    ten_bit = job.ten_bit and job.codec in ("hevc", "av1")
    if job.encoder in HARDWARE_ENCODERS:
        return "p010le" if ten_bit else "nv12"
    return "yuv420p10le" if ten_bit else "yuv420p"


def hardware_candidates(job: Job, software: Plan) -> tuple[str, ...]:
    """Аппаратный кодировщик нужен только для видео, которое предстоит перекодировать."""
    if job.fmt != "mp4" or job.h264_encoder == "cpu":
        return ()
    if not any(arg == "-c:v" and enc in ENCODERS[job.codec]
               for cmd in software.commands for arg, enc in zip(cmd, cmd[1:])):
        return ()
    if job.h264_encoder == "auto":
        preferences = ("h264_amf", "h264_nvenc", "h264_qsv") if job.size_limit_bytes else H264_HARDWARE
    elif job.h264_encoder in H264_HARDWARE:
        preferences = (job.h264_encoder,)
    else:
        return ()
    return tuple(f"{job.codec}_{encoder.split('_', 1)[1]}" for encoder in preferences)


@functools.lru_cache(maxsize=32)
def probe_hardware_encoder(ffmpeg: str, encoder: str, crf: int, preset: str,
                           fit_speed: str | None = None, ten_bit: bool = False) -> bool:
    """Проверить реальное кодирование. Наличие имени в -encoders не проверяет драйвер."""
    if encoder not in HARDWARE_ENCODERS or encoder not in available_encoders(ffmpeg):
        return False
    codec = encoder.split("_", 1)[0]
    job = Job(src="", dst="", start=0, end=1, codec=codec, encoder=encoder,
              crf=crf, preset=preset, ten_bit=ten_bit)
    bitrate = None
    if fit_speed is not None:
        job.target_mb = 1
        job.fit_speed = fit_speed
        bitrate = 1_000_000
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-xerror",
           "-abort_on", "empty_output", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
           "-frames:v", "8", "-vf", f"format={pix_fmt(job)}", "-an",
           *video_codec(job, bitrate), "-f", "null", "-"]
    flags = 0x08000000 if sys.platform == "win32" else 0
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=5, creationflags=flags,
                                text=True, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as exc:
        log.info("Video encoder probe for %s failed: %s", encoder, exc)
        return False
    if result.returncode:
        log.info("Video encoder probe for %s exited with %s: %s", encoder, result.returncode, result.stderr.strip())
    return result.returncode == 0


HW_BITRATE_SCALE = 0.92  # стартовый запас (−8%) для однопроходных GPU-кодеков


def video_codec(job: Job, bitrate: int | None = None, pass_no: int = 0,
                tmpdir: str | None = None) -> list[str]:
    """Аргументы кодировщика: качество (CRF) или битрейт для прохода pass_no."""
    enc = job.encoder or ENCODERS[job.codec][0]
    speed = job.fit_speed if bitrate and not job.source_limit_bytes else _PRESET_SPEED.get(job.preset, "fast")
    if enc in HARDWARE_ENCODERS:
        qp = str(min(51, max(1, codec_crf(job.codec, job.crf))))
        # У QSV VBR включается при maxrate > b:v; global_quality переключил бы его в ICQ.
        if enc.endswith("_qsv"):
            preset = _SPEED["libx264"].get(speed, "slow")
            args = ["-preset", preset] + ([] if bitrate else ["-global_quality", qp])
        elif enc.endswith("_nvenc"):
            preset = {"fast": "p3", "balanced": "p4", "quality": "p5", "best": "p6"}.get(speed, "p5")
            args = ["-preset", preset] + (["-rc", "vbr"] if bitrate else ["-rc", "constqp", "-qp", qp])
        else:
            preset = {"fast": "speed", "balanced": "balanced"}.get(speed, "quality")
            args = ["-quality", preset]
            if bitrate:
                args += ["-rc", "vbr_peak"]
                if enc == "h264_amf":
                    args += ["-frame_skipping", "0"]
            else:
                if job.codec == "av1":
                    qp = str(int(qp) * 4)
                args += ["-rc", "cqp", "-qp_i", qp, "-qp_p", qp]
                if job.codec == "h264":
                    args += ["-qp_b", qp]
        if bitrate:
            # Аппаратные однопроходные кодеки часто перелетают битрейт на динамичных сценах;
            # берём стартовый запас (−8%), а для AMF прижимаем maxrate до 1.25×, чтобы
            # укладываться в лимит размера с первого прохода (не трогая двухпроходный CPU).
            hw_bitrate = max(int(bitrate * HW_BITRATE_SCALE), 1)
            maxrate = (hw_bitrate * 5 // 4) if enc.endswith("_amf") else (hw_bitrate * 3 // 2)
            args += ["-b:v", str(hw_bitrate), "-maxrate", str(max(maxrate, hw_bitrate + 1)), "-bufsize", str(hw_bitrate * 2)]
        if job.codec == "hevc":
            args += ["-tag:v", "hvc1"]
        return ["-c:v", enc, *args]
    level = _SPEED[enc].get(speed, _SPEED[enc]["quality"])
    crf = str(codec_crf(job.codec, job.crf))
    # журнал проходов — во временной папке (ffmpeg запускается из неё, см. Exporter)
    log = os.path.join(tmpdir, "silven-2pass") if tmpdir else "silven-2pass"
    rate = ["-b:v", str(bitrate)] if bitrate else []
    if bitrate and pass_no:
        rate += ["-pass", str(pass_no), "-passlogfile", log]
    if enc == "libx264":
        vbv = ["-maxrate", str(int(bitrate * 1.5)), "-bufsize", str(int(bitrate * 2.0))] if bitrate else []
        return ["-c:v", enc, "-preset", level] + (rate + vbv if bitrate else ["-crf", crf])
    if enc == "libx265":
        # x265 проходы задаются своими параметрами; в них «:» — разделитель, поэтому
        # путь к журналу только относительный (без «C:»)
        x = ["log-level=error"]
        if bitrate and pass_no:
            x += [f"pass={pass_no}", "stats=silven-x265.log"]
        rate = ["-b:v", str(bitrate)] if bitrate else ["-crf", crf]
        return ["-c:v", enc, "-preset", level, "-tag:v", "hvc1"] + rate + ["-x265-params", ":".join(x)]
    if enc == "libsvtav1":
        return ["-c:v", enc, "-preset", level] + (rate or ["-crf", crf])
    # libaom-av1
    return (["-c:v", enc, "-cpu-used", level, "-row-mt", "1"]
            + (rate or ["-crf", crf, "-b:v", "0"]))


def plan(ffmpeg: str, job: Job, tmpdir: str | None = None) -> Plan:
    """Готовые команды ffmpeg. ValueError — если задачу не выполнить (понятный текст)."""
    # ffmpeg запускается из временной папки (там журналы двух проходов) — пути только полные
    job.src, job.dst = os.path.abspath(job.src), os.path.abspath(job.dst)
    pieces = timeline(job)
    if not any(p.keep for p in pieces):
        raise ValueError("Nothing is left after the cuts.")
    dur_in = job.end - job.start
    total = sum(p.out for p in pieces)
    has_audio = bool(audio_outputs(job))
    head = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-progress", "pipe:1", "-nostats",
            "-ss", f"{job.start:.3f}", "-t", f"{dur_in:.3f}", "-i", job.src]

    if job.fmt == "mp3":
        if job.audio_index is None:
            raise ValueError("This video has no audio.")
        if not has_audio:
            raise ValueError("All audio tracks in the mix are muted.")
        graph, amaps = _audio_parts(job, pieces)
        return Plan([head + ["-filter_complex", ";".join(graph)] + amaps
                     + ["-c:a", "libmp3lame"]
                     + (["-b:a", f"{job.mp3_kbps}k"] if job.mp3_kbps else ["-q:a", "2"])
                     + [job.dst]], total, ".mp3")

    # стабилизация: сначала отдельный проход — узнать, как трясёт (и для GIF, и для MP4)
    stab = ([head + ["-filter_complex", f"[0:v:0]{video_chain(job, pieces, stab_detect=True)}[v]",
                     "-map", "[v]", "-an", "-f", "null", os.devnull]]
            if job.stabilize and job.fmt != "mp3" else [])

    if job.fmt == "gif":
        w = min(job.gif_width, base_dims(job)[0] or job.gif_width)
        vf = video_chain(job, pieces, fps=job.gif_fps)
        graph = (f"[0:v:0]{vf},scale={even(w)}:-2:flags=lanczos,split[g0][g1];"
                 f"[g0]palettegen=stats_mode=diff[p];[g1][p]paletteuse=dither=bayer:bayer_scale=4[v]")
        return Plan(stab + [head + ["-filter_complex", graph, "-map", "[v]", job.dst]], total, ".gif")

    if job.copy and not needs_reencode(job):
        maps = ["-map", "0:v?", "-map", "0:s?", "-dn"]
        outs = audio_outputs(job)
        if len(outs) > 1:
            maps += ["-map", "0:a?"]  # все дорожки как есть
        elif outs:
            maps += ["-map", f"0:a:{outs[0]}"]
        return Plan([head + maps + ["-c", "copy", "-avoid_negative_ts", "make_zero", job.dst]],
                    total, Path(job.src).suffix or ".mp4")

    vbit = 0
    abps = job.audio_kbps * 1000
    if job.target_mb:
        _, _, vbit, abps = target_plan(job)  # abps — уже подогнанный на дорожку
    elif job.source_limit_bytes:
        vbit, abps = source_budget_rates(job, total)
    th, fps = out_height(job), out_fps(job)
    scale_h = th if th < base_dims(job)[1] else None
    vf = video_chain(job, pieces, scale_h=scale_h, fps=fps)
    graph = [f"[0:v:0]{vf},format={pix_fmt(job)}[v]"]
    maps = ["-map", "[v]"]
    if has_audio:
        agraph, amaps = _audio_parts(job, pieces)
        graph += agraph
        maps += amaps
    fc = ["-filter_complex", ";".join(graph)]
    tail = ["-movflags", "+faststart", "-sn", "-dn"]

    if not job.size_limit_bytes:
        audio = ["-c:a", "aac", "-b:a", f"{job.quality_audio_kbps}k"] if has_audio else []
        return Plan(stab + [head + fc + maps + audio + video_codec(job) + tail + [job.dst]],
                    total, ".mp4")

    # -b:a выдаётся один раз, но ffmpeg применяет его к каждой выходной дорожке —
    # поэтому битрейт берём из target_plan: там он уже рассчитан на дорожку и вместе
    # с видео укладывается в лимит (раньше при «все дорожки» звук съедал весь запас).
    audio = ["-c:a", "aac", "-b:a", f"{int(abps / 1000)}k"] if has_audio else []
    pass_no = 2 if job.target_mb and not job.single_pass_for_limit else 0
    encode = (head + fc + maps + video_codec(job, int(vbit), pass_no, tmpdir) + PASS_SYNC
              + audio + tail + ["-f", "mp4", job.dst])
    if not pass_no:
        return Plan(stab + [encode], total, ".mp4")
    fc_video = ["-filter_complex", graph[0]]  # проход анализа без звука
    analyse = (head + fc_video + ["-map", "[v]"] + video_codec(job, int(vbit), 1, tmpdir)
               + PASS_SYNC + ["-an", "-f", "null", os.devnull])
    return Plan(stab + [analyse, encode], total, ".mp4")
