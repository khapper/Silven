"""Стартовый экран: логотип, недавние файлы, фоновая картинка."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, theme
from ..paths import ASSETS_DIR
from .magic import MagicBackdrop


# ==========================================================================
# Заставка
# ==========================================================================
class AppLogo(QWidget):
    """Значок приложения (assets/logo.png)."""

    def __init__(self, size: int = 76, parent=None):
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)
        self._image = QImage(str(ASSETS_DIR / "logo.png"))

    def set_size(self, size: int) -> None:
        if size != self._size:
            self._size = size
            self.setFixedSize(size, size)
            self.update()

    def paintEvent(self, e):
        if self._image.isNull():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF(self.rect()), self._image)
        p.end()


class RecentRow(QFrame):
    clicked = Signal(str)

    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.setObjectName("RecentItem")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setAttribute(Qt.WA_Hover)
        self.setCursor(Qt.PointingHandCursor)
        self.path = path
        self.setToolTip(path)
        p = Path(path)
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 7, 12, 7)
        v.setSpacing(1)
        name = QLabel(p.name)
        name.setStyleSheet(f"color: {theme.TEXT};")
        folder = QLabel()
        folder.setStyleSheet(f"color: {theme.SECONDARY}; font-size: 11px;")
        folder.setText(folder.fontMetrics().elidedText(str(p.parent), Qt.ElideMiddle, 400))
        for lbl in (name, folder):
            lbl.setTextFormat(Qt.PlainText)
            lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
            v.addWidget(lbl)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.clicked.emit(self.path)


class Placeholder(QWidget):
    open_clicked = Signal()
    recent_clicked = Signal(str)

    def __init__(self, parent=None, *, animations: Callable[[], bool] | None = None):
        super().__init__(parent)
        self.setObjectName("Placeholder")
        self.setAttribute(Qt.WA_StyledBackground)
        # Высота заставки не должна задавать минимум окна: в низком окне она сама
        # прячет лишнее (_fit_height), а место нужно панели монтажа под видео.
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Ignored)
        self._drop = False
        self._bg_path: Path | None = None  # см. set_background
        # Вместо встроенной картинки — магические круги на прозрачном фоне окна
        # (своя картинка из настроек и «без фона» работают как раньше).
        self._magic = MagicBackdrop(self, animations=animations)
        self._apply_art()

        title = QLabel(APP_NAME, objectName="Title", alignment=Qt.AlignCenter)
        hint = QLabel("Drop a video here or open a file", objectName="Hint",
                      alignment=Qt.AlignCenter)
        self.title_lbl = title
        self.hint_lbl = hint
        btn = QPushButton("Open Video…", cursor=Qt.PointingHandCursor)
        btn.setProperty("primary", True)
        btn.setFocusPolicy(Qt.NoFocus)
        btn.clicked.connect(self.open_clicked)
        self.open_btn = btn
        self.error = QLabel("", objectName="Error", alignment=Qt.AlignCenter)
        self.error.setWordWrap(True)
        self.error.hide()

        self.recent_header = QLabel("RECENT", objectName="RecentHeader")
        self.recent_list = QFrame(objectName="RecentList")
        self.recent_list.setFixedWidth(440)
        self.recent_layout = QVBoxLayout(self.recent_list)
        self.recent_layout.setContentsMargins(5, 5, 5, 5)
        self.recent_layout.setSpacing(0)

        keys = QLabel("F1 — keyboard shortcuts", objectName="Hint", alignment=Qt.AlignCenter)
        keys.setStyleSheet(f"color: {theme.TERTIARY}; font-size: 11px;")
        self.keys_hint = keys

        self.logo = AppLogo(88)
        logo_row = QHBoxLayout()
        logo_row.addStretch(1)
        logo_row.addWidget(self.logo)
        logo_row.addStretch(1)

        lay = QVBoxLayout(self)
        lay.addStretch(3)
        lay.addLayout(logo_row)
        lay.addSpacing(14)
        lay.addWidget(title)
        lay.addSpacing(2)
        lay.addWidget(hint)
        lay.addSpacing(18)
        lay.addWidget(btn, 0, Qt.AlignCenter)
        lay.addSpacing(8)
        lay.addWidget(self.error)
        lay.addSpacing(22)
        lay.addWidget(self.recent_header, 0, Qt.AlignHCenter)
        lay.addSpacing(4)
        lay.addWidget(self.recent_list, 0, Qt.AlignHCenter)
        lay.addStretch(4)
        lay.addWidget(keys)
        lay.addSpacing(14)
        self.set_recent([])

    def set_error(self, text: str):
        self.error.setText(text)
        self.error.setVisible(bool(text))

    def set_recent(self, paths: list[str]):
        while self.recent_layout.count():
            item = self.recent_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._rows = []
        for path in paths[:6]:
            row = RecentRow(path)
            row.clicked.connect(self.recent_clicked)
            self.recent_layout.addWidget(row)
            self._rows.append(row)
        self._fit_height()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_height()

    def _fit_height(self):
        """Низкое или узкое окно: сначала прячем лишние строки «Recent», затем
        подсказки и текст заголовка — иконка приложения сохраняется до последнего."""
        h = self.height()
        w = self.width()
        rows = getattr(self, "_rows", [])

        # Иконка имеет высший приоритет: плавно уменьшаем её, но не прячем.
        if h >= 400:
            logo_sz = 88
        elif h >= 270:
            logo_sz = 72
        elif h >= 200:
            logo_sz = 56
        else:
            logo_sz = 44
        self.logo.set_size(logo_sz)
        self.logo.setVisible(True)

        show_title = h >= 280
        show_hint = h >= 350
        show_keys = h >= 420
        self.title_lbl.setVisible(show_title)
        self.hint_lbl.setVisible(show_hint)
        self.keys_hint.setVisible(show_keys)

        base = (
            logo_sz
            + 185  # кнопка Open Video, заголовок RECENT, отступы и поля контейнера
            + (38 if show_title else 0)
            + (24 if show_hint else 0)
            + (32 if show_keys else 0)
        )
        fit = max(0, min(len(rows), (h - base) // 50))
        for i, row in enumerate(rows):
            row.setVisible(i < fit)
        if w > 0:
            self.recent_list.setFixedWidth(max(220, min(440, w - 40)))
        self.recent_header.setVisible(fit > 0)
        self.recent_list.setVisible(fit > 0)

    def set_drop_active(self, active: bool):
        self._drop = active
        self.update()

    # --- фон: встроенная картинка, своя из настроек или никакой ----------------
    def set_background(self, path: Path | None):
        """Сменить картинку фона (None — без фона). Файла нет — фон просто не рисуется."""
        self._bg_path = path
        if hasattr(self, "_bg_src"):
            del self._bg_src  # перечитать при следующей отрисовке
        self._apply_art()
        self.update()

    def _circles(self) -> bool:
        """Выбран встроенный фон — рисуем магические круги вместо картинки."""
        return self._bg_path is None

    def _apply_art(self):
        # свой непрозрачный фон (#Placeholder в теме) — только для картинки и «без фона»;
        # под кругами виден фон окна («стекло» или цвет панели)
        self.setAttribute(Qt.WA_StyledBackground, not self._circles())
        if self._circles() and self.isVisible():
            self._magic.start()
        else:
            self._magic.stop()

    def sync_animations(self) -> None:
        self._magic.sync()
        self.update()

    def showEvent(self, e):
        super().showEvent(e)
        self._apply_art()

    def hideEvent(self, e):
        self._magic.stop()  # видео играет — круги не крутим
        super().hideEvent(e)

    def _background(self) -> QPixmap | None:
        if not hasattr(self, "_bg_src"):
            path = self._bg_path
            self._bg_src = QPixmap(str(path)) if path and path.exists() else QPixmap()
        return None if self._bg_src.isNull() else self._bg_src

    def paintEvent(self, e):
        super().paintEvent(e)
        if self._circles():
            p = QPainter(self)
            color = QColor(theme.ACCENT).lighter(125)  # акцентный цвет из настроек
            self._magic.paint(p, self.width(), self.height(), self.devicePixelRatioF(), color)
            p.end()
        bg = None if self._circles() else self._background()
        if bg is not None:
            p = QPainter(self)
            # Вписываем видимую часть исходника без создания копии на каждый размер.
            scale = max(self.width() / bg.width(), self.height() / bg.height())
            sw, sh = self.width() / scale, self.height() / scale
            source = QRectF((bg.width() - sw) / 2, (bg.height() - sh) / 2, sw, sh)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(QRectF(self.rect()), bg, source)
            # Затемнение: в центре (логотип, кнопка, недавние файлы) и к низу (панель
            # управления) — чтобы текст читался, а картинка оставалась видна по краям.
            w, h = self.width(), self.height()
            glow = QRadialGradient(QPointF(w / 2, h * 0.5), max(w, h) * 0.55)
            glow.setColorAt(0.0, QColor(10, 10, 16, 165))
            glow.setColorAt(0.6, QColor(10, 10, 16, 95))
            glow.setColorAt(1.0, QColor(10, 10, 16, 40))
            p.fillRect(self.rect(), glow)
            fade = QLinearGradient(0, h * 0.7, 0, h)
            fade.setColorAt(0.0, QColor(0, 0, 0, 0))
            fade.setColorAt(1.0, QColor(0, 0, 0, 150))
            p.fillRect(self.rect(), fade)
            p.end()
        if self._drop:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            pen = QPen(QColor(theme.ACCENT), 2, Qt.DashLine)
            p.setPen(pen)
            p.setBrush(QColor(110, 123, 242, 24))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(14, 14, -14, -14), 14, 14)
            p.end()
