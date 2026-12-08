"""Контроллер многодорожечного аудио (микшер, соло, очистка голоса) и субтитров."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QMenu

from ..export import VOICE_CLEAN
from ..media import SUB_EXTS
from ..sound import video_filter
from ..widgets import RoundMenu
from .common import pick_open_file, timer_ctx_of

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from .ports import AudioMixerHost


class AudioMixerController:
    """Управление звуковыми дорожками (микшер, соло, очистка голоса) и субтитрами."""

    def __init__(self, host: AudioMixerHost) -> None:
        self.host = host
        self.audio_mix: list[tuple[bool, float]] = []
        self.audio_solo: int | None = None
        self.audio_clean: list[bool] = []
        self._lavfi: str = ""
        self._sound_filter = ""
        self._aid_before_mix: int | None = None

    # ======================================================================
    # Звуковые дорожки и микшер
    # ======================================================================
    def _audio_tracks(self) -> list[dict[str, Any]]:
        """Звуковые дорожки самого файла (подключённые отдельно не считаем)."""
        h = self.host
        return [
            t for t in (h.player.get("track-list", []) or [])
            if isinstance(t, dict) and t.get("type") == "audio" and not t.get("external")
        ]

    audio_tracks = _audio_tracks

    @property
    def has_preview_filter(self) -> bool:
        return bool(self._lavfi)

    @staticmethod
    def _audio_label(n: int, t: dict[str, Any]) -> str:
        name = t.get("title") or ""
        lang = (t.get("lang") or "").upper()
        channels = t.get("demux-channels") or ""
        if not channels or channels.startswith("unknown"):
            # mpv пишет «unknown2», если в файле нет схемы каналов (частое в MKV) — по числу
            count = t.get("demux-channel-count")
            channels = {1: "mono", 2: "stereo"}.get(count, f"{count} ch" if count else "")
        details = " · ".join(x for x in (name, lang, channels) if x)
        return f"Track {n}" + (f"  —  {details}" if details else "")

    audio_label = _audio_label

    def _update_audio_tracks(self) -> None:
        """Кнопка ♪ и выбор дорожек в монтаже — только когда дорожек больше одной."""
        h = self.host
        tracks = self.host._audio_tracks()
        h.bar.set_audio_tracks(len(tracks) > 1)
        if len(self.audio_mix) != len(tracks):  # другой файл — микшер с чистого листа
            self.audio_mix = [(True, 1.0)] * len(tracks)
            self.audio_clean = [False] * len(tracks)
            self.audio_solo = None
        edit = h.editing.existing_panel
        if edit is not None:
            edit.set_audio(count=len(tracks))
            self._push_mix()
            h._update_summary()
        self._apply_audio_preview()
        h._restore_pending_audio(tracks)  # кусок склейки: его громкости и дорожка

    update_audio_tracks = _update_audio_tracks

    def _mix_volumes(self) -> list[float]:
        return [level if on else 0.0 for on, level in self.audio_mix]

    mix_volumes = _mix_volumes

    def _push_mix(self) -> None:
        h = self.host
        edit = h.editing.existing_panel
        if edit is not None:
            labels = [self._audio_label(n, t) for n, t in enumerate(self.host._audio_tracks(), 1)]
            edit.set_mix(labels, self.audio_mix, self.audio_solo, self.audio_clean)

    push_mix = _push_mix

    def _set_mix(self, index: int, on: bool, level: float) -> None:
        if not 0 <= index < len(self.audio_mix):
            return
        h = self.host
        self.audio_mix[index] = (on, level)
        self._push_mix()
        if h.cfg.export_audio != "mix":
            h._set_audio_mode("mix")  # уровни имеют смысл только для смеси
        else:
            self._apply_audio_preview()
            h._update_summary()

    set_mix = _set_mix

    def _set_solo(self, index: int | None) -> None:
        self.audio_solo = index
        self._apply_audio_preview()

    set_solo = _set_solo

    def clear_solo(self) -> None:
        if self.audio_solo is not None:
            self.audio_solo = None
            self._push_mix()

    def _set_clean(self, index: int, on: bool) -> None:
        """Очистка голоса на дорожке: слышно сразу, уходит в клип. Не запоминается
        между файлами — где включать, решает пользователь (по ушам)."""
        if not 0 <= index < len(self.audio_mix):
            return
        h = self.host
        self.audio_clean = (self.audio_clean + [False] * len(self.audio_mix))[:len(self.audio_mix)]
        self.audio_clean[index] = on
        self._push_mix()
        self._apply_audio_preview()
        h._update_summary()

    set_clean = _set_clean

    def _clean_flags(self, count: int) -> list[bool]:
        """Очистка голоса по дорожкам. У файла с одной дорожкой — из окна Custom."""
        h = self.host
        if count >= 2:
            return (list(self.audio_clean) + [False] * count)[:count]
        return [bool((h.saving.custom or {}).get("clean_voice"))] * count

    clean_flags = _clean_flags

    def _chosen_aid(self) -> int | None:
        """Дорожка, которую пользователь выбрал слушать (пока играет смесь или соло,
        mpv её не показывает — помним сами)."""
        h = self.host
        aid = self._aid_before_mix if (self._lavfi or self.audio_solo is not None) else h.player.get("aid")
        if isinstance(aid, int) and not isinstance(aid, bool):
            return aid
        tracks = self.host._audio_tracks()
        return tracks[0].get("id") if tracks else None

    chosen_aid = _chosen_aid

    def audio_index(self) -> int | None:
        """Индекс выбранной звуковой дорожки для ffmpeg (0 — первая)."""
        tracks = self.host._audio_tracks()
        if not tracks:
            return None
        aid = self._chosen_aid()
        if isinstance(aid, int) and not isinstance(aid, bool):
            ids = [t.get("id") for t in tracks]
            if aid in ids:
                return ids.index(aid)
        return 0

    def _audio_graph_preview(self) -> str:
        """Звук в плеере = звук клипа: смесь дорожек, «послушать одну», очистка голоса.
        "" — обычное воспроизведение mpv без фильтров."""
        h = self.host
        tracks = self.host._audio_tracks()
        if h.idle or not tracks or not h._preview_on():
            return ""
        ids = [t.get("id") for t in tracks]
        clean = self._clean_flags(len(ids))

        def chain(k: int, vol: float = 1.0) -> str:
            parts = [VOICE_CLEAN] if clean[k] else []
            if abs(vol - 1.0) > 1e-9:
                parts.append(f"volume={vol:.3f}")
            return ",".join(parts) or "anull"

        eff_audio = (
            "mix"
            if (getattr(h.cfg, "export_format", "mp4") == "mp3" and h.cfg.export_audio == "all")
            else h.cfg.export_audio
        )
        if len(ids) > 1 and self.audio_solo is not None and self.audio_solo < len(ids):
            # Без смеси и очистки голоса достаточно переключить aid в mpv:
            # перестройка lavfi-complex сбрасывает декодер и дёргает кадр к ключевому.
            if eff_audio == "mix" or clean[self.audio_solo]:
                return f"[aid{ids[self.audio_solo]}]{chain(self.audio_solo)}[ao]"
            return ""
        if len(ids) > 1 and eff_audio == "mix":
            vols = self._mix_volumes() + [1.0] * (len(ids) - len(self.audio_mix))
            chains = ";".join(f"[aid{i}]{chain(k, v)}[mx{k}]" for k, (i, v) in enumerate(zip(ids, vols)))
            inputs = "".join(f"[mx{k}]" for k in range(len(ids)))
            return f"{chains};{inputs}amix=inputs={len(ids)}:normalize=0[ao]"
        # слышна одна дорожка — фильтр нужен, только если на ней очистка голоса
        aid = self._chosen_aid()
        k = next((n for n, i in enumerate(ids) if i == aid), None)
        if k is not None and clean[k]:
            return f"[aid{aid}]{VOICE_CLEAN}[ao]"
        return ""

    audio_graph_preview = _audio_graph_preview

    def _apply_audio_preview(self) -> None:
        """Включить в плеере смесь / одну дорожку «послушать» / обычный звук."""
        h = self.host
        tracks = self.host._audio_tracks()
        ids = [t.get("id") for t in tracks]
        graph = self._audio_graph_preview()
        solo_aid = (
            ids[self.audio_solo]
            if not graph and len(ids) > 1
            and self.audio_solo is not None and 0 <= self.audio_solo < len(ids)
            else None
        )
        overriding = bool(graph) or solo_aid is not None
        if not overriding and not self._lavfi and self._aid_before_mix is None:
            return
        pos = None if h.idle else h.now()
        if overriding and not self._lavfi and self._aid_before_mix is None:
            # Входим в смесь или соло — запоминаем выбранную дорожку
            aid = h.player.get("aid")
            self._aid_before_mix = aid if isinstance(aid, int) and not isinstance(aid, bool) else None
        lavfi_changed = graph != self._lavfi
        if lavfi_changed:
            h.player.set("lavfi-complex", graph)
            self._lavfi = graph
        if not graph:  # обычный звук или соло-прослушивание через прямое переключение aid
            target_aid = solo_aid if solo_aid is not None else (self._aid_before_mix or "auto")
            if lavfi_changed or h.player.get("aid") != target_aid:
                h.player.set("aid", target_aid)
        if not overriding:
            self._aid_before_mix = None
        if lavfi_changed and pos is not None:
            h.player.seek_to(pos)  # смена смеси сдвигает позицию в mpv — возвращаем

    apply_audio_preview = _apply_audio_preview

    def _clear_audio_preview(self) -> None:
        """Новый файл: смесь от прежнего файла к нему не подходит (другие дорожки)."""
        h = self.host
        self.audio_mix, self.audio_solo, self.audio_clean = [], None, []
        self._aid_before_mix = None
        if self._lavfi:
            self._lavfi = ""
            h.player.set("lavfi-complex", "")

    clear_audio_preview = _clear_audio_preview

    def select_audio_for_preview(self, aid: Any) -> None:
        """Задать выбранную дорожку с учётом активного фильтра или режима соло."""
        if self._lavfi or self.audio_solo is not None:
            # играет через фильтр или в режиме соло — mpv выбранную дорожку не показывает, помним сами
            self._aid_before_mix = aid
        else:
            h = self.host
            h.player.set("aid", aid)

    _select_audio_for_preview = select_audio_for_preview

    def restore_audio_mix(self, count: int, volumes: list[float], clean: list[bool]) -> None:
        """Восстановить громкости микшера и флаги очистки голоса для count дорожек."""
        vols = (list(volumes) + [1.0] * count)[:count]
        self.audio_mix = [(v > 0, v if v > 0 else 1.0) for v in vols]
        self.audio_clean = (list(clean) + [False] * count)[:count]
        self.audio_solo = None

    _restore_audio_mix = restore_audio_mix

    def reset_file_specific(self) -> None:
        """Сбросить очистку голоса и задержку субтитров при смене файла."""
        h = self.host
        if any(self.audio_clean):
            self.audio_clean = [False] * len(self.audio_clean)
            self._push_mix()
        if h.player.get("sub-delay", 0.0):
            h.player.set("sub-delay", 0.0)

    def set_audio_track(self, aid: Any) -> None:
        h = self.host
        if h.cfg.export_audio == "mix" or self.audio_solo is not None:
            # выбрали дорожку в ♪ — слушаем (и сохраняем) её, а не смесь
            self.audio_solo = None
            self._aid_before_mix = aid
            self._push_mix()
            h._set_audio_mode("one")
        self.select_audio_for_preview(aid)
        self._apply_audio_preview()  # на новой дорожке может быть очистка голоса (или нет)
        h._update_summary()  # «audio track N» в сводке монтажа
        track = next((i for i, t in enumerate(self.host._audio_tracks(), 1) if t.get("id") == aid), None)
        if track is not None:
            h.player.osd(f"Audio: track {track}")

    def cycle_audio(self) -> None:
        h = self.host
        if h.idle:
            return
        tracks = self.host._audio_tracks()
        if len(tracks) < 2:
            h.player.osd("This file has only one audio track", 1500)
            return
        ids = [t.get("id") for t in tracks]
        aid = self._chosen_aid()
        nxt = ids[(ids.index(aid) + 1) % len(ids)] if aid in ids else ids[0]
        self.set_audio_track(nxt)

    def audio_menu(self, parent: QWidget | None) -> QMenu:
        h = self.host
        m = RoundMenu("Audio Track", parent)
        tracks = self.host._audio_tracks()
        aid = self._chosen_aid()
        mixed = h.cfg.export_audio == "mix" and self.audio_solo is None
        for n, t in enumerate(tracks, 1):
            a = m.addAction(self._audio_label(n, t), lambda i=t.get("id"): self.set_audio_track(i))
            a.setCheckable(True)
            a.setChecked(not mixed and t.get("id") == aid)
        if len(tracks) > 1:
            m.addSeparator()
            mix = m.addAction(
                "All tracks mixed (levels: Edit → Export → Audio)",
                lambda: h._set_audio_mode("mix"),
            )
            mix.setCheckable(True)
            mix.setChecked(mixed)
        m.setEnabled(not h.idle)
        return m

    def apply_sound(self):
        h = self.host
        mode = h.cfg.video_sound
        params = h.player.get("audio-params") or {}
        graph = video_filter(mode, params.get("channels")) if params else ""
        if self._sound_filter != graph:
            if self._sound_filter:
                h.player.cmd("af", "remove", "@silven-sound")
            self._sound_filter = ""
            if graph and h.player.cmd("af", "add", f"@silven-sound:lavfi=[{graph}]"):
                self._sound_filter = graph

    def _audio_popup(self) -> None:
        """Меню над кнопкой ♪ (раскрывается вверх, как у субтитров)."""
        h = self.host
        m = self.audio_menu(h)
        top_left = h.bar.audio.mapToGlobal(QPoint(0, 0))
        m.exec(top_left - QPoint(0, m.sizeHint().height() + 6))

    audio_popup = _audio_popup

    # ======================================================================
    # Субтитры
    # ======================================================================
    def _sub_tracks(self) -> list[dict[str, Any]]:
        h = self.host
        return [
            t for t in (h.player.get("track-list", []) or [])
            if isinstance(t, dict) and t.get("type") == "sub"
        ]

    sub_tracks = _sub_tracks

    @staticmethod
    def _sub_label(t: dict[str, Any]) -> str:
        name = t.get("title") or ""
        lang = t.get("lang") or ""
        ext = t.get("external-filename")
        if ext and not name:
            name = Path(ext).name
        label = " · ".join(x for x in (name, lang.upper() if lang else "") if x) or f"Track {t.get('id')}"
        return label + ("  (file)" if t.get("external") else "")

    sub_label = _sub_label

    def _show_sub_osd(self) -> None:
        h = self.host
        sid = h.player.get("sid")
        track = next((t for t in self._sub_tracks() if t.get("id") == sid), None)
        h.player.osd(f"Subtitles: {self._sub_label(track)}" if track else "Subtitles off")

    def _schedule_sub_osd(self) -> None:
        ctx = timer_ctx_of(self.host)
        if ctx is not None:
            QTimer.singleShot(120, ctx, self._show_sub_osd)
        else:
            QTimer.singleShot(120, self._show_sub_osd)

    def cycle_subtitles(self) -> None:
        h = self.host
        if h.idle:
            return
        if not self._sub_tracks():
            h.player.osd("No subtitles — press Shift+V to load a file", 2000)
            return
        h.player.cmd("cycle", "sub")
        self._schedule_sub_osd()

    def set_subtitle(self, sid: Any) -> None:
        h = self.host
        h.player.set("sid", sid if sid else "no")
        self._schedule_sub_osd()

    def load_subtitles_dialog(self) -> None:
        h = self.host
        if h.idle:
            return
        start = Path(h.current_path).parent if h.current_path else None
        patterns = " ".join(f"*{e}" for e in sorted(SUB_EXTS))
        path = pick_open_file(
            h,
            "Load Subtitles",
            start,
            f"Subtitles ({patterns});;All files (*)",
        )
        if path:
            self.add_subtitle(path)

    def add_subtitle(self, path: str) -> None:
        h = self.host
        if h.player.cmd("sub-add", path, "select"):
            h.player.osd(f"Subtitles loaded: {Path(path).name}")
        else:
            h.player.osd("Couldn’t load subtitles")

    def shift_subtitles(self, delta: float) -> None:
        h = self.host
        if h.idle or not self._sub_tracks():
            return
        delay = round(float(h.player.get("sub-delay", 0.0) or 0.0) + delta, 2)
        h.player.set("sub-delay", delay)
        h.player.osd(f"Subtitle delay {delay:+.1f} s")

    def subtitles_menu(self, parent: QWidget | None) -> QMenu:
        h = self.host
        m = RoundMenu("Subtitles", parent)
        tracks = self._sub_tracks()
        sid = h.player.get("sid")
        if tracks:
            off = m.addAction("Off", lambda: self.set_subtitle(None))
            off.setCheckable(True)
            off.setChecked(not (isinstance(sid, int) and not isinstance(sid, bool)))
            for t in tracks:
                a = m.addAction(self._sub_label(t), lambda i=t.get("id"): self.set_subtitle(i))
                a.setCheckable(True)
                a.setChecked(t.get("id") == sid)
            m.addSeparator()
        ctx = timer_ctx_of(self.host)
        if ctx is not None:
            m.addAction("Load Subtitle File…", lambda: QTimer.singleShot(0, ctx, self.load_subtitles_dialog))
        else:
            m.addAction("Load Subtitle File…", lambda: QTimer.singleShot(0, self.load_subtitles_dialog))
        if tracks:
            m.addSeparator()
            delay = float(h.player.get("sub-delay", 0.0) or 0.0)
            m.addAction("Show Earlier (−0.1 s)", lambda: self.shift_subtitles(-0.1))
            m.addAction("Show Later (+0.1 s)", lambda: self.shift_subtitles(+0.1))
            reset = m.addAction(f"Reset Delay ({delay:+.1f} s)", lambda: self.shift_subtitles(-delay))
            reset.setEnabled(abs(delay) > 1e-6)
        m.setEnabled(not h.idle)
        return m

    def _subtitles_popup(self) -> None:
        """Меню над кнопкой CC (раскрывается вверх, как в QuickTime)."""
        h = self.host
        m = self.subtitles_menu(h)
        btn = h.bar.subs
        top_left = btn.mapToGlobal(QPoint(0, 0))
        m.exec(top_left - QPoint(0, m.sizeHint().height() + 6))

    subtitles_popup = _subtitles_popup
