"""Подготовка задач и кусков склейки из текущего монтажа."""
from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

from .. import join
from ..export import Job, Segment, SPEED_PRESET, available_encoders, pick_encoder
from ..export.model import limit_trim_to_source
from ..images import read_image

if TYPE_CHECKING:
    from .ports import ExportBuilderHost


def resolve_encoder(ff: str | None, codec: str, *, cache_only: bool = False) -> str:
    """Кодировщик ffmpeg для кодека ("" — в этом ffmpeg такого нет или ffmpeg не найден)."""
    if not ff:
        return ""
    if cache_only and hasattr(available_encoders, "cache_info"):
        from ..export.ffmpeg_graph import cached_available_encoders

        avail = cached_available_encoders(ff)
        return (pick_encoder(codec, avail) or "") if avail is not None else ""
    return pick_encoder(codec, available_encoders(ff)) or ""


class ExportBuilder:
    """Считывает состояние в потоке UI до запуска фонового экспорта."""

    def __init__(self, host: ExportBuilderHost) -> None:
        self.host = host

    def make_job(self, src: Path, dst: Path, custom=..., *, cache_only: bool = False) -> Job:
        """Задача для ffmpeg: правки монтажа + параметры сохранения."""
        h = self.host
        st = h.edit_state
        c = (h.export_state.custom if custom is ... else custom) or {}
        cfg = h.cfg
        audio_index = h._audio_index()
        fps = h._num(h.player.get("container-fps")) or h._num(h.player.get("estimated-vf-fps"))
        w, h_px, _, _ = h._oriented_size()
        fmt = c.get("fmt", cfg.export_format)  # окно Custom показывает итог до «Apply»
        tracks = h._audio_tracks()
        target = c["target_mb"] if "target_mb" in c else (cfg.target_mb or None)
        clean = (h._clean_flags(len(tracks)) if len(tracks) > 1
                 else [bool(c.get("clean_voice"))] * len(tracks))
        enc = self._encode_params(c, cache_only=cache_only)
        enc["target_mb"] = target if fmt == "mp4" else None
        job = Job(
            src=str(src), dst=str(dst),
            start=st.trim_in or 0.0,
            end=st.trim_out if st.trim_out is not None else h.duration,
            slows=[Segment(s.start, s.end, s.speed) for s in st.slows],
            cuts=list(st.cuts),
            ramp=cfg.ramp,
            audio_index=audio_index, fps=fps,
            audio_count=len(tracks),
            audio_mode=c.get("audio_mode", cfg.export_audio),
            audio_meta=[(t.get("lang") or "", t.get("title") or "") for t in tracks],
            audio_volumes=h._mix_volumes(),
            slow_audio=cfg.slow_audio,
            copy=cfg.fast_trim,
            crop=st.crop, rotate=st.rotate, hflip=st.hflip,
            fmt=fmt,
            mute=c.get("mute", st.mute_export),
            src_size=(w, h_px),
            voice_clean=clean,
            **enc,
        )
        if (st.trim_in is not None or st.trim_out is not None or st.cuts) and not st.slows and not st.inserts:
            limit_trim_to_source(job, h.export_state.source_size, h.duration)
        return job

    def _encode_params(self, c: dict, *, cache_only: bool = False) -> dict:
        """Параметры кодирования: настройки + то, что задано в окне Custom (c)."""
        h = self.host
        cfg = h.cfg
        codec = c.get("codec", cfg.codec)
        speed = c.get("speed")
        enc_name = resolve_encoder(h._ffmpeg_path(), codec, cache_only=True) if cache_only else h._encoder(codec)
        return dict(
            crf=c.get("crf", cfg.crf),
            preset=SPEED_PRESET[speed] if speed else cfg.preset,
            codec=codec, encoder=enc_name,
            codec_forced="codec" in c and c["codec"] != cfg.codec,
            fit_priority=c.get("priority", cfg.fit_priority), fit_fps=float(cfg.fit_fps),
            fit_speed=speed or cfg.fit_speed,
            fit_single_pass=cfg.fit_single_pass,
            h264_encoder=c.get("h264_encoder", cfg.h264_encoder),
            audio_kbps=c.get("audio_kbps", cfg.fit_audio_kbps),
            quality_audio_kbps=c.get("audio_kbps", 192),
            height=c.get("height", 0), out_fps=float(c.get("fps", 0)),
            ten_bit=c.get("ten_bit", cfg.export_ten_bit),
            denoise=c.get("denoise", "off"), sharpen=c.get("sharpen", False),
            stabilize=c.get("stabilize", False), loudnorm=c.get("loudnorm", False),
            mp3_kbps=c.get("mp3_kbps", 0),
            gif_width=c.get("gif_width", 480), gif_fps=c.get("gif_fps", 15),
        )

    def output_template(self, dst: Path) -> Job:
        """Параметры сохранения без правок конкретного файла — для склейки (всегда MP4)."""
        h = self.host
        c = h.export_state.custom or {}
        target = c["target_mb"] if "target_mb" in c else (h.cfg.target_mb or None)
        return Job(src="", dst=str(dst), start=0.0, end=0.0, fmt="mp4", target_mb=target,
                   copy=h.cfg.fast_trim, **self._encode_params(c))

    def capture_piece(self, pid: str | None = None) -> join.JoinPiece:
        h = self.host
        st = h.edit_state
        tracks = h._audio_tracks()
        w, h_px, _, _ = h._oriented_size()
        fps = h._num(h.player.get("container-fps")) or h._num(h.player.get("estimated-vf-fps"))
        piece = join.JoinPiece(
            kind="video", path=str(h.current_path),
            start=st.trim_in or 0.0,
            end=st.trim_out if st.trim_out is not None else h.duration,
            duration=h.duration,
            cuts=[list(c) for c in st.cuts],
            slows=[[s.start, s.end, s.speed] for s in st.slows],
            ramp=h.cfg.ramp, slow_audio=h.cfg.slow_audio,
            crop=list(st.crop) if st.crop else None, rotate=st.rotate, hflip=st.hflip,
            audio_index=None if st.mute_export else h._audio_index(),
            audio_count=max(len(tracks), 1), audio_mode=h.cfg.export_audio,
            audio_volumes=h._mix_volumes(), voice_clean=h._clean_flags(len(tracks)),
            audio_meta=[[t.get("lang") or "", t.get("title") or ""] for t in tracks],
            fps=fps or 30.0, size=[w, h_px],
        )
        if pid:
            piece.id = pid
        # вырезки вне отрезка In–Out в кусок не берём (иначе в нём тайные «дыры»)
        return join.clips_within(piece, piece.start, piece.end)

    def insert_options(self) -> join.JoinOptions:
        """Как вставки соединяются с клипом (окно «Insert settings»)."""
        h = self.host
        s, d = h.settings, join.JoinOptions()
        try:
            dur = float(s.value("insert/trans_dur", d.trans_dur))
        except (TypeError, ValueError):
            dur = d.trans_dur
        return join.JoinOptions(transition=str(s.value("insert/transition", d.transition)),
                                trans_dur=dur, fill=str(s.value("insert/fill", d.fill)),
                                audio=str(s.value("insert/audio", d.audio)))


def prepare_photos(pieces, tmp: str, check_cancelled=None) -> dict[str, str]:
    """Фото — в PNG с поворотом по EXIF и не крупнее 4K."""
    from PySide6.QtCore import Qt

    out = {}
    for p in pieces:
        if check_cancelled is not None:
            check_cancelled()
        if p.kind != "photo":
            continue
        img, err = read_image(Path(p.path))
        if img.isNull():
            raise ValueError(f"{Path(p.path).name}: {err or 'can’t read the picture'}")
        if img.width() > 3840 or img.height() > 2160:
            img = img.scaled(3840, 2160, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        path = os.path.join(tmp, f"photo_{p.id}.png")
        if not img.save(path):
            raise ValueError(f"{Path(p.path).name}: can’t prepare the picture")
        out[p.id] = path
    return out
