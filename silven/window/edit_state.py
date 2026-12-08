"""Чистая модель состояния монтажа (без Qt и зависимости от MainWindow)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Literal, NamedTuple

from ..export.model import Segment
from ..join import Insert

class Snapshot(NamedTuple):
    trim_in: float | None
    trim_out: float | None
    slows: list[Segment]
    crop: tuple[int, int, int, int] | None
    cuts: list[tuple[float, float]]
    rotate: int
    hflip: bool
    inserts: list[Insert]
    zoom: tuple[float, float] | None


def merge_cuts(cuts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Вырезки по порядку; пересекающиеся и касающиеся — одним куском."""
    merged: list[tuple[float, float]] = []
    for a, b in sorted(cuts):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


@dataclass
class EditState:
    """Состояние правок текущего видео и стек отмены (Ctrl+Z).

    Важно: параметры сохранения (``mute_export``, ``audio_clean``, ``custom``)
    не входят в ``snapshot()`` и не считаются правками в ``has_edits()``.
    """

    MAX_HISTORY: ClassVar[int] = 100

    trim_in: float | None = None
    trim_out: float | None = None
    slows: list[Segment] = field(default_factory=list)
    pending_slow: float | None = None
    cuts: list[tuple[float, float]] = field(default_factory=list)
    pending_cut: float | None = None
    inserts: list[Insert] = field(default_factory=list)
    crop: tuple[int, int, int, int] | None = None
    rotate: int = 0
    hflip: bool = False
    zoom: tuple[float, float] | None = None
    mute_export: bool = False
    history: list[Snapshot] = field(default_factory=list)
    saved_snapshot: Snapshot | None = None
    nudge_mark: str | None = None

    # --- снимки и история -------------------------------------------------
    def snapshot(self) -> Snapshot:
        """Снимок правок; ``zoom`` идёт последним как состояние вида (см. ``has_unsaved``)."""
        return Snapshot(
            self.trim_in,
            self.trim_out,
            [Segment(s.start, s.end, s.speed) for s in self.slows],
            self.crop,
            list(self.cuts),
            self.rotate,
            self.hflip,
            list(self.inserts),
            self.zoom,
        )

    def remember(self) -> None:
        """Запомнить текущее состояние перед изменением (для Ctrl+Z)."""
        self.history.append(self.snapshot())
        del self.history[:-self.MAX_HISTORY]

    def begin_edit(self) -> None:
        """Зафиксировать точку истории и завершить серию покадрового сдвига точки."""
        self.nudge_mark = None
        self.remember()

    def restore(self, snap: Snapshot) -> None:
        """Восстановить состояние правок из снимка."""
        trim_in, trim_out, slows, crop, cuts, rotate, hflip, inserts, zoom = snap
        self.trim_in = trim_in
        self.trim_out = trim_out
        self.slows = [Segment(s.start, s.end, s.speed) for s in slows]
        self.crop = crop
        self.cuts = list(cuts)
        self.rotate = rotate
        self.hflip = hflip
        self.inserts = list(inserts)
        self.zoom = zoom
        self.pending_slow = None
        self.pending_cut = None
        self.nudge_mark = None

    def undo(self) -> Literal["pending_cancelled", "undone"] | None:
        """Отменить незавершённую отметку X/Z или откатить последний снимок истории."""
        if self.pending_slow is not None or self.pending_cut is not None:
            self.pending_slow = None
            self.pending_cut = None
            return "pending_cancelled"
        self.nudge_mark = None
        if not self.history:
            return None
        self.restore(self.history.pop())
        return "undone"

    def revert_all(self, *, cropping: bool = False) -> bool:
        """Сбросить все правки с сохранением точки отката в истории."""
        if not self.has_edits() and not self.has_pending() and not cropping:
            return False
        self.remember()
        self.restore(Snapshot(None, None, [], None, [], 0, False, [], None))
        return True

    def reset(self) -> None:
        """Полный сброс состояния под новый файл (включая историю и снимок сохранения)."""
        self.trim_in = None
        self.trim_out = None
        self.pending_slow = None
        self.pending_cut = None
        self.slows = []
        self.cuts = []
        self.inserts = []
        self.history = []
        self.saved_snapshot = None
        self.nudge_mark = None
        self.zoom = None
        self.mute_export = False
        self.rotate = 0
        self.hflip = False
        self.crop = None

    def reset_file_specific(self) -> None:
        """Сбросить привязанные к файлу параметры, не входящие в историю правок."""
        self.mute_export = False

    # --- проверки состояния -----------------------------------------------
    def has_edits(self) -> bool:
        """Есть ли хотя бы одна правка самого видео (без mute_export/audio_clean/custom)."""
        return (
            self.trim_in is not None
            or self.trim_out is not None
            or bool(self.slows)
            or self.crop is not None
            or bool(self.cuts)
            or bool(self.rotate)
            or self.hflip
            or bool(self.inserts)
        )

    def has_pending(self) -> bool:
        """Есть ли незавершённая вторая точка выреза (X) или участка скорости (Z)."""
        return self.pending_slow is not None or self.pending_cut is not None

    def has_unsaved(self) -> bool:
        """Есть ли правки, ещё не отражённые в ``saved_snapshot`` (без учёта ``zoom``)."""
        return self.has_edits() and not self.matches_saved_edits(self.saved_snapshot)

    def matches_saved_edits(self, snapshot: Snapshot | None) -> bool:
        """Compare exportable edits, ignoring preview zoom."""
        return snapshot is not None and self.snapshot()[:-1] == snapshot[:-1]

    def mark_saved(self, snapshot: Snapshot | None = None) -> None:
        """Зафиксировать текущие правки как сохранённые."""
        self.saved_snapshot = self.snapshot() if snapshot is None else snapshot

    def unsaved_summary(self) -> list[str]:
        """Короткий список несохранённых правок для диалога подтверждения."""
        parts: list[str] = []
        if self.trim_in is not None or self.trim_out is not None:
            parts.append("trim")
        if self.slows:
            parts.append(f"{len(self.slows)} speed segment(s)")
        if self.cuts:
            parts.append(f"{len(self.cuts)} cut part(s)")
        if self.crop:
            parts.append("crop")
        if self.rotate or self.hflip:
            parts.append("rotation")
        if self.inserts:
            parts.append(f"{len(self.inserts)} insert(s)")
        return parts

    # --- математика таймлайна и обрезки -----------------------------------
    def clip_range(self, duration: float) -> tuple[float, float]:
        """Текущий отрезок [In, Out] с подстановкой краёв видео."""
        a = self.trim_in if self.trim_in is not None else 0.0
        b = self.trim_out if self.trim_out is not None else duration
        return a, b

    @staticmethod
    def norm_in(t: float | None, duration: float = 0.0) -> float | None:
        """In в самом начале видео считается незаданным (None)."""
        del duration
        return None if t is None or t <= 1e-3 else t

    @staticmethod
    def norm_out(t: float | None, duration: float) -> float | None:
        """Out в самом конце видео считается незаданным (None)."""
        return None if t is None or t >= duration - 1e-3 else t

    def zoom_mode(self, idle: bool, duration: float) -> str:
        """Режим кнопки приближения полосы: ``'off'``, ``'in'``, ``'deeper'`` или ``'out'``."""
        if idle or not duration:
            return "off"
        a, b = self.clip_range(duration)
        full = a <= 0.001 and b >= duration - 0.001
        if self.zoom is None:
            return "off" if full else "in"
        za, zb = self.zoom
        return "deeper" if (a > za + 0.001 or b < zb - 0.001) else "out"

    def sync_zoom(self, duration: float) -> bool:
        """Подогнать ``zoom`` под отрезок In–Out; возвращает True, если ``zoom`` изменился."""
        if self.zoom is None:
            return False
        a, b = self.clip_range(duration)
        if a <= 1e-3 and b >= duration - 1e-3:
            new_zoom = None
        else:
            new_zoom = (min(self.zoom[0], a), max(self.zoom[1], b))
        if new_zoom != self.zoom:
            self.zoom = new_zoom
            return True
        return False

    def zoom_zone(self, duration: float) -> tuple[float, float] | None:
        """Границы просмотра при активном приближении полосы."""
        if self.zoom is None:
            return None
        a, b = self.clip_range(duration)
        start, end = max(self.zoom[0], a), min(self.zoom[1], b)
        return (start, end) if end > start else None

    def nudge(self, which: str, step: int, duration: float, frame: float) -> tuple[bool, float, str]:
        """Сдвинуть точку In/Out на ``step`` кадров; возвращает ``(изменилось, новая_позиция, blocked)``."""
        a, b = self.clip_range(duration)
        if which == "in":
            cur, new = a, min(max(a + step * frame, 0.0), max(0.0, b - frame))
            blocked = "In can’t go past Out" if step > 0 else ""
        else:
            cur, new = b, max(min(b + step * frame, duration), min(duration, a + frame))
            blocked = "Out can’t go before In" if step < 0 else ""
        if abs(new - cur) > 1e-6:
            if self.nudge_mark != which:
                self.remember()
            if which == "in":
                self.trim_in = self.norm_in(new, duration)
            else:
                self.trim_out = self.norm_out(new, duration)
            self.nudge_mark = which
            return True, new, ""
        return False, new, blocked

    # --- операции над вырезками, скоростью, вставками и кадром ------------
    def add_cut(self, a: float, b: float) -> None:
        self.begin_edit()
        self.cuts = merge_cuts([(a, b)] + list(self.cuts))

    def remove_cut(self, index: int) -> bool:
        if not 0 <= index < len(self.cuts):
            return False
        self.begin_edit()
        del self.cuts[index]
        return True

    def clear_cuts(self) -> bool:
        if not self.cuts:
            return False
        self.begin_edit()
        self.cuts = []
        return True

    def add_slow(self, a: float, b: float, speed: float) -> None:
        """Добавить участок скорости, вырезав перекрытия у прежних участков."""
        kept: list[Segment] = []
        for s in self.slows:
            if s.end <= a or s.start >= b:
                kept.append(s)
                continue
            if s.start < a:
                kept.append(Segment(s.start, a, s.speed))
            if s.end > b:
                kept.append(Segment(b, s.end, s.speed))
        kept.append(Segment(a, b, speed))
        self.slows = sorted(kept, key=lambda s: s.start)

    def set_segment_speed(self, index: int, speed: float) -> bool:
        if not 0 <= index < len(self.slows):
            return False
        self.begin_edit()
        self.slows[index].speed = speed
        return True

    def remove_segment(self, index: int) -> bool:
        if not 0 <= index < len(self.slows):
            return False
        self.begin_edit()
        del self.slows[index]
        return True

    def clear_slows(self) -> bool:
        had = bool(self.slows)
        if had:
            self.begin_edit()
        self.slows = []
        self.pending_slow = None
        return had

    def add_insert(self, ins: Insert) -> None:
        self.begin_edit()
        self.inserts = sorted(self.inserts + [ins], key=lambda i: i.at)

    def replace_insert(self, index: int, ins: Insert) -> bool:
        if not 0 <= index < len(self.inserts) or ins == self.inserts[index]:
            return False
        self.begin_edit()
        self.inserts[index] = ins
        return True

    def remove_insert(self, index: int) -> bool:
        if not 0 <= index < len(self.inserts):
            return False
        self.begin_edit()
        del self.inserts[index]
        return True

    def clear_inserts(self) -> bool:
        if not self.inserts:
            return False
        self.begin_edit()
        self.inserts = []
        return True

    def rotate_cw(self) -> int:
        self.begin_edit()
        self.rotate = (self.rotate + 90) % 360
        return self.rotate

    def toggle_hflip(self) -> bool:
        self.begin_edit()
        self.hflip = not self.hflip
        return self.hflip

    def apply_crop(self, new_crop: tuple[int, int, int, int] | None) -> bool:
        if new_crop == self.crop:
            return False
        self.begin_edit()
        self.crop = new_crop
        return True

    def reset_crop(self) -> bool:
        if self.crop is None and not self.rotate and not self.hflip:
            return False
        self.begin_edit()
        self.crop = None
        self.rotate = 0
        self.hflip = False
        return True
