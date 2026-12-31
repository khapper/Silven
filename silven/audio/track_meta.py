"""Отображение метаданных текущего трека, обложки, заголовка окна и расчёт битрейта."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel

from ..audiotags import AudioTags
from ..widgets.common import fmt_time
from .aurora import aurora_cover, aurora_thumb, cover_seed
from .common import (
    decode_cover_image,
    sample_cover_accent,
    save_cached_thumb,
    square_thumb_image,
    thumb_cache_key,
)
from .queue_panel import THUMB_DECODE_PX

if TYPE_CHECKING:
    from .ports import TrackMetaHost


class TrackMetaController:
    """Отвечает за чтение/применение тегов, обложки, подписей и технической строки битрейта."""

    def __init__(self, host: TrackMetaHost):
        self.host = host
        self._bitrate_kbps: int | None = None
        self._bitrate_path: Path | None = None
        self._caption_path: Path | None = None
        self.live_bitrate_timer = QTimer(host.as_widget(), interval=1000)
        self.live_bitrate_timer.timeout.connect(self.refresh_tech_label)

    @staticmethod
    def elide(label: QLabel, text: str, max_px: int) -> str:
        return label.fontMetrics().elidedText(text, Qt.ElideRight, max_px)

    def meta_max_widths(self) -> tuple[int, int]:
        qw = self.host.queue_width() if self.host.is_queue_open() else 0
        pane_w = (
            self.host.player_pane.width()
            if hasattr(self.host, "player_pane") and self.host.player_pane.width() > 0
            else max(self.host.width() - qw, self.host.PLAYER_MIN_WIDTH)
        )
        return max(pane_w - 96, 140), max(pane_w - 44, 180)

    def subtitle_text(self, tags: AudioTags, path: Path) -> str:
        parts = [tags.artist, tags.album] if self.host.cfg.audio_show_album else [tags.artist]
        return "  ·  ".join(x for x in parts if x) or "Unknown artist"

    def refresh_track_labels(self) -> None:
        title_w, artist_w = self.meta_max_widths()
        self.host.title_lbl.set_max_text_width(title_w)
        path = self.host.current_path
        if path is None:
            return
        tags = self.host.cached_tags(path)
        if tags is None:
            return
        self.host.title_lbl.setText(tags.title or path.stem)
        self.host.artist_lbl.setText(self.elide(self.host.artist_lbl, self.subtitle_text(tags, path), artist_w))

    def request_tags_and_cover(self, path: Path, *, known_tags: AudioTags | None = None) -> None:
        allow_folder = bool(self.host.cfg.audio_folder_cover)
        preview_only = not bool(self.host.cfg.audio_large_cover)
        p_key = thumb_cache_key(path, THUMB_DECODE_PX)

        def _prepare(tags: AudioTags):
            cover_bytes = tags.cover_bytes
            if tags.cover_from_folder and not allow_folder:
                cover_bytes = None
            img = decode_cover_image(cover_bytes, max_side=96 if preview_only else 1024)
            # Кэш на диске только для настоящих обложек. Иначе Aurora может
            # заслонить появившийся позже cover.jpg или попасть в редактор.
            if img.isNull() and p_key is not None:
                seed = cover_seed(path, tags)
                img = aurora_cover(seed, small=preview_only)
                thumb = aurora_thumb(seed, THUMB_DECODE_PX)
            else:
                thumb = square_thumb_image(img, THUMB_DECODE_PX)
                if not thumb.isNull() and not tags.cover_from_folder:
                    save_cached_thumb(path, THUMB_DECODE_PX, thumb, expected_key=p_key)
            return img, sample_cover_accent(img), thumb

        def _loaded(p: Path, tags: AudioTags, prepared) -> None:
            if tags.duration <= 0.0 and p == self.host.current_path and self.host.duration > 0.0:
                tags.duration = self.host.duration
            image, accent, thumb = prepared or (None, None, None)
            from_folder = tags.cover_from_folder and allow_folder
            img = self.host.cover.set_cover(
                tags.cover_bytes if allow_folder or not tags.cover_from_folder else None,
                from_folder=from_folder,
                preview_only=preview_only,
                decoded_image=image,
            )
            self.host.win_media.set_cover_path(p)
            self.host.mini_pane.cover.set_image(img)
            self.host.queue_panel.cache_thumb_image(p, thumb if thumb is not None else img)
            self.host.set_cover_accent(img, precomputed=accent)
            if known_tags is None:
                self.apply_tags_to_ui(p, tags, update_cover=False)
            else:
                self.host.win_media.publish_system_media()

        self.host.playlist.request_tags_and_cover(
            path, on_loaded=_loaded, transform=_prepare, known_tags=known_tags,
        )

    def apply_tags_to_ui(self, path: Path, tags: AudioTags, *, update_cover: bool = True) -> None:
        if update_cover and path == self.host.current_path:
            # Текст после редактирования показываем сразу, картинку готовим в фоне.
            self.request_tags_and_cover(path, known_tags=tags)
        title = tags.title or path.stem
        title_w, artist_w = self.meta_max_widths()
        self.host.title_lbl.set_max_text_width(title_w)
        self.host.title_lbl.setText(title)
        self.host.mini_pane.set_title(title, tags.artist)
        self.host.artist_lbl.setText(self.elide(self.host.artist_lbl, self.subtitle_text(tags, path), artist_w))
        self.set_track_caption(title, tags.artist)
        self.refresh_tech_label()
        self.host.win_media.publish_system_media()
        if hasattr(self.host, "queue_panel") and self.host.queue_panel.isVisible():
            self.host.sync_queue_sidebar()

    def set_track_caption(self, title: str, artist: str = "") -> None:
        if self._caption_path != self.host.current_path:
            self._caption_path = self.host.current_path
            self.host.restart_track_marquees()
        caption = f"{title} — {artist}" if artist else title
        if self.host.is_classic_caption() and self.host.duration > 0:
            caption = f"{caption} · {fmt_time(self.host.duration)}"
        self.host.setWindowTitle(caption)

    def refresh_caption_for_duration(self) -> None:
        path = self.host.current_path
        if self.host.is_classic_caption() and path is not None:
            tags = self.host.cached_tags(path)
            self.set_track_caption(
                tags.title if tags and tags.title else path.stem,
                tags.artist if tags else "",
            )

    def sync_live_bitrate_timer(self) -> None:
        want = (
            bool(self.host.cfg.audio_live_bitrate)
            and self.host.current_path is not None
            and not self.host.is_paused()
            and not self.host.is_closing()
            and self.host.tech_lbl.isVisible()
            and not self.host.as_widget().isMinimized()
        )
        if want:
            if not self.live_bitrate_timer.isActive():
                self.live_bitrate_timer.start()
                self.refresh_tech_label()
        else:
            self.live_bitrate_timer.stop()

    def shutdown(self) -> None:
        self.live_bitrate_timer.stop()

    def resolve_track_bitrate_kbps(self) -> int | None:
        path = self.host.current_path
        if path is None:
            self._bitrate_kbps = None
            self._bitrate_path = None
            return None
        if self.host.cfg.audio_live_bitrate:
            br = self.host.engine.get("audio-bitrate")
            if isinstance(br, (int, float)) and br > 0:
                return int(round(br / 1000))
        if self._bitrate_path == path and self._bitrate_kbps is not None:
            return self._bitrate_kbps

        # 1. Средний битрейт аудиодорожки из заголовка контейнера (без веса обложки)
        tracks = self.host.engine.get("track-list")
        if isinstance(tracks, list):
            audio_tracks = [t for t in tracks if isinstance(t, dict) and t.get("type") == "audio"]
            selected = next((t for t in audio_tracks if t.get("selected")), audio_tracks[0] if audio_tracks else None)
            if isinstance(selected, dict):
                br = selected.get("demux-bitrate")
                if isinstance(br, (int, float)) and br > 0:
                    kbps = int(round(br / 1000))
                    self._bitrate_path = path
                    self._bitrate_kbps = kbps
                    return kbps

        # 2. Общий средний битрейт по размеру файла (за вычетом встроенной обложки) и длительности
        if self.host.duration > 0.5:
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            if size > 0:
                tags = self.host.cached_tags(path)
                if tags is not None and tags.cover_bytes and not tags.cover_from_folder:
                    size = max(0, size - len(tags.cover_bytes))
                if size > 0:
                    kbps = int(round((size * 8.0) / self.host.duration / 1000.0))
                    if kbps > 0:
                        self._bitrate_path = path
                        self._bitrate_kbps = kbps
                        return kbps

        # 3. Фолбэк до прихода duration: одноразовое чтение audio-bitrate без подписки
        br = self.host.engine.get("audio-bitrate")
        if isinstance(br, (int, float)) and br > 0:
            return int(round(br / 1000))
        return None

    def refresh_tech_label(self) -> None:
        path = self.host.current_path
        if path is None:
            self._bitrate_kbps = None
            self._bitrate_path = None
            if self.host.tech_lbl.toolTip():
                self.host.tech_lbl.setToolTip("")
            if self.host.tech_lbl.text():
                self.host.tech_lbl.setText("")
            return
        parts = [path.suffix.lstrip(".").upper()]
        codec = str(self.host.engine.get("audio-codec-name") or "").upper()
        if codec and codec != parts[0]:
            parts.append(codec)
        kbps = self.resolve_track_bitrate_kbps()
        if kbps:
            parts.append(f"{kbps} kbps")
        ap = self.host.engine.get("audio-params")
        if isinstance(ap, dict) and ap.get("samplerate"):
            parts.append(f"{ap['samplerate'] / 1000:g} kHz")
        tip = " · ".join(parts)
        if self.host.tech_lbl.toolTip() != tip:
            self.host.tech_lbl.setToolTip(tip)
        self.fit_tech_label()

    def fit_tech_label(self) -> None:
        full = self.host.tech_lbl.toolTip()
        elided = self.elide(self.host.tech_lbl, full, self.host.tech_lbl.width())
        if self.host.tech_lbl.text() != elided:
            self.host.tech_lbl.setText(elided)

    def clear_display(self) -> None:
        self._caption_path = None
        self.live_bitrate_timer.stop()
        self._bitrate_kbps = None
        self._bitrate_path = None
        self.host.title_lbl.setText("No audio loaded")
        self.host.artist_lbl.setText("")
        self.host.tech_lbl.setToolTip("")
        self.host.tech_lbl.setText("")
        self.host.win_media.set_cover_path(None)
        self.host.set_cover_accent(self.host.cover.set_cover(None))
