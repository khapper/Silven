"""Минималистичный компактный режим аудиоплеера (появляется при сворачивании с Always on Top)."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..widgets.common import PlaybackButton
from ..widgets.sliders import AppleSlider
from .common import MarqueeLabel, paint_repeat_icon


def _rounded_perimeter_path(box: QRectF, radius: float, fraction: float) -> QPainterPath:
    """Путь по часовой стрелке вдоль периметра скруглённого прямоугольника на долю fraction (0..1)."""
    path = QPainterPath()
    frac = max(0.0, min(1.0, float(fraction)))
    if frac <= 0.0:
        return path

    l, t, ri, b = box.left(), box.top(), box.right(), box.bottom()
    r = max(0.0, min(radius, (ri - l) / 2.0, (b - t) / 2.0))
    w_s = max(0.0, ri - l - 2.0 * r)
    h_s = max(0.0, b - t - 2.0 * r)
    arc_len = 0.5 * math.pi * r
    total = 2.0 * w_s + 2.0 * h_s + 4.0 * arc_len
    if total <= 0.0:
        return path

    if frac >= 1.0 - 1e-6:
        path.addRoundedRect(box, r, r)
        return path

    rem = total * frac
    path.moveTo(l + r, t)
    segments = (
        ("line", w_s, (l + r, t), (ri - r, t)),
        ("arc", arc_len, QRectF(ri - 2.0 * r, t, 2.0 * r, 2.0 * r), 90.0),
        ("line", h_s, (ri, t + r), (ri, b - r)),
        ("arc", arc_len, QRectF(ri - 2.0 * r, b - 2.0 * r, 2.0 * r, 2.0 * r), 0.0),
        ("line", w_s, (ri - r, b), (l + r, b)),
        ("arc", arc_len, QRectF(l, b - 2.0 * r, 2.0 * r, 2.0 * r), 270.0),
        ("line", h_s, (l, b - r), (l, t + r)),
        ("arc", arc_len, QRectF(l, t, 2.0 * r, 2.0 * r), 180.0),
    )
    for seg in segments:
        if rem <= 1e-6:
            break
        kind, seg_len = seg[0], seg[1]
        if seg_len <= 1e-6:
            continue
        if kind == "line":
            (_, _, (x0, y0), (x1, y1)) = seg
            if rem >= seg_len:
                path.lineTo(x1, y1)
                rem -= seg_len
            else:
                k = rem / seg_len
                path.lineTo(x0 + (x1 - x0) * k, y0 + (y1 - y0) * k)
                break
        else:
            (_, _, arc_rect, start_ang) = seg
            if rem >= seg_len:
                path.arcTo(arc_rect, start_ang, -90.0)
                rem -= seg_len
            else:
                path.arcTo(arc_rect, start_ang, -90.0 * (rem / seg_len))
                break
    return path


def _perimeter_locate(box: QRectF, radius: float, pos: QPointF) -> tuple[float, float]:
    """Найти ближайшую к pos точку на скруглённом периметре box; вернуть (долю 0..1, расстояние в px)."""
    l, t, ri, b = box.left(), box.top(), box.right(), box.bottom()
    r = max(0.0, min(radius, (ri - l) / 2.0, (b - t) / 2.0))
    w_s = max(0.0, ri - l - 2.0 * r)
    h_s = max(0.0, b - t - 2.0 * r)
    arc_len = 0.5 * math.pi * r
    total = 2.0 * w_s + 2.0 * h_s + 4.0 * arc_len
    if total <= 0.0:
        return 0.0, 0.0

    px, py = float(pos.x()), float(pos.y())
    best_d2 = float("inf")
    best_len = 0.0
    acc = 0.0

    segments = (
        ("line", w_s, (l + r, t), (ri - r, t)),
        ("arc", arc_len, (ri - r, t + r), 90.0),
        ("line", h_s, (ri, t + r), (ri, b - r)),
        ("arc", arc_len, (ri - r, b - r), 0.0),
        ("line", w_s, (ri - r, b), (l + r, b)),
        ("arc", arc_len, (l + r, b - r), 270.0),
        ("line", h_s, (l, b - r), (l, t + r)),
        ("arc", arc_len, (l + r, t + r), 180.0),
    )
    for seg in segments:
        kind, seg_len = seg[0], seg[1]
        if seg_len <= 1e-6:
            continue
        if kind == "line":
            (_, _, (x0, y0), (x1, y1)) = seg
            dx, dy = x1 - x0, y1 - y0
            k = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / (dx * dx + dy * dy)))
            qx, qy = x0 + dx * k, y0 + dy * k
        else:
            (_, _, (acx, acy), start_ang) = seg
            ang = math.degrees(math.atan2(acy - py, px - acx))
            cw = (start_ang - ang) % 360.0
            if cw > 90.0:
                cw = 0.0 if cw > 225.0 else 90.0
            k = cw / 90.0
            rad = math.radians(start_ang - cw)
            qx, qy = acx + r * math.cos(rad), acy - r * math.sin(rad)
        d2 = (px - qx) ** 2 + (py - qy) ** 2
        if d2 < best_d2:
            best_d2 = d2
            best_len = acc + k * seg_len
        acc += seg_len

    return max(0.0, min(1.0, best_len / total)), math.sqrt(best_d2)


def _perimeter_fraction_at(box: QRectF, radius: float, pos: QPointF) -> float:
    """Найти ближайшую к pos точку на скруглённом периметре box и вернуть долю пути (0..1)."""
    return _perimeter_locate(box, radius, pos)[0]


class _MiniCoverThumb(QWidget):
    """Мини-обложка: перемотка только по внешней рамке прогресса, клик внутрь меняет режим повтора."""

    BORDER_HIT_PX = 5.0

    seek_fraction = Signal(float)
    scrub_started = Signal()
    scrub_finished = Signal()
    repeat_clicked = Signal()

    expand_requested = Signal()

    def __init__(self, size: int = 58, parent=None, *, expand_only=False):
        super().__init__(parent)
        self.expand_only = expand_only
        if expand_only:
            self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(size, size)
        self.setMouseTracking(True)
        self._pixmap = QPixmap()
        self._scaled: tuple[float, QPixmap] | None = None
        self._progress = 0.0
        self._scrubbing = False
        self._clicking_repeat = False
        self._press_pos: QPointF | None = None
        self._repeat_mode = "all"
        self._repeat_hint = ""
        self._hint_timer = QTimer(self, singleShot=True, interval=950)
        self._hint_timer.timeout.connect(self._clear_repeat_hint)

    def _track_box(self) -> tuple[QRectF, float]:
        return QRectF(2.0, 2.0, self.width() - 4.0, self.height() - 4.0), 9.0

    def is_border_pos(self, pos: QPointF) -> bool:
        """Проверить, попал ли курсор именно в тонкую зону рамки прогресса."""
        box, radius = self._track_box()
        return _perimeter_locate(box, radius, pos)[1] <= self.BORDER_HIT_PX

    def set_image(self, img: QImage | None):
        if img is not None and not img.isNull():
            self._pixmap = QPixmap.fromImage(img)
        else:
            self._pixmap = QPixmap()
        self._scaled = None
        self.update()

    def cancel_scrub(self):
        self._scrubbing = False
        self._clicking_repeat = False
        self._press_pos = None

    def set_progress(self, pos: float, duration: float):
        if self._scrubbing:
            return
        frac = max(0.0, min(1.0, float(pos) / float(duration))) if duration > 0 else 0.0
        if abs(frac - self._progress) >= 0.01 or (frac == 0.0 and self._progress != 0.0):
            self._progress = frac
            self.update()

    def set_repeat_mode(self, mode: str, *, flash: bool = False):
        self._repeat_mode = mode if mode in ("all", "one", "off") else "all"
        if flash:
            self._repeat_hint = self._repeat_mode
            self._hint_timer.start()
            self.update()
        elif self._repeat_hint:
            self._repeat_hint = ""
            self._hint_timer.stop()
            self.update()

    def _clear_repeat_hint(self):
        if self._repeat_hint:
            self._repeat_hint = ""
            self.update()

    def _emit_seek_at(self, pos: QPointF):
        box, radius = self._track_box()
        frac = _perimeter_fraction_at(box, radius, pos)
        self._progress = frac
        self.update()
        self.seek_fraction.emit(frac)

    def mouseDoubleClickEvent(self, e):
        super().mouseDoubleClickEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            if self.expand_only:
                self._scrubbing = False
                self._clicking_repeat = True
                self._press_pos = e.position()
                e.accept()
                return
            box, radius = self._track_box()
            frac, dist = _perimeter_locate(box, radius, e.position())
            if dist <= self.BORDER_HIT_PX:
                self._scrubbing = True
                self._clicking_repeat = False
                self._press_pos = None
                self._progress = frac
                self.update()
                self.scrub_started.emit()
                self.seek_fraction.emit(frac)
            else:
                self._scrubbing = False
                self._clicking_repeat = True
                self._press_pos = e.position()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._scrubbing:
            if not (e.buttons() & Qt.LeftButton):
                self._scrubbing = False
            else:
                self._emit_seek_at(e.position())
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._scrubbing and e.button() == Qt.LeftButton:
            self._emit_seek_at(e.position())
            self._scrubbing = False
            self.scrub_finished.emit()
            e.accept()
            return
        if self._clicking_repeat and e.button() == Qt.LeftButton:
            pressed = self._press_pos
            self._clicking_repeat = False
            self._press_pos = None
            moved = (e.position() - pressed).manhattanLength() if pressed is not None else 0.0
            if moved <= 8.0 and self.rect().contains(e.position().toPoint()):
                self.repeat_clicked.emit()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        box, radius = self._track_box()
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
        p.restore()

        if self._repeat_hint:
            pill = QRectF(box.center().x() - 14.0, box.center().y() - 13.0, 28.0, 26.0)
            p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
            p.setBrush(QColor(12, 12, 16, 198))
            p.drawRoundedRect(pill, 8.0, 8.0)
            icon_col = (
                QColor(theme.ACCENT_HI)
                if self._repeat_hint in ("all", "one")
                else QColor(255, 255, 255, 118)
            )
            paint_repeat_icon(p, pill.center().x(), pill.center().y() - 0.8, icon_col, self._repeat_hint)

        if not self.expand_only:
            # Постоянная видимая рамка-дорожка прямо на обложке, по которой едет прогресс-бар
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 125), 3.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawRoundedRect(box, radius, radius)
            p.setPen(QPen(QColor(255, 255, 255, 64), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawRoundedRect(box, radius, radius)
            if self._progress > 0.0:
                prog_path = _rounded_perimeter_path(box, radius, self._progress)
                pen = QPen(QColor(theme.ACCENT_HI), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                p.setPen(pen)
                p.drawPath(prog_path)
        else:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
            p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        p.end()


class _ExpandPlayerButton(QToolButton):
    """A small window expanding into a larger one, independent of system icon fonts."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(28, 28)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Return to full player")
        self.setToolTip("Return to full player")

    def paintEvent(self, event):
        from ..widgets.common import paint_expand_player_icon

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 40 if self.isDown() else 26 if self.underMouse() else 12))
        p.drawRoundedRect(QRectF(self.rect()), 8, 8)
        paint_expand_player_icon(p, QRectF(self.rect()), QColor(theme.TEXT), QColor(theme.ACCENT_HI))
        p.end()


class MiniPlayerBar(QWidget):
    """Компактный мини-плеер (326×78): обложка с прогрессом по краям, транспорт, разделитель, окна и громкость."""

    MINI_SIZE = (326, 78)

    minimize_clicked = Signal()
    restore_clicked = Signal()
    close_clicked = Signal()
    prev_clicked = Signal()
    play_clicked = Signal()
    next_clicked = Signal()
    repeat_clicked = Signal()
    seek_fraction_requested = Signal(float)
    scrub_started = Signal()
    scrub_finished = Signal()
    mute_clicked = Signal()
    volume_changed = Signal(int)

    def __init__(self, parent=None, *, single_row=False):
        super().__init__(parent)
        self.single_row = single_row
        self.setMouseTracking(True)

        # Единая сетка 2×7 гарантирует строго общую вертикальную ось для нижних и верхних контролов
        grid = QGridLayout(self)
        if not single_row:
            grid.setContentsMargins(10, 8, 10, 8)
            grid.setHorizontalSpacing(0)
            grid.setVerticalSpacing(3)
            grid.setRowMinimumHeight(0, 29)
            grid.setRowMinimumHeight(1, 30)
            grid.setColumnMinimumWidth(1, 8)
            grid.setColumnMinimumWidth(2, 125)
            grid.setColumnStretch(2, 1)
            grid.setColumnMinimumWidth(3, 6)
            grid.setColumnMinimumWidth(5, 6)
            grid.setColumnMinimumWidth(6, 102)

        self.cover = _MiniCoverThumb(46 if single_row else 58, self, expand_only=single_row)
        self.cover.seek_fraction.connect(self.seek_fraction_requested)
        self.cover.scrub_started.connect(self.scrub_started)
        self.cover.scrub_finished.connect(self.scrub_finished)
        self.cover.repeat_clicked.connect(self.repeat_clicked)

        self.title_lbl = MarqueeLabel(
            "No audio loaded",
            align=Qt.AlignLeft,
            font_px=12,
            weight=theme.SEMIBOLD,
            color=theme.TEXT,
            hint_max_w=125,
            parent=self,
        )
        self.title_lbl.setMinimumWidth(80)
        self.title_lbl.setFixedHeight(16)
        self.title_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        self.artist_lbl = MarqueeLabel(
            "",
            align=Qt.AlignLeft,
            font_px=10,
            weight=QFont.Normal,
            color=theme.SECONDARY,
            hint_max_w=125,
            parent=self,
        )
        self.artist_lbl.setMinimumWidth(80)
        self.artist_lbl.setFixedHeight(13)
        self.artist_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        ctrl = QHBoxLayout()
        ctrl.setContentsMargins(0, 0, 0, 0)
        ctrl.setSpacing(12)
        self.prev_btn = self._icon_btn("prev_file", 11.5, 26)
        self.prev_btn.clicked.connect(self.prev_clicked)

        self.play_btn = PlaybackButton()
        pf = theme.icon_font(12)
        if pf is not None:
            self.play_btn.setFont(pf)
        self.play_btn.setText(theme.icon("play"))
        self.play_btn.setObjectName("AudioPlayBtn")
        self.play_btn.setFixedSize(30, 30)
        self.play_btn.setFocusPolicy(Qt.NoFocus)
        self.play_btn.clicked.connect(self.play_clicked)

        self.next_btn = self._icon_btn("next_file", 11.5, 26)
        self.next_btn.clicked.connect(self.next_clicked)

        ctrl.addStretch(1)
        ctrl.addWidget(self.prev_btn, 0, Qt.AlignVCenter)
        ctrl.addWidget(self.play_btn, 0, Qt.AlignVCenter)
        ctrl.addWidget(self.next_btn, 0, Qt.AlignVCenter)
        ctrl.addStretch(1)

        self.separator = QFrame(self)
        self.separator.setObjectName("MiniSep")
        self.separator.setFixedSize(1, 52)

        self.min_btn = self._chrome_btn("win_min", danger=False)
        self.min_btn.clicked.connect(self.minimize_clicked)
        self.restore_btn = _ExpandPlayerButton(self) if single_row else self._chrome_btn("win_restore", danger=False)
        self.restore_btn.clicked.connect(self.restore_clicked)
        self.close_btn = self._chrome_btn("win_close", danger=True)
        self.close_btn.clicked.connect(self.close_clicked)
        vol_row = QHBoxLayout()
        vol_row.setContentsMargins(0, 0, 0, 0)
        vol_row.setSpacing(2)
        self.mute_btn = self._icon_btn("volume", 10.5, 24)
        self.mute_btn.clicked.connect(self.mute_clicked)

        self.vol = AppleSlider(track=3, fill="#ffffff", parent=self)
        self.vol.unsetCursor()
        self.vol.pad = 5
        self.vol.setFixedWidth(76)
        self.vol.setRange(0, 100)
        self.vol.valueChanged.connect(self.volume_changed)
        vol_row.addWidget(self.mute_btn, 0, Qt.AlignVCenter)
        vol_row.addWidget(self.vol, 0, Qt.AlignVCenter)
        if single_row:
            self.title_lbl.hide()
            self.artist_lbl.hide()
            self.min_btn.hide()
            self.close_btn.hide()
            self.separator.setFixedHeight(24)
            ctrl.setSpacing(6)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(0)
            grid.setVerticalSpacing(0)
            # Выравниваем видимые края на 10 px: у cover встроенный отступ 2 px,
            # у progress pad=8 px (запас под ручку 7.5 px с тенью без обрезки).
            top_row = QHBoxLayout()
            top_row.setContentsMargins(8, 5, 10, 0)
            top_row.setSpacing(6)
            top_row.addWidget(self.cover)
            top_row.addLayout(ctrl, 1)
            top_row.addWidget(self.separator)
            top_row.addLayout(vol_row)
            top_row.addWidget(self.restore_btn)
            grid.addLayout(top_row, 0, 0)
            self.progress = AppleSlider(track=3, fill=theme.ACCENT_HI, parent=self)
            self.progress.setAccessibleName("Playback position")
            self.progress.setFixedHeight(18)
            self.progress.pad = 8
            self.progress.setRange(0, 10000)
            self.progress.sliderPressed.connect(self.scrub_started)
            self.progress.sliderReleased.connect(self.scrub_finished)
            self.progress.valueChanged.connect(lambda value: self.seek_fraction_requested.emit(value / 10000))
            prog_row = QHBoxLayout()
            prog_row.setContentsMargins(2, 0, 2, 2)
            prog_row.setSpacing(0)
            prog_row.addWidget(self.progress)
            grid.addLayout(prog_row, 1, 0)
        else:
            grid.addWidget(self.cover, 0, 0, 2, 1, Qt.AlignCenter)
            meta_col = QVBoxLayout()
            meta_col.setContentsMargins(0, 0, 0, 0)
            meta_col.setSpacing(0)
            meta_col.addWidget(self.title_lbl)
            meta_col.addWidget(self.artist_lbl)
            grid.addLayout(meta_col, 0, 2, Qt.AlignVCenter)
            grid.addLayout(ctrl, 1, 2)
            grid.addWidget(self.separator, 0, 4, 2, 1, Qt.AlignCenter)
            win_row = QHBoxLayout()
            win_row.setContentsMargins(0, 0, 0, 0)
            win_row.setSpacing(0)
            win_row.addWidget(self.min_btn, 0, Qt.AlignVCenter)
            win_row.addStretch(1)
            win_row.addWidget(self.restore_btn, 0, Qt.AlignVCenter)
            win_row.addStretch(1)
            win_row.addWidget(self.close_btn, 0, Qt.AlignVCenter)
            grid.addLayout(win_row, 0, 6)

            grid.addLayout(vol_row, 1, 6)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.single_row:
            self.vol.setVisible(event.size().width() >= 310)

    @staticmethod
    def _icon_btn(icon_name: str, size: float, fixed: int) -> QToolButton:
        b = QToolButton()
        b.setObjectName("AudioMiniIconBtn")
        b.setProperty("btnSize", str(fixed))
        f = theme.icon_font(size)
        if f is not None:
            b.setFont(f)
        b.setText(theme.icon(icon_name))
        b.setFixedSize(fixed, fixed)
        b.setFocusPolicy(Qt.NoFocus)
        return b

    @staticmethod
    def _chrome_btn(icon_name: str, *, danger: bool) -> QToolButton:
        b = QToolButton()
        b.setObjectName("AudioMiniChromeBtn")
        b.setProperty("danger", bool(danger))
        f = theme.icon_font(8.5)
        if f is not None:
            b.setFont(f)
        b.setText(theme.icon(icon_name))
        b.setFixedSize(24, 22)
        b.setFocusPolicy(Qt.NoFocus)
        return b

    def set_title(self, text: str, artist: str = ""):
        self.title_lbl.setText(text or "No audio loaded")
        self.artist_lbl.setText(artist or "")

    def set_paused(self, paused: bool):
        self.play_btn.setText(theme.icon("play" if paused else "pause"))

    def set_volume_state(self, vol: int, muted: bool):
        self.vol.blockSignals(True)
        self.vol.setValue(vol)
        self.vol.blockSignals(False)
        self.mute_btn.setText(theme.icon("mute" if muted or vol == 0 else "volume"))

    def set_nav_enabled(self, multi: bool, *, has_track=False):
        self.prev_btn.setEnabled(multi or has_track)
        self.next_btn.setEnabled(multi)

    def cancel_scrub(self):
        self.cover.cancel_scrub()
        if self.single_row:
            self.progress.setSliderDown(False)

    def set_progress(self, pos: float, duration: float):
        if self.single_row:
            if self.isVisible() and not self.progress.isSliderDown():
                self.progress.setEnabled(duration > 0)
                with QSignalBlocker(self.progress):
                    self.progress.setValue(round(10000 * pos / duration) if duration > 0 else 0)
        else:
            self.cover.set_progress(pos, duration)

    def set_repeat_mode(self, mode: str, *, flash: bool = False):
        self.cover.set_repeat_mode(mode, flash=flash)
