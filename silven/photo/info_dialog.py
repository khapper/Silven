"""Компактный инспектор информации о фото и EXIF-метаданных (F3)."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..photo_meta import PhotoMeta
from ..settings import Settings
from ..titlebar import attach_window_chrome, sync_titlebar_on_show


class _InfoCard(QFrame):
    """Скруглённая карточка «ключ — значение» в стиле SettingsDialog."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(14, 4, 14, 4)
        self.lay.setSpacing(0)
        self._rows = 0

    def add_pair(self, label: str, value: str, *, tooltip: str = "") -> QLabel:
        if self._rows:
            self.lay.addWidget(QFrame(objectName="RowSep"))
        self._rows += 1
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 7, 0, 7)
        h.setSpacing(14)

        k_lbl = QLabel(label, objectName="RowHint")
        k_lbl.setMinimumWidth(92)
        v_lbl = QLabel(value, objectName="InfoValue")
        v_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        v_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v_lbl.setWordWrap(True)
        if tooltip:
            v_lbl.setToolTip(tooltip)

        h.addWidget(k_lbl, 0, Qt.AlignTop)
        h.addWidget(v_lbl, 1, Qt.AlignVCenter)
        self.lay.addWidget(row)
        return v_lbl


class PhotoInfoDialog(QDialog):
    """Тёмная карточка свойств фото, EXIF камеры и геолокации GPS."""

    def __init__(
        self,
        meta: PhotoMeta,
        settings: Settings,
        *,
        has_unsaved_edits: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.meta = meta
        self.setObjectName("SettingsDialog")
        self.resize(470, 500 if (meta.has_camera_info or meta.has_gps) else 370)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=settings.window_frame_mode,
            title="Photo Info",
            translucent=False,
            accept_drops=False,
            init_attrs=False,
            mode="compact",
            animations=lambda: settings.animations,
        )
        self.setWindowModality(Qt.WindowModal)
        self._titlebar.compact_bar.min_btn.hide()
        self._titlebar.compact_bar.max_btn.hide()
        self._titlebar.compact_bar._on_toggle_max = lambda: None

        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(20, 10, 20, 14)
        col.setSpacing(6)

        def add_section(title: str) -> _InfoCard:
            if col.count():
                col.addSpacing(10)
            col.addWidget(QLabel(title.upper(), objectName="SectionTitle"))
            card = _InfoCard()
            col.addWidget(card)
            return card

        # --- FILE ---
        file_card = add_section("File")
        file_card.add_pair("Name", meta.file_name)
        file_card.add_pair("Folder", meta.folder, tooltip=meta.folder)
        file_card.add_pair("Format", meta.format_name)
        file_card.add_pair("Size", meta.file_size_text)
        if meta.modified_at:
            file_card.add_pair("Modified", meta.modified_at)

        # --- IMAGE ---
        img_card = add_section("Image")
        img_card.add_pair("Dimensions", meta.dimensions_text)
        if meta.megapixels_text:
            img_card.add_pair("Megapixels", meta.megapixels_text)
        if meta.aspect_ratio_text:
            img_card.add_pair("Aspect ratio", meta.aspect_ratio_text)
        if meta.has_alpha is not None:
            img_card.add_pair("Transparency", "Alpha channel" if meta.has_alpha else "Opaque")
        if meta.orientation is not None and meta.orientation != 1:
            img_card.add_pair("EXIF orientation", meta.orientation_text)
        if has_unsaved_edits:
            img_card.add_pair("Edits", "Unsaved edits in editor (file info shows source)")

        # --- CAMERA (EXIF) ---
        if meta.has_camera_info:
            cam_card = add_section("Camera")
            if meta.camera_display:
                cam_card.add_pair("Camera", meta.camera_display)
            if meta.lens_model:
                cam_card.add_pair("Lens", meta.lens_model)
            if meta.date_taken:
                cam_card.add_pair("Taken", meta.date_taken)
            if meta.exposure_summary:
                cam_card.add_pair("Exposure", meta.exposure_summary)
            if meta.software:
                cam_card.add_pair("Software", meta.software)

        # --- LOCATION (GPS) ---
        if meta.has_gps and meta.gps_text:
            loc_card = add_section("Location")
            loc_card.add_pair("Coordinates", meta.gps_text)
            warn = QLabel(
                "This file contains GPS coordinates. You can strip metadata when exporting a copy.",
                objectName="ExportWarning",
            )
            warn.setWordWrap(True)
            col.addSpacing(2)
            col.addWidget(warn)
        elif not meta.has_exif:
            col.addSpacing(6)
            no_exif = QLabel("No EXIF metadata found in this file.", objectName="RowHint")
            col.addWidget(no_exif)

        col.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        scroll.setFrameShape(QFrame.NoFrame)

        footer = QFrame(objectName="SettingsFooter")
        btns = QHBoxLayout(footer)
        btns.setContentsMargins(20, 12, 20, 14)
        btns.setSpacing(10)
        self.copy_btn = QPushButton("Copy info")
        self.copy_btn.setAutoDefault(False)
        self.copy_btn.clicked.connect(self._copy_info)
        btns.addWidget(self.copy_btn)
        btns.addStretch(1)
        self.close_btn = QPushButton("Close")
        self.close_btn.setProperty("primary", True)
        self.close_btn.setDefault(True)
        self.close_btn.setMinimumWidth(96)
        self.close_btn.clicked.connect(self.accept)
        btns.addWidget(self.close_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._titlebar.compact_bar)
        root.addWidget(scroll, 1)
        root.addWidget(footer)

    def _copy_info(self) -> None:
        QApplication.clipboard().setText(self.meta.to_clipboard_text())
        self.copy_btn.setText("Copied")
        QTimer.singleShot(1200, self, lambda: self.copy_btn.setText("Copy info"))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_F3:
            self.accept()
            return
        super().keyPressEvent(e)

    def showEvent(self, e):
        super().showEvent(e)
        sync_titlebar_on_show(self)

    def nativeEvent(self, event_type, message):
        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            handled, res = tb.handle_native_event(event_type, message)
            if handled:
                return True, res
        return super().nativeEvent(event_type, message)
