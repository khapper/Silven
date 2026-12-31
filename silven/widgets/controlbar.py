"""Панель управления воспроизведением (как в QuickTime)."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QWidget,
)

from .. import theme
from .common import (
    SIDE_COLUMN,
    SIDE_MARGIN,
    ClickLabel,
    PlaybackButton,
    RoundMenu,
    fmt_time,
    set_prop,
)
from .seek_preview import SeekPreview
from .sliders import AppleSlider, SeekSlider, SpeedSlider, add_slider


# ==========================================================================
# Панель управления
# ==========================================================================
class ControlBar(QWidget):
    """Панель управления. Только отображает состояние и шлёт сигналы."""

    skip_clicked = Signal(int)
    play_clicked = Signal()
    frame_back_clicked = Signal()
    frame_fwd_clicked = Signal()
    seek_pressed = Signal(float)   # секунды, нажатие мыши на полосу
    seek_dragged = Signal(float)   # секунды, перемотка во время перетаскивания
    seek_released = Signal(float)  # секунды, отпускание мыши / конец перемотки
    volume_changed = Signal(int)
    mute_clicked = Signal()
    speed_selected = Signal(float)
    ab_clicked = Signal()
    screenshot_clicked = Signal()
    fullscreen_clicked = Signal()
    edit_clicked = Signal()
    close_clicked = Signal()
    subs_clicked = Signal()
    audio_clicked = Signal()
    prev_file_clicked = Signal()
    next_file_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ControlBar")
        self.setAttribute(Qt.WA_StyledBackground)  # фон-плашка в режиме «стекла»
        self._duration = 0.0
        self._position = 0.0
        self._mini = False
        self._inline_seek = False
        self._audio_available = self._subs_available = self._subs_active = self._file_nav_shown = False
        self._speed_val = 1.0
        self._ab_state: tuple[float | None, float | None] = (None, None)
        self._overflow = False
        self._paused = True
        self._show_remaining = True
        self._view: tuple[float, float] | None = None  # приближенный отрезок полосы
        self._chapters: list[tuple[float, str]] = []

        # --- верхний ряд: громкость | транспорт | инструменты ---
        self.close_btn = self._icon_btn("close", "Close video (Ctrl+W)", self.close_clicked, 11)
        self.mute = self._icon_btn("volume", "Mute (M)", self.mute_clicked)
        self.volume = AppleSlider(track=3, fill="#ffffff")
        self.volume.setObjectName("VolumeSlider")
        self.volume.setRange(0, 100)
        self.volume.setFixedWidth(88)
        self.volume.setValue(80)
        self.volume.valueChanged.connect(self._volume_moved)

        self.frame_back = self._text_btn("‹ Frame", "Back exactly one frame ( , )", self.frame_back_clicked)
        self.play = self._icon_btn("play", "Play / pause (Space)", self.play_clicked, 14.5)
        self.skip_back = self._icon_btn("rewind", "Seek back", lambda: self.skip_clicked.emit(-1), 12)
        self.skip_fwd = self._icon_btn("fast_forward", "Seek forward", lambda: self.skip_clicked.emit(1), 12)
        for button in (self.skip_back, self.skip_fwd):
            button.setObjectName("SkipButton")
            button.setAutoRepeat(True)
            button.setAutoRepeatDelay(400)
            button.setAutoRepeatInterval(120)
        self.play.setFixedSize(34, 34)
        self.play.setObjectName("PlayButton")
        self.frame_fwd = self._text_btn("Frame ›", "Forward exactly one frame ( . )", self.frame_fwd_clicked)

        # Соседние файлы папки: видны, только если в папке есть ещё видео.
        self.prev_file = self._icon_btn("prev_file", "Previous file (P)", self.prev_file_clicked, 10)
        self.next_file = self._icon_btn("next_file", "Next file (N)", self.next_file_clicked, 10)
        for b in (self.prev_file, self.next_file):
            b.setObjectName("FileNavButton")
            b.hide()

        self.ab = QToolButton(objectName="AbButton", text="A–B")
        self.set_ab_shortcuts([])
        self.ab.setFocusPolicy(Qt.NoFocus)
        self.ab.clicked.connect(self.ab_clicked)
        set_prop(self.ab, "state", "none")

        self.speed = QToolButton(objectName="SpeedButton", text="100%")
        self.speed.setToolTip("Playback speed  ( [ / ] , Backspace — 1× )")
        self.speed.setFocusPolicy(Qt.NoFocus)
        # Вместо списка «4× … 0.25×» — всплывающий вертикальный ползунок.
        self.speed_slider = SpeedSlider(width=46, height=150)
        self.speed_slider.changed.connect(self.speed_selected)
        self.speed_menu = RoundMenu(self)
        self.speed_menu.open_up, self.speed_menu.anchor = True, self.speed  # всегда над кнопкой
        add_slider(self.speed_menu, self.speed_slider)
        self.speed.setMenu(self.speed_menu)
        self.speed.setPopupMode(QToolButton.InstantPopup)
        # меню ровно по ширине кнопки (12 px — поля и рамка меню)
        self.speed_menu.aboutToShow.connect(
            lambda: self.speed_slider.setFixedWidth(max(40, self.speed.width() - 12)))

        # Субтитры: кнопка видна, только если у видео есть дорожки субтитров.
        self.subs = QToolButton(objectName="SubsButton", text="CC")
        self.subs.setToolTip("Subtitles (V — next track, Shift+V — load file)")
        self.subs.setFocusPolicy(Qt.NoFocus)
        self.subs.clicked.connect(self.subs_clicked)
        self.subs.hide()
        # Звуковые дорожки: кнопка видна, только если их в файле больше одной.
        self.audio = QToolButton(objectName="SubsButton", text="\u266a")
        self.audio.setToolTip("Audio track")
        self.audio.setFocusPolicy(Qt.NoFocus)
        self.audio.clicked.connect(self.audio_clicked)
        self.audio.hide()
        self.edit = self._icon_btn("cut", "Edit: trim, speed, crop (E)", self.edit_clicked)
        self.edit.setCheckable(True)
        self.shot = self._icon_btn("camera", "Screenshot (S)", self.screenshot_clicked)
        self.more_btn = self._icon_btn("more", "More tools (A–B, speed, screenshot)", self._show_more_menu)
        self.more_btn.setObjectName("MoreButton")
        self.more_btn.hide()
        self.more_menu = RoundMenu(self)
        self.more_menu.open_up, self.more_menu.anchor = True, self.more_btn
        self.overflow_speed_slider = SpeedSlider(width=54, height=150)
        self.overflow_speed_slider.changed.connect(self.speed_selected)
        self.fullscreen = self._icon_btn("fullscreen", "Full screen (F)", self.fullscreen_clicked)

        # Правые действия выравнены с краем шкалы перемотки; в углу — только полный экран.
        center = self._center = QHBoxLayout()
        center.setSpacing(6)
        center.addWidget(self.prev_file)
        center.addWidget(self.frame_back)
        center.addWidget(self.skip_back)
        center.addWidget(self.play)
        center.addWidget(self.skip_fwd)
        center.addWidget(self.frame_fwd)
        center.addWidget(self.next_file)

        top = self._top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(2)
        top.addWidget(self.mute)
        top.addWidget(self.volume)
        top.addStretch(1)
        top.addLayout(center)
        top.addStretch(1)
        self._actions = QHBoxLayout()
        self._actions.setSpacing(2)
        top.addLayout(self._actions)
        for button in (self.audio, self.subs, self.ab, self.speed, self.edit, self.shot, self.more_btn):
            self._actions.addWidget(button)
        self._mini_row = QGridLayout()
        self._mini_row.setColumnStretch(0, 1)
        self._mini_row.setColumnStretch(2, 1)
        self._mini_sound = QHBoxLayout()
        self._mini_sound.setSpacing(2)
        self._mini_row.addLayout(self._mini_sound, 0, 0)

        self.seek = SeekSlider(precise=True)
        self.seek.setFixedHeight(20)
        self.seek.setAccessibleDescription("Drag up while seeking for finer control")
        self.seek.sliderPressed.connect(self._on_seek_pressed)
        self.seek.sliderMoved.connect(self._on_seek_moved)
        self.seek.sliderReleased.connect(self._on_seek_released)
        self.time = QLabel("00:00", objectName="Time")
        self.time.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.time_right = ClickLabel("−00:00", objectName="Time")
        self.time_right.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.time_right.setCursor(Qt.PointingHandCursor)
        self.time_right.setToolTip("Remaining / total time — click to switch")
        self.time_right.clicked.connect(self._toggle_remaining)

        self._aligned = False

        # Маленькая подпись времени над полосой при наведении (вместо системной подсказки).
        self.hover_time = QLabel(self, objectName="HoverTime")
        self.hover_time.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.hover_time.hide()
        self.preview = SeekPreview(self)
        self.seek.hovered.connect(self._show_hover_time)

        grid = self.grid = QGridLayout(self)
        grid.setContentsMargins(SIDE_MARGIN, 4, SIDE_MARGIN, 5)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(0)
        grid.setColumnMinimumWidth(0, SIDE_COLUMN)
        grid.setColumnMinimumWidth(2, SIDE_COLUMN)
        grid.setColumnStretch(1, 1)
        grid.addWidget(self.close_btn, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
        grid.addLayout(top, 0, 1, 1, 1)
        grid.addWidget(self.fullscreen, 0, 2, Qt.AlignRight | Qt.AlignVCenter)
        grid.addWidget(self.time, 1, 0, Qt.AlignLeft | Qt.AlignVCenter)
        grid.addWidget(self.seek, 1, 1)
        grid.addWidget(self.time_right, 1, 2, Qt.AlignRight | Qt.AlignVCenter)

        self.set_speed(1.0)
        self._update_responsive()
        self._update_time()

    def clear_hover(self):
        self.hover_time.hide()
        self.preview.reset()

    def hideEvent(self, e):
        self.clear_hover()
        super().hideEvent(e)

    def closeEvent(self, e):
        self.clear_hover()
        self.preview.close()
        super().closeEvent(e)

    def _chapter_title_at(self, seconds: float) -> str:
        title = ""
        for t, name in self._chapters:
            if t <= seconds + 0.05:
                title = name
            else:
                break
        if len(title) > 32:
            title = title[:31].rstrip() + "…"
        return title

    def _show_hover_time(self, x: float, seconds: float):
        if x < 0 or self._duration <= 0:
            self.clear_hover()
            return
        suffix = f" · {self.seek.factor:.0%}" if self.seek.factor < 1 else ""
        label = fmt_time(seconds, bool(suffix)) + suffix
        if not self.dragging and self._chapters:
            ch = self._chapter_title_at(seconds)
            if ch:
                label = f"{label}  ·  {ch}"
        self.hover_time.setText(label)
        self.hover_time.adjustSize()
        pt = self.seek.mapTo(self, QPoint(int(x), 0))
        w, h = self.hover_time.width(), self.hover_time.height()
        left = min(max(pt.x() - w // 2, 0), self.width() - w)
        self.hover_time.move(left, max(0, pt.y() - h + 2))
        self.hover_time.show()
        self.hover_time.raise_()
        if not self.dragging:
            self.preview.follow(QPoint(pt.x(), self.hover_time.y()), seconds)

    def minimumSizeHint(self) -> QSize:
        return QSize(220 if self._mini else 480, 38 if self._inline_seek else (46 if self._mini else 48))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_responsive(self.width())

    @property
    def mini_inline(self) -> bool:
        return self._inline_seek

    @staticmethod
    def needs_inline_seek(width: int, height: int) -> bool:
        return width < 340 or height < 220

    def fit_mini(self, width: int, height: int):
        if not self._mini:
            return
        inline = self.needs_inline_seek(width, height)
        self._set_inline_seek(inline)
        self._update_responsive(width)

    def _set_inline_seek(self, inline: bool):
        if inline == self._inline_seek:
            return
        self._inline_seek = inline
        self.hover_time.hide()
        if inline:
            self.grid.removeWidget(self.seek)
            self._center.addWidget(self.seek, 1)
        else:
            self._center.removeWidget(self.seek)
            self.grid.addWidget(self.seek, 1, 1)
        for column in (0, 2):
            self._mini_row.setColumnStretch(column, 0 if inline else 1)
        self._mini_row.setColumnStretch(1, int(inline))

    def _update_responsive(self, w: int | None = None):
        if w is None:
            w = self.width()

        extra = int(self._audio_available) + int(self._subs_available)
        overflow = not self._mini and w < (660 + extra * 32)
        self._overflow = overflow
        for button in (self.prev_file, self.next_file):
            button.setVisible(self._file_nav_shown and not self._inline_seek and (not self._mini or w >= 390))
        self.close_btn.setVisible(not self._mini)
        self.edit.setVisible(not self._mini)
        self.audio.setVisible(not self._mini and self._audio_available and not overflow)
        self.subs.setVisible(not self._mini and self._subs_available and not overflow)
        for button in (self.ab, self.speed, self.shot):
            button.setVisible(not self._mini and not overflow)
        self.more_btn.setVisible(overflow)
        self.fullscreen.setVisible(True)
        self.volume.setVisible(not self._inline_seek and (not self._mini or w >= 360))
        for button in (self.frame_back, self.frame_fwd):
            button.setVisible(not self._mini)
        for button in (self.skip_back, self.skip_fwd):
            button.setVisible(self._mini and not self._inline_seek and w >= 300)
        for label in (self.time, self.time_right):
            label.setVisible(not self._mini or (not self._inline_seek and w >= 290))
        ab_active = self.ab.property("state") not in (None, "none")
        more_changed = ab_active or abs(self._speed_val - 1.0) > 1e-6 or self._subs_active
        set_prop(self.more_btn, "changed", "true" if more_changed else "false")

        if self._mini:
            self.volume.setFixedWidth(min(86, max(44, (w - 290) // 2)))
            col_w = 36 if not self._inline_seek and w >= 290 else 0
            h_sp, mx, my = 4, 8, 4
            self._align_mini_volume()
            self.grid.setColumnMinimumWidth(0, col_w)
            self.grid.setColumnMinimumWidth(2, col_w)
            self.grid.setHorizontalSpacing(h_sp)
            self.grid.setVerticalSpacing(0)
            self.grid.setContentsMargins(mx, 3, mx, 3 if self._inline_seek else my)
            self.ab.hide()
            return

        narrow = w < 580
        compact = w < 860
        self.grid.setVerticalSpacing(0)

        # Компактные стрелки кадров без слов при сужении (как в PiP, но без их скрытия).
        if compact:
            if self.frame_back.text() != "‹":
                self.frame_back.setText("‹")
            if self.frame_fwd.text() != "›":
                self.frame_fwd.setText("›")
        else:
            if self.frame_back.text() != "‹ Frame":
                self.frame_back.setText("‹ Frame")
            if self.frame_fwd.text() != "Frame ›":
                self.frame_fwd.setText("Frame ›")

        self._center.setSpacing(2 if narrow else (4 if compact else 6))
        slot = 34 if narrow else (36 if compact else 40)
        slot_changed = False
        for button in (self.audio, self.subs, self.ab, self.speed, self.edit, self.shot, self.more_btn, self.fullscreen):
            if button.minimumWidth() != slot or button.maximumWidth() != slot:
                button.setFixedWidth(slot)
                slot_changed = True

        if narrow:
            vol_w = max(44, min(54, 44 + (w - 480) * 10 // 140))
            col_w, h_sp, mx = 50, 4, 10
        elif compact:
            vol_w = min(84, max(54, 54 + (w - 580) * 30 // 280))
            col_w, h_sp, mx = 62, 6, 12
        else:
            vol_w = 88
            col_w, h_sp, mx = SIDE_COLUMN, 8, SIDE_MARGIN
        self.volume.setFixedWidth(vol_w)
        self.grid.setColumnMinimumWidth(0, col_w)
        self.grid.setColumnMinimumWidth(2, col_w)
        self.grid.setHorizontalSpacing(h_sp)
        self.grid.setContentsMargins(mx, 4, mx, 5)
        if self._aligned and (slot_changed or overflow != getattr(self, "_aligned_overflow", None)):
            self._aligned_overflow = overflow
            self.align_to_glyphs()

    def _show_more_menu(self):
        menu = self.more_menu
        menu.clear()
        has_tracks = False
        if self._audio_available:
            act = menu.addAction("Audio Track…", self.audio_clicked.emit)
            act.setEnabled(self.audio.isEnabled())
            has_tracks = True
        if self._subs_available:
            lbl = "Subtitles…  ·  On" if self._subs_active else "Subtitles…"
            act = menu.addAction(lbl, self.subs_clicked.emit)
            act.setEnabled(self.subs.isEnabled())
            has_tracks = True
        if has_tracks:
            menu.addSeparator()

        a, b = self._ab_state
        if a is None:
            ab_lbl = "A–B Loop: Set A"
        elif b is None:
            ab_lbl = "A–B Loop: Set B"
        else:
            ab_lbl = "A–B Loop: Clear"
        ab_act = menu.addAction(ab_lbl, self.ab_clicked.emit)
        ab_act.setEnabled(self.ab.isEnabled())

        sp_sub = RoundMenu(f"Speed ({self.speed.text()})", menu)
        add_slider(sp_sub, self.overflow_speed_slider)
        sp_sub.addSeparator()
        reset_sp = sp_sub.addAction("Normal (1.0×)", lambda: self.speed_selected.emit(1.0))
        reset_sp.setEnabled(abs(self._speed_val - 1.0) > 1e-6)
        sp_act = menu.addMenu(sp_sub)
        sp_act.setEnabled(self.speed.isEnabled())

        shot_act = menu.addAction("Screenshot (S)", self.screenshot_clicked.emit)
        shot_act.setEnabled(self.shot.isEnabled())
        menu.exec(self.more_btn.mapToGlobal(QPoint(0, -4)))

    def showEvent(self, e):
        super().showEvent(e)
        self._update_responsive(self.width())
        if not self._aligned:  # размеры кнопок известны только после применения стилей
            self._aligned = True
            self.align_to_glyphs()

    def _align_mini_volume(self):
        if self._mini and not self.volume.isHidden():
            start = max(36, self.time.sizeHint().width()) + 4
            gap = max(0, start - self.mute.width() - self.volume.pad)
            if self._mini_sound.spacing() != gap:
                self._mini_sound.setSpacing(gap)

    def align_to_glyphs(self):
        """Значок внутри кнопки отстоит от её края на inset пикселей. Тот же отступ
        даём тексту времени и дорожке перемотки — всё встаёт на одни вертикали."""
        if self._mini:
            return
        rightmost = self.more_btn if self._overflow else self.shot
        self.close_btn.ensurePolished()
        self.fullscreen.ensurePolished()
        rightmost.ensurePolished()
        inset_l = self._glyph_inset(self.close_btn)
        inset_r = self._glyph_inset(self.fullscreen, from_right=True)
        edge_r = self._glyph_inset(rightmost, from_right=True)
        self.time.setContentsMargins(inset_l, 0, 0, 0)
        self.time_right.setContentsMargins(0, 0, inset_r, 0)
        self.seek.pad = inset_l
        self.seek.pad_right = edge_r
        self.seek.update()

    @staticmethod
    def _glyph_inset(button: QToolButton, *, from_right: bool = False) -> int:
        from PySide6.QtGui import QFontMetrics

        fm = QFontMetrics(button.font())
        text = button.text()
        ink = fm.tightBoundingRect(text)  # видимая часть значка, без полей шрифта
        max_w = button.maximumWidth()
        btn_w = max_w if 0 < max_w < 16777215 else button.sizeHint().width()
        left_edge = (btn_w - fm.horizontalAdvance(text)) / 2
        if from_right:
            return max(4, round(btn_w - (left_edge + ink.right())))
        return max(4, round(left_edge + ink.left()))

    def _icon_btn(self, name: str, tip: str, signal, size: float = 12.5) -> QToolButton:
        b = PlaybackButton() if name == "play" else QToolButton()
        font = theme.icon_font(size)
        if font is not None:
            b.setFont(font)
        b.setText(theme.icon(name))
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(signal)
        return b

    def _text_btn(self, text: str, tip: str, signal) -> QToolButton:
        b = QToolButton(objectName="FrameButton", text=text)
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.NoFocus)
        b.setAutoRepeat(True)  # зажатая кнопка листает кадры с фиксированной скоростью
        b.setAutoRepeatDelay(350)
        b.setAutoRepeatInterval(round(1000 / 12))
        b.clicked.connect(signal)
        return b

    def _volume_moved(self, v: int):
        if not self.volume.signalsBlocked():
            self.volume_changed.emit(v)

    def _on_seek_pressed(self):
        self.preview.reset()
        pos = self.seek.seconds_at(self.seek.value())
        self._position = pos
        self._update_time()
        self.seek_pressed.emit(pos)

    def _on_seek_moved(self, v: int):
        pos = self.seek.seconds_at(v)
        self._position = pos
        self._update_time()
        self.seek_dragged.emit(pos)

    def _on_seek_released(self):
        pos = self.seek.seconds_at(self.seek.value())
        self._position = pos
        self._update_time()
        self.seek_released.emit(pos)

    # --- обновление состояния ---------------------------------------------
    @property
    def dragging(self) -> bool:
        return self.seek.isSliderDown()

    def set_duration(self, d: float | None):
        if not d or d != self._duration:
            self.hover_time.hide()
            self.preview.clear_source()
        self._duration = d or 0.0
        self._apply_range()

    def set_view(self, view: tuple[float, float] | None):
        """Показывать на полосе только отрезок view (секунды) или всё видео (None)."""
        if view != self._view:
            self.clear_hover()
        self._view = view
        self.preview.set_view_span((view[1] - view[0]) if view else None)
        set_prop(self.seek, "zoomed", "true" if view else "false")
        for lbl in (self.time, self.time_right):
            lbl.setStyleSheet(f"color: {theme.TRIM};" if view else "")
        self._apply_range()

    def _apply_range(self):
        view = getattr(self, "_view", None)
        lo, hi = (view if view else (0.0, self._duration))
        blocked = self.seek.blockSignals(True)
        try:
            self.seek.set_time_range(lo, hi)
            self.seek.set_position(self._position)
        finally:
            self.seek.blockSignals(blocked)
        self.seek.update()
        self._update_time()

    def set_position(self, t: float | None):
        if self.dragging:
            return
        self._position = t or 0.0
        blocked = self.seek.blockSignals(True)
        try:
            self.seek.set_position(self._position)
        finally:
            self.seek.blockSignals(blocked)
        self._update_time()

    def set_paused(self, paused: bool):
        self._paused = bool(paused)
        self.play.setText(theme.icon("play" if self._paused else "pause"))
        self._update_time()

    def set_volume(self, v: float | None, muted: bool):
        self.volume.blockSignals(True)
        self.volume.setValue(int(round(v or 0)))
        self.volume.blockSignals(False)
        self.volume.update()
        self.mute.setText(theme.icon("mute" if muted else "volume"))

    def set_seek_step(self, seconds: float):
        # Скорость покадровой прокрутки зажатием фиксирована (12 fps) и не зависит от шага стрелок ← →.
        for button, label in ((self.frame_back, "Previous frame (,)"), (self.frame_fwd, "Next frame (.)")):
            button.setAutoRepeatInterval(round(1000 / 12))
            button.setToolTip(f"{label} · Hold to scrub frames (12 fps)")
        for button, direction in ((self.skip_back, "Back"), (self.skip_fwd, "Forward")):
            tip = f"{direction} {seconds:g} s"
            button.setToolTip(tip)
            button.setAccessibleName(tip)

    def set_speed(self, s: float | None):
        s = s or 1.0
        self._speed_val = float(s)
        self.speed.setText(f"{s:g}×" if s % 1 else f"{s:.1f}×")
        set_prop(self.speed, "changed", "true" if abs(s - 1.0) > 1e-6 else "false")
        self.speed_slider.set_value(s)
        self.overflow_speed_slider.set_value(s)
        self._update_responsive()

    def set_ab_shortcuts(self, keys: list[str]) -> None:
        suffix = f" ({', '.join(keys)})" if keys else ""
        self.ab.setToolTip(f"A–B loop{suffix}: first press sets A, second sets B, third clears")

    def set_ab(self, a: float | None, b: float | None):
        self._ab_state = (a, b)
        self.seek.ab = (a, b)
        self.seek.update()
        if a is None:
            state, text = "none", "A–B"
        elif b is None:
            state, text = "a", "A–"
        else:
            state, text = "ab", "A–B"
        self.ab.setText(text)
        set_prop(self.ab, "state", state)
        self._update_responsive()

    def set_chapters(self, chapters: list[tuple[float, str]]):
        self._chapters = list(chapters)
        self.seek.chapters = self._chapters
        self.seek.update()

    def set_file_nav(self, prev_name: str | None, next_name: str | None, shown: bool):
        """Кнопки «предыдущий/следующий файл». Обе видны или скрыты вместе,
        чтобы кнопка воспроизведения оставалась по центру."""
        self._file_nav_shown = shown
        for b, name, label, key in ((self.prev_file, prev_name, "Previous", "P"),
                                    (self.next_file, next_name, "Next", "N")):
            b.setVisible(shown and not self._inline_seek and (not self._mini or self.width() >= 390))
            b.setEnabled(name is not None)
            b.setToolTip(f"{label}: {name}  ({key})" if name else f"No {label.lower()} file")

    def set_subtitles(self, available: bool, active: bool):
        self._subs_available = available
        self._subs_active = bool(active)
        set_prop(self.subs, "active", "true" if active else "false")
        self._update_responsive()

    def set_audio_tracks(self, several: bool):
        self._audio_available = several
        self._update_responsive()

    def set_mini(self, on: bool):
        on = bool(on)
        if on == self._mini:
            return
        self._mini = on
        set_prop(self, "mini", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        for button in (self.skip_back, self.skip_fwd):
            button.style().unpolish(button)
            button.style().polish(button)
        if on:
            self.seek.setFixedHeight(16)
            self.grid.removeWidget(self.close_btn)
            self.grid.removeWidget(self.fullscreen)
            self.grid.removeItem(self._top)
            self._top.removeItem(self._center)
            for button in (self.mute, self.volume):
                self._top.removeWidget(button)
                self._mini_sound.addWidget(button)
            self._mini_sound.setAlignment(Qt.AlignLeft)
            self._center.setSpacing(2)
            self._mini_row.addLayout(self._center, 0, 1)
            self._mini_row.addWidget(self.fullscreen, 0, 2, Qt.AlignRight)
            self.grid.addLayout(self._mini_row, 0, 0, 1, 3)
            for b, sz, bw, bh in (
                (self.mute, 9.0, 24, 22),
                (self.prev_file, 9.5, 24, 22),
                (self.next_file, 9.5, 24, 22),
                (self.fullscreen, 9.0, 24, 22),
                (self.play, 12.0, 32, 32),
            ):
                f = theme.icon_font(sz)
                if f is not None:
                    b.setFont(f)
                b.setFixedSize(bw, bh)
                b.style().unpolish(b)
                b.style().polish(b)
            self.time.setContentsMargins(0, 0, 0, 0)
            self.time_right.setContentsMargins(0, 0, 0, 0)
            self.seek.pad = 0
            self.seek.pad_right = None
            self.seek.update()
        else:
            self._set_inline_seek(False)
            self.seek.setFixedHeight(20)
            self.grid.removeItem(self._mini_row)
            self._mini_row.removeWidget(self.fullscreen)
            self._mini_row.removeItem(self._center)
            self._center.setSpacing(6)
            for i, button in enumerate((self.mute, self.volume)):
                self._mini_sound.removeWidget(button)
                self._top.insertWidget(i, button)
            self._top.insertLayout(3, self._center)
            self.grid.addWidget(self.close_btn, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
            self.grid.addLayout(self._top, 0, 1, 1, 1)
            self.grid.addWidget(self.fullscreen, 0, 2, Qt.AlignRight | Qt.AlignVCenter)
            for b, sz in (
                (self.mute, 12.5),
                (self.prev_file, 10.0),
                (self.next_file, 10.0),
                (self.fullscreen, 12.5),
                (self.play, 14.5),
            ):
                f = theme.icon_font(sz)
                if f is not None:
                    b.setFont(f)
                b.setMinimumSize(0, 0)
                b.setMaximumSize(16777215, 16777215)
                b.style().unpolish(b)
                b.style().polish(b)
            self.play.setFixedSize(34, 34)
            self.align_to_glyphs()
        self._update_responsive()
        self._update_time()
        self.updateGeometry()

    def set_fullscreen(self, on: bool):
        self.fullscreen.setText(theme.icon("windowed" if on else "fullscreen"))

    def _toggle_remaining(self):
        self._show_remaining = not self._show_remaining
        self._update_time()

    def _update_time(self):
        ms = self._paused and self._duration > 0 and not self._mini  # в обычном режиме на паузе — с миллисекундами
        self.time.setText(fmt_time(self._position, ms))
        self._align_mini_volume()
        end = self._view[1] if getattr(self, "_view", None) else self._duration
        if self._show_remaining:
            self.time_right.setText("−" + fmt_time(max(end - self._position, 0)))
        else:
            self.time_right.setText(fmt_time(end))
