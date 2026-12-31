"""Диалог настройки оформления вставки (переход, длина, поля и звук клипа)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QWidget

from ..join import FILLS, JOIN_AUDIO, TRANSITION_SECONDS, TRANSITIONS
from ..settings_ui import _combo


class InsertLookDialog(QDialog):
    """Окно оформления вставки: переход (с обеих сторон), его длина, поля;
    ``audio`` передаётся только в настройках вставок по умолчанию."""

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        note: str,
        transition: str,
        trans_dur: float,
        fill: str,
        audio: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowModality(Qt.WindowModal)
        form = QFormLayout(self)
        form.setContentsMargins(20, 16, 20, 14)
        form.setSpacing(10)

        hint = QLabel(note, objectName="CardHint")
        hint.setWordWrap(True)
        form.addRow(hint)

        self.trans = _combo(TRANSITIONS, transition)
        self.dur = _combo(TRANSITION_SECONDS, trans_dur)
        self.fill_box = _combo(FILLS, fill)
        form.addRow("Transition", self.trans)
        form.addRow("Transition length", self.dur)
        form.addRow("Different shape", self.fill_box)

        self.audio_box = None
        if audio is not None:
            self.audio_box = _combo(JOIN_AUDIO, audio)
            form.addRow("Audio (whole clip)", self.audio_box)

        self.trans.currentIndexChanged.connect(self._sync_duration_enabled)
        self._sync_duration_enabled()

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _sync_duration_enabled(self) -> None:
        self.dur.setEnabled(self.trans.currentData() != "cut")

    def result_values(self) -> tuple[str, float, str, str | None]:
        return (
            self.trans.currentData(),
            float(self.dur.currentData()),
            self.fill_box.currentData(),
            self.audio_box.currentData() if self.audio_box else None,
        )


def open_insert_look_dialog(
    parent: QWidget | None,
    title: str,
    note: str,
    transition: str,
    trans_dur: float,
    fill: str,
    audio: str | None = None,
) -> tuple[str, float, str, str | None] | None:
    """Показать диалог оформления вставки и вернуть выбранные значения либо None при отмене."""
    dlg = InsertLookDialog(parent, title, note, transition, trans_dur, fill, audio)
    try:
        return dlg.result_values() if dlg.exec() else None
    finally:
        dlg.deleteLater()
