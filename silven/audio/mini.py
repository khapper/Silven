"""Мини-плеер с двумя компоновками для собственной и системной рамки окна."""
from __future__ import annotations

from PySide6.QtCore import (
    QAbstractAnimation, QEasingCurve, QPointF, QRectF, QSignalBlocker, Qt, QVariantAnimation, Signal,
)
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget,
)

from .. import theme
from ..widgets.common import PinButton, PlaybackButton, fmt_time, paint_expand_player_icon
from ..widgets.sliders import AppleSlider
from .common import AudioVectorButton, MarqueeLabel, draw_heart, heart_animation


class _MiniCoverThumb(QToolButton):
    """На всей площади обложки переключается избранное (как на миниатюрах в очереди)."""

    def __init__(self, size: int, parent, *, single_row: bool):
        super().__init__(parent)
        self.single_row = single_row
        self.setFixedSize(size, size)
        self.setFocusPolicy(Qt.NoFocus)
        self.setEnabled(False)
        self._pixmap = QPixmap()
        self._scaled: tuple[float, QPixmap] | None = None
        self._accent = QColor(theme.ACCENT_HI)
        self._liked = False
        self._has_track = False
        self._hovered = False
        self._beat = heart_animation(self)
        self._beat.valueChanged.connect(lambda *_: self.update())

    def set_accent(self, color: QColor) -> None:
        self._accent = QColor(color)
        self.update()

    def set_image(self, img: QImage | None):
        self._pixmap = QPixmap.fromImage(img) if img is not None and not img.isNull() else QPixmap()
        self._scaled = None
        self.update()

    def set_favorite(self, liked: bool, *, has_track: bool = True, animate: bool = False) -> None:
        self._has_track = bool(has_track)
        self._liked = bool(liked) and self._has_track
        self.setEnabled(self._has_track)
        if not self._has_track:
            self._hovered = False
        self.setAccessibleName(
            "Remove from Favorites" if self._liked else "Add to Favorites"
        )
        self._beat.stop()
        self._beat.setCurrentTime(0)
        if self._liked and animate:
            self._beat.start()
        self.update()

    def enterEvent(self, e):
        if self._has_track:
            self._hovered = True
            self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        if self._hovered:
            self._hovered = False
            self.update()
        super().leaveEvent(e)

    def hideEvent(self, e):
        self._hovered = False
        super().hideEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        box, radius = QRectF(self.rect()), 9.0
        clip = QPainterPath()
        clip.addRoundedRect(box, radius, radius)
        p.save()
        p.setClipPath(clip)
        if not self._pixmap.isNull():
            dpr = max(float(self.devicePixelRatioF()), 1.0)
            if self._scaled is None or self._scaled[0] != dpr:
                tw = max(1, round(self.width() * dpr))
                th = max(1, round(self.height() * dpr))
                sc = self._pixmap.scaled(tw, th, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
                sc.setDevicePixelRatio(dpr)
                self._scaled = (dpr, sc)
            sc = self._scaled[1]
            sx = (sc.width() / dpr - self.width()) / 2.0
            sy = (sc.height() / dpr - self.height()) / 2.0
            p.drawPixmap(QRectF(-sx, -sy, sc.width() / dpr, sc.height() / dpr).toRect(), sc)
        else:
            p.fillRect(box, QColor(34, 34, 42, 220))
            p.setFont(QFont(theme.UI_FAMILY, 16))
            p.setPen(QColor(255, 255, 255, 78))
            p.drawText(box, Qt.AlignCenter, "\u266b")

        show_heart_hover = self._hovered and self._has_track
        if show_heart_hover:
            p.fillRect(box, QColor(0, 0, 0, 140))
            pulse = self._beat.currentValue() if (self._liked and self._beat.state() == QAbstractAnimation.Running) else 1.0
            heart_size = 20.0 if self.single_row else 24.0
            draw_heart(p, box.center(), heart_size * pulse, self._liked)
        p.restore()

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
        p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)

        if self._liked and self._has_track and not show_heart_hover:
            # Тот же компактный бейдж избранного, что и на миниатюре в очереди.
            center = box.bottomRight() - QPointF(8.0, 8.0)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#18131c"))
            p.drawEllipse(center, 7.5, 7.5)
            draw_heart(p, center, 10.0, True)
        p.end()


def _transition(anim: QVariantAnimation, target: bool, animate: bool):
    """При смене направления начинаем с текущего кадра."""
    value = float(anim.currentValue() or 0)
    anim.stop()
    anim.setStartValue(value)
    anim.setEndValue(float(target))
    if animate and value != float(target):
        anim.start()
    else:
        anim.setCurrentTime(anim.duration())


class _MiniProgress(AppleSlider):
    preview = Signal(float)

    def enterEvent(self, e):
        super().enterEvent(e)
        self.preview.emit(self._value_at(e.position().x()) / self.maximum())

    def mouseMoveEvent(self, e):
        super().mouseMoveEvent(e)
        self.preview.emit(self._value_at(e.position().x()) / self.maximum())

    def leaveEvent(self, e):
        super().leaveEvent(e)
        if not self.isSliderDown():
            self.preview.emit(-1.0)


class _ExpandPlayerButton(QToolButton):
    def __init__(self, parent, *, single_row: bool):
        super().__init__(parent)
        self.single_row = single_row
        self._accent = QColor(theme.ACCENT_HI)
        if single_row:
            self.setFixedSize(28, 28)
        else:
            self.setFixedSize(24, 22)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAccessibleName("Return to full player")
        if single_row:
            self.setCursor(Qt.PointingHandCursor)
            self.setToolTip("Return to full player")

    def set_accent(self, color: QColor) -> None:
        col = QColor(color) if color.isValid() else QColor(theme.ACCENT_HI)
        if col != self._accent:
            self._accent = col
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        rest = 12 if self.single_row else 0
        p.setBrush(QColor(255, 255, 255, 40 if self.isDown() else 26 if self.underMouse() else rest))
        p.drawRoundedRect(QRectF(self.rect()), 6, 6)
        paint_expand_player_icon(p, QRectF(self.rect()), QColor(theme.TEXT), self._accent)
        p.end()


class MiniPlayerBar(QWidget):
    """Двухрядный плеер 326×78 и однорядная версия для системной рамки."""

    MINI_SIZE = (326, 78)

    minimize_clicked = Signal()
    restore_clicked = Signal()
    close_clicked = Signal()
    prev_clicked = Signal()
    play_clicked = Signal()
    next_clicked = Signal()
    favorite_clicked = Signal()
    repeat_clicked = Signal()
    seek_fraction_requested = Signal(float)
    scrub_started = Signal()
    scrub_finished = Signal()
    mute_clicked = Signal()
    volume_changed = Signal(int)

    def __init__(self, parent=None, *, single_row=False):
        super().__init__(parent)
        self.single_row = single_row
        self._duration = self._position = 0.0
        self._preview_frac = -1.0
        self._animations = True
        self._hovered = False
        self.cover = _MiniCoverThumb(42 if single_row else 54, self, single_row=single_row)
        self.cover.clicked.connect(self.favorite_clicked)
        self.title_lbl = MarqueeLabel(
            "No audio loaded", align=Qt.AlignLeft, font_px=14, weight=theme.SEMIBOLD,
            color=theme.TEXT, hint_max_w=132, parent=self,
        )
        self.artist_lbl = MarqueeLabel(
            "", align=Qt.AlignLeft, font_px=11, weight=QFont.Normal,
            color=theme.SECONDARY, hint_max_w=158, parent=self,
        )
        self.pin_btn = PinButton(self, compact_pill=True)
        self.pin_btn.setFixedSize(24, 22)
        self.repeat_btn = AudioVectorButton("repeat", fixed=(24, 24), parent=self)
        self.repeat_btn.set_state("all")
        self.repeat_btn.setAccessibleName("Repeat: All")
        self.repeat_btn.clicked.connect(self.repeat_clicked)
        self.prev_btn = self._icon_btn("prev_file", 11.5, 26 if single_row else 24)
        self.prev_btn.setAccessibleName("Previous track")
        self.prev_btn.clicked.connect(self.prev_clicked)
        self.play_btn = PlaybackButton(self)
        self.play_btn.filled = not single_row
        self.play_btn.setText(theme.icon("play"))
        self.play_btn.setObjectName("AudioPlayBtn")
        side = 30 if single_row else 24
        self.play_btn.setFixedSize(side, side)
        self.play_btn.setFocusPolicy(Qt.NoFocus)
        self.play_btn.clicked.connect(self.play_clicked)
        self.next_btn = self._icon_btn("next_file", 11.5, 26 if single_row else 24)
        self.next_btn.setAccessibleName("Next track")
        self.next_btn.clicked.connect(self.next_clicked)
        self.min_btn = self._chrome_btn("win_min", danger=False)
        self.min_btn.setAccessibleName("Minimize")
        self.min_btn.clicked.connect(self.minimize_clicked)
        self.restore_btn = _ExpandPlayerButton(self, single_row=single_row)
        self.restore_btn.clicked.connect(self.restore_clicked)
        self.close_btn = self._chrome_btn("win_close", danger=True)
        self.close_btn.setAccessibleName("Close")
        self.close_btn.clicked.connect(self.close_clicked)
        self.mute_btn = self._icon_btn("volume", 10.5, 24)
        self.mute_btn.clicked.connect(self.mute_clicked)
        self.vol = AppleSlider(track=3, fill="#ffffff", parent=self)
        self.vol.pad = 5
        self.vol.setFixedWidth(66 if single_row else 83)
        self.vol.setRange(0, 100)
        self.vol.valueChanged.connect(self.volume_changed)

        self.progress = _MiniProgress(track=3, fill=theme.ACCENT_HI, parent=self)
        self.progress.setAccessibleName("Playback position")
        self.progress.setFixedHeight(18 if single_row else 16)
        self.progress.pad = 8
        self.progress.setRange(0, 10000)
        self.progress.sliderPressed.connect(self.scrub_started)
        self.progress.sliderReleased.connect(self._finish_scrub)
        self.progress.valueChanged.connect(self._seek)
        if single_row:
            self._build_single_row()
        else:
            self._build_compact()
        self.set_progress(0, 0)

    def _build_single_row(self):
        for widget in (self.title_lbl, self.artist_lbl, self.min_btn, self.close_btn):
            widget.hide()
        self.separator = QFrame(self)
        self.separator.setObjectName("MiniSep")
        self.separator.setFixedSize(1, 24)
        grid = QVBoxLayout(self)
        grid.setContentsMargins(2, 5, 2, 1)
        grid.setSpacing(0)
        row = QHBoxLayout()
        row.setContentsMargins(8, 0, 8, 0)
        row.setSpacing(4)
        row.addWidget(self.cover)
        row.addStretch()
        for widget in (self.prev_btn, self.play_btn, self.next_btn, self.repeat_btn):
            row.addWidget(widget)
        row.addStretch()
        for widget in (self.separator, self.mute_btn, self.vol, self.pin_btn, self.restore_btn):
            row.addWidget(widget)
        grid.addLayout(row)
        grid.addWidget(self.progress)

    def _build_compact(self):
        # Окно фиксированного размера. Время и кнопки занимают одно место,
        # поэтому при наведении название трека и остальные контролы не смещаются.
        self.setFixedSize(*self.MINI_SIZE)
        self.setMouseTracking(True)
        self.cover.move(10, 8)
        self.title_lbl.setFixedHeight(18)
        self.artist_lbl.setFixedHeight(14)
        self.title_lbl.setGeometry(75, 5, 134, 18)
        self.artist_lbl.setGeometry(75, 23, 158, 14)
        self.pin_btn.move(212, 3)
        self.prev_btn.move(73, 38)
        self.play_btn.move(107, 38)
        self.next_btn.move(141, 38)
        self.repeat_btn.move(178, 38)
        self.mute_btn.move(212, 38)
        self.vol.move(236, 39)
        self.progress.setGeometry(3, 62, 320, 16)

        self.time_lbl = QLabel(self)
        self.time_lbl.setGeometry(239, 5, 84, 22)
        self.time_lbl.setAlignment(Qt.AlignCenter)
        font = QFont(theme.UI_FAMILY)
        font.setPixelSize(11)
        if hasattr(QFont, "Tag"):
            font.setFeature(QFont.Tag("tnum"), 1)
        self.time_lbl.setFont(font)
        pal = self.time_lbl.palette()
        pal.setColor(QPalette.WindowText, QColor(theme.SECONDARY))
        self.time_lbl.setPalette(pal)
        self._actions = QWidget(self)
        self._actions.setGeometry(self.time_lbl.geometry())
        for i, button in enumerate((self.min_btn, self.restore_btn, self.close_btn)):
            button.setParent(self._actions)
            button.move(2 + 28 * i, 0)
        self._actions_opacity: QGraphicsOpacityEffect | None = None
        self._time_opacity: QGraphicsOpacityEffect | None = None
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(150)
        self._fade.setEasingCurve(QEasingCurve.Linear)
        self._fade.valueChanged.connect(self._set_fade)
        self._set_fade(0)
        self.progress.preview.connect(self._preview)

    def _icon_btn(self, icon_name: str, size: float, fixed: int) -> QToolButton:
        b = QToolButton(self)
        b.setObjectName("AudioMiniIconBtn")
        b.setProperty("btnSize", str(fixed))
        f = theme.icon_font(size)
        if f is not None:
            b.setFont(f)
        b.setText(theme.icon(icon_name))
        b.setFixedSize(fixed, fixed)
        b.setFocusPolicy(Qt.NoFocus)
        return b

    def _chrome_btn(self, icon_name: str, *, danger: bool) -> QToolButton:
        b = QToolButton(self)
        b.setObjectName("AudioMiniChromeBtn")
        b.setProperty("danger", bool(danger))
        f = theme.icon_font(8.5)
        if f is not None:
            b.setFont(f)
        b.setText(theme.icon(icon_name))
        b.setFixedSize(24, 22)
        b.setFocusPolicy(Qt.NoFocus)
        return b

    def set_paused(self, paused: bool):
        self.play_btn.setAccessibleName("Play" if paused else "Pause")
        self.play_btn.setText(theme.icon("play" if paused else "pause"))

    def set_volume_state(self, vol: int, muted: bool):
        self.vol.blockSignals(True)
        self.vol.setValue(vol)
        self.vol.blockSignals(False)
        self.mute_btn.setText(theme.icon("mute" if muted or vol == 0 else "volume"))

    def set_nav_enabled(self, multi: bool, *, has_track=False):
        self.prev_btn.setEnabled(multi or has_track)
        self.next_btn.setEnabled(multi)

    def _set_fade(self, value: float):
        # Не даём нажать на ещё невидимый крестик при быстром входе мыши.
        self._actions.setAttribute(Qt.WA_TransparentForMouseEvents, value < 0.5 or not self._hovered)
        # Держим QGraphicsOpacityEffect только на время перехода, чтобы в покое текст и иконки были чёткими.
        if value <= 0.0:
            if self._actions_opacity is not None:
                self._actions.setGraphicsEffect(None)
                self._actions_opacity = None
            if self._time_opacity is not None:
                self.time_lbl.setGraphicsEffect(None)
                self._time_opacity = None
            self._actions.hide()
            self.time_lbl.show()
            return
        if value >= 1.0:
            if self._actions_opacity is not None:
                self._actions.setGraphicsEffect(None)
                self._actions_opacity = None
            if self._time_opacity is not None:
                self.time_lbl.setGraphicsEffect(None)
                self._time_opacity = None
            self.time_lbl.hide()
            self._actions.show()
            return
        if self._actions_opacity is None:
            self._actions_opacity = QGraphicsOpacityEffect(self._actions)
            self._actions.setGraphicsEffect(self._actions_opacity)
        if self._time_opacity is None:
            self._time_opacity = QGraphicsOpacityEffect(self.time_lbl)
            self.time_lbl.setGraphicsEffect(self._time_opacity)
        self._actions.show()
        self.time_lbl.show()
        self._actions_opacity.setOpacity(max(0.0, 2 * value - 1))
        self._time_opacity.setOpacity(max(0.0, 1 - 2 * value))

    def _show_actions(self, show: bool, *, immediate=False):
        if self.single_row:
            return
        _transition(self._fade, show, self._animations and not immediate)

    def enterEvent(self, e):
        self._hovered = True
        self._show_actions(True)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self._show_actions(False)
        super().leaveEvent(e)

    def hideEvent(self, e):
        self._hovered = False
        self.cancel_scrub()
        self._show_actions(False, immediate=True)
        super().hideEvent(e)

    def set_animations(self, enabled: bool):
        self._animations = enabled
        self.pin_btn.set_animations(enabled)
        self.progress.set_hover_animation(enabled)
        self._show_actions(self._hovered and self._preview_frac < 0, immediate=True)

    def set_accent(self, accent: QColor, accent_hi: QColor) -> None:
        self.cover.set_accent(accent_hi)
        self.repeat_btn.set_accent(accent, accent_hi)
        self.progress.set_fill_color(accent_hi)
        self.pin_btn.accent = QColor(accent_hi)
        self.pin_btn.update()
        self.restore_btn.set_accent(accent_hi)

    def set_title(self, text: str, artist: str = ""):
        self.title_lbl.setText(text or "No audio loaded")
        self.artist_lbl.setText(artist or "")

    def _update_time(self):
        if self.single_row:
            return
        pos = self._preview_frac * self._duration if self._preview_frac >= 0 else self._position
        elapsed = fmt_time(pos).removeprefix("0")
        total = fmt_time(self._duration).removeprefix("0")
        display = f"{elapsed} / {total}"
        if self.time_lbl.fontMetrics().horizontalAdvance(display) > self.time_lbl.width():
            display = elapsed
        if self.time_lbl.text() != display:
            self.time_lbl.setText(display)

    def mouseMoveEvent(self, e):
        if (
            not self.single_row
            and self._hovered
            and self._preview_frac < 0
            and e.position().y() < self.progress.geometry().top()
            and float(self._fade.endValue() or 0.0) < 0.5
        ):
            self._show_actions(True)
        super().mouseMoveEvent(e)

    def _cursor_above_progress(self) -> bool:
        local = self.mapFromGlobal(QCursor.pos())
        return self.rect().contains(local) and local.y() < self.progress.geometry().top()

    def _preview(self, fraction: float):
        was_preview = self._preview_frac >= 0
        self._preview_frac = fraction
        if (fraction < 0) != (not was_preview):
            if fraction >= 0:
                self._show_actions(False, immediate=True)
            elif self._hovered and self._cursor_above_progress():
                self._show_actions(True)
        self._update_time()

    def _seek(self, value: int):
        fraction = value / self.progress.maximum()
        self._position = fraction * self._duration
        if self._preview_frac >= 0:
            self._preview_frac = fraction
        self._update_time()
        self.seek_fraction_requested.emit(fraction)

    def _finish_scrub(self):
        self.scrub_finished.emit()
        if not self.progress.underMouse():
            self._preview(-1)

    def cancel_scrub(self):
        self.progress.setSliderDown(False)
        self._preview(-1)

    def set_progress(self, pos: float, duration: float):
        self._duration = max(0.0, float(duration))
        if not self._duration and (self.progress.isSliderDown() or self._preview_frac >= 0):
            self.cancel_scrub()
        if self.progress.isSliderDown():
            return
        self._position = min(max(0.0, pos), self._duration)
        self.progress.setEnabled(self._duration > 0)
        with QSignalBlocker(self.progress):
            fraction = self._position / self._duration if self._duration else 0
            self.progress.setValue(round(self.progress.maximum() * fraction))
        self._update_time()

    def set_favorite(self, liked: bool, *, has_track: bool = True, animate: bool = False) -> None:
        self.cover.set_favorite(liked, has_track=has_track, animate=animate)

    def set_repeat_mode(self, mode: str) -> None:
        norm = mode if mode in ("all", "one", "off") else "all"
        self.repeat_btn.set_state(norm)
        self.repeat_btn.setAccessibleName(
            {"all": "Repeat: All", "one": "Repeat: Track", "off": "Repeat: Off"}[norm]
        )
