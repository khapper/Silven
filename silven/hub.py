"""Стартовый экран-хаб Silven (Concept B: Minimal Hero & Dock).

Открывается при чистом запуске Silven без флагов и файлов: выбор режима
(Video / Audio / Photo), недавние файлы всех типов, кнопка открытия и
универсальный Drag & Drop.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from . import APP_NAME, theme
from .media import (
    AUDIO_EXTS,
    PHOTO_EXTS,
    PLAYLIST_EXTS,
    VIDEO_ONLY_EXTS,
    is_audio_folder,
    is_audio_or_playlist,
    is_photo,
)
from .paths import ASSETS_DIR
from .settings import Settings
from .titlebar import (
    apply_backdrop,
    attach_window_chrome,
    install_body_drag,
    sync_titlebar_on_show,
)
from .widgets.home import AppLogo
from .widgets.magic import MagicBackdrop


def detect_mode_for_path(raw: str) -> str | None:
    """Определить режим (photo / audio / video) для одного пути или None, если формат не поддерживается."""
    if not raw:
        return None
    if is_photo(raw):
        return "photo"
    if is_audio_or_playlist(raw) or is_audio_folder(raw):
        return "audio"
    ext = Path(raw).suffix.lower().lstrip(".")
    if ext in VIDEO_ONLY_EXTS:
        return "video"
    return None


def detect_mode_for_files(paths: list[str]) -> str:
    """Определить режим (photo / audio / video) по первому переданному пути."""
    if not paths:
        return "video"
    return detect_mode_for_path(paths[0]) or "video"


def partition_files_by_mode(paths: list[str]) -> tuple[list[tuple[str, list[str]]], list[str]]:
    """Разбить смешанный список файлов по режимам и отдельно вернуть неподдерживаемые пути."""
    buckets: dict[str, list[str]] = {}
    order: list[str] = []
    unsupported: list[str] = []
    for raw in paths:
        if not raw:
            continue
        mode = detect_mode_for_path(raw)
        if mode is None:
            unsupported.append(raw)
            continue
        if mode not in buckets:
            buckets[mode] = []
            order.append(mode)
        buckets[mode].append(raw)
    return [(mode, buckets[mode]) for mode in order], unsupported


def group_files_by_mode(paths: list[str]) -> list[tuple[str, list[str]]]:
    """Разбить смешанный список файлов по режимам (photo / audio / video) с сохранением порядка."""
    batches, _ = partition_files_by_mode(paths)
    return batches


class _ModeTile(QToolButton):
    """Крупная стеклянная плитка выбора режима в доке."""

    def __init__(self, mode: str, title: str, accent: str, tip: str, parent=None):
        super().__init__(parent)
        self.mode = mode
        self._accent = accent
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip(tip)
        self.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.setFixedSize(134, 88)

        ico = QIcon(str(ASSETS_DIR / f"{mode}.ico"))
        if ico.isNull():
            ico = QIcon(str(ASSETS_DIR / "logo.png"))
        self.setIcon(ico)
        self.setIconSize(QSize(40, 40))
        self.setText(title)
        self._apply_style()

    def _apply_style(self):
        ac = QColor(self._accent)
        hover_bg = f"rgba({ac.red()}, {ac.green()}, {ac.blue()}, 44)"
        hover_bd = f"rgba({ac.red()}, {ac.green()}, {ac.blue()}, 155)"
        press_bg = f"rgba({ac.red()}, {ac.green()}, {ac.blue()}, 72)"
        self.setStyleSheet(
            f"QToolButton {{ color: {theme.TEXT}; font-size: 13px; font-weight: 600; "
            "background: rgba(255, 255, 255, 11); "
            "border: 1px solid rgba(255, 255, 255, 18); border-radius: 14px; "
            "padding: 10px 8px 8px 8px; }}"
            f"QToolButton:hover {{ background: {hover_bg}; border-color: {hover_bd}; }}"
            f"QToolButton:pressed {{ background: {press_bg}; border-color: {hover_bd}; }}"
        )


class _RecentChip(QPushButton):
    """Компактный чип недавнего медиафайла с цветной иконкой типа."""

    def __init__(self, kind: str, path: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.path = path
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setToolTip(path)
        self.setFixedHeight(36)
        self.setMaximumWidth(186)

        ico = QIcon(str(ASSETS_DIR / f"{kind}.ico"))
        if not ico.isNull():
            self.setIcon(ico)
            self.setIconSize(QSize(18, 18))

        name = Path(path).name
        if len(name) > 20:
            name = name[:19] + "…"
        self.setObjectName("RecentChip")
        self.setText(" " + name)


class HubWindow(QWidget):
    """Домашний экран-хаб Silven: выбор режима (Video / Audio / Photo) + Recent + Drag & Drop."""

    launch_requested = Signal(str, list)  # (mode, files)
    launch_batches_requested = Signal(list)  # list[tuple[str, list[str]]]
    recreate_requested = Signal()

    def __init__(self, settings: Settings | None = None, parent=None):
        super().__init__(parent)
        self.cfg = settings or Settings()
        self.setObjectName("SilvenHub")
        self._drop = False
        self._launched = False
        self._recreating = False
        self._recreate_cb = None
        self.chosen_launch: tuple[str, list[str]] | None = None
        self.chosen_batches: list[tuple[str, list[str]]] = []

        frame_mode = self.cfg.window_frame_mode
        glass = bool(self.cfg.is_glass("video") and theme.TRANSLUCENT and frame_mode != "system")
        self._initial_glass = glass
        self._initial_frame_mode = frame_mode
        self.resize(860, 560)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=frame_mode,
            title=APP_NAME,
            translucent=glass,
            accept_drops=True,
            min_size=(520, 380),
            mode="compact",
            animations=lambda: self.cfg.animations,
            on_settings=self._open_settings,
            is_busy=lambda: QApplication.activePopupWidget() is not None,
        )

        self._magic = MagicBackdrop(self, animations=lambda: self.cfg.animations)
        install_body_drag(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        if not self._system_frame:
            outer.addWidget(self._titlebar.compact_bar)

        content = QWidget(self)
        content.setAttribute(Qt.WA_TranslucentBackground)
        col = QVBoxLayout(content)
        col.setContentsMargins(24, 14, 24, 18)
        col.setSpacing(0)

        # Hero
        self.logo = AppLogo(84, content)
        self.title_lbl = QLabel(APP_NAME, objectName="Title", alignment=Qt.AlignCenter)
        self.hint_lbl = QLabel("Drop video, audio, or photo anywhere", objectName="Hint", alignment=Qt.AlignCenter)

        # Glass Dock with 3 symmetric mode tiles
        self.dock = QFrame(content)
        self.dock.setObjectName("HubDock")
        self.dock.setFixedHeight(112)
        dock_lay = QHBoxLayout(self.dock)
        dock_lay.setContentsMargins(12, 12, 12, 12)
        dock_lay.setSpacing(10)

        self.video_tile = _ModeTile("video", "Video", "#6e7bf2", "Open Video Player (Ctrl+1)", self.dock)
        self.audio_tile = _ModeTile("audio", "Audio", "#30c0a2", "Open Audio Player (Ctrl+2)", self.dock)
        self.photo_tile = _ModeTile("photo", "Photo", "#e8767c", "Open Photo Viewer (Ctrl+3)", self.dock)
        for tile in (self.video_tile, self.audio_tile, self.photo_tile):
            tile.clicked.connect(lambda _=False, m=tile.mode: self._launch(m, []))
            dock_lay.addWidget(tile)

        # Recent header + compact folder Open button
        self.recent_header_row = QWidget(content)
        self.recent_header_row.setFixedHeight(28)
        rh = QHBoxLayout(self.recent_header_row)
        rh.setContentsMargins(0, 0, 0, 0)
        rh.setSpacing(8)
        rh.addStretch(1)
        self.recent_lbl = QLabel("RECENT", objectName="RecentHeader")
        self.open_folder_btn = QToolButton(self.recent_header_row)
        self.open_folder_btn.setObjectName("HubOpenBtn")
        self.open_folder_btn.setCursor(Qt.PointingHandCursor)
        self.open_folder_btn.setFocusPolicy(Qt.NoFocus)
        self.open_folder_btn.setFixedSize(26, 24)
        self.open_folder_btn.setToolTip("Open file… (Ctrl+O)")
        self.open_folder_btn.setText(theme.icon("open"))
        icf = theme.icon_font(11.5)
        if icf is not None:
            self.open_folder_btn.setFont(icf)
        self.open_folder_btn.clicked.connect(self._open_file_dialog)
        rh.addWidget(self.recent_lbl, 0, Qt.AlignVCenter)
        rh.addWidget(self.open_folder_btn, 0, Qt.AlignVCenter)
        rh.addStretch(1)

        # Recent chips row
        self.recent_row_widget = QWidget(content)
        self.recent_row_lay = QHBoxLayout(self.recent_row_widget)
        self.recent_row_lay.setContentsMargins(0, 0, 0, 0)
        self.recent_row_lay.setSpacing(10)
        self._chips: list[_RecentChip] = []

        self.keys_hint = QLabel(
            "Video: Ctrl+1  ·  Audio: Ctrl+2  ·  Photo: Ctrl+3  ·  Open: Ctrl+O",
            objectName="KeysHint",
            alignment=Qt.AlignCenter,
        )

        col.addStretch(3)
        col.addWidget(self.logo, 0, Qt.AlignHCenter)
        col.addSpacing(12)
        col.addWidget(self.title_lbl)
        col.addSpacing(4)
        col.addWidget(self.hint_lbl)
        col.addSpacing(22)
        col.addWidget(self.dock, 0, Qt.AlignHCenter)
        col.addSpacing(22)
        col.addWidget(self.recent_header_row)
        col.addSpacing(8)
        col.addWidget(self.recent_row_widget, 0, Qt.AlignHCenter)
        col.addStretch(4)
        col.addWidget(self.keys_hint)

        outer.addWidget(content, 1)

        # Shortcuts
        QShortcut(QKeySequence("Ctrl+1"), self, activated=lambda: self._launch("video", []))
        QShortcut(QKeySequence("Ctrl+2"), self, activated=lambda: self._launch("audio", []))
        QShortcut(QKeySequence("Ctrl+3"), self, activated=lambda: self._launch("photo", []))
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self._open_file_dialog)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=self._open_settings)
        QShortcut(QKeySequence("Esc"), self, activated=self.close)

        self.refresh_recent()

    def refresh_recent(self) -> None:
        if not isValid(self) or not isValid(self.recent_row_lay) or not isValid(self.recent_row_widget):
            return
        while self.recent_row_lay.count():
            item = self.recent_row_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._chips = []
        for kind, path in self.cfg.recent_media(limit=4):
            chip = _RecentChip(kind, path, self.recent_row_widget)
            chip.clicked.connect(lambda _=False, k=kind, p=path: self._launch(k, [p]))
            self.recent_row_lay.addWidget(chip)
            self._chips.append(chip)
        self._fit_layout()

    def _fit_layout(self) -> None:
        h = self.height()
        w = self.width()
        logo_sz = 84 if h >= 460 else (68 if h >= 400 else 56)
        self.logo.set_size(logo_sz)
        self.logo.setVisible(True)
        self.hint_lbl.setVisible(h >= 420)
        self.title_lbl.setVisible(h >= 370)
        self.keys_hint.setVisible(h >= 500)

        has_chips = bool(self._chips) and h >= 470
        max_chips = max(0, min(len(self._chips), (w - 48) // 176)) if has_chips else 0
        for i, chip in enumerate(self._chips):
            chip.setVisible(i < max_chips)
        self.recent_lbl.setText("RECENT" if max_chips > 0 else "OPEN FILE")
        self.recent_row_widget.setVisible(max_chips > 0)

    def _launch(self, mode: str, files: list[str]) -> None:
        self._launch_batches([(mode, list(files))])

    def _launch_batches(self, batches: list[tuple[str, list[str]]]) -> None:
        if self._launched or not batches:
            return
        self._launched = True
        self.chosen_batches = [(m, list(fs)) for m, fs in batches]
        self.chosen_launch = self.chosen_batches[0]
        self.launch_batches_requested.emit(self.chosen_batches)
        if len(self.chosen_batches) == 1:
            self.launch_requested.emit(self.chosen_launch[0], self.chosen_launch[1])
        self.close()

    def _open_files(self, paths: list[str]) -> None:
        batches, unsupported = partition_files_by_mode(paths)
        if unsupported:
            names = [Path(p).name or p for p in unsupported[:5]]
            tail = f"\n…and {len(unsupported) - 5} more" if len(unsupported) > 5 else ""
            listing = "\n".join(f"• {n}" for n in names) + tail
            if not batches:
                QMessageBox.warning(
                    self,
                    APP_NAME,
                    f"Unsupported file type:\n{listing}",
                )
                return
            QMessageBox.warning(
                self,
                APP_NAME,
                f"Skipped unsupported files:\n{listing}",
            )
        if batches:
            self._launch_batches(batches)

    def _open_file_dialog(self) -> None:
        all_exts = sorted(VIDEO_ONLY_EXTS | AUDIO_EXTS | PLAYLIST_EXTS | PHOTO_EXTS)
        patterns = " ".join(f"*.{e}" for e in all_exts)
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            f"Open Media — {APP_NAME}",
            str(Path.home()),
            f"Media files ({patterns});;All files (*)",
        )
        if paths:
            self._open_files(paths)

    def needs_chrome_recreate(self) -> bool:
        """True, если сменилось стекло или режим рамки и требуется пересоздать HWND."""
        want_frame = self.cfg.window_frame_mode
        want_glass = bool(self.cfg.is_glass("video") and theme.TRANSLUCENT and want_frame != "system")
        return want_glass != self._initial_glass or want_frame != self._initial_frame_mode

    def restore_window_state_from(self, other: "HubWindow") -> None:
        """Перенести геометрию и состояние разворачивания с предыдущего экземпляра хаба."""
        if other.isMaximized():
            self.setGeometry(other.normalGeometry())
            self.setWindowState(self.windowState() | Qt.WindowMaximized)
        else:
            self.setGeometry(other.geometry())

    def set_recreate_handler(self, callback) -> None:
        self._recreate_cb = callback

    def _open_settings(self) -> None:
        from .settings_ui import SettingsDialog

        dlg = SettingsDialog(self.cfg, self, mode="general")
        accepted = dlg.exec()
        dlg.deleteLater()
        if accepted:
            self.apply_settings_change()

    def apply_settings_change(self) -> None:
        self._apply_settings_change()

    def _apply_settings_change(self) -> None:
        if self.needs_chrome_recreate():
            if self._recreate_cb is not None:
                self.recreate_requested.emit()
                self._recreate_cb()
                return
            self.recreate_requested.emit()
            # Локальный откат, если хаб открыт без внешнего контроллера пересоздания.
            want_glass = bool(
                self.cfg.is_glass("video") and theme.TRANSLUCENT and self.cfg.window_frame_mode != "system"
            )
            if want_glass and not getattr(self, "backdrop", False):
                apply_backdrop(self, enabled=True, on_applied=self.update)
            elif not want_glass:
                self.backdrop = False
        self._titlebar.restyle()
        for tile in (self.video_tile, self.audio_tile, self.photo_tile):
            tile._apply_style()
        self._magic.sync()
        self.update()

    # --- Drag & Drop ---
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            self._drop = True
            self.update()
            e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self._drop = False
        self.update()

    def dropEvent(self, e):
        self._drop = False
        self.update()
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._open_files(paths)
            e.acceptProposedAction()

    # --- Qt lifecycle ---
    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_layout()

    def showEvent(self, e):
        super().showEvent(e)
        self._launched = False
        sync_titlebar_on_show(self)
        if self.cfg.is_glass("video") and theme.TRANSLUCENT:
            apply_backdrop(self, enabled=True, on_applied=self.update)
        self._magic.start()
        self._fit_layout()
        from .updater import schedule_update_check

        schedule_update_check(self, self.cfg)

    def hideEvent(self, e):
        self._magic.stop()
        super().hideEvent(e)

    def nativeEvent(self, event_type, message):
        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            handled, res = tb.handle_native_event(event_type, message)
            if handled:
                return True, res
        return super().nativeEvent(event_type, message)

    def paintEvent(self, e):
        p = QPainter(self)
        if getattr(self, "backdrop", False):
            p.fillRect(self.rect(), theme.tint_color())
        else:
            p.fillRect(self.rect(), QColor(theme.PANEL).darker(135))
        self._magic.paint(p, self.width(), self.height(), self.devicePixelRatioF(), QColor(theme.ACCENT).lighter(125))
        if self._drop:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(theme.ACCENT), 2, Qt.DashLine))
            p.setBrush(QColor(110, 123, 242, 26))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(14, 42, -14, -14), 14, 14)
        p.end()

    def closeEvent(self, e):
        self._magic.stop()
        super().closeEvent(e)
        app = QApplication.instance()
        if app is not None and not self._launched and not self._recreating and not app.property("_silven_resident"):
            app.quit()
