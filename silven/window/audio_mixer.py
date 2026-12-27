"""Контроллер многодорожечного аудио (микшер, соло, очистка голоса) и субтитров."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QInputDialog, QMenu

from ..export import VOICE_CLEAN
from ..media import AUDIO_EXTS, SUB_EXTS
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
    def audio_tracks(self) -> list[dict[str, Any]]:
        """Звуковые дорожки самого файла (подключённые отдельно не считаем)."""
        h = self.host
        return [
            t for t in (h.player.get("track-list", []) or [])
            if isinstance(t, dict) and t.get("type") == "audio" and not t.get("external")
        ]

    def _all_audio_tracks(self) -> list[dict[str, Any]]:
        """Все звуковые дорожки в mpv, включая подключённые внешние."""
        h = self.host
        return [
            t for t in (h.player.get("track-list", []) or [])
            if isinstance(t, dict) and t.get("type") == "audio"
        ]

    @staticmethod
    def _external_audio_label(t: dict[str, Any]) -> str:
        raw = t.get("external-filename") or t.get("title") or "External audio"
        name = Path(str(raw)).name or str(raw)
        return f"External  —  {name}"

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

    def update_audio_tracks(self) -> list[dict[str, Any]]:
        """Кнопка ♪ активна, когда дорожек > 1 (или подключена внешняя); выбор в монтаже — по встроенным."""
        h = self.host
        tracks = self.audio_tracks()
        all_tracks = self._all_audio_tracks()
        has_ext = any(t.get("external") for t in all_tracks)
        h.bar.set_audio_tracks(len(all_tracks) > 1 or has_ext)
        if len(self.audio_mix) != len(tracks):  # другой файл — микшер с чистого листа
            self.audio_mix = [(True, 1.0)] * len(tracks)
            self.audio_clean = [False] * len(tracks)
            self.audio_solo = None
        edit = h.existing_edit
        if edit is not None:
            edit.set_audio(count=len(tracks))
            self._push_mix()
            h._update_summary()
        self._apply_audio_preview()
        return tracks

    def _mix_volumes(self) -> list[float]:
        return [level if on else 0.0 for on, level in self.audio_mix]

    mix_volumes = _mix_volumes

    def _push_mix(self) -> None:
        h = self.host
        edit = h.existing_edit
        if edit is not None:
            labels = [self._audio_label(n, t) for n, t in enumerate(self.audio_tracks(), 1)]
            edit.set_mix(labels, self.audio_mix, self.audio_solo, self.audio_clean)

    push_mix = _push_mix

    def set_audio_mode(self, mode: str) -> None:
        h = self.host
        h.cfg.set("export_audio", mode)
        if mode != "mix":
            self.clear_solo()
        if h.existing_edit is not None:
            h.existing_edit.set_audio(mode=mode)
        self._apply_audio_preview()
        h._update_summary()

    def _set_mix(self, index: int, on: bool, level: float) -> None:
        if not 0 <= index < len(self.audio_mix):
            return
        h = self.host
        self.audio_mix[index] = (on, level)
        self._push_mix()
        if h.cfg.export_audio != "mix":
            self.set_audio_mode("mix")  # уровни имеют смысл только для смеси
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
        return [bool((h.export_state.custom or {}).get("clean_voice"))] * count

    clean_flags = _clean_flags

    def _chosen_aid(self) -> int | None:
        """Дорожка, которую пользователь выбрал слушать (пока играет смесь или соло,
        mpv её не показывает — помним сами)."""
        h = self.host
        aid = self._aid_before_mix if (self._lavfi or self.audio_solo is not None) else h.player.get("aid")
        if isinstance(aid, int) and not isinstance(aid, bool):
            return aid
        tracks = self.audio_tracks()
        return tracks[0].get("id") if tracks else None

    chosen_aid = _chosen_aid

    def audio_index(self) -> int | None:
        """Индекс выбранной звуковой дорожки для ffmpeg (0 — первая)."""
        tracks = self.audio_tracks()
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
        tracks = self.audio_tracks()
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
        tracks = self.audio_tracks()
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
        """Сбросить очистку голоса и задержки аудио/субтитров при смене файла."""
        h = self.host
        if any(self.audio_clean):
            self.audio_clean = [False] * len(self.audio_clean)
            self._push_mix()
        for prop in ("sub-delay", "audio-delay"):
            if h.player.get(prop, 0.0):
                h.player.set(prop, 0.0)

    @staticmethod
    def _format_delay(delay: float) -> str:
        rounded = round(float(delay), 2)
        if abs(rounded * 10 - round(rounded * 10)) < 1e-6:
            return f"{rounded:+.1f} s"
        return f"{rounded:+.2f} s"

    def set_delay(self, prop: str, value: float, osd_label: str) -> None:
        h = self.host
        delay = round(float(value), 2)
        if abs(delay) < 1e-6:
            delay = 0.0
        h.player.set(prop, delay)
        h.player.osd(f"{osd_label} {self._format_delay(delay)}")

    def shift_delay(self, prop: str, delta: float, osd_label: str, *, active: bool = True) -> None:
        h = self.host
        if h.idle or not active:
            return
        cur = float(h.player.get(prop, 0.0) or 0.0)
        self.set_delay(prop, cur + delta, osd_label)

    def delay_dialog(self, prop: str, title: str, osd_label: str) -> None:
        h = self.host
        if h.idle:
            return
        cur = round(float(h.player.get(prop, 0.0) or 0.0), 2)
        val, ok = QInputDialog.getDouble(
            h,
            title,
            "Delay in seconds (+ later, − earlier):",
            cur,
            -3600.0,
            3600.0,
            2,
        )
        if ok:
            self.set_delay(prop, val, osd_label)

    def _add_delay_actions(
        self,
        menu: QMenu,
        prop: str,
        title: str,
        osd_label: str,
        *,
        earlier_text: str,
        later_text: str,
    ) -> None:
        h = self.host
        delay = float(h.player.get(prop, 0.0) or 0.0)
        fmt = self._format_delay(delay)
        menu.addAction(earlier_text, lambda: self.shift_delay(prop, -0.1, osd_label))
        menu.addAction(later_text, lambda: self.shift_delay(prop, +0.1, osd_label))
        ctx = timer_ctx_of(h)
        if ctx is not None:
            menu.addAction(
                f"Set Delay ({fmt})…",
                lambda: QTimer.singleShot(0, ctx, lambda: self.delay_dialog(prop, title, osd_label)),
            )
        else:
            menu.addAction(
                f"Set Delay ({fmt})…",
                lambda: QTimer.singleShot(0, lambda: self.delay_dialog(prop, title, osd_label)),
            )
        reset = menu.addAction(f"Reset Delay ({fmt})", lambda: self.set_delay(prop, 0.0, osd_label))
        reset.setEnabled(abs(delay) > 1e-6)

    def set_audio_track(self, aid: Any) -> None:
        h = self.host
        all_tracks = self._all_audio_tracks()
        has_external = any(t.get("external") for t in all_tracks)
        prev_aid = h.player.get("aid")
        ext = next((t for t in all_tracks if t.get("id") == aid and t.get("external")), None)
        if ext is not None:
            if h.cfg.export_audio == "mix" or self.audio_solo is not None or self._lavfi:
                self.audio_solo = None
                if self._lavfi:
                    self._lavfi = ""
                    h.player.set("lavfi-complex", "")
                self._aid_before_mix = None
                self.set_audio_mode("one")
            h.player.set("aid", aid)
            raw = ext.get("external-filename") or ext.get("title") or "external"
            h.player.osd(f"Audio: {Path(str(raw)).name}")
            self._resync_audio_after_switch(has_external and prev_aid != aid)
            return
        if h.cfg.export_audio == "mix" or self.audio_solo is not None:
            # выбрали дорожку в ♪ — слушаем (и сохраняем) её, а не смесь
            self.audio_solo = None
            self._aid_before_mix = aid
            self._push_mix()
            self.set_audio_mode("one")
        self.select_audio_for_preview(aid)
        self._apply_audio_preview()  # на новой дорожке может быть очистка голоса (или нет)
        self._resync_audio_after_switch(has_external and prev_aid != aid)
        h._update_summary()  # «audio track N» в сводке монтажа
        track = next((i for i, t in enumerate(self.audio_tracks(), 1) if t.get("id") == aid), None)
        if track is not None:
            h.player.osd(f"Audio: track {track}")

    def _resync_audio_after_switch(self, needed: bool) -> None:
        """Пересинхронизировать демуксер mpv на текущей секунде при переключении с внешним аудио."""
        if not needed:
            return
        h = self.host
        if h.idle or not getattr(h, "duration", 0.0):
            return
        pos = h.now()
        if pos < 0.0 or pos >= max(h.duration - 0.15, 0.0):
            return
        ctx = timer_ctx_of(h)
        if ctx is not None:
            QTimer.singleShot(20, ctx, lambda: h.player.seek_to(pos))
        else:
            QTimer.singleShot(20, lambda: h.player.seek_to(pos))

    def cycle_audio(self) -> None:
        h = self.host
        if h.idle:
            return
        tracks = self._all_audio_tracks()
        if len(tracks) < 2:
            h.player.osd("This file has only one audio track", 1500)
            return
        ids = [t.get("id") for t in tracks]
        aid = self._chosen_aid()
        nxt = ids[(ids.index(aid) + 1) % len(ids)] if aid in ids else ids[0]
        self.set_audio_track(nxt)

    def load_audio_dialog(self) -> None:
        h = self.host
        if h.idle:
            return
        start = Path(h.current_path).parent if h.current_path else None
        exts = AUDIO_EXTS | {"mka", "ac3", "dts", "eac3", "thd"}
        patterns = " ".join(f"*.{e}" for e in sorted(exts))
        path = pick_open_file(
            h,
            "Load Audio Track",
            start,
            f"Audio ({patterns});;All files (*)",
        )
        if path:
            self.add_audio_track(path)

    def add_audio_track(self, path: str) -> None:
        h = self.host
        if h.cfg.export_audio == "mix" or self.audio_solo is not None or self._lavfi:
            self.audio_solo = None
            if self._lavfi:
                self._lavfi = ""
                h.player.set("lavfi-complex", "")
            self._aid_before_mix = None
            self.set_audio_mode("one")
        if h.player.cmd("audio-add", path, "select"):
            h.player.osd(f"Audio loaded: {Path(path).name}")
            self.update_audio_tracks()
        else:
            h.player.osd("Couldn’t load audio track")

    def audio_menu(self, parent: QWidget | None) -> QMenu:
        h = self.host
        m = RoundMenu("Audio Track", parent)
        tracks = self.audio_tracks()
        ext_tracks = [t for t in self._all_audio_tracks() if t.get("external")]
        aid = self._chosen_aid()
        mixed = h.cfg.export_audio == "mix" and self.audio_solo is None
        for n, t in enumerate(tracks, 1):
            a = m.addAction(self._audio_label(n, t), lambda i=t.get("id"): self.set_audio_track(i))
            a.setCheckable(True)
            a.setChecked(not mixed and t.get("id") == aid)
        for t in ext_tracks:
            a = m.addAction(self._external_audio_label(t), lambda i=t.get("id"): self.set_audio_track(i))
            a.setCheckable(True)
            a.setChecked(not mixed and t.get("id") == aid)
        if tracks or ext_tracks:
            m.addSeparator()
        ctx = timer_ctx_of(self.host)
        if ctx is not None:
            m.addAction("Load Audio Track…", lambda: QTimer.singleShot(0, ctx, self.load_audio_dialog))
        else:
            m.addAction("Load Audio Track…", lambda: QTimer.singleShot(0, self.load_audio_dialog))
        if tracks or ext_tracks:
            m.addSeparator()
            self._add_delay_actions(
                m,
                "audio-delay",
                "Audio Delay",
                "Audio delay",
                earlier_text="Earlier (−0.1 s)",
                later_text="Later (+0.1 s)",
            )
        if len(tracks) > 1:
            m.addSeparator()
            mix = m.addAction(
                "All tracks mixed (levels: Edit → Export → Audio)",
                lambda: self.set_audio_mode("mix"),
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
        self.shift_delay("sub-delay", delta, "Subtitle delay", active=bool(self._sub_tracks()))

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
            self._add_delay_actions(
                m,
                "sub-delay",
                "Subtitle Delay",
                "Subtitle delay",
                earlier_text="Show Earlier (−0.1 s)",
                later_text="Show Later (+0.1 s)",
            )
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
