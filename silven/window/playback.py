"""Контроллер воспроизведения: соседние файлы, подгонка окна, пауза, громкость, скорость, A–B, скриншот."""
from __future__ import annotations

import logging
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer

from ..titlebar import fit_window_to_content
from ..widgets import (
    SPEEDS,
    fmt_percent,
    fmt_time,
)
from .common import folder_media, natural_key, timer_ctx_of

if TYPE_CHECKING:
    from .ports import PlaybackHost

log = logging.getLogger("silven.playback")


class PlaybackController:
    """Воспроизведение: соседние файлы, подгонка окна, пауза, громкость, скорость, A–B, скриншот."""

    def __init__(self, host: PlaybackHost) -> None:
        self.host = host
        self._seek_stamp = 0.0
        self._seek_total = 0.0
        self._seek_path = None
        self._in_slow: float | None = 1.0
        self._skip_target: float | None = None
        self._skip_requested_at = 0.0
        self._restart_generation = 0
        self._zoom_target: float | None = None
        self._nav_osd: str = ""
        self._jitter: deque = deque()
        self._jitter_logged: str | None = None
        self._speed_cache_key: Any = None
        self._speed_cache_pieces: list[Any] = []
        self._frame_step_until = 0.0
        self._scrub_timer: QTimer | None = None
        self._scrub_dragging = False
        self._scrub_paused = False
        self._scrub_was_playing = False
        self._scrub_last_target: float | None = None
        self._scrub_last_time: float = 0.0
        self._scrub_pending: float | None = None

    def invalidate_speed(self) -> None:
        self._in_slow = None

    def clear_cut_seek(self) -> None:
        self._skip_target = None

    def cancel_restart(self) -> None:
        self._restart_generation += 1

    def _after_restart(self, delay: int, action) -> None:
        generation = self._restart_generation
        h = self.host
        path = h.current_path

        def run() -> None:
            if generation == self._restart_generation and h.current_path == path:
                action()

        ctx = timer_ctx_of(h)
        if ctx is None:
            QTimer.singleShot(delay, run)
        else:
            QTimer.singleShot(delay, ctx, run)

    def clear_zoom_seek(self) -> None:
        self._zoom_target = None

    def reset_end_diagnostics(self) -> None:
        self._jitter.clear()
        self._jitter_logged = None

    def show_pending_navigation(self) -> None:
        if self._nav_osd:
            self.host.player.osd(self._nav_osd, 1800)
            self._nav_osd = ""

    # --- соседние файлы ----------------------------------------------------
    def neighbors(self) -> tuple[list, float]:
        """Список, по которому листаем, и позиция текущего файла в нём.

        Открыто несколько файлов — листаем их (плейлист mpv), иначе — папку.
        Если текущего файла в папке уже нет, позиция дробная (между соседями)."""
        h = self.host
        count = h.player.get("playlist-count", 0) or 0
        active_branch = getattr(getattr(h, "queue_store", None), "active_id", lambda: None)()
        if count > 1 or (active_branch is not None and count >= 1):
            return [None] * count, h.player.get("playlist-pos", 0) or 0
        if h.idle or not h.current_path or not Path(h.current_path).is_file():
            return [], 0
        cur = Path(h.current_path)
        files = folder_media(cur)
        for i, f in enumerate(files):
            if f.name.casefold() == cur.name.casefold():
                return files, i
        key = natural_key(cur.name)
        return files, sum(1 for f in files if natural_key(f.name) < key) - 0.5

    @staticmethod
    def _step_index(pos: float, step: int) -> int:
        if pos != int(pos):  # между файлами
            return int(pos + 0.5) if step > 0 else int(pos - 0.5)
        return int(pos) + step

    def _update_file_nav(self) -> None:
        h = self.host
        items, pos = self.neighbors()
        others = len(items) - (1 if pos == int(pos) else 0)
        if h.idle or others < 1:
            h.bar.set_file_nav(None, None, False)
            return

        def name(i):
            if not 0 <= i < len(items):
                return None
            if items[i] is None:  # плейлист
                return Path(h.player.get(f"playlist/{i}/filename", "") or "?").name
            return items[i].name

        h.bar.set_file_nav(name(self._step_index(pos, -1)), name(self._step_index(pos, +1)), True)

    def switch_file(self, step: int) -> None:
        """Следующий/предыдущий файл (N / P) — с вопросом о несохранённых правках."""
        h = self.host
        if h.idle:
            return
        items, pos = self.neighbors()
        target = self._step_index(pos, step)
        if not 0 <= target < len(items):
            h.player.osd("This is the last file" if step > 0 else "This is the first file")
            return
        if items[target] is None:
            h._guard(lambda: h.player.cmd("playlist-play-index", target))
            return
        path = items[target]

        def go():
            self._nav_osd = f"{path.name}   ·   {target + 1} of {len(items)}"
            h.open_files([str(path)])

        h._guard(go)

    def _fit_to_video(self, dw: int, dh: int) -> None:
        """Подгоняем окно под размер видео (до 100 % экрана в настройке, иначе до 85 % для первого запуска)."""
        h = self.host
        h._auto_fit = False
        if h.isFullScreen() or h.isMaximized() or getattr(h, "video_mini_active", False):
            return
        ratio = max(1.0, float(h.devicePixelRatioF()))
        chrome_h = max(0, h.height() - h.stack.height())
        fit_cfg = bool(getattr(h.cfg, "video_fit_window", False))
        h._programmatic_move = True
        try:
            fit_window_to_content(
                h,
                dw / ratio,
                dh / ratio,
                chrome_h=chrome_h,
                cap=1.0 if fit_cfg else 0.85,
                min_w=None if fit_cfg else 760,
                center=fit_cfg and not getattr(h, "_user_moved", False),
            )
        finally:
            h._programmatic_move = False

    # ======================================================================
    # Воспроизведение
    # ======================================================================
    def now(self) -> float:
        h = self.host
        return float(h.player.get("time-pos", 0.0) or 0.0)

    def toggle_pause(self) -> None:
        h = self.host
        self._frame_step_until = 0.0
        st = h.edit_state
        if h.idle:
            h.open_dialog()
            return
        # Видео доиграло до конца (mpv остаётся на последнем кадре) — «Play»
        # запускает его заново: с начала клипа (In), если он отмечен, иначе с нуля.
        pos = h._num(h.player.get("time-pos")) or 0.0
        zone = self._zoom_zone()
        if zone and h.player.get("pause", False) and pos >= zone[1] - 0.05:
            # Приближены к отрезку и стоим на его конце — играть отрезок заново.
            self._zoom_target = None
            self.restart_from(zone[0])
            return
        at_end = bool(h.player.get("eof-reached", False)) or (
            h.duration and pos >= h.duration - 0.1)
        if at_end and h.player.get("pause", False):
            self.restart_from(st.trim_in if st.trim_in is not None else 0.0)
            return
        h.player.toggle_pause()

    def restart_from(self, start: float) -> None:
        """«Play» после конца файла: перезапустить файл и играть с start."""
        h = self.host
        self.cancel_restart()
        h.player.seek_to(start)
        h.player.cmd("playlist-play-index", h.player.get("playlist-pos", 0) or 0)
        self._after_restart(0, lambda: self._start_playing_at(start))

    def _start_playing_at(self, start: float) -> None:
        h = self.host
        h.player.set("pause", False)
        if start > 1e-3:
            h.player.seek_to(start)
        self._after_restart(150, lambda: self._hold_play(start))

    def _hold_play(self, start: float) -> None:
        h = self.host
        if start > 1e-3 and h.now() < min(0.2, start / 2):
            h.player.seek_to(start)

    def frame_step(self, back: bool = False) -> None:
        h = self.host
        if not h.idle:
            # mpv на каждом frame-step кратковременно снимает паузу — удерживаем
            # отображаемый статус паузы, чтобы кнопка Play/Pause не мигала при зажатии.
            self._frame_step_until = time.monotonic() + 0.25
            h.bar.set_paused(True)
            h.player.frame_step(back=back)

    def change_volume(self, delta: int) -> None:
        h = self.host
        vol = max(0, min(100, int(round(h.player.get("volume", 0))) + delta))
        self.set_volume(vol)

    def seek_relative(self, seconds: float, exact: bool = True) -> None:
        h = self.host
        if h.idle:
            return
        now = time.monotonic()
        if now - self._seek_stamp > 0.6 or self._seek_path != h.current_path:
            self._seek_total = 0.0
        self._seek_path = h.current_path
        self._seek_stamp = now
        self._seek_total += seconds
        h.player.seek(seconds, exact=exact)
        self._feedback("Seek", f"{self._seek_total:+g} s")

    def _feedback(self, label: str, value: str) -> None:
        self.host.player.osd(f"{label}  {value}", 900)

    def set_volume(self, vol: int) -> None:
        h = self.host
        h.player.set("volume", vol)
        h.player.set("mute", False)
        self._feedback("Volume", f"{vol}%")

    def toggle_mute(self) -> None:
        h = self.host
        muted = not h.player.get("mute", False)
        h.player.set("mute", muted)
        self._feedback("Sound", "Muted" if muted else "On")

    def set_speed(self, speed: float) -> None:
        h = self.host
        h.base_speed = speed
        h.bar.set_speed(speed)
        self._apply_speed(h.now(), force=True)
        self._feedback("Speed", f"{speed:g}×")

    def _speed_pieces(self):
        """Кэшированные участки таймлайна в секундах исходника с учётом вырезок и рамп."""
        h = self.host
        st = h.edit_state
        key = (
            st.trim_in,
            st.trim_out,
            tuple((s.start, s.end, s.speed) for s in st.slows),
            tuple(st.cuts),
            bool(getattr(h.cfg, "ramp", True)),
            getattr(h, "duration", 0.0),
        )
        if getattr(self, "_speed_cache_key", None) == key:
            return self._speed_cache_pieces

        from ..export import Job, Segment, timeline

        S = st.trim_in or 0.0
        E = st.trim_out if st.trim_out is not None else (h.duration or 0.0)
        if E <= S or not st.slows:
            self._speed_cache_key = key
            self._speed_cache_pieces = []
            return []

        job = Job(
            src="", dst="", start=S, end=E,
            slows=[Segment(s.start, s.end, s.speed) for s in st.slows],
            cuts=list(st.cuts),
            ramp=bool(h.cfg.ramp),
            audio_index=0, fps=30.0,
        )
        pieces = [(S + p.a, S + p.b, p.keep, p.s0, p.s1) for p in timeline(job)]
        self._speed_cache_key = key
        self._speed_cache_pieces = pieces
        return pieces

    def _speed_factor(self, t: float) -> float:
        """Скорость участка в момент t (синхронизирована с export.timeline)."""
        h = self.host
        st = h.edit_state
        if not st.slows:
            return 1.0
        pieces = self._speed_pieces()
        for a, b, keep, s0, s1 in pieces:
            if not keep:
                continue
            if a <= t < b:
                if abs(s0 - s1) < 1e-4:
                    return s0
                dur = b - a
                if dur <= 1e-4:
                    return s0
                prog = max(0.0, min(1.0, (t - a) / dur))
                return s0 + (s1 - s0) * prog
        return 1.0

    def _apply_speed(self, t: float, force: bool = False) -> None:
        """Скорость mpv = выбранная пользователем × скорость участка (предпросмотр)."""
        h = self.host
        st = h.edit_state
        if h.bar.dragging:
            return
        factor = h._speed_factor(t)
        prev = self._in_slow
        at_normal = abs(factor - 1.0) < 1e-6
        was_normal = prev is not None and abs(prev - 1.0) < 1e-6
        if force or prev is None or (at_normal != was_normal) or abs(factor - prev) > 0.015:
            entering = (prev is None or was_normal) and not at_normal
            self._in_slow = factor
            h.player.set("speed", h.base_speed * factor)
            if entering:
                seg = next((s for s in st.slows if s.start <= t < s.end), None)
                if seg:
                    kind = "Slow motion" if seg.speed < 1 else "Fast forward"
                    h.player.osd(f"{kind}  {fmt_percent(seg.speed)}", 800)

    def _skip_cuts(self, t: float) -> None:
        """При просмотре перепрыгиваем вырезанные куски — как будет в клипе."""
        h = self.host
        st = h.edit_state
        if not st.cuts or h._paused or h.bar.dragging:
            self.clear_cut_seek()
            return
        for a, b in st.cuts:
            if not a <= t < b:
                continue
            now = time.monotonic()
            if self._skip_target == b and now - self._skip_requested_at < 0.15:
                return
            self._skip_target = b
            self._skip_requested_at = now
            loop_a, loop_b = h.ab
            if loop_a is not None and loop_b is not None and loop_a < a <= loop_b < b:
                target = loop_a
            elif h.duration > 0 and b >= h.duration - 0.05:
                target = max(a - h._frame(), 0.0)
                h.player.set("pause", True)
            else:
                target = min(b, h.duration) if h.duration > 0 else b
            if h.player.seek_to(target) is False:
                self.clear_cut_seek()
            return
        self.clear_cut_seek()

    def _hold_end(self, t: float) -> None:
        """При приближении к концу видео ставим паузу на последнем кадре."""
        h = self.host
        st = h.edit_state
        if h.idle or not h.duration or h._paused or h.bar.dragging:
            return
        if h.ab != (None, None) or st.zoom is not None:
            return
        count = h.player.get("playlist-count", 0) or 0
        pos = h.player.get("playlist-pos", 0) or 0
        should_hold = count <= 1 or pos >= count - 1 or h._has_unsaved()
        if should_hold and t >= h.duration - 0.02:
            h.player.set("pause", True)

    def _zoom_zone(self) -> tuple[float, float] | None:
        """Границы просмотра при «Zoom to clip»."""
        h = self.host
        st = h.edit_state
        return st.zoom_zone(h.duration)

    def _hold_zoom(self, t: float) -> None:
        """При «Zoom to clip» смотрим только отрезок."""
        h = self.host
        zone = self._zoom_zone()
        if zone is None or h.bar.dragging:
            self._zoom_target = None
            return
        start, end = zone
        target = None
        if not h._paused and (t > end + 0.05 or t >= end - 0.01):
            target = max(end - h._frame(), start)
            h.player.set("pause", True)
        elif t > end + 0.05:
            target = max(end - h._frame(), start)
        elif t < start - 0.05:
            target = start
        if target is None:
            self._zoom_target = None
        elif self._zoom_target != target:
            self._zoom_target = target
            h.player.seek_to(target)

    def _watch_end_jitter(self, t: float) -> None:
        """Диагностика и защита: у конца видео позиция скачет туда-сюда сама по себе."""
        h = self.host
        st = h.edit_state
        if h.idle or not h.duration or t < h.duration - 1.5 or h.bar.dragging:
            return
        now = time.monotonic()
        w = self._jitter
        w.append((now, t))
        while w and now - w[0][0] > 3.0:
            w.popleft()
        steps = [b[1] - a[1] for a, b in zip(w, list(w)[1:])]
        dirs = [1 if d > 0 else -1 for d in steps if abs(d) > 0.005]
        turns = sum(1 for a, b in zip(dirs, dirs[1:]) if a != b)
        if turns < 4:
            return
        p = h.player
        if self._jitter_logged != h.current_path:
            self._jitter_logged = h.current_path
            seeks = [(round(ts - now, 2), " ".join(map(str, args)), who)
                     for ts, args, who in p.recent_seeks if now - ts < 5]
            log.warning(
                "position jitter at the end of %s: dur=%.3f times=%s | seeks=%s | pause=%s "
                "eof=%s keep-open=%s speed=%s base=%s trim=%s cuts=%s zoom=%s slows=%s "
                "lavfi=%s ab=%s hwdec=%s fullscreen=%s",
                Path(h.current_path or "").name, h.duration,
                [round(x[1], 3) for x in w], seeks, p.get("pause"), p.get("eof-reached"),
                p.get("keep-open"), p.get("speed"), h.base_speed, (st.trim_in, st.trim_out),
                st.cuts, st.zoom, [(s.start, s.end, s.speed) for s in st.slows],
                h.audio_mixer.has_preview_filter, h.ab, p.get("hwdec-current"), h.isFullScreen())
        p.set("pause", True)
        count = p.get("playlist-count", 0) or 0
        pos = p.get("playlist-pos", 0) or 0
        if count > 1 and pos < count - 1 and not h._has_unsaved():
            self.switch_file(+1)
        else:
            p.seek_to(max(h.duration - h._frame(), 0.0))

    def step_speed(self, direction: int) -> None:
        h = self.host
        cur = h.base_speed
        if direction > 0:
            nxt = next((s for s in SPEEDS if s > cur + 1e-6), SPEEDS[-1])
        else:
            nxt = next((s for s in reversed(SPEEDS) if s < cur - 1e-6), SPEEDS[0])
        self.set_speed(nxt)

    def ab_loop(self) -> None:
        h = self.host
        if h.idle:
            return
        a, b = h.ab
        h.player.ab_loop()
        pos = fmt_time(h.now(), ms=True)
        if a is None:
            h.player.osd(f"Point A  {pos}")
        elif b is None:
            h.player.osd(f"A–B loop on  (B {pos})")
        else:
            h.player.osd("A–B loop off")

    def screenshot(self) -> None:
        h = self.host
        if h.idle:
            return
        if h.player.screenshot():
            h.player.osd(f"Screenshot saved  ·  {h.cfg.screenshots_path().name}")
        else:
            h.player.osd("Couldn’t save screenshot")

    def copy_frame(self) -> None:
        from PySide6.QtWidgets import QApplication

        h = self.host
        if h.idle:
            return
        img = h.player.screenshot_image()
        clipboard = QApplication.clipboard()
        if img is not None and not img.isNull() and clipboard is not None:
            clipboard.setImage(img)
            h.player.osd("Frame copied to clipboard")
        else:
            h.player.osd("Couldn’t copy frame")

    # ======================================================================
    # Перемотка и плавный скраббинг
    # ======================================================================
    def _ensure_scrub_timer(self) -> QTimer:
        if self._scrub_timer is None:
            ctx = timer_ctx_of(self.host)
            self._scrub_timer = QTimer(ctx) if ctx is not None else QTimer()
            self._scrub_timer.setSingleShot(True)
            self._scrub_timer.setInterval(0)
            self._scrub_timer.timeout.connect(self._on_scrub_timeout)
        return self._scrub_timer

    def on_seek_pressed(self, seconds: float) -> None:
        h = self.host
        self.cancel_restart()
        if self._scrub_timer is not None:
            self._scrub_timer.stop()
        self._scrub_dragging = False
        self._scrub_paused = False
        self._scrub_was_playing = not bool(h.player.get("pause", False)) and not h.idle
        self._scrub_last_target = seconds
        self._scrub_last_time = time.monotonic()
        self._scrub_pending = None
        self.clear_cut_seek()
        h.player.seek_to(seconds, fast=False)

    def on_seek_dragged(self, seconds: float) -> None:
        h = self.host
        self.clear_cut_seek()
        if not self._scrub_dragging:
            self._scrub_dragging = True
            if self._scrub_was_playing and not self._scrub_paused:
                self._scrub_paused = True
                h.player.set("pause", True)

        self._scrub_pending = seconds
        now = time.monotonic()
        elapsed = now - self._scrub_last_time
        timer = self._ensure_scrub_timer()
        if elapsed >= 0.035:
            timer.stop()
            self._dispatch_scrub_seek(seconds)
        elif not timer.isActive():
            rem_ms = int(max((0.035 - elapsed) * 1000, 1))
            timer.start(rem_ms)

    def _on_scrub_timeout(self) -> None:
        if self._scrub_pending is not None:
            t = self._scrub_pending
            self._scrub_pending = None
            self._dispatch_scrub_seek(t)

    def _dispatch_scrub_seek(self, seconds: float) -> None:
        self.clear_cut_seek()
        self._scrub_last_time = time.monotonic()
        self._scrub_last_target = seconds
        self.host.player.seek_to(seconds, fast=False)

    def on_seek_released(self, seconds: float) -> None:
        if self._scrub_timer is not None:
            self._scrub_timer.stop()
        self._scrub_pending = None

        if self._scrub_last_target is None or abs(self._scrub_last_target - seconds) > 0.005:
            self._dispatch_scrub_seek(seconds)

        if self._scrub_paused:
            self.host.player.set("pause", False)

        self._scrub_dragging = False
        self._scrub_paused = False

    def reset_scrub(self) -> None:
        if self._scrub_timer is not None:
            self._scrub_timer.stop()
        self._scrub_dragging = False
        self._scrub_paused = False
        self._scrub_pending = None
        self._scrub_last_target = None
