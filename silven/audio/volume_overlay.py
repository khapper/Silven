"""Оверлей громкости поверх шкалы перемотки, жест перетаскивания mute и синхронизация громкости с mpv."""
from __future__ import annotations

import sys
import time
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QEvent, QObject, QSignalBlocker, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QCursor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QSlider,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from .. import theme

if TYPE_CHECKING:
    from .ports import VolumeOverlayHost


class VolumeOverlayController(QObject):
    """Управляет виджетом громкости, анимацией затухания, жестом mute и колёсиком мыши."""

    volume_changed = Signal()

    def __init__(self, host: VolumeOverlayHost):
        super().__init__(host.as_widget())
        self.host = host
        self._muted = False
        self._volume_press: tuple[float, float, float] | None = None
        self._volume_dragging = False
        self._volume_up_ts = 0.0
        self._volume_alpha = 0.0
        self._sample_volume_cursor = sys.platform == "win32" and QApplication.platformName() == "windows"
        self.vol: QSlider
        self.wrap: QWidget
        self.panel: QWidget
        self.caption: QLabel
        self.percent: QLabel
        self._timeline: QWidget | None = None
        self._timeline_opacity: QGraphicsOpacityEffect | None = None
        self._volume_opacity: QGraphicsOpacityEffect | None = None
        self._volume_animation: QVariantAnimation
        self._volume_hold: QTimer
        self._volume_watch: QTimer

    @property
    def muted(self) -> bool:
        return self._muted

    @muted.setter
    def muted(self, value: bool) -> None:
        self._muted = bool(value)

    @property
    def alpha(self) -> float:
        return self._volume_alpha

    def is_dragging(self) -> bool:
        return self._volume_dragging

    def build(self, stack: QStackedLayout, timeline: QWidget) -> None:
        self.wrap = QWidget()
        wrap_lay = QVBoxLayout(self.wrap)
        wrap_lay.setContentsMargins(0, 0, 0, 0)
        wrap_lay.setSpacing(0)

        self.panel = QWidget(self.wrap)
        self.panel.setObjectName("AudioVolumeFeedback")
        self.panel.setAttribute(Qt.WA_StyledBackground)
        self.panel.setFixedHeight(26)
        self.restyle(self.host.accent_color())
        row = QHBoxLayout(self.panel)
        row.setContentsMargins(10, 0, 10, 0)
        row.setSpacing(8)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setFocusPolicy(Qt.NoFocus)
        self.vol.setCursor(Qt.PointingHandCursor)
        self.vol.setRange(0, 100)
        self.vol.valueChanged.connect(self.on_slider)
        self.vol.sliderPressed.connect(self.hold_feedback)
        self.vol.sliderReleased.connect(self.release_slider)

        vfont = QFont(theme.UI_FAMILY)
        vfont.setPixelSize(11)
        vfont.setHintingPreference(QFont.PreferNoHinting)
        pfont = QFont(vfont)
        if hasattr(QFont, "Tag"):
            pfont.setFeature(QFont.Tag("tnum"), 1)

        self.percent = QLabel()
        self.percent.setFont(pfont)
        self.percent.setFixedWidth(self.percent.fontMetrics().horizontalAdvance("100%") + 4)
        self.percent.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.caption = QLabel("Volume")
        self.caption.setFont(vfont)
        fm = self.caption.fontMetrics()
        self.caption.setFixedWidth(max(fm.horizontalAdvance("Volume"), fm.horizontalAdvance("Muted")) + 4)
        row.addWidget(self.caption)
        row.addWidget(self.vol, 1)
        row.addWidget(self.percent)
        wrap_lay.addStretch(1)
        wrap_lay.addWidget(self.panel)
        wrap_lay.addStretch(1)
        stack.addWidget(self.wrap)

        self._timeline = timeline
        self._volume_alpha = 0.0
        self._volume_animation = QVariantAnimation(self)
        self._volume_animation.setEasingCurve(QEasingCurve.InOutQuad)
        self._volume_animation.valueChanged.connect(self._set_volume_alpha)
        self._volume_hold = QTimer(self, singleShot=True, interval=600)
        self._volume_hold.timeout.connect(lambda: self.fade_feedback(False))
        self._volume_watch = QTimer(self, interval=16)
        self._volume_watch.setTimerType(Qt.PreciseTimer)
        self._volume_watch.timeout.connect(self._check_volume_gesture)
        self._set_volume_alpha(0.0)

    def restyle(self, accent: QColor) -> None:
        rgb = f"{accent.red()}, {accent.green()}, {accent.blue()}"
        fill = accent.lighter(145).name()
        thumb = accent.lighter(175).name()
        self.panel.setStyleSheet(
            f"QWidget#AudioVolumeFeedback {{ background: rgba({rgb}, 84); "
            f"border: 1px solid rgba({rgb}, 135); border-radius: 8px; }}"
            "QSlider::groove:horizontal { background: rgba(255, 255, 255, 40); height: 4px; border-radius: 2px; }"
            f"QSlider::sub-page:horizontal {{ background: {fill}; border-radius: 2px; }}"
            f"QSlider::handle:horizontal {{ background: {thumb}; width: 10px; height: 10px; margin: -3px 0; border-radius: 5px; }}"
        )

    def init_from_engine(self, vol: int) -> None:
        self._muted = bool(self.host.engine.get("mute", False))
        self.sync_ui(vol, self._muted)
        self.host.engine.set("volume", vol)

    def read_volume(self, fallback: int = 80) -> int:
        # Не используем `or fallback`, потому что громкость 0 — валидное значение
        raw = self.host.engine.get("volume", None)
        if raw is None:
            return max(0, min(100, int(fallback)))
        return max(0, min(100, int(round(float(raw)))))

    def sync_ui(self, vol: int, muted: bool) -> None:
        if self.vol.value() != vol:
            blocked = self.vol.blockSignals(True)
            self.vol.setValue(vol)
            self.vol.blockSignals(blocked)
        self.caption.setText("Muted" if muted else "Volume")
        self.percent.setText(f"{vol}%")
        self.host.mute_btn.setText(theme.icon("mute" if muted or vol == 0 else "volume"))
        if hasattr(self.host, "mini_pane"):
            self.host.mini_pane.set_volume_state(vol, muted)
        self.volume_changed.emit()

    def toggle_mute(self, *, show_feedback: bool = True) -> None:
        new_muted = not self._muted
        self._muted = new_muted
        self.sync_ui(self.vol.value(), new_muted)
        self.host.engine.set("mute", new_muted)
        if show_feedback and not self.host.is_mini_mode() and not self.host.is_scrubbing():
            self.fade_feedback(True)
            if not self._volume_watch.isActive():
                self._volume_hold.start()

    def on_slider(self, vol: int) -> None:
        v = max(0, min(100, int(vol)))
        if v > 0 and self._muted:
            self._muted = False
            self.host.engine.set("mute", False)
        self.sync_ui(v, self._muted)
        self.host.engine.set("volume", v)

    def on_engine_mute(self, value: Any) -> None:
        actual = self.host.engine.get("mute", None)
        self._muted = bool(value if actual is None else actual)
        self.sync_ui(self.vol.value(), self._muted)

    def on_engine_volume(self, value: Any) -> None:
        if (
            not self._volume_dragging
            and not self.vol.isSliderDown()
            and not self.host.mini_pane.vol.isSliderDown()
        ):
            shown = self.vol.value()
            if value is not None and abs(float(value) - shown) >= 0.5:
                self.sync_ui(self.read_volume(shown), self._muted)

    def hold_feedback(self) -> None:
        self._volume_hold.stop()
        self.fade_feedback(True)

    def release_slider(self) -> None:
        self._volume_hold.stop()
        self.fade_feedback(False)

    def cancel_gesture(self, *, immediate: bool = False, fade: bool = True) -> None:
        self._volume_watch.stop()
        if fade or immediate:
            self._volume_hold.stop()
        self._volume_press = None
        self._volume_dragging = False
        self._volume_up_ts = 0.0
        if QWidget.mouseGrabber() is self.host.mute_btn:
            self.host.mute_btn.releaseMouse()
        self.host.mute_btn.setDown(False)
        self.vol.setRepeatAction(QSlider.SliderAction.SliderNoAction)
        self.vol.setSliderDown(False)
        if fade or immediate:
            self.fade_feedback(False, immediate=immediate)

    def _check_volume_gesture(self) -> None:
        if self._sample_volume_cursor:
            import ctypes

            user32 = ctypes.windll.user32
            left = 0x02 if user32.GetSystemMetrics(23) else 0x01
            # Lightshot может забрать отпускание мыши до того, как его увидит Qt.
            down = bool(user32.GetAsyncKeyState(left) & 0x8000)
        else:
            down = bool(QApplication.mouseButtons() & Qt.LeftButton)
        if down:
            self._volume_up_ts = 0.0
            if self._sample_volume_cursor and self._volume_press is not None:
                self._apply_volume_drag(float(QCursor.pos().x()))
        elif self._volume_press is not None and not self._volume_dragging:
            # Даём обычному MouseButtonRelease достаточное окно, чтобы короткий клик не терялся.
            now = time.monotonic()
            if self._volume_up_ts == 0.0:
                self._volume_up_ts = now
            if now - self._volume_up_ts < 0.12:
                return
            self.cancel_gesture(fade=False)
        else:
            self.cancel_gesture()

    def _set_volume_alpha(self, alpha: float) -> None:
        self._volume_alpha = alpha
        timeline = self._timeline
        if alpha <= 0.0:
            # В покое снимаем оба QGraphicsOpacityEffect, чтобы полоса перемотки рисовалась напрямую.
            if timeline is not None and self._timeline_opacity is not None:
                timeline.setGraphicsEffect(None)
                self._timeline_opacity = None
            if self._volume_opacity is not None:
                self.wrap.setGraphicsEffect(None)
                self._volume_opacity = None
            self.wrap.hide()
            return
        tl_alpha = max(0.0, 1.0 - 4.0 * alpha)
        vol_alpha = max(0.0, (alpha - 0.25) / 0.75)
        if timeline is not None:
            if self._timeline_opacity is None:
                self._timeline_opacity = QGraphicsOpacityEffect(timeline)
                timeline.setGraphicsEffect(self._timeline_opacity)
            self._timeline_opacity.setOpacity(tl_alpha)
        if vol_alpha >= 1.0:
            if self._volume_opacity is not None:
                self.wrap.setGraphicsEffect(None)
                self._volume_opacity = None
        else:
            if self._volume_opacity is None:
                self._volume_opacity = QGraphicsOpacityEffect(self.wrap)
                self.wrap.setGraphicsEffect(self._volume_opacity)
            self._volume_opacity.setOpacity(vol_alpha)
        if alpha > 0.25 and self.wrap.isHidden():
            self.wrap.show()
            self.wrap.raise_()
        elif alpha <= 0.25:
            self.wrap.hide()

    def fade_feedback(self, show: bool, *, immediate: bool = False) -> None:
        target = float(show)
        if (
            not immediate
            and self._volume_animation.endValue() == target
            and self._volume_animation.state() == QAbstractAnimation.State.Running
        ):
            return
        self._volume_animation.stop()
        start = self._volume_alpha
        if immediate or not self.host.cfg.animations or abs(target - start) < 1e-4:
            self._set_volume_alpha(target)
            return
        with QSignalBlocker(self._volume_animation):
            self._volume_animation.setCurrentTime(0)
            self._volume_animation.setDuration(100 if show else 500)
            self._volume_animation.setStartValue(start)
            self._volume_animation.setEndValue(target)
        self._volume_animation.start()

    def handle_slider_event(self, e: Any) -> bool:
        kind = e.type()
        if kind == QEvent.Wheel and self.wheel_volume(e.angleDelta().y()):
            e.accept()
            return True
        if kind == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
            self.hold_feedback()
        elif kind == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
            if not self.vol.isSliderDown():
                self.release_slider()
        elif kind in (QEvent.Hide, QEvent.UngrabMouse) and self._volume_watch.isActive():
            self.cancel_gesture()
        elif kind == QEvent.MouseMove and e.buttons() & Qt.LeftButton and not self.vol.isSliderDown():
            return True
        return False

    def handle_gesture(self, e: Any) -> bool:
        kind = e.type()
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and e.button() == Qt.LeftButton:
            self._volume_hold.stop()
            x = float(e.globalPosition().x())
            self._volume_press = (x, x, float(self.vol.value()))
            self._volume_dragging = False
            self._volume_up_ts = 0.0
            self.host.mute_btn.setDown(True)
            self.host.mute_btn.grabMouse()
            self._volume_watch.start()
            return True
        if self._volume_press is None:
            return False
        if kind == QEvent.MouseMove:
            self._apply_volume_drag(float(e.globalPosition().x()))
            return True
        if kind == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
            was_dragging = self._volume_dragging
            if was_dragging:
                self._apply_volume_drag(float(e.globalPosition().x()))
            in_hit = self.host.mute_btn.rect().adjusted(-12, -12, 12, 12).contains(e.position().toPoint())
            self.cancel_gesture(fade=was_dragging)
            if not was_dragging and in_hit:
                self.host.mute_btn.click()
            return True
        if kind in (QEvent.Hide, QEvent.UngrabMouse):
            self.cancel_gesture()
        return False

    def _apply_volume_drag(self, x: float) -> None:
        if self._volume_press is None:
            return
        start_x, last_x, level = self._volume_press
        if not self._volume_dragging:
            threshold = max(6, QApplication.startDragDistance())
            if abs(x - start_x) < threshold:
                return
            self._volume_dragging = True
            self.host.mute_btn.setDown(False)
            self._volume_hold.stop()
            if not self.host.is_scrubbing():
                self.fade_feedback(True, immediate=True)
            # Начинаем отсчёт изменения громкости с точки порога, без скачка
            self._volume_press = (start_x, x, level)
            return
        dx = x - last_x
        # Храним дробный шаг и обрезаем его на границах, чтобы обратное
        # движение начиналось сразу, даже если курсор вышел далеко за шкалу.
        level = max(0.0, min(100.0, level + dx * 100 / 160))
        self._volume_press = (start_x, x, level)
        volume = round(level)
        if volume != self.vol.value() or (volume > 0 and self._muted):
            self.on_slider(volume)

    def wheel_volume(self, delta: int) -> bool:
        if not delta:
            return False
        step = self.host.cfg.wheel_volume_step * (1 if delta > 0 else -1)
        self.on_slider(self.vol.value() + step)
        if not self.host.is_mini_mode() and not self.host.is_scrubbing():
            self.fade_feedback(True)
            if not self._volume_watch.isActive():
                self._volume_hold.start()
        return True
