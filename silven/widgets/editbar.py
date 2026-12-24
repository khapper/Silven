"""Панель монтажа: карточки обрезки, скорости, кадра и экспорта."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QPainter,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLayout,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedLayout,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetItem,
)

from .. import theme
from .common import SIDE_MARGIN, fmt_time, set_prop
from .editcards import (
    ROW_H,
    CropCard,
    EditCard,
    ElidedLabel,
    ExportCard,
    MixRow,
    SpeedCard,
    TargetSizeWidget,
    Thumb,
    TrimCard,
    btn,
    parse_size_input,
    same_width,
    short_target,
)

__all__ = [
    "ROW_H",
    "CardFlow",
    "CropCard",
    "EditBar",
    "EditCard",
    "ElidedLabel",
    "ExportCard",
    "MixRow",
    "Notice",
    "SpeedCard",
    "StatusIcon",
    "TargetSizeWidget",
    "Thumb",
    "TrimCard",
    "parse_size_input",
    "same_width",
    "short_target",
]


# ==========================================================================
# Раскладка карточек в ряд с переносом строк (CardFlow)
# ==========================================================================
class CardFlow(QLayout):
    """Карточки в ряд; если окно узкое — переносятся на следующую строку.
    Лишняя ширина в строке делится между карточками пропорционально stretch."""

    def __init__(self, parent=None, spacing: int = 10):
        super().__init__(parent)
        self._items: list[tuple] = []  # (QLayoutItem, stretch)
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addWidget(self, w: QWidget, stretch: int = 0):
        self.addChildWidget(w)
        self._items.append((QWidgetItem(w), stretch))
        self.invalidate()

    def addItem(self, item):
        self._items.append((item, 0))

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i][0] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i)[0] if 0 <= i < len(self._items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._layout(QRect(0, 0, width, 0), apply=False)

    def sizeHint(self):
        w = sum(i.sizeHint().width() for i, _ in self._items) + self._spacing * max(len(self._items) - 1, 0)
        h = max((i.sizeHint().height() for i, _ in self._items), default=0)
        return QSize(w, h)

    def minimumSize(self):
        # Высоту при заданной ширине даёт heightForWidth; здесь — только самая узкая
        # раскладка по ширине и высота одной строки. Иначе Qt растягивает окно-панель
        # (полноэкранный режим) до высоты «все карточки в столбик» — вниз за экран.
        w = max((i.minimumSize().width() for i, _ in self._items), default=0)
        cur = self.geometry().width()
        if cur > 0:  # известна ширина — столько, сколько реально займут ряды карточек
            return QSize(w, self.heightForWidth(max(cur, w)))
        h = max((i.minimumSize().height() for i, _ in self._items), default=0)
        return QSize(w, h)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, apply=True)

    def _layout(self, rect: QRect, apply: bool) -> int:
        visible = [(i, st) for i, st in self._items if not i.isEmpty()]
        rows, row, used = [], [], 0
        for item, st in visible:
            w = item.sizeHint().width()
            if row and used + self._spacing + w > rect.width():
                rows.append(row)
                row, used = [], 0
            used += (self._spacing if row else 0) + w
            row.append((item, st))
        if row:
            rows.append(row)
        y = rect.y()
        for r in rows:
            widths = [i.sizeHint().width() for i, _ in r]
            height = max(i.sizeHint().height() for i, _ in r)
            extra = rect.width() - sum(widths) - self._spacing * (len(r) - 1)
            total_st = sum(st for _, st in r)
            if extra > 0:
                if total_st:
                    widths = [w + extra * st // total_st for w, (_, st) in zip(widths, r)]
                else:
                    widths[-1] += extra
            x = rect.x()
            for (item, _), w in zip(r, widths):
                if apply:
                    item.setGeometry(QRect(x, y, w, height))
                x += w + self._spacing
            y += height + self._spacing
        return y - rect.y() - (self._spacing if rows else 0)


# ==========================================================================
# Уведомления и индикаторы статуса (StatusIcon, Notice)
# ==========================================================================
class StatusIcon(QWidget):
    """Значок уведомления: крутящаяся дуга (идёт работа), ✓ (готово), ! (ошибка), i (инфо)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(26, 26)
        self.kind = "busy"
        self._angle = 0
        from PySide6.QtCore import QTimer

        self._timer = QTimer(self, interval=16)
        self._timer.timeout.connect(self._tick)

    def set_kind(self, kind: str):
        self.kind = kind
        if kind == "busy" and self.isVisible():
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self.kind == "busy":
            self._timer.start()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _tick(self):
        self._angle = (self._angle + 6) % 360
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(3, 3, 20, 20)
        if self.kind == "busy":
            p.setPen(QPen(QColor(255, 255, 255, 40), 2.5))
            p.drawEllipse(r)
            p.setPen(QPen(QColor(theme.ACCENT), 2.5, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(r, -self._angle * 16, 100 * 16)
        else:
            color = {"done": theme.SUCCESS, "error": theme.DANGER}.get(self.kind, theme.SECONDARY)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(color))
            p.drawEllipse(r)
            p.setPen(QPen(QColor("#ffffff" if self.kind != "info" else "#1c1c1e"), 2.2,
                          Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            if self.kind == "done":
                p.drawPolyline(QPolygonF([QPointF(8.5, 13.2), QPointF(11.8, 16.4), QPointF(17.6, 9.8)]))
            elif self.kind == "error":
                p.drawLine(QPointF(13, 8), QPointF(13, 14))
                p.drawPoint(QPointF(13, 17.6))
            else:
                p.drawLine(QPointF(13, 12), QPointF(13, 17.5))
                p.drawPoint(QPointF(13, 8.6))
        p.end()


class _NoticeLabel(ElidedLabel):
    """Подпись в Notice: занимает ровно ширину текста без разрывов, при тесноте обрезается."""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)

    def minimumSizeHint(self) -> QSize:
        sh = super().sizeHint()
        return QSize(min(self.minimumWidth(), sh.width()), sh.height())


class Notice(QFrame):
    """Плашка-уведомление о работе: значок, заголовок, подробности, прогресс, действия."""

    stop = Signal()
    reveal = Signal()
    active = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Notice")
        self.icon = StatusIcon()
        self.title = _NoticeLabel("")
        self.title.setObjectName("NoticeTitle")
        self.detail = _NoticeLabel("")
        self.detail.setObjectName("NoticeDetail")
        self.bar = QProgressBar(textVisible=False, maximum=1000)
        self.bar.setFixedHeight(6)
        self.bar.setMinimumWidth(96)
        self.bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.stop_btn = QPushButton("Stop", objectName="NoticeButton")
        self.reveal_btn = QPushButton("Show in Folder", objectName="NoticeButton")
        self.close_btn = QToolButton(text="✕", objectName="NoticeClose")
        for b in (self.stop_btn, self.reveal_btn, self.close_btn):
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
        self.stop_btn.clicked.connect(self.stop)
        self.reveal_btn.clicked.connect(self.reveal)
        self.close_btn.clicked.connect(self.dismiss)
        self.close_btn.setToolTip("Dismiss")

        h = self._layout = QHBoxLayout(self)
        h.setContentsMargins(10, 2, 8, 2)
        h.setSpacing(10)
        h.addWidget(self.icon)
        h.addWidget(self.title)
        h.addWidget(self.detail)
        h.addWidget(self.bar, 1)
        h.addWidget(self.stop_btn, 0, Qt.AlignVCenter)
        h.addWidget(self.reveal_btn, 0, Qt.AlignVCenter)
        h.addWidget(self.close_btn, 0, Qt.AlignVCenter)

        from PySide6.QtCore import QElapsedTimer, QTimer

        self._clock = QElapsedTimer()
        self._passes = 1
        self._hide_timer = QTimer(self, singleShot=True)
        self._hide_timer.timeout.connect(self.dismiss)
        self._sync_stretch()

    def _sync_stretch(self):
        bar_on = not self.bar.isHidden()
        detail_on = not bar_on and not self.detail.isHidden()
        title_on = not bar_on and not detail_on
        self.title.setSizePolicy(
            QSizePolicy.Preferred if title_on else QSizePolicy.Maximum,
            QSizePolicy.Preferred,
        )
        self.detail.setSizePolicy(
            QSizePolicy.Preferred if detail_on else QSizePolicy.Maximum,
            QSizePolicy.Preferred,
        )
        self._layout.setStretchFactor(self.title, int(title_on))
        self._layout.setStretchFactor(self.detail, int(detail_on))
        self._layout.setStretchFactor(self.bar, int(bar_on))

    def dismiss(self):
        self._hide_timer.stop()
        self.active.emit(False)

    def busy(self, title: str, passes: int = 1, indeterminate: bool = False):
        self._hide_timer.stop()
        self._passes = max(1, passes)
        self._clock.start()
        self.icon.set_kind("busy")
        self.title.setText(title)
        self.detail.setText("Starting…" if not indeterminate else "")
        self.detail.setVisible(not indeterminate)
        self.bar.setVisible(not indeterminate)
        self.bar.setValue(0)
        self.stop_btn.setVisible(not indeterminate)
        self.reveal_btn.hide()
        self.close_btn.hide()
        self._sync_stretch()
        self.active.emit(True)

    def progress(self, f: float):
        f = min(max(f, 0.0), 1.0)
        self.bar.setValue(int(f * 1000))
        parts = []
        if self._passes > 1:
            parts.append(f"Pass {min(int(f * self._passes) + 1, self._passes)} of {self._passes}")
        parts.append(f"{f * 100:.0f}%")
        elapsed = self._clock.elapsed() / 1000
        if f > 0.03 and elapsed > 1.5:
            left = elapsed * (1 - f) / f
            parts.append(f"about {fmt_time(left)} left" if left >= 1 else "almost done")
        self.detail.setText(" · ".join(parts))

    def finish(self, kind: str, title: str, detail: str = "", can_reveal: bool = False,
               auto_hide_ms: int = 0):
        self._hide_timer.stop()
        self.icon.set_kind(kind)
        self.title.setText(title)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        self.bar.hide()
        self.stop_btn.hide()
        self.reveal_btn.setVisible(can_reveal)
        self.close_btn.show()
        self._sync_stretch()
        set_prop(self, "kind", kind)
        self.active.emit(True)
        if auto_hide_ms:
            self._hide_timer.start(auto_hide_ms)


# ==========================================================================
# Главная панель монтажа (EditBar)
# ==========================================================================
class EditBar(QWidget):
    """Шапка (сводка + отмена) · карточки Обрезка · Скорость · Кадр · Сохранение ·
    строка состояния (появляется, когда есть что сказать)."""

    set_in = Signal()
    zoom = Signal()                   # «рабочая область» полосы = отрезок обрезки
    set_out = Signal()
    nudge = Signal(str, int)          # ("in"/"out", ±1 кадр)
    jump_to = Signal(float)
    cut_mark = Signal()
    cut_remove = Signal(int)
    clear_cuts = Signal()
    slow_mark = Signal()
    segment_speed = Signal(int, float)
    segment_remove = Signal(int)
    clear_slows = Signal()
    ramp_changed = Signal(bool)
    crop_toggle = Signal()
    crop_ratio = Signal(object)
    crop_reset = Signal()
    rotate = Signal()
    flip = Signal()
    format_changed = Signal(str)
    target_changed = Signal(object)   # МБ или None
    mute_changed = Signal(bool)
    audio_mode_changed = Signal(str)  # one / all / mix — для файлов с несколькими дорожками
    mix_changed = Signal(int, bool, float)  # микшер: дорожка, включена, громкость
    solo_changed = Signal(object)           # слушать только дорожку N (None — смесь)
    clean_changed = Signal(int, bool)       # очистка голоса на дорожке
    custom_requested = Signal()             # «Custom…» — окно со всеми параметрами
    join_add = Signal()                     # кусок в склейку (или обновить открытый кусок)
    join_open = Signal()                    # окно склейки
    insert_media = Signal()                 # вставить фото / видео в точке плеера
    insert_remove = Signal(int)             # убрать вставку N
    insert_look = Signal(int)               # переход и поля вставки N
    clear_inserts = Signal()
    custom_reset = Signal()                 # вернуть параметры из настроек
    undo = Signal()
    revert_all = Signal()
    save_copy = Signal()
    replace_original = Signal()
    cancel_export = Signal()
    reveal_last = Signal()
    ffmpeg_terminal = Signal()

    FORMATS = ExportCard.FORMATS
    AUDIO_MODES = ExportCard.AUDIO_MODES
    TARGETS = ExportCard.TARGETS

    def __init__(self, speeds: list[float], ratios: list[tuple], parent=None):
        super().__init__(parent)
        self.setObjectName("EditBar")
        self.setAttribute(Qt.WA_StyledBackground)  # фон-плашка в режиме «стекла»

        # Карточки монтажа
        self.trim_card = TrimCard(self)
        self.speed_card = SpeedCard(speeds, self)
        self.crop_card = CropCard(ratios, self)
        self.export_card = ExportCard(self)

        # Проброс сигналов от карточек наружу
        self._wire_signals()

        # ===== Шапка: сводка и отмена ========================================
        self.summary = ElidedLabel("")
        self.summary.setObjectName("Summary")
        self.terminal_btn = btn("ffmpeg ›_", "Open a console with ffmpeg to type your own command; "
                                "the open video is in %IN% (Ctrl+T)", self.ffmpeg_terminal, "HeaderLink")
        self.undo_btn = btn("↶  Undo", "Undo the last change (Ctrl+Z)", self.undo, "HeaderLink")
        self.revert_btn = btn("Reset All", "Remove all edits (Delete)", self.revert_all, "HeaderDanger")
        header = QHBoxLayout()
        header.setContentsMargins(4, 0, 2, 0)
        header.setSpacing(14)
        self.join_link = btn("Join", "Join several clips, files and photos into one "
                             "(Ctrl+Shift+J)", self.join_open, "HeaderLink")
        header.addWidget(self.summary, 1)
        header.addWidget(self.join_link)
        header.addWidget(self.terminal_btn)
        header.addWidget(self.undo_btn)
        header.addWidget(self.revert_btn)

        # ===== Уведомление о работе (вместо шапки) ===========================
        self.notice = Notice()
        self.notice.stop.connect(self.cancel_export)
        self.notice.reveal.connect(self.reveal_last)

        cards = CardFlow(spacing=10)
        cards.addWidget(self.trim_card, 3)
        cards.addWidget(self.speed_card, 2)
        cards.addWidget(self.crop_card, 2)
        cards.addWidget(self.export_card, 0)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(SIDE_MARGIN, 10, SIDE_MARGIN, 6)
        lay.setSpacing(8)
        heading = QWidget()
        heading.setLayout(header)
        pages = QStackedLayout()
        pages.addWidget(heading)
        pages.addWidget(self.notice)
        self.notice.setFixedHeight(36)
        self.notice.active.connect(lambda active: pages.setCurrentIndex(int(active)))
        lay.addLayout(pages)
        lay.addLayout(cards)

        self.set_trim(None, None, 0)
        self.set_cuts([], False)
        self.set_slows([])
        self.set_crop(None, False)
        self.set_history(False, False)
        self.set_slow_speed(0.5)
        self.set_export(fmt="mp4", target=None, mute=False, ramp=True)
        self.hide_status()

    def _wire_signals(self):
        connections = (
            (self.trim_card, (
                "set_in", "set_out", "zoom", "nudge", "jump_to",
                "cut_mark", "cut_remove", "clear_cuts",
                "insert_media", "insert_remove", "insert_look", "clear_inserts",
                "join_add",
            )),
            (self.speed_card, (
                "slow_mark", "segment_speed", "segment_remove",
                "clear_slows", "ramp_changed", "jump_to",
            )),
            (self.crop_card, (
                "crop_toggle", "crop_ratio", "crop_reset", "rotate", "flip",
            )),
            (self.export_card, (
                "format_changed", "target_changed", "mute_changed",
                "audio_mode_changed", "mix_changed", "solo_changed", "clean_changed",
                "custom_requested", "custom_reset", "save_copy", "replace_original",
            )),
        )
        for card, names in connections:
            for name in names:
                getattr(card, name).connect(getattr(self, name))

    # --- методы управления состоянием ---------------------------------------
    def set_join(self, count: int, editing: bool):
        """Сколько кусков в склейке; editing — открыт кусок из склейки (кнопка обновляет его)."""
        self.join_link.setText(f"Join · {count}" if count else "Join")
        self.trim_card.set_join(count, editing)

    def set_custom(self, label: str):
        """Действует Custom (label — подпись для кнопки) или нет ("")."""
        self.export_card.set_custom(label)

    def set_slow_speed(self, sp: float):
        self.speed_card.set_slow_speed(sp)

    def current_slow_speed(self) -> float:
        return self.speed_card.current_slow_speed()

    def set_trim(self, t_in: float | None, t_out: float | None, duration: float):
        self.trim_card.set_trim(t_in, t_out, duration)

    # --- публичный API выбора параметров и доступа к элементам --------------
    def select_target(self, mb: float | None) -> None:
        """Выбрать целевой размер файла (МБ или None/0 для оригинала)."""
        val = float(mb) if (mb and float(mb) > 0) else None
        self.export_card.target_box.set_custom("")
        self.export_card.target_box.set_target(val)
        self.target_changed.emit(val)

    def target_choice(self) -> float | None:
        """Текущий выбранный лимит размера в МБ (или None)."""
        return self.export_card.target_box.target_mb()

    def target_text(self) -> str:
        """Текущая подпись кнопки целевого размера."""
        return self.export_card.target_box.btn.text()

    def reset_custom(self) -> None:
        """Сбросить пользовательские параметры экспорта к настройкам."""
        self.export_card.reset_custom_act.trigger()

    def can_reset_custom(self) -> bool:
        """Доступен ли сброс пользовательских параметров экспорта."""
        return self.export_card.reset_custom_act.isVisible()

    def formats(self) -> list[str]:
        """Доступные форматы экспорта."""
        return self.export_card.formats()

    def select_format(self, fmt: str) -> bool:
        """Выбрать формат экспорта (mp4 / gif / mp3)."""
        return self.export_card.select_format(fmt)

    def audio_modes(self) -> list[str]:
        """Доступные режимы звуковых дорожек."""
        return self.export_card.audio_modes()

    def select_audio_mode(self, mode: str) -> bool:
        """Выбрать режим звуковых дорожек (one / all / mix)."""
        return self.export_card.select_audio_mode(mode)

    def mix_rows(self) -> list[MixRow]:
        """Строки микшера звуковых дорожек."""
        return self.export_card.mix_rows()

    def crop_ratios(self) -> list:
        """Доступные значения соотношения сторон кадрирования."""
        return self.crop_card.ratios()

    def select_crop_ratio(self, ratio) -> bool:
        """Выбрать соотношение сторон кадрирования."""
        return self.crop_card.select_ratio(ratio)

    def jump_to_trim(self, which: str | int) -> None:
        """Перейти к точке обрезки ('in'/0 или 'out'/1)."""
        self.trim_card.jump_to_point(which)

    def insert_button(self) -> QPushButton:
        """Кнопка меню вставки медиа (для привязки контекстного меню)."""
        return self.trim_card.insert_btn

    def set_zoom(self, mode: str):
        self.trim_card.set_zoom(mode)

    def set_thumb(self, slot: str, img: QImage | None):
        if slot in ("in", "out"):
            self.trim_card.set_thumb(slot, img)
        elif slot == "crop":
            self.crop_card.set_thumb(img)

    def set_cuts(self, cuts: list[tuple[float, float]], pending: bool):
        self.trim_card.set_cuts(cuts, pending)

    def set_inserts(self, inserts: list):
        self.trim_card.set_inserts(inserts)

    def set_pending(self, pending: bool):
        self.speed_card.set_pending(pending)

    def set_slows(self, segments: list):
        self.speed_card.set_slows(segments)

    def set_crop(self, crop, editing: bool, rotate: int = 0, hflip: bool = False,
                 norm=None, size: tuple[int, int] | None = None):
        self.crop_card.set_crop(crop, editing, rotate, hflip, norm, size)

    def set_export(self, fmt: str | None = None, target="keep", mute: bool | None = None,
                   ramp: bool | None = None):
        self.export_card.set_export(fmt=fmt, target=target, mute=mute)
        if ramp is not None:
            self.speed_card.set_ramp(ramp)

    def set_audio(self, count: int | None = None, mode: str | None = None,
                  fmt: str | None = None, mute: bool | None = None):
        self.export_card.set_audio(count=count, mode=mode, fmt=fmt, mute=mute)

    def set_mix(self, labels: list[str], levels: list[tuple[bool, float]], solo: int | None,
                clean: list[bool] | None = None):
        self.export_card.set_mix(labels, levels, solo, clean)

    def set_summary(self, text: str):
        self.summary.setText(text)

    def set_history(self, can_undo: bool, has_changes: bool):
        self.undo_btn.setEnabled(can_undo)
        self.revert_btn.setEnabled(has_changes)

    # --- уведомления ----------------------------------------------------------
    def notice_busy(self, title: str, passes: int = 1, indeterminate: bool = False):
        self.export_card.set_busy(True)
        self.notice.busy(title, passes, indeterminate)

    def set_progress(self, f: float):
        self.notice.progress(f)

    def notice_done(self, title: str, detail: str = "", can_reveal: bool = False):
        self.export_card.set_busy(False)
        self.notice.finish("done", title, detail, can_reveal, auto_hide_ms=15000)

    def notice_error(self, title: str, detail: str = ""):
        self.export_card.set_busy(False)
        self.notice.finish("error", title, detail)

    def notice_info(self, title: str, detail: str = ""):
        self.export_card.set_busy(False)
        self.notice.finish("info", title, detail, auto_hide_ms=6000)

    def hide_status(self):
        self.notice.dismiss()
