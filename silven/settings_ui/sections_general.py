"""Секции вкладки General (Appearance, System, плеер по умолчанию и обновления)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QStandardPaths, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QWidget,
)

from .. import APP_NAME, theme
from .. import winintegration as wi
from ..settings import Settings
from ..widgets.common import Switch, apply_tooltip_policy
from .widgets import (
    ACCENT_PRESETS,
    CONTROL_WIDTH,
    PANEL_PRESETS,
    TINT_PRESETS,
    BackgroundPicker,
    Card,
    ColorPicker,
    PercentSlider,
    _combo,
)

if TYPE_CHECKING:
    from .dialog import SettingsDialog


def glass_hint_for(scope: str) -> str:
    if scope in ("audio", "photo"):
        return "Blurred desktop behind the window. Takes effect immediately."
    return "Blurred desktop behind the panels. Video takes effect after restarting the player."


def build_appearance_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    dlg._look_orig = {m: dict(settings.look(m)) for m in ("video", "audio", "photo")}
    dlg._look_edits = {m: dict(dlg._look_orig[m]) for m in ("video", "audio", "photo")}
    dlg._glass_orig = {m: settings.is_glass(m) for m in ("video", "audio", "photo")}
    dlg._glass_edits = dict(dlg._glass_orig)
    dlg._look_scope_val = "all" if dlg._initial_mode == "general" else dlg._initial_mode
    base_mode = "video" if dlg._look_scope_val == "all" else dlg._look_scope_val

    dlg.look_scope = _combo(
        [
            ("All modes", "all"),
            ("Video", "video"),
            ("Audio", "audio"),
            ("Photo", "photo"),
        ],
        dlg._look_scope_val,
    )
    card.add_row(
        "Transparency profile",
        dlg.look_scope,
        "Apply glass and opacity to all modes or customize a single player",
    )
    dlg.glass = Switch(dlg._glass_edits[base_mode])
    dlg._glass_row = card.add_row("Translucent window", dlg.glass, glass_hint_for(dlg._look_scope_val))
    dlg.window_frame_mode = _combo(
        [
            ("Classic borderless (0px)", "legacy"),
            ("Smooth resize (1px native frame)", "native_1px"),
            ("Windows title bar (opaque, alpha)", "system"),
        ],
        settings.window_frame_mode,
    )
    card.add_row(
        "Window frame mode",
        dlg.window_frame_mode,
        "Applies to all modes after restart. Windows title bars disable window transparency.",
    )
    dlg.animations = Switch(settings.animations)
    card.add_row(
        "Animations",
        dlg.animations,
        "Master switch for UI fades, transitions, background motion, and scrolling titles across all modes",
    )
    dlg.show_tooltips = Switch(settings.show_tooltips)
    card.add_row(
        "Show tooltips",
        dlg.show_tooltips,
        "Hover hints on buttons and controls across all modes",
    )
    dlg.background = BackgroundPicker(settings)
    card.add_row(
        "Start screen background",
        dlg.background,
        "Your own picture is copied into the program’s folder, so it stays "
        "even if the original is moved or deleted",
    )
    dlg._look0 = dict(dlg._look_orig[base_mode])  # что вернуть при «Cancel»
    look = dlg._look0
    dlg._applied_look = dict(look)
    dlg.accent = ColorPicker(ACCENT_PRESETS, look["accent"], "Accent color")
    dlg.tint = ColorPicker(TINT_PRESETS, look["tint"], "Background tint")
    dlg.panel = ColorPicker(PANEL_PRESETS, look["panel"], "Panel color")
    dlg.tint_alpha = PercentSlider(20, 100, look["tint_alpha"])
    dlg.panel_alpha = PercentSlider(50, 100, look["panel_alpha"])
    dlg._scope_loaded = (
        dlg.glass.isChecked(),
        dlg.tint_alpha.value(),
        dlg.panel_alpha.value(),
    )
    card.add_row("Accent color", dlg.accent, "Buttons, highlights and sliders")
    card.add_row("Panel color", dlg.panel)
    dlg._alpha_rows = [
        card.add_row("Panel opacity", dlg.panel_alpha, "Lower — more of the desktop shows through"),
        card.add_row("Background tint", dlg.tint, "Color laid over the blurred desktop"),
        card.add_row(
            "Background opacity",
            dlg.tint_alpha,
            "How much the tint covers the desktop behind the window and photos",
        ),
    ]
    reset = QPushButton("Reset appearance")
    reset.setProperty("flat", True)
    reset.clicked.connect(dlg._reset_look)
    card.add_row("", reset)
    for w in (dlg.accent, dlg.tint, dlg.panel):
        w.changed.connect(dlg._schedule_preview)
    for w in (dlg.tint_alpha, dlg.panel_alpha):
        w.changed.connect(dlg._schedule_preview)
    dlg.look_scope.currentIndexChanged.connect(dlg._on_look_scope_changed)
    dlg.window_frame_mode.currentIndexChanged.connect(dlg._update_alpha_rows)
    dlg.glass.toggled.connect(dlg._update_alpha_rows)
    dlg._update_alpha_rows()
    # Предпросмотр на лету; при перетаскивании ползунка — не чаще ~15 раз в секунду
    dlg._preview_timer = QTimer(dlg, singleShot=True, interval=60)
    dlg._preview_timer.timeout.connect(dlg._preview)


def build_player_section(dlg: SettingsDialog, card: Card, settings: Settings) -> None:
    dlg.single = Switch(settings.single_instance)
    card.add_row(
        "Open files in the running window",
        dlg.single,
        "Double-clicking a video won’t spawn new windows",
    )
    dlg.warmup = Switch(settings.background_warmup)
    card.add_row(
        "Start in background with Windows",
        dlg.warmup,
        "Keeps a lightweight process with tray icon warm in the background for instant launch",
    )
    dlg.default_status = QLabel()
    dlg.default_status.setFixedWidth(CONTROL_WIDTH)
    dlg.default_status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    dlg.default_btn = QPushButton()
    dlg.default_btn.clicked.connect(dlg._make_default)
    dlg.unregister_btn = QPushButton("Remove")
    dlg.unregister_btn.clicked.connect(dlg._unregister)
    box = QWidget()
    box.setFixedWidth(CONTROL_WIDTH)
    bh = QHBoxLayout(box)
    bh.setContentsMargins(0, 0, 0, 0)
    bh.setSpacing(6)
    bh.addWidget(dlg.unregister_btn, 1)
    bh.addWidget(dlg.default_btn, 1)
    hint = "Windows asks you to confirm in Settings — that’s how it protects default apps."
    if not getattr(sys, "frozen", False):
        hint += f" Best done from the installed {APP_NAME}.exe, so the path won’t change."
    card.add_row("Default media player", box, hint)
    card.add_row("Status", dlg.default_status)
    if wi.IS_WIN:
        sc_box = QWidget()
        sc_box.setFixedWidth(CONTROL_WIDTH)
        sc_h = QHBoxLayout(sc_box)
        sc_h.setContentsMargins(0, 0, 0, 0)
        sc_h.setSpacing(6)
        for sc_mode, sc_label in (("video", "Video"), ("audio", "Audio"), ("photo", "Photo")):
            btn = QPushButton(sc_label, objectName="CompactBtn")
            btn.clicked.connect(lambda _=False, m=sc_mode: dlg._create_mode_shortcut(m))
            sc_h.addWidget(btn, 1)
        card.add_row("Desktop shortcuts", sc_box, "Create a shortcut on your desktop for any mode")

    dlg._refresh_default()
    if not wi.IS_WIN:
        for w in (dlg.default_btn, dlg.unregister_btn, dlg.warmup):
            w.setEnabled(False)

    dlg.check_updates = Switch(settings.check_updates)
    card.add_row(
        "Check for updates on startup",
        dlg.check_updates,
        "Checks GitHub Releases once a day and shows a single quiet notification",
    )

    dlg.update_btn = QPushButton("Check for updates")
    dlg.update_btn.clicked.connect(dlg._check_updates)
    dlg._update_checked.connect(dlg._on_update_checked)
    card.add_row(
        "Updates",
        dlg.update_btn,
        "Opens GitHub Releases (khapper/Silven) if a newer version is available",
    )


def check_updates(dlg: SettingsDialog) -> None:
    from threading import Thread

    from ..updater import check_latest_release

    dlg.update_btn.setEnabled(False)
    dlg.update_btn.setText("Checking…")

    def worker():
        try:
            info = check_latest_release()
            exc = None
        except Exception as err:
            info = None
            exc = err
        try:
            dlg._update_checked.emit(info, exc)
        except RuntimeError:
            pass  # Диалог закрыли до завершения запроса.

    Thread(target=worker, daemon=True).start()


def on_update_checked(dlg: SettingsDialog, info, exc) -> None:
    from .. import __version__
    from ..updater import is_newer, open_releases_page

    dlg.update_btn.setEnabled(True)
    dlg.update_btn.setText("Check for updates")
    if not dlg.isVisible():
        return
    if exc is not None:
        QMessageBox.warning(dlg, APP_NAME, f"Could not check for updates.\n\n{exc}")
        return
    if info is None or not is_newer(info.version, __version__):
        QMessageBox.information(dlg, APP_NAME, f"You have the latest version of {APP_NAME} (v{__version__}).")
        return
    ans = QMessageBox.question(
        dlg,
        f"{APP_NAME} v{info.version}",
        f"{APP_NAME} v{info.version} is available (current: v{__version__}).\n\n"
        "Open the GitHub release page?",
        QMessageBox.Yes | QMessageBox.No,
        QMessageBox.Yes,
    )
    if ans == QMessageBox.Yes:
        open_releases_page(info)


def create_mode_shortcut(dlg: SettingsDialog, target_mode: str | None = None) -> None:
    from ..winintegration.shell import create_desktop_shortcut

    mode = target_mode or (dlg.mode if dlg.mode in ("video", "audio", "photo") else "video")
    try:
        desktop = QStandardPaths.writableLocation(QStandardPaths.DesktopLocation)
        if not desktop:
            raise OSError("The Windows desktop folder is unavailable.")
        path = create_desktop_shortcut(Path(desktop), mode)
    except OSError as exc:
        QMessageBox.warning(dlg, APP_NAME, f"Could not create the desktop shortcut.\n\n{exc}")
        return
    QMessageBox.information(dlg, APP_NAME, f"{path.name} is ready on your desktop.")


def refresh_default(dlg: SettingsDialog) -> None:
    registered = wi.is_registered()
    dlg.default_status.setText(
        f"{APP_NAME} is registered with Windows" if registered else "Not registered"
    )
    dlg.default_status.setObjectName("DefaultStatus")
    dlg.default_status.setProperty("registered", bool(registered))
    dlg.default_status.style().unpolish(dlg.default_status)
    dlg.default_status.style().polish(dlg.default_status)
    dlg.default_btn.setText("Open Default apps…" if registered else "Register and open Settings…")
    dlg.default_btn.setProperty("primary", not registered)
    dlg.default_btn.style().unpolish(dlg.default_btn)
    dlg.default_btn.style().polish(dlg.default_btn)
    dlg.unregister_btn.setVisible(registered)


def make_default(dlg: SettingsDialog) -> None:
    registration_error = None
    try:
        if not wi.is_registered():
            wi.register()
    except OSError as exc:
        registration_error = exc
    dlg._refresh_default()
    try:
        wi.open_default_apps_settings(registered=registration_error is None)
    except OSError as exc:
        errors = [f"Could not open Windows Default apps: {exc}"]
        if registration_error is not None:
            errors.insert(0, f"Could not register {APP_NAME}: {registration_error}")
        QMessageBox.warning(dlg, APP_NAME, "\n\n".join(errors))
    else:
        if registration_error is not None:
            QMessageBox.warning(dlg, APP_NAME, f"Could not register {APP_NAME}: {registration_error}")


def unregister_default(dlg: SettingsDialog) -> None:
    wi.unregister()
    dlg._refresh_default()


def commit_scope_edits(dlg: SettingsDialog, *, only_changed: bool = False) -> None:
    """Зафиксировать текущие значения glass / прозрачности в буфере активного профиля."""
    scope = dlg._look_scope_val
    targets = ("video", "audio", "photo") if scope == "all" else (scope,)
    g_cur = dlg.glass.isChecked()
    ta_cur = dlg.tint_alpha.value()
    pa_cur = dlg.panel_alpha.value()
    g_prev, ta_prev, pa_prev = dlg._scope_loaded
    for m in targets:
        if not only_changed or g_cur != g_prev:
            dlg._glass_edits[m] = g_cur
        if not only_changed or abs(ta_cur - ta_prev) > 1e-6:
            dlg._look_edits[m]["tint_alpha"] = ta_cur
        if not only_changed or abs(pa_cur - pa_prev) > 1e-6:
            dlg._look_edits[m]["panel_alpha"] = pa_cur
    for m in ("video", "audio", "photo"):
        dlg._look_edits[m]["accent"] = dlg.accent.color
        dlg._look_edits[m]["tint"] = dlg.tint.color
        dlg._look_edits[m]["panel"] = dlg.panel.color
    dlg._scope_loaded = (g_cur, ta_cur, pa_cur)


def on_look_scope_changed(dlg: SettingsDialog) -> None:
    new_scope = dlg.look_scope.currentData()
    if new_scope == dlg._look_scope_val:
        return
    dlg._commit_scope_edits(only_changed=True)
    dlg._look_scope_val = new_scope
    src = "video" if new_scope == "all" else new_scope
    dlg.glass.blockSignals(True)
    dlg.glass.setChecked(dlg._glass_edits[src])
    dlg.glass.blockSignals(False)
    dlg.tint_alpha.set_value(dlg._look_edits[src]["tint_alpha"])
    dlg.panel_alpha.set_value(dlg._look_edits[src]["panel_alpha"])
    dlg._scope_loaded = (
        dlg.glass.isChecked(),
        dlg.tint_alpha.value(),
        dlg.panel_alpha.value(),
    )
    dlg._glass_row.hint.setText(glass_hint_for(new_scope))  # type: ignore[attr-defined]
    dlg._update_alpha_rows()


def current_look(dlg: SettingsDialog) -> dict:
    active_mode = "video" if dlg._initial_mode == "general" else dlg._initial_mode
    if dlg._look_scope_val in ("all", active_mode):
        tint_alpha = dlg.tint_alpha.value()
        panel_alpha = dlg.panel_alpha.value()
    else:
        tint_alpha = dlg._look_edits[active_mode]["tint_alpha"]
        panel_alpha = dlg._look_edits[active_mode]["panel_alpha"]
    return {
        "accent": dlg.accent.color,
        "tint": dlg.tint.color,
        "tint_alpha": tint_alpha,
        "panel": dlg.panel.color,
        "panel_alpha": panel_alpha,
    }


def apply_look(dlg: SettingsDialog, look: dict) -> None:
    if (
        look == dlg._applied_look
        and theme.ACCENT == look["accent"]
        and theme.TINT == look["tint"]
        and abs(theme.TINT_ALPHA - look["tint_alpha"]) < 1e-6
        and theme.PANEL == look["panel"]
        and abs(theme.PANEL_ALPHA - look["panel_alpha"]) < 1e-6
    ):
        return
    theme.customize(**look)
    dlg._applied_look = dict(look)
    theme.restyle(QApplication.instance())
    if getattr(dlg, "_titlebar", None) is not None:
        dlg._titlebar.restyle()
    for w in QApplication.topLevelWidgets():
        w.update()
    for s in (dlg.tint_alpha, dlg.panel_alpha):
        s.set_fill(theme.ACCENT)


def update_alpha_rows(dlg: SettingsDialog) -> None:
    # прозрачность имеет смысл только у «стеклянного» окна (Windows)
    system = dlg.window_frame_mode.currentData() == "system"
    for row in [dlg._glass_row, *dlg._alpha_rows]:
        enabled = not system and (row is dlg._glass_row or (wi.IS_WIN and dlg.glass.isChecked()))
        row.setEnabled(enabled)
        if not enabled and row.graphicsEffect() is None:
            dim = QGraphicsOpacityEffect(row)
            dim.setOpacity(0.48)
            row.setGraphicsEffect(dim)
        elif enabled and row.graphicsEffect() is not None:
            row.setGraphicsEffect(None)


def reset_look(dlg: SettingsDialog) -> None:
    d = theme.DEFAULT_LOOK
    dlg.accent.set_color(d["accent"])
    dlg.panel.set_color(d["panel"])
    if dlg.window_frame_mode.currentData() != "system":
        dlg.tint.set_color(d["tint"])
        dlg.tint_alpha.set_value(d["tint_alpha"])
        dlg.panel_alpha.set_value(d["panel_alpha"])
    dlg._commit_scope_edits(only_changed=False)
    dlg._preview()


def save_general_settings(dlg: SettingsDialog, s: Settings) -> tuple[object, bool, bool]:
    """Сохранить настройки General / System / Appearance. Вернуть (host, warmup_on, isolated)."""
    dlg.storage.save_limit(s)
    s.set("single_instance", dlg.single.isChecked())
    s.set("check_updates", dlg.check_updates.isChecked())
    prev_warmup = s.background_warmup
    warmup_on = dlg.warmup.isChecked()
    s.set("background_warmup", warmup_on)
    isolated = bool(os.environ.get("SILVEN_SETTINGS")) or QCoreApplication.applicationName() != APP_NAME
    if wi.IS_WIN and not isolated and (
        warmup_on != prev_warmup or (warmup_on and not wi.is_autostart_enabled())
    ):
        try:
            wi.set_autostart(warmup_on)
        except OSError as exc:
            QMessageBox.warning(dlg, APP_NAME, f"Couldn’t update Windows autostart: {exc}")
    app = QApplication.instance()
    host = getattr(app, "_silven_resident_host", None) if app is not None else None

    dlg._commit_scope_edits(only_changed=True)
    for m in ("video", "audio", "photo"):
        if dlg._glass_edits[m] != dlg._glass_orig[m]:
            s.set_glass(m, dlg._glass_edits[m])
        ta_key, pa_key = s.look_keys(m)
        if abs(dlg._look_edits[m]["tint_alpha"] - dlg._look_orig[m]["tint_alpha"]) > 1e-6:
            s.set(ta_key, dlg._look_edits[m]["tint_alpha"])
        if abs(dlg._look_edits[m]["panel_alpha"] - dlg._look_orig[m]["panel_alpha"]) > 1e-6:
            s.set(pa_key, dlg._look_edits[m]["panel_alpha"])
    for k in ("accent", "tint", "panel"):
        s.set(k, dlg._look_edits["video"][k])

    s.set("window_frame_mode", dlg.window_frame_mode.currentData())
    s.set("animations", dlg.animations.isChecked())
    show_tips = dlg.show_tooltips.isChecked()
    s.set("show_tooltips", show_tips)
    apply_tooltip_policy(show_tips)
    if dlg.background.choice != s.start_background:
        try:
            s.set_background(dlg.background.choice)
        except OSError as exc:
            QMessageBox.warning(dlg, APP_NAME, f"Couldn’t set the background picture: {exc}")
    dlg._preview_timer.stop()
    active_look_mode = "video" if dlg._initial_mode == "general" else dlg._initial_mode
    dlg._apply_look(dlg._look_edits[active_look_mode])
    return host, warmup_on, isolated
