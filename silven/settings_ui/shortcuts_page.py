"""Страница настройки горячих клавиш (ShortcutsPage и KeyChip)."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..widgets.common import set_prop
from .widgets import Card, align_with_scrollbar


class KeyChip(QPushButton):
    """Клавиша-«чип». Клик — ждём новую клавишу, правый клик — убрать."""

    captured = Signal(str)  # новая клавиша
    removed = Signal()

    def __init__(
        self,
        key: str | None,
        parent=None,
        *,
        allow_wheel: bool = False,
        allow_modifier: bool = False,
    ):
        super().__init__(parent)
        self.setObjectName("KeyChip")
        self.key = key
        self.capturing = False
        self._allow_wheel = bool(allow_wheel)
        self._allow_modifier = bool(allow_modifier)
        self._pending_mod: str | None = None
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.ClickFocus)
        empty_tip = "Click and press a key or scroll wheel" if self._allow_wheel else "Click and press a key"
        self.setToolTip("Click to change · right-click to remove" if key else empty_tip)
        self.clicked.connect(self._start)
        self._refresh(repolish=False)

    def _refresh(self, *, repolish: bool = True):
        if self.capturing:
            self.setText("Press key / wheel…" if self._allow_wheel else "Press a key…")
        elif self.key:
            from .. import shortcuts

            self.setText(shortcuts.display(self.key))
        else:
            self.setText("+")
        state = "capture" if self.capturing else ("set" if self.key else "add")
        if repolish:
            set_prop(self, "state", state)
        else:
            self.setProperty("state", state)

    def _start(self):
        self.capturing = True
        self._pending_mod = None
        self._refresh()
        self.setFocus()
        self.grabKeyboard()

    def _stop(self):
        self.capturing = False
        self._pending_mod = None
        self.releaseKeyboard()
        self._refresh()

    def event(self, e):
        # Tab/Enter (и колесо мыши в фоторежиме) тоже должны назначаться, а не уводить фокус.
        if self.capturing and e.type() == QEvent.KeyPress:
            self.keyPressEvent(e)
            return True
        if self.capturing and e.type() == QEvent.KeyRelease:
            self.keyReleaseEvent(e)
            return True
        if self.capturing and self._allow_wheel and e.type() == QEvent.Wheel:
            from ..keys import wheel_name

            name = wheel_name(e)
            if name is not None:
                self._stop()
                self.captured.emit(name)
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        if not self.capturing:
            return super().keyPressEvent(e)
        from ..keys import key_name, modifier_name

        name = key_name(e)
        if name is None:  # нажат только Ctrl/Shift/Alt — ждём саму клавишу (или отпускание для hold)
            if self._allow_modifier and not e.isAutoRepeat():
                self._pending_mod = modifier_name(e)
            return
        self._pending_mod = None
        self._stop()
        if name == "ESC":  # Esc — отмена
            return
        self.captured.emit(name)

    def keyReleaseEvent(self, e):
        if self.capturing and self._allow_modifier and self._pending_mod and not e.isAutoRepeat():
            from ..keys import modifier_name

            if modifier_name(e) == self._pending_mod:
                mod = self._pending_mod
                self._stop()
                self.captured.emit(mod)
                return
        super().keyReleaseEvent(e)

    def focusOutEvent(self, e):
        if self.capturing:
            self._stop()
        super().focusOutEvent(e)

    def contextMenuEvent(self, e):
        if self.key:
            self.removed.emit()


_COEXIST_GROUPS = (
    frozenset({"quick_eyedropper", "magnetic_lasso_straight"}),
)

_AUDIO_RESERVED_KEYS = frozenset({"DEL", "BS", "Ctrl+z", "Ctrl+a"})


def _reserved_reason(mode: str, key: str) -> str | None:
    if mode == "video" and len(key) == 1 and key.isdigit():
        return "Keys 0–9 are fixed for seeking (0–90%) in Video mode."
    if mode == "audio" and key in _AUDIO_RESERVED_KEYS:
        return "Delete, Backspace, Ctrl+Z and Ctrl+A are reserved for queue and playlist actions in Audio mode."
    return None


def _actions_can_share(a: str, b: str) -> bool:
    return any(a in group and b in group for group in _COEXIST_GROUPS)


class ShortcutsPage(QWidget):
    def __init__(self, parent=None, *, audio=False, mode: str | None = None):
        super().__init__(parent)
        from .. import shortcuts

        self.mode = "audio" if audio else (mode or "video")
        self.actions, _, self.max_keys = shortcuts._mode_spec(self.mode)
        self.by_id = {a.id: a for a in self.actions}
        self.bindings = shortcuts.load(mode=self.mode)
        self.search = QLineEdit(placeholderText="Search shortcuts")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        reset = QPushButton("Reset to Defaults")
        reset.clicked.connect(self._reset)

        top = QHBoxLayout()
        top.setContentsMargins(20, 10, 20, 4)
        top.addWidget(self.search, 1)
        top.addWidget(reset)

        self.body = QWidget()
        self.col = QVBoxLayout(self.body)
        self.col.setContentsMargins(20, 0, 20, 18)
        self.col.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.body)
        scroll.setFrameShape(QFrame.NoFrame)
        align_with_scrollbar(scroll, self.col)
        self.scroll = scroll

        if self.mode == "audio":
            mode_hint = "Use the mouse wheel to change volume. Delete, Backspace, Ctrl+Z and Ctrl+A are reserved for queue actions."
        elif self.mode == "photo":
            mode_hint = "You can also bind Mouse Wheel (e.g. for next/previous photo)."
        else:
            mode_hint = "Mouse controls and keys 0–9 (jump to 0–90%) are fixed."
        hint = QLabel(
            "Click a key to change it, right-click to remove it, Esc to cancel. " + mode_hint,
            objectName="RowHint",
        )
        hint.setWordWrap(True)
        hint.setContentsMargins(22, 2, 22, 0)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        lay.addLayout(top)
        lay.addWidget(hint)
        lay.addWidget(scroll, 1)
        self._rows: list[tuple[QWidget, str]] = []
        self._groups: list[tuple[QWidget, QWidget, list[tuple[QWidget, str]]]] = []
        self._built = False

    def ensure_built(self):
        if not self._built:
            self._built = True
            self._build()

    def showEvent(self, e):
        self.ensure_built()
        super().showEvent(e)

    def _build(self):
        from .. import shortcuts

        while self.col.count():
            item = self.col.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._rows = []
        self._groups = []
        allow_wheel = self.mode == "photo"
        for group in dict.fromkeys(a.group for a in self.actions):
            title = QLabel(group.upper(), objectName="SectionTitle")
            card = Card()
            self.col.addSpacing(10)
            self.col.addWidget(title)
            self.col.addWidget(card)
            group_rows: list[tuple[QWidget, str]] = []
            for a in self.actions:
                if a.group != group:
                    continue
                keys = QWidget()
                kh = QHBoxLayout(keys)
                kh.setContentsMargins(0, 0, 0, 0)
                kh.setSpacing(6)
                current = self.bindings.get(a.id, [])
                allow_mod = a.id in shortcuts.HOLD_ACTIONS
                for i, key in enumerate(current):
                    chip = KeyChip(key, allow_wheel=allow_wheel, allow_modifier=allow_mod)
                    chip.captured.connect(lambda k, aid=a.id, i=i: self._assign(aid, i, k))
                    chip.removed.connect(lambda aid=a.id, i=i: self._remove(aid, i))
                    kh.addWidget(chip)
                if len(current) < self.max_keys:
                    add = KeyChip(None, allow_wheel=allow_wheel, allow_modifier=allow_mod)
                    add.captured.connect(lambda k, aid=a.id: self._assign(aid, None, k))
                    kh.addWidget(add)
                row = card.add_row(a.title, keys)
                entry = (
                    row,
                    f"{a.title} {a.group} "
                    + " ".join(shortcuts.display(k) for k in current)
                    + " "
                    + " ".join(current),
                )
                self._rows.append(entry)
                group_rows.append(entry)
            self._groups.append((title, card, group_rows))
        self.col.addStretch(1)
        self._filter(self.search.text())

    def _filter(self, text: str):
        text = text.strip().lower()
        if not self._built:
            if not text:
                return
            self.ensure_built()
        for title, card, group_rows in self._groups:
            any_visible = False
            for row, haystack in group_rows:
                visible = not text or text in haystack.lower()
                row.setVisible(visible)
                if visible:
                    any_visible = True
            title.setVisible(any_visible)
            card.setVisible(any_visible)

    def _owner(self, key: str, aid: str | None = None) -> str | None:
        return next(
            (
                other
                for other, keys in self.bindings.items()
                if key in keys and (aid is None or other == aid or not _actions_can_share(aid, other))
            ),
            None,
        )

    def _rebuild_preserving_scroll(self):
        val = self.scroll.verticalScrollBar().value()
        self._build()
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(val))

    def _assign(self, aid: str, index: int | None, key: str):
        from .. import shortcuts

        reason = _reserved_reason(self.mode, key)
        if reason is not None:
            QMessageBox.information(self, "Reserved shortcut", reason)
            return

        current = list(self.bindings.get(aid, []))
        # Не теряем соседний бинд и не переставляем клавиши молча при вводе дубля.
        if key in current:
            return

        owner = self._owner(key, aid)
        if owner and owner != aid:
            other = self.by_id[owner].title
            r = QMessageBox.question(
                self,
                "Shortcut in use",
                f"“{shortcuts.display(key)}” is already used for “{other}”.\n"
                f"Use it for “{self.by_id[aid].title}” instead?",
            )
            if r != QMessageBox.Yes:
                return
            self.bindings[owner] = [k for k in self.bindings[owner] if k != key]
        if index is None or index >= len(current):
            current.append(key)
        else:
            current[index] = key
        self.bindings[aid] = current[:self.max_keys]
        QTimer.singleShot(0, self._rebuild_preserving_scroll)

    def _remove(self, aid: str, index: int):
        keys = list(self.bindings.get(aid, []))
        if 0 <= index < len(keys):
            del keys[index]
        self.bindings[aid] = keys
        QTimer.singleShot(0, self._rebuild_preserving_scroll)

    def _reset(self):
        self.bindings = {a.id: list(a.default) for a in self.actions}
        self._built = True
        self._build()
