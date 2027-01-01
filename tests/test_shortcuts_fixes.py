"""Проверки исправлений настроек и горячих клавиш."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QLabel, QMessageBox


def test_tab_key_name_and_display(qapp):
    from silven import shortcuts
    from silven.keys import key_name

    ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Tab, Qt.NoModifier)
    assert key_name(ev) == "TAB"
    assert shortcuts.display("TAB") == "Tab"


def test_shortcuts_page_reserved_coexist_duplicate_and_filter(qapp, monkeypatch):
    from silven.settings_ui.shortcuts_page import ShortcutsPage

    notices = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, title, text: notices.append((title, text)))
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("unexpected conflict")))

    # Video: 0–9 зарезервированы под перемотку 0–90%
    vp = ShortcutsPage(mode="video")
    vp.ensure_built()
    before_play = list(vp.bindings["play_pause"])
    vp._assign("play_pause", None, "5")
    assert vp.bindings["play_pause"] == before_play
    assert notices and "0–9" in notices[-1][1]

    # Video: ввод дубля того же действия не теряет соседнюю клавишу и не меняет порядок
    assert vp.bindings["play_pause"] == ["SPACE", "k"]
    vp._assign("play_pause", 0, "k")
    assert vp.bindings["play_pause"] == ["SPACE", "k"]
    vp._assign("play_pause", 1, "SPACE")
    assert vp.bindings["play_pause"] == ["SPACE", "k"]

    # Video: поиск по сырому имени ("left") находит "←" и скрывает пустые группы
    vp._filter("left")
    visible_titles = [t.text() for t, _card, _rows in vp._groups if not t.isHidden()]
    assert visible_titles == ["PLAYBACK"]
    visible_cards = [c for _t, c, _rows in vp._groups if not c.isHidden()]
    assert len(visible_cards) == 1

    # Audio: DEL / BS / Ctrl+z / Ctrl+a зарезервированы под очередь
    ap = ShortcutsPage(mode="audio")
    ap.ensure_built()
    before_mute = list(ap.bindings["mute"])
    for key in ("DEL", "BS", "Ctrl+z", "Ctrl+a"):
        ap._assign("mute", None, key)
    assert ap.bindings["mute"] == before_mute
    assert len(notices) == 5

    # Photo: quick_eyedropper и magnetic_lasso_straight могут делить ALT без конфликта
    pp = ShortcutsPage(mode="photo")
    pp.ensure_built()
    pp.bindings["quick_eyedropper"] = []
    assert pp._owner("ALT", "quick_eyedropper") is None
    pp._assign("quick_eyedropper", None, "ALT")
    assert pp.bindings["quick_eyedropper"] == ["ALT"]
    assert pp.bindings["magnetic_lasso_straight"] == ["ALT"]
    pp.bindings["magnetic_lasso_straight"] = []
    assert pp._owner("ALT", "magnetic_lasso_straight") is None
    pp._assign("magnetic_lasso_straight", None, "ALT")
    assert pp.bindings["quick_eyedropper"] == ["ALT"]
    assert pp.bindings["magnetic_lasso_straight"] == ["ALT"]

    # Photo: подсказка больше не обещает назначение Esc (close)
    hints = " ".join(lbl.text() for lbl in pp.findChildren(QLabel))
    assert "Esc (close)" not in hints


def test_discard_held_handles_modifier_released_first():
    from silven.photo.interaction.controller import PhotoInteractionController

    held = {"Ctrl+x"}
    assert PhotoInteractionController._discard_held(held, "CTRL", None) is True
    assert held == set()

    held = {"Ctrl+x"}
    assert PhotoInteractionController._discard_held(held, None, "x") is True
    assert held == set()

    held = {"ALT"}
    assert PhotoInteractionController._discard_held(held, "ALT", None) is True
    assert held == set()


def test_pure_window_forwards_key_release(qapp):
    from silven.photo.display_modes import _PurePhotoWindow

    seen = []

    class _View:
        def handle_key(self, name, *, is_repeat=False):
            return False

        def keyPressEvent(self, e):
            seen.append(("press", e.key()))

        def keyReleaseEvent(self, e):
            seen.append(("release", e.key()))

    class _Owner:
        view = _View()

        def windowTitle(self):
            return "Photo"

        def is_closing(self):
            return True

        def close(self):
            return True

    pure = _PurePhotoWindow(_Owner())
    try:
        pure.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Backslash, Qt.NoModifier))
        pure.keyReleaseEvent(QKeyEvent(QEvent.KeyRelease, Qt.Key_Backslash, Qt.NoModifier))
        assert seen == [("press", Qt.Key_Backslash), ("release", Qt.Key_Backslash)]
    finally:
        pure.mark_exiting()
        pure.close()
        pure.deleteLater()
