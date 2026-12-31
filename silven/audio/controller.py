"""Контроллер отдельного режима --audio: маршрутизация файлов, папка-плейлист и управление окном."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRect, QSettings
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from .. import APP_NAME
from ..media import (
    AUDIO_EXTS,
    PLAYLIST_EXTS,
    expand_audio_inputs,
    is_audio,
    is_audio_folder,
    is_audio_or_playlist,
    is_photo,
    is_playlist,
)
from ..paths import LIB_DIR
from ..settings import Settings
from ..widgets.common import restore_minimized
from .playlist import apply_saved_order
from .window import AudioWindow


class AudioApp(QObject):
    """Управляет компактным аудиоокном (--audio) и маршрутизацией смешанных файлов."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lib_dir = LIB_DIR
        self.window: AudioWindow | None = None
        self.settings = QSettings()
        self._dialog_open = False

    def has_tracks(self) -> bool:
        return self.window is not None and self.window.has_tracks()

    def _ensure_window(self) -> AudioWindow:
        if self.window is None:
            w = AudioWindow(settings=self.settings, lib_dir=self.lib_dir)
            w.open_files_requested.connect(lambda: self.open_dialog(w))
            w.open_folder_requested.connect(lambda: self.open_folder_dialog(w))
            w.paths_dropped.connect(lambda paths: self.open(paths, w))
            w.closing.connect(self.window_closed)

            qw = w.queue_width()
            queue_open = w.is_queue_open()
            min_w, min_h = w._min_window_size(queue_open)
            geo = self.settings.value(w.geometry_setting_key())
            placed = False
            if isinstance(geo, QRect) and geo.height() >= min(440, min_h):
                target_geo = QRect(geo)
                if queue_open and target_geo.width() < min_w:
                    # Апгрейд старой узкой геометрии без очереди — расширяем вправо под [Плеер | Очередь]
                    target_w = max(min_w, qw + 400)
                    target_geo = QRect(
                        target_geo.x(),
                        target_geo.y(),
                        target_w,
                        max(target_geo.height(), min_h),
                    )
                elif not queue_open and target_geo.width() < min_w:
                    target_geo = QRect(
                        target_geo.x(),
                        target_geo.y(),
                        min_w,
                        max(target_geo.height(), min_h),
                    )
                for scr in QApplication.screens():
                    avail = scr.availableGeometry()
                    if avail.intersects(target_geo):
                        ww = min(target_geo.width(), avail.width())
                        hh = min(target_geo.height(), avail.height())
                        nx = max(avail.left(), min(target_geo.x(), avail.right() + 1 - ww))
                        ny = max(avail.top(), min(target_geo.y(), avail.bottom() + 1 - hh))
                        w.setGeometry(nx, ny, ww, hh)
                        placed = True
                        break
            if not placed:
                avail = QApplication.primaryScreen().availableGeometry()
                base_w = max(680, qw + 400) if queue_open else 400
                ww = min(base_w, int(avail.width() * 0.85))
                hh = min(w.default_window_height(), int(avail.height() * 0.82))
                w.setGeometry(avail.center().x() - ww // 2, avail.center().y() - hh // 2, ww, hh)
            if queue_open:
                w.restore_splitter_sizes()
            self.window = w
            w.show()
        return self.window

    def open(self, paths: list, target: AudioWindow | None = None):
        """Открыть аудио или плейлист (.m3u/.m3u8); фото и видео уходят в свои процессы."""
        raw = [str(p) for p in paths if p]
        if not raw:
            if self.window is not None:
                self._bring_to_front(self.window)
            return

        photos = [p for p in raw if is_photo(p)]
        if photos:
            from ..winintegration import open_in_photo_viewer

            open_in_photo_viewer(photos)

        audio_inputs = [
            p for p in raw
            if is_audio_or_playlist(p) or is_audio_folder(p)
        ]
        videos = [p for p in raw if p not in photos and p not in audio_inputs]
        if videos:
            from ..winintegration import open_in_video_player

            open_in_video_player(videos)

        tracks = expand_audio_inputs(audio_inputs)
        if not tracks:
            return

        folder = None
        preserve = any(is_playlist(p) for p in audio_inputs)
        playlist_file = None
        if len(audio_inputs) == 1 and preserve and Path(audio_inputs[0]).is_file():
            playlist_file = Path(audio_inputs[0]).resolve()
        if len(audio_inputs) == 1 and Path(audio_inputs[0]).is_dir():
            folder = Path(audio_inputs[0]).resolve()

        # Один файл открывает свою папку. Полный набор файлов из папки
        # тоже считаем папкой-плейлистом, даже когда переданы сами файлы.
        start_idx = 0
        if folder is None and not preserve and all(is_audio(p) and Path(p).is_file() for p in audio_inputs):
            parent = tracks[0].parent
            if all(track.parent == parent for track in tracks):
                siblings = expand_audio_inputs([parent])
                if len(audio_inputs) == 1 and tracks[0] in siblings:
                    start_idx = siblings.index(tracks[0])
                    tracks = siblings
                    folder = parent
                elif set(tracks) == set(siblings):
                    folder = parent
        self._open_tracks(tracks, target, start_idx=start_idx, preserve_order=preserve,
                          folder=folder, playlist_file=playlist_file)

    def _open_tracks(self, tracks, target=None, *, start_idx=0, preserve_order=False,
                     folder=None, playlist_file=None, paused=False, restore_shuffled=False):
        w = target or self._ensure_window()
        w.load_tracks(tracks, start_idx, preserve_order=preserve_order, paused=paused,
                      playlist_file=playlist_file, playlist_folder=folder,
                      restore_shuffled=restore_shuffled)
        self.settings.setValue("audio_last_dir", str(tracks[start_idx].parent))
        if playlist_file is None:
            self.settings.remove("audio_playlist_file")
            self.settings.remove("audio_playlist_file_track")
        else:
            self.settings.setValue("audio_playlist_file", str(playlist_file))
            self.settings.setValue("audio_playlist_file_track", str(w.current_path or tracks[start_idx]))
        if folder is not None:
            self.settings.setValue("audio_playlist_dir", str(folder))
            self.settings.setValue("audio_playlist_track", str(w.current_path or tracks[start_idx]))
        if folder is not None or playlist_file is not None:
            self.settings.sync()
        self._bring_to_front(w)

    def open_dialog(self, target: AudioWindow | None = None):
        if self._dialog_open:
            return
        start = self.settings.value("audio_last_dir") or str(Path.home() / "Music")
        if not Path(str(start)).is_dir():
            start = str(Path.home())
        patterns = " ".join(f"*.{e}" for e in sorted(AUDIO_EXTS | PLAYLIST_EXTS))
        self._dialog_open = True
        try:
            files, _ = QFileDialog.getOpenFileNames(
                target,
                "Open Audio or Playlist",
                str(start),
                f"Audio & playlists ({patterns});;All files (*)",
            )
        finally:
            self._dialog_open = False
        if files:
            self.open(files, target)

    def open_folder_dialog(self, target: AudioWindow | None = None) -> bool:
        """Выбрать папку с песнями как текущий плейлист и запомнить её между перезапусками."""
        if self._dialog_open:
            return False
        start = self.settings.value("audio_playlist_dir") or self.settings.value("audio_last_dir") or str(Path.home() / "Music")
        if not Path(str(start)).is_dir():
            start = str(Path.home())
        self._dialog_open = True
        try:
            chosen = QFileDialog.getExistingDirectory(target, "Select Playlist Folder", str(start))
        finally:
            self._dialog_open = False
        if not chosen:
            return False
        folder = Path(chosen).resolve()
        tracks = apply_saved_order(expand_audio_inputs([folder]), self.settings)
        if not tracks:
            QMessageBox.information(target, APP_NAME, f"No audio files found in:\n{folder}")
            return False
        self._open_tracks(tracks, target, folder=folder)
        return True

    def open_empty(self) -> AudioWindow:
        """Открыть пустое окно аудиоплеера (если прошлые файлы перемещены или запуск без аргументов)."""
        w = self._ensure_window()
        store = w.saved_playlists.store()
        has_saved = w.favorites.count > 0 or (bool(w.cfg.audio_saved_playlists) and bool(store.all()))
        if has_saved:
            if not w.is_queue_open():
                w.set_queue_open(True)
            w.queue_panel.show_playlists()
        self._bring_to_front(w)
        return w

    def restore_playlist(self) -> bool:
        """Восстановить сохранённую подборку или заново прочитать последнюю папку."""
        from .favorites import FAVORITES_ID

        resume = self.settings.value("audio_saved_playlist_resume")
        if isinstance(resume, (tuple, list)) and len(resume) == 2 and (Settings().audio_saved_playlists or resume[0] == FAVORITES_ID):
            w = self._ensure_window()
            if w.restore_saved_playlist():
                self._bring_to_front(w)
                return True
        paused = bool(Settings().audio_start_paused)
        saved = self.settings.value("audio_playlist_file")
        if saved:
            playlist_file = Path(str(saved))
            tracks = expand_audio_inputs([playlist_file]) if playlist_file.is_file() else []
            if not tracks:
                return False
            last_track = Path(str(self.settings.value("audio_playlist_file_track", "")))
            start_idx = tracks.index(last_track) if last_track in tracks else 0
            self._open_tracks(tracks, start_idx=start_idx, preserve_order=True,
                              playlist_file=playlist_file, paused=paused, restore_shuffled=True)
            return True
        saved = self.settings.value("audio_playlist_dir")
        if not saved:
            return False
        folder = Path(str(saved))
        if not folder.is_dir():
            return False
        folder = folder.resolve()
        tracks = apply_saved_order(expand_audio_inputs([folder]), self.settings)
        if not tracks:
            return False
        start_idx = 0
        last_track = self.settings.value("audio_playlist_track")
        if last_track:
            lp = Path(str(last_track)).resolve()
            if lp in tracks:
                start_idx = tracks.index(lp)
        self._open_tracks(tracks, start_idx=start_idx, folder=folder, paused=paused, restore_shuffled=True)
        return True

    def window_closed(self, w: AudioWindow):
        geo = w.compact_geometry()
        if geo.isValid():
            self.settings.setValue(w.geometry_setting_key(), geo)
        self.settings.sync()
        if w is self.window:
            self.window = None
        w.deleteLater()
        app = QApplication.instance()
        if app is not None and not app.property("_silven_resident"):
            app.quit()

    @staticmethod
    def _bring_to_front(w: QWidget):
        restore_minimized(w)
        w.raise_()
        w.activateWindow()
