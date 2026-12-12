"""Карточка обложки трека и диалог редактирования тегов/обложки."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QImage,
    QImageReader,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..audiotags import AudioTags, supports_embedded_cover, supports_metadata_write
from ..titlebar import attach_window_chrome
from .common import IMAGE_OPEN_EXTS, dropped_image_path, image_to_jpeg_bytes


class CoverArtCard(QWidget):
    """Квадратная обложка трека со скруглением, drag&drop картинки и кликом для показа трека в очереди."""

    image_dropped = Signal(Path)
    locate_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(180, 180)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self._image = QImage()
        self._pixmap = QPixmap()
        self._cover_source = QRectF()
        self._drag_over = False
        self._is_folder_cover = False
        self._press_pos: QPointF | None = None

    def cover_rect(self) -> QRectF:
        """Фактический прямоугольник самой квадратной обложки (без свободных полей вокруг)."""
        side = max(min(self.width() - 12, self.height() - 18), 80)
        top = max(4.0, (self.height() - side) / 2.0 - 2.0)
        return QRectF((self.width() - side) / 2.0, top, side, side)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.cover_rect().contains(e.position()):
            self._press_pos = e.position()
            e.accept()
            return
        self._press_pos = None
        e.ignore()

    def mouseMoveEvent(self, e):
        if self._press_pos is not None and (e.buttons() & Qt.LeftButton):
            if (e.position() - self._press_pos).manhattanLength() >= QApplication.startDragDistance():
                from ..titlebar import start_system_drag

                self._press_pos = None
                win = self.window()
                if win is not None and not win.isFullScreen():
                    start_system_drag(win)
                e.accept()
                return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._press_pos is not None:
            self._press_pos = None
            if self.cover_rect().contains(e.position()):
                self.locate_requested.emit()
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def set_cover(self, data: bytes | None, *, from_folder: bool = False,
                  preview_only: bool = False, decoded_image: QImage | None = None) -> QImage:
        if decoded_image is not None:
            img = decoded_image
        else:
            img = QImage()
            if data and preview_only:
                buffer = QBuffer()
                buffer.setData(data)
                if buffer.open(QIODevice.ReadOnly):
                    reader = QImageReader(buffer)
                    size = reader.size()
                    if size.isValid() and max(size.width(), size.height()) > 96:
                        reader.setScaledSize(size.scaled(QSize(96, 96), Qt.KeepAspectRatio))
                    img = reader.read()
                    if max(img.width(), img.height()) > 96:
                        img = img.scaled(96, 96, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            elif data:
                img.loadFromData(data)
        self._image = img
        self._pixmap = QPixmap.fromImage(img) if not preview_only and not img.isNull() else QPixmap()
        width, height = self._pixmap.width(), self._pixmap.height()
        side = min(width, height)
        self._cover_source = QRectF((width - side) / 2, (height - side) / 2, side, side)
        self._is_folder_cover = from_folder and not img.isNull()
        self.update()
        return img

    def dragEnterEvent(self, e: QDragEnterEvent):
        if dropped_image_path(e.mimeData(), existing_only=False) is not None:
            self._drag_over = True
            self.update()
            e.acceptProposedAction()
            return
        super().dragEnterEvent(e)

    def dragLeaveEvent(self, e):
        self._drag_over = False
        self.update()
        super().dragLeaveEvent(e)

    def dropEvent(self, e: QDropEvent):
        self._drag_over = False
        self.update()
        img_path = dropped_image_path(e.mimeData(), existing_only=True)
        if img_path is not None:
            e.acceptProposedAction()
            self.image_dropped.emit(img_path)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        # Сдвигаем карточку чуть выше центра, оставляя воздух под тень над заголовком
        box = self.cover_rect()
        side = box.width()
        radius = 16.0

        # Мягкая тень под карточкой
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 90))
        p.drawRoundedRect(box.adjusted(0, 4, 0, 6), radius + 1, radius + 1)

        clip = QPainterPath()
        clip.addRoundedRect(box, radius, radius)
        p.save()
        p.setClipPath(clip)

        if not self._pixmap.isNull():
            p.drawPixmap(box, self._pixmap, self._cover_source)
        else:
            p.fillRect(box, QColor(34, 34, 40, 220))
            note_font = QFont(theme.UI_FAMILY, max(int(side * 0.26), 28))
            p.setFont(note_font)
            p.setPen(QColor(255, 255, 255, 70))
            p.drawText(box, Qt.AlignCenter, "\u266b")

        if self._drag_over:
            p.fillRect(box, QColor(0, 0, 0, 125))
            p.setPen(QColor(theme.TEXT))
            p.setFont(QFont(theme.UI_FAMILY, 10, theme.SEMIBOLD))
            p.drawText(box, Qt.AlignCenter, "Drop cover image")
        p.restore()

        border_col = QColor(theme.ACCENT) if self._drag_over else QColor(255, 255, 255, 36)
        p.setPen(border_col)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(box, radius, radius)
        p.end()


class AudioTagDialog(QDialog):
    """Окно редактирования тегов и обложки файла (сохранение без перекодирования звука)."""

    def __init__(self, path: Path, tags: AudioTags, *, staged_image: Path | None = None, parent=None):
        super().__init__(parent)
        self.path = path
        self._initial_tags = tags
        self._cover_action = "keep"  # keep | set | remove
        self._cover_bytes: bytes | None = None if tags.cover_from_folder else tags.cover_bytes
        self._initial_embedded = (tags.cover_bytes is not None) and not tags.cover_from_folder
        self._folder_cover = tags.cover_bytes if tags.cover_from_folder else None

        self.setMinimumWidth(580)
        parent_cfg = getattr(parent, "cfg", None)
        frame_mode = getattr(parent_cfg, "window_frame_mode", "legacy")
        animations_fn = (lambda: parent_cfg.animations) if parent_cfg is not None else (lambda: True)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=frame_mode,
            title=f"Tags & Cover — {path.name}",
            translucent=False,
            accept_drops=True,
            init_attrs=False,
            mode="compact",
            animations=animations_fn,
        )
        self._titlebar.compact_bar.min_btn.hide()
        self._titlebar.compact_bar.max_btn.hide()
        self._titlebar.compact_bar._on_toggle_max = lambda: None

        self.preview = QLabel()
        self.preview.setFixedSize(176, 176)
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setStyleSheet(
            f"background: {theme.ELEVATED}; border: 1px solid {theme.SEPARATOR};"
            f" border-radius: 14px; color: {theme.SECONDARY};"
        )

        self.cover_hint = QLabel("")
        self.cover_hint.setAlignment(Qt.AlignCenter)
        self.cover_hint.setWordWrap(True)
        self.cover_hint.setStyleSheet(f"color: {theme.SECONDARY}; font-size: 11px;")

        btn_pick = QPushButton("Choose…")
        btn_pick.setFixedHeight(30)
        btn_pick.clicked.connect(self._pick_image)
        btn_paste = QPushButton("Paste")
        btn_paste.setToolTip("Paste cover from clipboard (Ctrl+V)")
        btn_paste.setFixedHeight(30)
        btn_paste.clicked.connect(self._paste_image)
        self.btn_remove = QPushButton("Remove Cover")
        self.btn_remove.setFixedHeight(30)
        self.btn_remove.clicked.connect(self._remove_cover)

        cover_btns = QHBoxLayout()
        cover_btns.setSpacing(6)
        cover_btns.addWidget(btn_pick, 1)
        cover_btns.addWidget(btn_paste, 1)

        left_box = QWidget()
        left_box.setFixedWidth(176)
        left = QVBoxLayout(left_box)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(8)
        left.addWidget(self.preview, alignment=Qt.AlignHCenter)
        left.addWidget(self.cover_hint)
        left.addLayout(cover_btns)
        left.addWidget(self.btn_remove)

        form_card = QFrame()
        form_card.setObjectName("TagFormCard")
        form_card.setStyleSheet(
            f"QFrame#TagFormCard {{"
            f"  background: rgba(255, 255, 255, 0.03);"
            f"  border: 1px solid {theme.SEPARATOR};"
            f"  border-radius: 12px;"
            f"}}"
        )
        form = QFormLayout(form_card)
        form.setContentsMargins(16, 14, 16, 14)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)

        self.f_title = QLineEdit(tags.title)
        self.f_artist = QLineEdit(tags.artist)
        self.f_album = QLineEdit(tags.album)
        self.f_album_artist = QLineEdit(tags.album_artist)
        self.f_date = QLineEdit(tags.date)
        self.f_date.setPlaceholderText("YYYY")
        self.f_track = QLineEdit(tags.track)
        self.f_track.setPlaceholderText("1/12")
        self.f_track.setFixedWidth(84)
        self.f_genre = QLineEdit(tags.genre)

        for field in (
            self.f_title, self.f_artist, self.f_album, self.f_album_artist,
            self.f_date, self.f_track, self.f_genre,
        ):
            field.setFixedHeight(32)

        def _row_label(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setStyleSheet(f"color: {theme.SECONDARY}; font-size: 12px; background: transparent;")
            return lbl

        year_track = QHBoxLayout()
        year_track.setContentsMargins(0, 0, 0, 0)
        year_track.setSpacing(8)
        year_track.addWidget(self.f_date, 1)
        year_track.addWidget(_row_label("Track #"))
        year_track.addWidget(self.f_track)

        form.addRow(_row_label("Title"), self.f_title)
        form.addRow(_row_label("Artist"), self.f_artist)
        form.addRow(_row_label("Album"), self.f_album)
        form.addRow(_row_label("Album Artist"), self.f_album_artist)
        form.addRow(_row_label("Year / Date"), year_track)
        form.addRow(_row_label("Genre"), self.f_genre)

        can_cover = supports_embedded_cover(path)
        for b in (btn_pick, btn_paste):
            b.setEnabled(can_cover)
        if not can_cover:
            self.btn_remove.setEnabled(False)

        note = QLabel(
            "Lossless copy (-c:a copy) — no re-encoding."
            if can_cover else
            f".{path.suffix.lstrip('.').upper()} supports text tags only (no embedded cover)."
        )
        note.setStyleSheet(f"color: {theme.SECONDARY}; font-size: 11px;")

        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(left_box, alignment=Qt.AlignTop)
        body.addWidget(form_card, 1)

        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet(f"background: {theme.SEPARATOR}; border: none;")

        btn_cancel = QPushButton("Cancel")
        btn_cancel.setFixedHeight(32)
        btn_cancel.setMinimumWidth(84)
        btn_cancel.clicked.connect(self.reject)
        self.btn_save = QPushButton("Save to File")
        self.btn_save.setProperty("primary", True)
        self.btn_save.setDefault(True)
        self.btn_save.setFixedHeight(32)
        self.btn_save.setMinimumWidth(112)
        self.btn_save.setEnabled(supports_metadata_write(path))
        self.btn_save.clicked.connect(self.accept)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        footer.addWidget(note, 1)
        footer.addWidget(btn_cancel)
        footer.addWidget(self.btn_save)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._titlebar.compact_bar)

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(18, 12, 18, 16)
        root.setSpacing(14)
        root.addLayout(body)
        root.addWidget(divider)
        root.addLayout(footer)
        outer.addWidget(content, 1)

        self._paste_shortcut = QKeySequence.Paste
        self._refresh_preview()
        if staged_image is not None and can_cover:
            self._load_image_file(staged_image)

    def nativeEvent(self, eventType, message):
        if hasattr(self, "_titlebar"):
            handled, res = self._titlebar.handle_native_event(eventType, message)
            if handled:
                return True, res
        return super().nativeEvent(eventType, message)

    def keyPressEvent(self, e):
        if e.matches(QKeySequence.Paste) and supports_embedded_cover(self.path):
            self._paste_image()
            e.accept()
            return
        super().keyPressEvent(e)

    def dragEnterEvent(self, e: QDragEnterEvent):
        if supports_embedded_cover(self.path) and dropped_image_path(e.mimeData(), existing_only=False) is not None:
            e.acceptProposedAction()
            return
        super().dragEnterEvent(e)

    def dropEvent(self, e: QDropEvent):
        img_path = dropped_image_path(e.mimeData(), existing_only=True)
        if img_path is not None:
            self._load_image_file(img_path)
            e.acceptProposedAction()

    def _pick_image(self):
        exts = " ".join(f"*.{e}" for e in IMAGE_OPEN_EXTS)
        start = str(self.path.parent) if self.path.parent.is_dir() else str(Path.home())
        p, _ = QFileDialog.getOpenFileName(self, "Choose Cover Image", start, f"Images ({exts});;All files (*)")
        if p:
            self._load_image_file(Path(p))

    def _paste_image(self):
        img = QApplication.clipboard().image()
        if img.isNull():
            self.cover_hint.setText("Clipboard has no image.")
            return
        raw = image_to_jpeg_bytes(img)
        if not raw:
            self.cover_hint.setText("Failed to encode clipboard image.")
            return
        self._cover_action = "set"
        self._cover_bytes = raw
        self._refresh_preview()

    def _load_image_file(self, img_path: Path):
        img = QImage(str(img_path))
        if img.isNull():
            self.cover_hint.setText(f"Can’t read image: {img_path.name}")
            return
        raw = image_to_jpeg_bytes(img)
        if not raw:
            return
        self._cover_action = "set"
        self._cover_bytes = raw
        self._refresh_preview()

    def _remove_cover(self):
        self._cover_action = "remove"
        self._cover_bytes = None
        self._refresh_preview()

    def _refresh_preview(self):
        raw = self._cover_bytes
        can_remove = supports_embedded_cover(self.path) and (
            self._cover_action == "set" or (self._cover_action == "keep" and self._initial_embedded)
        )
        self.btn_remove.setEnabled(can_remove)
        if raw:
            pm = QPixmap()
            pm.loadFromData(raw)
            if not pm.isNull():
                self.preview.setPixmap(pm.scaled(172, 172, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.cover_hint.setText("New cover ready to embed" if self._cover_action == "set" else "Embedded cover")
                return
        self.preview.setPixmap(QPixmap())
        self.preview.setText("\u266b\nNo cover")
        if self._cover_action == "remove":
            self.cover_hint.setText("Embedded cover will be removed")
        elif self._folder_cover is not None:
            self.cover_hint.setText("Folder cover only (not embedded in track)")
        else:
            self.cover_hint.setText("Drop an image or click Choose Image")

    def result_data(self) -> tuple[AudioTags, str, bytes | None]:
        tags = AudioTags(
            title=self.f_title.text().strip(),
            artist=self.f_artist.text().strip(),
            album=self.f_album.text().strip(),
            album_artist=self.f_album_artist.text().strip(),
            date=self.f_date.text().strip(),
            track=self.f_track.text().strip(),
            genre=self.f_genre.text().strip(),
        )
        return tags, self._cover_action, self._cover_bytes

    def changed_fields(self) -> set[str]:
        """Имена текстовых полей, реально изменённых пользователем в диалоге."""
        cur = {
            "title": self.f_title.text().strip(),
            "artist": self.f_artist.text().strip(),
            "album": self.f_album.text().strip(),
            "album_artist": self.f_album_artist.text().strip(),
            "date": self.f_date.text().strip(),
            "track": self.f_track.text().strip(),
            "genre": self.f_genre.text().strip(),
        }
        orig = {
            "title": self._initial_tags.title.strip(),
            "artist": self._initial_tags.artist.strip(),
            "album": self._initial_tags.album.strip(),
            "album_artist": self._initial_tags.album_artist.strip(),
            "date": self._initial_tags.date.strip(),
            "track": self._initial_tags.track.strip(),
            "genre": self._initial_tags.genre.strip(),
        }
        return {k for k, v in cur.items() if v != orig[k]}
