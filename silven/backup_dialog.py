"""Диалоги экспорта и импорта резервных копий Silven (.silvenbackup / .json)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .backup import (
    BACKUP_SECTIONS,
    BackupData,
    current_counts,
)
from .settings import Settings
from .titlebar import attach_window_chrome, sync_titlebar_on_show


def _make_card() -> tuple[QFrame, QVBoxLayout]:
    card = QFrame(objectName="Card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 10, 14, 10)
    lay.setSpacing(8)
    return card, lay


def _section_label(text: str) -> QLabel:
    return QLabel(text.upper(), objectName="SectionTitle")


def _format_exported_at(raw: str) -> str:
    if not raw:
        return "unknown date"
    return raw.replace("T", " ").removesuffix("Z") + (" UTC" if raw.endswith("Z") else "")


class _CheckBox(QCheckBox):
    """Чекбокс в стиле Silven с чёткой векторной галочкой и буквальным текстом без мнемоник '&'."""

    _BOX = 17
    _GAP = 10

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setAttribute(Qt.WA_Hover)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        w = self._BOX + self._GAP + fm.horizontalAdvance(self.text()) + 8
        h = max(self._BOX + 6, fm.height() + 6)
        return QSize(w, h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def changeEvent(self, e):
        super().changeEvent(e)
        self.setCursor(Qt.PointingHandCursor if self.isEnabled() else Qt.ArrowCursor)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        enabled = self.isEnabled()
        checked = self.isChecked()
        hover = self.underMouse() and enabled

        y = (self.height() - self._BOX) / 2.0
        box = QRectF(0.5, y + 0.5, self._BOX - 1.0, self._BOX - 1.0)
        if checked:
            fill = QColor(theme.ACCENT_HI if hover else theme.ACCENT)
            if not enabled:
                fill.setAlpha(110)
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(box, 4.5, 4.5)

            cx, cy = box.center().x(), box.center().y()
            check = QPainterPath(QPointF(cx - 3.7, cy + 0.2))
            check.lineTo(QPointF(cx - 1.0, cy + 2.9))
            check.lineTo(QPointF(cx + 3.9, cy - 2.7))
            pen_col = QColor("#ffffff") if enabled else QColor(255, 255, 255, 160)
            p.setPen(QPen(pen_col, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(check)
        else:
            bg = QColor(255, 255, 255, 18 if hover else (8 if enabled else 4))
            border = QColor(255, 255, 255, 125 if hover else (74 if enabled else 34))
            p.setPen(QPen(border, 1.2))
            p.setBrush(bg)
            p.drawRoundedRect(box, 4.5, 4.5)

        p.setFont(self.font())
        p.setPen(QColor(theme.TEXT if enabled else theme.TERTIARY))
        text_rect = QRectF(self._BOX + self._GAP, 0.0, max(0.0, self.width() - self._BOX - self._GAP), float(self.height()))
        p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft | Qt.TextSingleLine, self.text())
        p.end()


class BackupExportDialog(QDialog):
    """Выбор секций перед сохранением резервной копии .silvenbackup."""

    def __init__(self, settings: Settings, parent=None):
        super().__init__(parent)
        self.setObjectName("SettingsDialog")
        self.resize(460, 360)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=settings.window_frame_mode,
            title="Export backup",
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

        counts = current_counts(settings)
        self.checks: dict[str, QCheckBox] = {}

        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(20, 10, 20, 14)
        col.setSpacing(10)

        col.addWidget(_section_label("Sections to include"))
        card, card_lay = _make_card()
        labels = {
            "settings": f"Settings & appearance ({counts.settings} options)",
            "shortcuts": (
                f"Keyboard shortcuts ({counts.shortcuts} custom)"
                if counts.shortcuts
                else "Keyboard shortcuts (all defaults)"
            ),
            "favorites": (
                "Favorites (1 track)" if counts.favorites == 1 else f"Favorites ({counts.favorites} tracks)"
            ),
            "saved_playlists": (
                f"Saved playlists ({counts.saved_playlists}, {counts.playlist_tracks} tracks)"
                if counts.saved_playlists
                else "Saved playlists (none)"
            ),
        }
        for key in BACKUP_SECTIONS:
            cb = _CheckBox(labels[key])
            cb.setChecked(True)
            cb.toggled.connect(self._sync_ok)
            self.checks[key] = cb
            card_lay.addWidget(cb)
        col.addWidget(card)

        note = QLabel(
            "Audio files are not included — only playlist links, custom covers, "
            "start screen background, shortcuts and settings.",
            objectName="RowHint",
        )
        note.setWordWrap(True)
        col.addWidget(note)
        col.addStretch(1)

        footer = QFrame(objectName="SettingsFooter")
        btns = QHBoxLayout(footer)
        btns.setContentsMargins(20, 12, 20, 14)
        btns.setSpacing(10)
        btns.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.setMinimumWidth(92)
        cancel.clicked.connect(self.reject)
        self.export_btn = QPushButton("Export…")
        self.export_btn.setProperty("primary", True)
        self.export_btn.setDefault(True)
        self.export_btn.setMinimumWidth(104)
        self.export_btn.clicked.connect(self.accept)
        btns.addWidget(cancel)
        btns.addWidget(self.export_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._titlebar.compact_bar)
        root.addWidget(body, 1)
        root.addWidget(footer)
        self._sync_ok()

    def selected_sections(self) -> tuple[str, ...]:
        return tuple(k for k in BACKUP_SECTIONS if self.checks[k].isChecked())

    def _sync_ok(self) -> None:
        self.export_btn.setEnabled(bool(self.selected_sections()))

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


class BackupImportDialog(QDialog):
    """Сводка архива, выбор секций, режима Merge / Replace и опциональная подмена корня путей."""

    def __init__(self, settings: Settings, data: BackupData, parent=None):
        super().__init__(parent)
        self.data = data
        self.setObjectName("SettingsDialog")
        self.resize(520, 520)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=settings.window_frame_mode,
            title="Import backup",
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

        summary = data.summary
        counts = summary.counts
        available = set(summary.sections)
        empty = set(summary.empty_sections)

        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(20, 10, 20, 14)
        col.setSpacing(10)

        meta_parts = [summary.path.name]
        if summary.app_version:
            meta_parts.append(f"Silven v{summary.app_version}")
        if summary.exported_at:
            meta_parts.append(_format_exported_at(summary.exported_at))
        meta = QLabel(" · ".join(meta_parts), objectName="RowHint")
        meta.setWordWrap(True)
        col.addWidget(meta)

        col.addWidget(_section_label("Import mode"))
        seg = QWidget(objectName="Segmented")
        seg.setAttribute(Qt.WA_StyledBackground)
        seg_h = QHBoxLayout(seg)
        seg_h.setContentsMargins(2, 2, 2, 2)
        seg_h.setSpacing(2)
        self.mode_group = QButtonGroup(self)
        self.merge_btn = QPushButton("Merge (recommended)", objectName="SegmentButton")
        self.merge_btn.setCheckable(True)
        self.merge_btn.setChecked(True)
        self.merge_btn.setFocusPolicy(Qt.NoFocus)
        self.replace_btn = QPushButton("Replace selected", objectName="SegmentButton")
        self.replace_btn.setCheckable(True)
        self.replace_btn.setFocusPolicy(Qt.NoFocus)
        self.mode_group.addButton(self.merge_btn, 0)
        self.mode_group.addButton(self.replace_btn, 1)
        seg_h.addWidget(self.merge_btn, 1)
        seg_h.addWidget(self.replace_btn, 1)
        col.addWidget(seg)

        self.mode_hint = QLabel(objectName="RowHint")
        self.mode_hint.setWordWrap(True)
        col.addWidget(self.mode_hint)

        col.addWidget(_section_label("Sections in backup"))
        sec_card, sec_lay = _make_card()
        self.checks: dict[str, QCheckBox] = {}
        section_titles = {
            "settings": (
                f"Settings & appearance ({counts.settings} options"
                + (", custom background" if summary.has_start_background else "")
                + ")"
            ),
            "shortcuts": (
                f"Keyboard shortcuts ({counts.shortcuts} overrides)"
                if counts.shortcuts
                else "Keyboard shortcuts (all defaults)"
            ),
            "favorites": (
                "Favorites (empty)"
                if "favorites" in empty
                else ("Favorites (1 track)" if counts.favorites == 1 else f"Favorites ({counts.favorites} tracks)")
            ),
            "saved_playlists": (
                "Saved playlists (empty)"
                if "saved_playlists" in empty
                else (
                    f"Saved playlists ({counts.saved_playlists}, {counts.playlist_tracks} tracks"
                    + (f", {summary.playlist_cover_count} covers" if summary.playlist_cover_count else "")
                    + ")"
                )
            ),
        }
        for key in BACKUP_SECTIONS:
            present = key in available
            label = section_titles[key] if present else f"{key.replace('_', ' ').title()} (not in backup)"
            cb = _CheckBox(label)
            cb.setEnabled(present)
            cb.setChecked(present)
            cb.toggled.connect(self._sync_state)
            self.checks[key] = cb
            sec_lay.addWidget(cb)
        col.addWidget(sec_card)

        col.addWidget(_section_label("Relink music folder (optional)"))
        remap_card, remap_lay = _make_card()
        remap_hint = QLabel(
            "Moved your music to another drive or folder? Replace the old folder prefix in Favorites and playlists.",
            objectName="RowHint",
        )
        remap_hint.setWordWrap(True)
        remap_lay.addWidget(remap_hint)

        from_row = QHBoxLayout()
        from_row.setSpacing(8)
        from_lbl = QLabel("Old path", objectName="RowLabel")
        from_lbl.setFixedWidth(64)
        self.remap_from = QLineEdit()
        self.remap_from.setPlaceholderText(r"e.g. D:\Music")
        from_row.addWidget(from_lbl)
        from_row.addWidget(self.remap_from, 1)
        remap_lay.addLayout(from_row)

        to_row = QHBoxLayout()
        to_row.setSpacing(8)
        to_lbl = QLabel("New path", objectName="RowLabel")
        to_lbl.setFixedWidth(64)
        self.remap_to = QLineEdit()
        self.remap_to.setPlaceholderText(r"e.g. E:\Audio")
        browse_btn = QPushButton("Browse…")
        browse_btn.setAutoDefault(False)
        browse_btn.clicked.connect(self._browse_new_root)
        to_row.addWidget(to_lbl)
        to_row.addWidget(self.remap_to, 1)
        to_row.addWidget(browse_btn)
        remap_lay.addLayout(to_row)
        self._remap_card = remap_card
        col.addWidget(remap_card)

        self.warning_lbl = QLabel(objectName="ExportWarning")
        self.warning_lbl.setWordWrap(True)
        col.addWidget(self.warning_lbl)
        col.addStretch(1)

        footer = QFrame(objectName="SettingsFooter")
        btns = QHBoxLayout(footer)
        btns.setContentsMargins(20, 12, 20, 14)
        btns.setSpacing(10)
        snap_hint = QLabel("A safety backup is saved automatically first.", objectName="RowHint")
        btns.addWidget(snap_hint, 1, Qt.AlignVCenter)
        cancel = QPushButton("Cancel")
        cancel.setMinimumWidth(92)
        cancel.clicked.connect(self.reject)
        self.import_btn = QPushButton("Import")
        self.import_btn.setProperty("primary", True)
        self.import_btn.setDefault(True)
        self.import_btn.setMinimumWidth(104)
        self.import_btn.clicked.connect(self.accept)
        btns.addWidget(cancel)
        btns.addWidget(self.import_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._titlebar.compact_bar)
        root.addWidget(body, 1)
        root.addWidget(footer)

        self.mode_group.idClicked.connect(lambda _id: self._sync_state())
        self._sync_state()

    def import_mode(self) -> str:
        return "replace" if self.replace_btn.isChecked() else "merge"

    def selected_sections(self) -> tuple[str, ...]:
        return tuple(k for k in BACKUP_SECTIONS if self.checks[k].isEnabled() and self.checks[k].isChecked())

    def remap_roots(self) -> tuple[str, str]:
        return self.remap_from.text().strip(), self.remap_to.text().strip()

    def _browse_new_root(self) -> None:
        start = self.remap_to.text().strip() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Choose new music folder", start)
        if folder:
            self.remap_to.setText(folder)

    def _sync_state(self) -> None:
        selected = self.selected_sections()
        replace = self.import_mode() == "replace"
        if replace:
            self.mode_hint.setText(
                "Replaces the checked sections with values from the backup. Unchecked or missing sections stay untouched."
            )
        else:
            self.mode_hint.setText(
                "Keeps your existing playlists and Favorites, adding missing tracks and applying settings from the backup."
            )
        has_media = "favorites" in selected or "saved_playlists" in selected
        self._remap_card.setEnabled(has_media)

        warnings: list[str] = []
        if replace:
            empty_selected = [s for s in selected if s in self.data.summary.empty_sections and s in ("favorites", "saved_playlists")]
            if empty_selected:
                names = ", ".join("Favorites" if s == "favorites" else "Saved playlists" for s in empty_selected)
                warnings.append(f"Selected empty section ({names}) will clear your existing entries in Replace mode.")
        warnings.append("Unsaved changes in the open Settings window will be discarded when importing.")
        self.warning_lbl.setText(" ".join(warnings))
        self.warning_lbl.setProperty("bad", replace and any(s in self.data.summary.empty_sections for s in selected))
        self.warning_lbl.style().unpolish(self.warning_lbl)
        self.warning_lbl.style().polish(self.warning_lbl)
        self.import_btn.setEnabled(bool(selected))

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
