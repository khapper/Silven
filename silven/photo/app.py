"""Контроллер процесса просмотра фотографий (PhotoApp)."""
from __future__ import annotations

import gc
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, QSettings, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget

from .. import shortcuts
from ..media import PHOTO_EXTS, is_photo
from ..settings import Settings
from ..widgets.common import restore_minimized
from .common import show_like
from .window import PhotoWindow


class PhotoApp(QObject):
    """Просмотр фото как отдельная программа: открывает каждое фото в своём окне и
    завершает процесс, когда закрыто последнее окно."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.windows: list[PhotoWindow] = []
        self.settings = QSettings()
        self.cfg = Settings()

    def sync_photo_settings(self, source: PhotoWindow) -> None:
        """Порядок файлов и горячие клавиши общие для всех открытых фото."""
        bindings = shortcuts.load(mode="photo")
        source.sync_folder_and_shortcuts(bindings, source.cfg.photo_sort)
        for window in tuple(self.windows):
            if window is not source:
                window.sync_folder_and_shortcuts(bindings, source.cfg.photo_sort)

    def open(self, paths: list, target: PhotoWindow | None = None):
        """Открыть фото: в окне target (Ctrl+O / перетаскивание в нём) или в новом.
        Из нескольких файлов открывается первое фото — остальные рядом, листаются ← →."""
        paths = [str(p) for p in paths if p]
        photos = [Path(p) for p in paths if is_photo(p) and Path(p).is_file()]
        if not photos:
            if target is not None and paths:
                target.view.show_hint("Only photos open here")
            elif not paths and self.windows:  # запустили ещё раз без файла — показаться
                self._bring_to_front(self.windows[-1].display_window())
            elif not paths and target is None:
                pw = PhotoWindow(self)
                geo, maximized = self._geometry()
                self.windows.append(pw)
                pw.show_empty_home()
                show_like(pw, geo, maximized=maximized)
                self._bring_to_front(pw)
            return
        path = photos[0]
        empty_target = next(
            (w for w in self.windows if w.view.path is None and w.is_empty_home()),
            None,
        )
        if target is not None and target in self.windows and (target.isVisible() or target.is_pure_mode()):
            pw = target
        elif empty_target is not None:
            pw = empty_target
        else:
            pw = PhotoWindow(self)
            geo, maximized = self._geometry()
            self.windows.append(pw)
            show_like(pw, geo, maximized=maximized)
        if not pw.open(path, folder_files=photos if len(photos) > 1 else None):
            return
        self._bring_to_front(pw.display_window())
        self.settings.setValue("photo_last_dir", str(path.parent))
        self.cfg.add_recent_photo(str(path))

    def open_dialog(self, target: PhotoWindow | None = None):
        start = self.settings.value("photo_last_dir") or str(Path.home() / "Pictures")
        patterns = " ".join(f"*.{e}" for e in sorted(PHOTO_EXTS))
        dlg_parent = target.display_window() if target is not None else None
        path, _ = QFileDialog.getOpenFileName(
            dlg_parent,
            "Open Photo",
            str(start),
            f"Photos ({patterns});;All files (*)",
        )
        if path:
            self.open([path], target)

    def window_closed(self, pw: PhotoWindow, saved: tuple[QRect, bool] | None = None):
        """Окно закрыли: запоминаем его место, освобождаем память; последнее — выходим."""
        geo, maximized = saved if saved is not None else pw.saved_geometry()
        if geo.isValid():
            self.settings.setValue("photo_geometry", geo)
        self.settings.setValue("photo_maximized", maximized)
        if pw in self.windows:
            self.windows.remove(pw)
        pw.view.release_memory()
        pw.deleteLater()
        QTimer.singleShot(0, gc.collect)
        if not self.windows:
            app = QApplication.instance()
            if app is not None and not app.property("_silven_resident"):
                app.quit()

    @staticmethod
    def _bring_to_front(w: QWidget):
        restore_minimized(w)
        w.raise_()
        w.activateWindow()

    def _geometry(self) -> tuple[QRect, bool]:
        """Где показать новое окно: в режиме fit-window по центру экрана;
        иначе — чуть ниже и правее последнего (лесенкой) или там, где окно закрыли."""
        visible = [w for w in self.windows if w.isVisible() or w.is_pure_mode()]
        if self.cfg.photo_fit_window:
            screen = visible[-1].display_window().screen() if visible else QApplication.primaryScreen()
            avail = screen.availableGeometry()
            w = min(1280, int(avail.width() * 0.7))
            h = min(840, int(avail.height() * 0.75))
            return QRect(avail.center().x() - w // 2, avail.center().y() - h // 2, w, h), False
        if visible:
            last = visible[-1]
            base, maximized = last.saved_geometry()
            avail = last.display_window().screen().availableGeometry()
            geo = base.translated(32, 32)
            if not avail.contains(geo):  # упёрлись в край экрана — начинаем лесенку сначала
                geo.moveTopLeft(avail.topLeft() + QPoint(40, 40))
            return geo, maximized
        saved = self.settings.value("photo_geometry")
        maximized = str(self.settings.value("photo_maximized", "false")).lower() in ("true", "1")
        if isinstance(saved, QRect) and saved.width() >= 420 and saved.height() >= 300:
            for screen in QApplication.screens():
                if screen.availableGeometry().intersects(saved):
                    return saved, maximized
        avail = QApplication.primaryScreen().availableGeometry()
        w = min(1280, int(avail.width() * 0.7))
        h = min(840, int(avail.height() * 0.75))
        return QRect(avail.center().x() - w // 2, avail.center().y() - h // 2, w, h), False
