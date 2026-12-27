"""Карточка Storage в общих настройках."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from .cache import CATEGORIES, MB, AUTO_MB, media_cache
from .widgets.common import RoundMenu, style_menu

_IO = ThreadPoolExecutor(max_workers=1, thread_name_prefix="silven-storage")
_INFO = {
    "covers": ("Cover artwork", "Thumbnails for the queue and playlists", "#9198ff"),
    "gain": ("Loudness analysis", "Saved volume measurements for ReplayGain", "#65d4bc"),
    "tags": ("Track metadata", "Titles, artists, albums and duration", "#f2b575"),
}


def size_text(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < MB:
        return f"{size / 1024:.1f} KB"
    if size < 1024 * MB:
        return f"{size / MB:.1f} MB"
    return f"{size / (1024 * MB):.2f} GB"


class _Icon(QWidget):
    def __init__(self, kind: str):
        super().__init__()
        self.kind = kind
        self.setFixedSize(34, 34)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        color = QColor(_INFO[self.kind][2])
        bg = QColor(color)
        bg.setAlpha(30)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()), 9, 9)
        p.setPen(QPen(color, 1.55, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        if self.kind == "covers":
            p.drawRoundedRect(QRectF(9, 9, 16, 16), 3, 3)
            p.drawEllipse(QPointF(14, 14), 1.25, 1.25)
            p.drawPolyline([QPointF(10, 22), QPointF(14, 18), QPointF(17, 21),
                            QPointF(21, 16.5), QPointF(25, 20.5)])
        elif self.kind == "gain":
            for i, h in enumerate((4, 10, 17, 8, 4)):
                x = 9 + 4 * i
                p.drawLine(QPointF(x, 17 - h / 2), QPointF(x, 17 + h / 2))
        else:
            p.drawRoundedRect(QRectF(10, 8.5, 14, 17), 2.5, 2.5)
            for y in (13, 17, 21):
                p.drawLine(13, y, 18 if y == 21 else 21, y)
        p.end()


class _UsageBar(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(7)
        self.sizes = {}

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        parts = [(k, n) for k, n in self.sizes.items() if n]
        total = sum(self.sizes.values())
        if not total:
            p.setBrush(QColor(255, 255, 255, 24))
            p.drawRoundedRect(QRectF(self.rect()), 3, 3)
        x = 0.0
        remaining = self.width() - 3 * (len(parts) - 1)
        widths = {}
        for key, size in sorted(parts, key=lambda pair: pair[1]):
            # Оставляем тонкую отметку даже для самой маленькой категории.
            width = max(3.0, size / total * remaining)
            remaining -= width
            total -= size
            widths[key] = width
        for key, _ in parts:
            width = widths[key]
            p.setBrush(QColor(_INFO[key][2]))
            p.drawRoundedRect(QRectF(x, 0, width, 7), 3, 3)
            x += width + 3
        p.end()


def _labels(title, hint):
    col = QVBoxLayout()
    col.setSpacing(2)
    name = QLabel(title)
    name.setObjectName("CacheLabel")
    sub = QLabel(hint, objectName="RowHint")
    sub.setWordWrap(True)
    col.addWidget(name)
    col.addWidget(sub)
    return col, name, sub


class StoragePanel(QWidget):
    def __init__(self, limit, scroll: QScrollArea):
        super().__init__()
        self.cache = media_cache()
        self.scroll = scroll
        self.limit = limit
        self._job = None
        self._sizes = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(3, 11, 3, 13)
        root.setSpacing(14)
        head = QHBoxLayout()
        text, title, self.summary = _labels("Media cache", "Calculating…")
        title.setObjectName("CacheTitle")
        head.addLayout(text, 1)
        self.manage = QPushButton("Manage…")
        self.manage.setFixedWidth(128)
        self.manage.setAutoDefault(False)
        self.manage.clicked.connect(self._toggle)
        head.addWidget(self.manage)
        root.addLayout(head)
        self.bar = _UsageBar()
        root.addWidget(self.bar)

        self.details = QWidget()
        col = QVBoxLayout(self.details)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(11)
        self.amounts = {}
        self.buttons = {}
        for key in CATEGORIES:
            name, hint, _ = _INFO[key]
            row = QHBoxLayout()
            row.setSpacing(13)
            row.addWidget(_Icon(key))
            row.addLayout(_labels(name, hint)[0], 1)
            amount = QLabel("—")
            amount.setObjectName("CacheSize")
            self.amounts[key] = amount
            row.addWidget(amount)
            button = QPushButton("Clear…")
            button.setAccessibleName("Clear " + name.lower())
            button.setFixedWidth(80)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, k=key: self._clear(k))
            self.buttons[key] = button
            row.addWidget(button)
            col.addLayout(row)
            col.addWidget(QFrame(objectName="RowSep"))

        options = QHBoxLayout()
        options.addLayout(_labels("Cache limit", f"Auto uses up to {AUTO_MB} MB. Older entries are removed first.")[0], 1)
        limit.setFixedWidth(128)
        options.addWidget(limit)
        more = QPushButton("…")
        more.setObjectName("CacheOptions")
        more.setFixedWidth(40)
        more.setAccessibleName("Cache options")
        more.setAutoDefault(False)
        more.clicked.connect(lambda: self._options(more))
        options.addWidget(more)
        col.addLayout(options)
        col.addWidget(QFrame(objectName="RowSep"))
        bottom = QHBoxLayout()
        bottom.addLayout(_labels("Silven rebuilds the cache as you play media.",
                                 "Your files, favorites and playlists stay intact.")[0], 1)
        clear = QPushButton("Clear all…")
        clear.setFixedWidth(128)
        clear.setAutoDefault(False)
        clear.clicked.connect(lambda: self._clear(None))
        self.buttons[None] = clear
        bottom.addWidget(clear)
        col.addLayout(bottom)
        root.addWidget(self.details)
        self.details.hide()
        self._enable_buttons()

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def _toggle(self):
        expanded = self.details.isHidden()
        self.details.setVisible(expanded)
        self.manage.setText("Hide details" if expanded else "Manage…")
        if expanded:
            self.refresh()
            QTimer.singleShot(0, self, lambda: self.scroll.ensureWidgetVisible(self.details, 0, 20))

    def _options(self, button):
        menu = RoundMenu(self)
        menu.addAction("Refresh sizes", self.refresh)
        menu.addSeparator()
        for title, path in (("Open cache folder", self.cache.root), ("Open artwork folder", self.cache.covers)):
            action = menu.addAction(title, lambda p=path: QDesktopServices.openUrl(QUrl.fromLocalFile(str(p))))
            action.setEnabled(path.is_dir())
        style_menu(menu)
        menu.exec(button.mapToGlobal(button.rect().bottomLeft()))
        menu.deleteLater()

    def _enable_buttons(self):
        for key, button in self.buttons.items():
            size = self._sizes.get(key, 0) if key else sum(self._sizes.values())
            button.setEnabled(self._job is None and size > 0)

    def refresh(self):
        if self._job is None:
            self._job = _IO.submit(self.cache.sizes)
            self._poll()

    def _clear(self, key):
        if self._job is not None:
            return
        amount = self._sizes[key] if key else sum(self._sizes.values())
        name = _INFO[key][0].lower() if key else "all media cache data"
        answer = QMessageBox.question(
            self, "Clear media cache", f"Clear {name} ({size_text(amount)})?\n\n"
            "Silven will rebuild this data when needed. Your files, favorites and playlists will stay intact.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.summary.setText("Clearing…")
            self._job = _IO.submit(self.cache.clear, key)
            self._poll()

    def _poll(self):
        if not self._job.done():
            self._enable_buttons()
            QTimer.singleShot(40, self, self._poll)
            return
        job, self._job = self._job, None
        try:
            self._sizes = job.result()
        except OSError:
            self._sizes = {}
            self.summary.setText("Cache unavailable. Refresh to try again.")
        else:
            total = sum(self._sizes.values())
            self.summary.setText(f"{size_text(total)} on disk" if total else "Cache is empty")
        self.bar.sizes = self._sizes
        self.bar.update()
        for key, label in self.amounts.items():
            label.setText(size_text(self._sizes[key]) if self._sizes else "—")
        self._enable_buttons()

    def save_limit(self, settings):
        value = self.limit.currentData()
        if value != settings.cache_limit_mb:
            settings.set("cache_limit_mb", value)
            self.cache.limit_mb = value
            _IO.submit(self.cache.maintain, force=True)
