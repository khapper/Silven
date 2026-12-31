"""Нижняя панель просмотра фото и пустой стартовый экран (--photo без файла)."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, theme
from ..paths import ASSETS_DIR
from ..settings import Settings
from ..titlebar import install_body_drag
from .common import TRANSLUCENT


def _viewer_icon(name: str) -> QIcon:
    """Панель просмотра не зависит от шрифта системных значков и редактора."""
    pix = QPixmap(36, 36)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(theme.TEXT), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if name in ("prev_file", "next_file", "chev_left", "chev_right"):
        if name in ("next_file", "chev_right"):
            p.translate(18, 0)
            p.scale(-1, 1)
        p.drawLine(12, 4, 7, 9)
        p.drawLine(7, 9, 12, 14)
        if name.endswith("_file"):
            p.drawLine(4, 4, 4, 14)
    elif name == "fullscreen":
        p.translate(9, 9)
        for _ in range(4):
            p.drawLine(-7, -7, -2, -7)
            p.drawLine(-7, -7, -7, -2)
            p.rotate(90)
    elif name == "rotate":
        p.drawArc(3, 3, 12, 12, 50 * 16, 290 * 16)
        p.drawLine(13, 1, 13, 5)
        p.drawLine(13, 5, 9, 5)
    elif name == "edit":
        p.translate(9, 9)
        p.rotate(45)
        p.drawRect(QRectF(-2, -8, 4, 13))
        p.drawLine(-2, 5, 0, 8)
        p.drawLine(2, 5, 0, 8)
        p.drawLine(-2, -5, 2, -5)
    elif name == "crop":
        p.drawLine(5, 2, 5, 13)
        p.drawLine(5, 13, 16, 13)
        p.drawLine(2, 5, 13, 5)
        p.drawLine(13, 5, 13, 16)
    elif name == "info":
        p.drawEllipse(QRectF(2.5, 2.5, 13.0, 13.0))
        p.drawLine(9, 8, 9, 12)
        p.setBrush(QColor(theme.TEXT))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(8.1, 4.9, 1.8, 1.8))
    p.end()
    return QIcon(pix)


class PhotoToolbar(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PhotoToolbar")
        self.setAttribute(Qt.WA_StyledBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(2)
        self._buttons = []

        def tool(icon_name, tip):
            b = QToolButton()
            b.setIcon(_viewer_icon(icon_name))
            b.setAccessibleName(tip)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            lay.addWidget(b)
            self._buttons.append(b)
            return b

        def sep():
            line = QFrame(objectName="PhotoSep")
            line.setFixedSize(1, 18)
            lay.addSpacing(3)
            lay.addWidget(line)
            lay.addSpacing(3)

        self.first = tool("prev_file", "First photo (Home)")
        self.prev = tool("chev_left", "Previous photo (←)")
        self.counter = QLabel("", objectName="PhotoCounter")
        self.counter.setAlignment(Qt.AlignCenter)
        self.counter.setMinimumWidth(44)
        lay.addWidget(self.counter)
        self.next = tool("chev_right", "Next photo (→)")
        self.last = tool("next_file", "Last photo (End)")
        sep()
        self.rotate = tool("rotate", "Rotate right (R), Shift+R — left")
        self.crop = tool("crop", "Crop: drag a frame, Enter — save a copy (C)")
        self.edit = tool("edit", "Open or close the photo editor")
        self.edit.setCheckable(True)
        sep()
        self.info = tool("info", "Photo info / EXIF (F3)")
        self.fullscreen = tool("fullscreen", "Full screen (F / F11)")

    def measure_for_width(self, available_width):
        layout = self.layout()
        # Measure the actual styled frame, gaps and counter separately from the buttons.
        used = sum(layout.itemAt(layout.indexOf(b)).sizeHint().width() for b in self._buttons)
        overhead = self.sizeHint().width() - used
        cap = max(1, (available_width - overhead) // len(self._buttons))
        for button in self._buttons:
            width = min(button.sizeHint().width(), cap)
            if button.maximumWidth() != width:
                button.setFixedWidth(width)
        layout.activate()
        return self.sizeHint()


class _PhotoHome(QWidget):
    """Пустой стартовый экран для --photo без файла (аналог видео-заставки)."""

    open_clicked = Signal()
    recent_clicked = Signal(str)

    def __init__(self, parent=None, *, animations: Callable[[], bool] | None = None):
        super().__init__(parent)
        self.setObjectName("Placeholder")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Ignored)
        from ..widgets.magic import MagicBackdrop

        self._magic = MagicBackdrop(self, animations=animations)
        self._icon = QIcon(str(ASSETS_DIR / "photo.ico"))
        if self._icon.isNull():
            self._icon = QIcon(str(ASSETS_DIR / "logo.png"))

        self.logo = QLabel(alignment=Qt.AlignCenter)
        self.logo.setFixedSize(84, 84)
        self._sync_logo(84)

        self.title_lbl = QLabel(f"{APP_NAME} Photo", objectName="Title", alignment=Qt.AlignCenter)
        self.hint_lbl = QLabel("Drop a photo here or open a file", objectName="Hint", alignment=Qt.AlignCenter)
        btn = QPushButton("Open Photo…", cursor=Qt.PointingHandCursor)
        btn.setProperty("primary", True)
        btn.setFocusPolicy(Qt.NoFocus)
        btn.clicked.connect(self.open_clicked)

        self.recent_header = QLabel("RECENT", objectName="RecentHeader", alignment=Qt.AlignCenter)
        self.recent_box = QFrame(objectName="RecentList")
        self.recent_box.setFixedWidth(420)
        self.recent_lay = QVBoxLayout(self.recent_box)
        self.recent_lay.setContentsMargins(6, 6, 6, 6)
        self.recent_lay.setSpacing(2)
        self._rows: list[QPushButton] = []

        lay = QVBoxLayout(self)
        lay.addStretch(3)
        lay.addWidget(self.logo, 0, Qt.AlignHCenter)
        lay.addSpacing(12)
        lay.addWidget(self.title_lbl)
        lay.addSpacing(2)
        lay.addWidget(self.hint_lbl)
        lay.addSpacing(16)
        lay.addWidget(btn, 0, Qt.AlignHCenter)
        lay.addSpacing(20)
        lay.addWidget(self.recent_header, 0, Qt.AlignHCenter)
        lay.addSpacing(4)
        lay.addWidget(self.recent_box, 0, Qt.AlignHCenter)
        lay.addStretch(4)
        recent_fn = getattr(getattr(parent, "cfg", None), "recent_photos", None)
        self.set_recent((recent_fn() if callable(recent_fn) else Settings().recent_photos())[:4])
        install_body_drag(self)

    def _sync_logo(self, size: int):
        pm = self._icon.pixmap(size, size)
        self.logo.setFixedSize(size, size)
        self.logo.setPixmap(pm)

    def set_recent(self, paths: list[str]):
        while self.recent_lay.count():
            item = self.recent_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._rows = []
        for raw in paths[:4]:
            p = Path(raw)
            b = QPushButton(p.name, objectName="PhotoRecentItem")
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(raw)
            b.clicked.connect(lambda _=False, path=raw: self.recent_clicked.emit(path))
            self.recent_lay.addWidget(b)
            self._rows.append(b)
        self._fit_height()

    def _fit_height(self):
        h = self.height()
        w = self.width()
        logo_sz = 84 if h >= 380 else (68 if h >= 260 else 52)
        self._sync_logo(logo_sz)
        self.hint_lbl.setVisible(h >= 340)
        self.title_lbl.setVisible(h >= 270)
        base = logo_sz + 140 + (36 if h >= 270 else 0) + (22 if h >= 340 else 0)
        fit = max(0, min(len(self._rows), (h - base) // 36))
        for i, row in enumerate(self._rows):
            row.setVisible(i < fit)
        if w > 0:
            self.recent_box.setFixedWidth(max(220, min(420, w - 40)))
        self.recent_header.setVisible(fit > 0)
        self.recent_box.setVisible(fit > 0)

    def sync_magic(self) -> None:
        self._magic.sync()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_height()

    def showEvent(self, e):
        super().showEvent(e)
        self._magic.start()

    def hideEvent(self, e):
        self._magic.stop()
        super().hideEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        win = self.window()
        if win is not None and hasattr(win, "view_paint_options"):
            win_glass, backdrop, win_tint_alpha = win.view_paint_options()
        else:
            win_cfg = getattr(win, "cfg", None)
            win_glass = bool(getattr(win_cfg, "photo_glass", True)) and not getattr(win, "_system_frame", False)
            backdrop = bool(getattr(win, "backdrop", False))
            win_tint_alpha = getattr(win_cfg, "photo_tint_alpha", None)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        if TRANSLUCENT and win_glass and backdrop:
            # Единая плотность «стекла» со стартовым хабом и видео-заставкой (1.0×).
            p.fillRect(self.rect(), theme.tint_color(1.0, tint_alpha=win_tint_alpha))
        else:
            bg = QColor(14, 14, 18, 190) if (TRANSLUCENT and win_glass) else QColor(theme.PANEL).darker(135)
            p.fillRect(self.rect(), bg)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        self._magic.paint(p, self.width(), self.height(), self.devicePixelRatioF(), QColor(theme.ACCENT).lighter(125))
        p.end()
