"""Фоновый резидентный режим (--warmup): единый IPC для всех режимов, прогрев и иконка в трее."""
from __future__ import annotations

import gc
import logging
import os
import sys
import time
from datetime import datetime
from importlib import import_module

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QAction, QIcon, QPixmapCache
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
from shiboken6 import isValid

from . import APP_NAME
from . import winintegration as wi
from .paths import ASSETS_DIR, log_dir

log = logging.getLogger(__name__)


class _OpenTimer:
    """Лёгкий таймер открытия окна внутри резидента (пишет в startup.log при --startup-log)."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled or os.environ.get("SILVEN_STARTUP_LOG", "").strip().lower() in ("1", "true", "yes")
        self.t0 = time.perf_counter()
        self.marks: list[tuple[str, float]] = []

    def mark(self, stage: str) -> None:
        if self.enabled:
            self.marks.append((stage, (time.perf_counter() - self.t0) * 1000.0))

    def flush(self, mode: str) -> None:
        if not self.enabled:
            return
        total = self.marks[-1][1] if self.marks else 0.0
        lines = [f"[{datetime.now():%Y-%m-%d %H:%M:%S}] mode=resident-{mode} pid={os.getpid()} total={total:.1f} ms"]
        prev = 0.0
        for stage, elapsed in self.marks:
            lines.append(f"  {stage:<16}: {elapsed:7.1f} ms (+{elapsed - prev:6.1f} ms)")
            prev = elapsed
        report = "\n".join(lines) + "\n"
        target = log_dir() / "startup.log"
        try:
            mode_open = "w" if target.exists() and target.stat().st_size > 65_536 else "a"
            with open(target, mode_open, encoding="utf-8") as f:
                f.write(report)
        except OSError:
            pass


class ResidentHost(QObject):
    """Управляет фоновым состоянием, треем и открытием окон по IPC."""

    def __init__(self, app: QApplication, prepare_mpv, *, startup_log: bool = False) -> None:
        super().__init__(app)
        self.app = app
        self._prepare_mpv = prepare_mpv
        self._startup_log = startup_log
        self._mpv_ready = False
        self._warmup_started = False
        self._servers: dict[str, wi.InstanceServer] = {}
        self._server_retry = QTimer(self, interval=1000)
        self._server_retry.timeout.connect(self._start_servers)
        self._enabled = True
        self._shutdown_timer = QTimer(self, interval=250)
        self._shutdown_timer.timeout.connect(self._finish_exit)
        self._memory_trim_timer = QTimer(self, singleShot=True, interval=2500)
        self._memory_trim_timer.timeout.connect(self._trim_idle_memory)
        self._exit_pending = False
        self._video_win = None
        self._video_opened_at = 0.0
        self._video_batch: list[str] = []
        self._photo_app = None
        self._audio_app = None
        self._hub_win = None
        self._hub_gen = 0
        self._handoff_gen: dict[str, int] = {}
        self._settings_dlg = None

        app.setProperty("_silven_resident", True)
        app._silven_resident_host = self  # для мгновенного отклика из SettingsDialog
        self._trim_connected = True
        app.lastWindowClosed.connect(self._schedule_memory_trim)

        self.tray = self._build_tray()
        if self.tray is None and QApplication.platformName() == "windows":
            QTimer.singleShot(1000, self, self._retry_tray)
        self._start_servers()
        QTimer.singleShot(50, self.warmup)

    def _build_tray(self) -> QSystemTrayIcon | None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return None
        icon = self.app.windowIcon()
        if icon.isNull():
            ico = ASSETS_DIR / "app.ico"
            if ico.is_file():
                icon = QIcon(str(ico))
        tray = QSystemTrayIcon(icon, self)
        tray.setToolTip(f"{APP_NAME} (Background)")

        menu = QMenu()
        act_hub = QAction("Home…", menu)
        act_video = QAction("Open Video…", menu)
        act_audio = QAction("Open Audio…", menu)
        act_photo = QAction("Open Photo…", menu)
        act_settings = QAction("Settings…", menu)
        act_exit = QAction("Exit", menu)

        act_hub.triggered.connect(lambda: self.open_hub([]))
        act_video.triggered.connect(lambda: self.open_video([]))
        act_audio.triggered.connect(lambda: self.open_audio([]))
        act_photo.triggered.connect(lambda: self.open_photo([]))
        act_settings.triggered.connect(self.open_settings)
        act_exit.triggered.connect(self.exit_app)

        menu.addAction(act_hub)
        menu.addSeparator()
        menu.addAction(act_video)
        menu.addAction(act_audio)
        menu.addAction(act_photo)
        menu.addSeparator()
        menu.addAction(act_settings)
        menu.addSeparator()
        menu.addAction(act_exit)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray_menu = menu  # держим ссылку на меню
        return tray

    def _start_servers(self) -> None:
        handlers = {
            wi.HUB: self.open_hub,
            wi.VIDEO: self.open_video,
            wi.PHOTO: self.open_photo,
            wi.AUDIO: self.open_audio,
        }
        for mode, handler in handlers.items():
            if mode in self._servers:
                continue
            ok = wi.acquire_primary(mode)
            log.debug("Resident server %s mutex=%s", mode, ok)
            if ok:
                srv = wi.InstanceServer(self, mode=mode)
                if not srv.server.isListening():
                    log.warning("Resident server %s could not listen: %s", mode, srv.server.errorString())
                    wi.release_primary(mode)
                    srv.deleteLater()
                    continue
                srv.files_received.connect(handler)
                self._servers[mode] = srv
        if len(self._servers) == len(handlers):
            self._server_retry.stop()
        elif not self._server_retry.isActive():
            self._server_retry.start()

    def _retry_tray(self) -> None:
        if self.tray is not None or not self._enabled:
            return
        self.tray = self._build_tray()
        if self.tray is None:
            QTimer.singleShot(1000, self, self._retry_tray)

    def warmup(self) -> None:
        """Лёгкий прогрев модулей UI, иконки и libmpv без создания скрытых окон."""
        if self._warmup_started:
            return
        self._warmup_started = True

        modules = iter((
            "silven.window.main",
            "silven.audio.controller",
            "silven.photo",
        ))

        def warm_next():
            if not self._enabled:
                return
            name = next(modules, None)
            if name is None:
                self._schedule_memory_trim()
                return
            try:
                import_module(name)
            except Exception:
                log.exception("Warmup import failed for %s", name)
            QTimer.singleShot(25, self, warm_next)

        try:
            if not self._mpv_ready:
                self._mpv_ready = bool(self._prepare_mpv(show_error=False))
        except Exception:
            log.exception("Warmup libmpv check failed")
        QTimer.singleShot(25, self, warm_next)

    def _schedule_memory_trim(self) -> None:
        if self._enabled and not self._has_open_windows() and self._settings_dlg is None:
            self._memory_trim_timer.start()

    def _trim_idle_memory(self) -> None:
        """Освободить кэш pixmap, собрать мусор Python и сжать рабочий набор спящего резидента."""
        if not self._enabled or self._has_open_windows() or self._settings_dlg is not None:
            return
        QPixmapCache.clear()
        gc.collect()
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                kernel32 = ctypes.windll.kernel32
                kernel32.SetProcessWorkingSetSize.argtypes = [
                    wintypes.HANDLE,
                    ctypes.c_size_t,
                    ctypes.c_size_t,
                ]
                kernel32.SetProcessWorkingSetSize.restype = wintypes.BOOL
                kernel32.SetProcessWorkingSetSize(
                    wintypes.HANDLE(-1),
                    ctypes.c_size_t(-1),
                    ctypes.c_size_t(-1),
                )
            except Exception:
                pass

    @staticmethod
    def _is_alive(obj) -> bool:
        return obj is not None and (not isinstance(obj, QObject) or isValid(obj))

    def _live_hub(self):
        if self._hub_win is not None and not self._is_alive(self._hub_win):
            self._hub_win = None
        return self._hub_win

    def _live_video(self):
        if self._video_win is not None and not self._is_alive(self._video_win):
            self._video_win = None
        return self._video_win

    def _has_open_windows(self) -> bool:
        if self._live_hub() is not None:
            return True
        if self._live_video() is not None:
            return True
        if self._photo_app is not None and any(self._is_alive(w) for w in self._photo_app.windows):
            return True
        if self._audio_app is not None and self._is_alive(self._audio_app.window):
            return True
        return False

    def _bring_to_front(self, w) -> None:
        if not self._is_alive(w):
            return
        from .widgets.common import restore_minimized

        restore_minimized(w)
        w.raise_()
        w.activateWindow()

    def _on_tray_activated(self, reason) -> None:
        if reason not in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            return
        video_win = self._live_video()
        hub_win = self._live_hub()
        if video_win is not None:
            self._bring_to_front(video_win)
        elif self._audio_app is not None and self._is_alive(self._audio_app.window):
            self._bring_to_front(self._audio_app.window)
        elif self._photo_app is not None and self._photo_app.windows:
            live_photos = [w for w in self._photo_app.windows if self._is_alive(w)]
            if live_photos:
                self._bring_to_front(live_photos[-1].display_window())
            else:
                self.open_hub([])
        elif hub_win is not None:
            self._bring_to_front(hub_win)
        else:
            self.open_hub([])

    def open_hub(self, files: list[str]) -> None:
        self._memory_trim_timer.stop()
        if files:
            from .hub import group_files_by_mode

            self._on_hub_launch_batches(group_files_by_mode(files))
            return
        hub_win = self._live_hub()
        if hub_win is not None:
            try:
                hub_win.refresh_recent()
                self._bring_to_front(hub_win)
                return
            except RuntimeError:
                self._hub_win = None
        from .hub import HubWindow
        from .settings import Settings

        self._hub_gen += 1
        gen = self._hub_gen
        win = HubWindow(Settings())
        win.setAttribute(Qt.WA_DeleteOnClose, True)
        win.set_recreate_handler(self._recreate_hub)
        win.launch_batches_requested.connect(self._on_hub_launch_batches)
        win.destroyed.connect(lambda _obj=None, g=gen: self._on_hub_destroyed(g))
        self._hub_win = win
        win.show()
        self._bring_to_front(win)

    def _recreate_hub(self) -> None:
        old = self._live_hub()
        if old is None:
            return
        from .hub import HubWindow
        from .settings import Settings

        self._hub_gen += 1
        gen = self._hub_gen
        new_win = HubWindow(Settings())
        new_win.setAttribute(Qt.WA_DeleteOnClose, True)
        new_win.restore_window_state_from(old)
        new_win.set_recreate_handler(self._recreate_hub)
        new_win.launch_batches_requested.connect(self._on_hub_launch_batches)
        new_win.destroyed.connect(lambda _obj=None, g=gen: self._on_hub_destroyed(g))
        self._hub_win = new_win
        old._recreating = True
        new_win.show()
        self._bring_to_front(new_win)
        old.close()

    def _on_hub_launch_batches(self, batches: list[tuple[str, list[str]]]) -> None:
        handlers = {wi.VIDEO: self.open_video, wi.AUDIO: self.open_audio, wi.PHOTO: self.open_photo}
        for mode, files in batches:
            handler = handlers.get(mode)
            if handler is not None:
                QTimer.singleShot(0, self, lambda h=handler, f=list(files): h(f))

    def _on_hub_destroyed(self, gen: int | None = None) -> None:
        if gen is not None and gen != self._hub_gen:
            return
        self._hub_win = None
        if self._exit_pending:
            self._finish_exit()
        else:
            self._schedule_memory_trim()

    def _hand_off_if_unowned(self, mode: str, files: list[str]) -> bool:
        """Если канал режима занят другим процессом и включён Single Instance — отдать запрос ему."""
        if mode in self._servers:
            return False
        from .settings import Settings

        if not Settings().single_instance:
            return False
        handler = {wi.VIDEO: self.open_video, wi.PHOTO: self.open_photo, wi.AUDIO: self.open_audio}[mode]
        gen = self._handoff_gen.get(mode, 0) + 1
        self._handoff_gen[mode] = gen
        deadline = time.monotonic() + 10.0

        def route() -> bool:
            if self._exit_pending or gen != self._handoff_gen.get(mode):
                return True
            if mode in self._servers or not Settings().single_instance:
                return False
            status = wi.acquire_or_hand_off(files, mode, wait_s=0)
            if status == "handed_off":
                return True
            if status == "primary":
                self._start_servers()
                if mode in self._servers:
                    return False
            if time.monotonic() < deadline:
                QTimer.singleShot(100, self, resume)
            else:
                from PySide6.QtWidgets import QMessageBox

                QMessageBox.warning(None, APP_NAME, f"The {mode} player did not respond.")
            return True

        def resume() -> None:
            if gen != self._handoff_gen.get(mode):
                return
            if not route():
                handler(files)

        return route()

    def open_video(self, files: list[str]) -> None:
        self._memory_trim_timer.stop()
        if self._hand_off_if_unowned(wi.VIDEO, files):
            return
        log.debug("Resident open_video files=%s", files)
        timer = _OpenTimer(self._startup_log)
        timer.mark("ipc_received")
        if not self._mpv_ready:
            log.debug("Resident open_video prepare_mpv")
            self._mpv_ready = bool(self._prepare_mpv(show_error=True))
            log.debug("Resident open_video prepare_mpv=%s", self._mpv_ready)
            if not self._mpv_ready:
                return
        if self._video_win is not None:
            try:
                if files:
                    # Пачка файлов из Проводника приходит почти одновременно:
                    # в первые 1.5 с добавляем видео в плейлист без перезапуска первого файла,
                    # но через штатный request_open (с маршрутизацией фото/аудио и проверками).
                    now = time.monotonic()
                    in_burst = (
                        now - self._video_opened_at < 1.5
                        and not self._video_win._has_unsaved()
                    )
                    self._video_opened_at = now
                    if not in_burst:
                        self._video_batch = list(files)
                    self._video_win.files.request_open(
                        files,
                        append_videos=in_burst,
                        seen=self._video_batch if in_burst else None,
                    )
                else:
                    self._bring_to_front(self._video_win)
            except RuntimeError:
                # Старое окно успело удалиться между close() и сигналом destroyed — создаём новое.
                self._video_win = None
                self._video_batch = []
            else:
                timer.mark("window_reuse")
                QTimer.singleShot(0, self, lambda: (timer.mark("event_loop"), timer.flush("video")))
                return
        log.debug("Resident open_video importing MainWindow")
        from .window import MainWindow

        log.debug("Resident open_video creating MainWindow")
        timer.mark("window_import")
        win = MainWindow(files, startup_mark=timer.mark)
        log.debug("Resident open_video created MainWindow")
        timer.mark("window_init")
        win.setAttribute(Qt.WA_DeleteOnClose, True)
        win.destroyed.connect(self._on_video_destroyed)
        self._video_win = win
        self._video_opened_at = time.monotonic()
        self._video_batch = list(files)
        win.show()
        self._bring_to_front(win)
        log.debug("Resident open_video shown MainWindow")
        timer.mark("window_show")
        QTimer.singleShot(0, lambda: (timer.mark("event_loop"), timer.flush("video")))

    def _on_video_destroyed(self, *_args) -> None:
        self._video_win = None
        self._video_batch = []
        if self._exit_pending:
            self._finish_exit()
        else:
            self._schedule_memory_trim()

    def open_photo(self, files: list[str]) -> None:
        self._memory_trim_timer.stop()
        if self._hand_off_if_unowned(wi.PHOTO, files):
            return
        timer = _OpenTimer(self._startup_log)
        timer.mark("ipc_received")
        from .photo import PhotoApp

        if self._photo_app is None:
            self._photo_app = PhotoApp(self.app)
        timer.mark("window_init")
        self._photo_app.open(files)
        timer.mark("window_show")
        QTimer.singleShot(0, lambda: (timer.mark("event_loop"), timer.flush("photo")))

    def open_audio(self, files: list[str]) -> None:
        self._memory_trim_timer.stop()
        if self._hand_off_if_unowned(wi.AUDIO, files):
            return
        timer = _OpenTimer(self._startup_log)
        timer.mark("ipc_received")
        if not self._mpv_ready:
            self._mpv_ready = bool(self._prepare_mpv(show_error=True))
            if not self._mpv_ready:
                return
        from .audio import AudioApp

        if self._audio_app is None:
            self._audio_app = AudioApp(self.app)
        timer.mark("window_init")
        if files:
            self._audio_app.open(files)
        else:
            if not self._audio_app.has_tracks():
                self._audio_app.restore_playlist()
            if not self._audio_app.has_tracks():
                self._audio_app.open_dialog()
            elif self._audio_app.window is not None:
                self._bring_to_front(self._audio_app.window)
        timer.mark("window_show")
        QTimer.singleShot(0, lambda: (timer.mark("event_loop"), timer.flush("audio")))

    def open_settings(self) -> None:
        from .settings import Settings
        from .settings_ui import SettingsDialog

        if self._settings_dlg is not None:
            self._bring_to_front(self._settings_dlg)
            return
        dlg = SettingsDialog(Settings(), mode="general")
        dlg.setAttribute(Qt.WA_DeleteOnClose, True)
        dlg.destroyed.connect(self._settings_closed)
        self._settings_dlg = dlg
        dlg.show()
        self._bring_to_front(dlg)

    def _settings_closed(self, *_args):
        self._settings_dlg = None
        if not self._enabled or self._exit_pending:
            self._finish_exit()
        else:
            self._schedule_memory_trim()

    def apply_settings_to_open_windows(self, *, exclude=None) -> None:
        """Обновить все уже открытые окна после сохранения единого окна настроек."""
        candidates = [
            self._live_hub(),
            self._live_video(),
            self._audio_app.window if self._audio_app is not None else None,
        ]
        if self._photo_app is not None:
            candidates.extend(list(self._photo_app.windows))
        for win in candidates:
            if not self._is_alive(win) or win is exclude:
                continue
            if exclude is not None and getattr(win, "display_window", None) is not None:
                try:
                    if win.display_window() is exclude:
                        continue
                except RuntimeError:
                    continue
            apply_fn = getattr(win, "apply_settings_change", None)
            if apply_fn is None:
                continue
            try:
                apply_fn()
            except RuntimeError:
                continue

    def set_enabled(self, enabled: bool) -> None:
        """Синхронизация с переключателем background_warmup из настроек."""
        self._enabled = enabled
        if enabled:
            self._shutdown_timer.stop()
            if self.tray is not None:
                self.tray.show()
            elif QApplication.platformName() == "windows":
                self._retry_tray()
            self._start_servers()
            return
        self._server_retry.stop()
        if self.tray is not None:
            self.tray.hide()
        if self._has_open_windows() or self._settings_dlg is not None:
            self._shutdown_timer.start()
        else:
            self._finish_exit()

    def exit_app(self) -> None:
        """Полный выход из фонового режима по команде из трея."""
        if self._settings_dlg is not None:
            try:
                self._settings_dlg.reject()
            except RuntimeError:
                self._settings_dlg = None
        windows = [
            self._live_hub(),
            self._live_video(),
            self._audio_app.window if self._audio_app is not None else None,
        ]
        if self._photo_app is not None:
            windows.extend(list(self._photo_app.windows))
        deferred = False
        for window in windows:
            if not self._is_alive(window):
                continue
            try:
                closed = window.close()
            except RuntimeError:
                continue
            if not closed:
                # Видеоокно (остановка экспорта) или аудиоокно (запись тегов) может отложить закрытие
                # только при явном согласии пользователя.
                is_deferred = bool(
                    getattr(window, "_close_after_export", False)
                    or getattr(window, "_close_after_tag_write", False)
                )
                if is_deferred:
                    deferred = True
                    continue
                return
        self._exit_pending = True
        if deferred or self._has_open_windows() or self._settings_dlg is not None:
            self._shutdown_timer.start()
        else:
            self._finish_exit()

    def _finish_exit(self) -> None:
        if self._has_open_windows() or self._settings_dlg is not None:
            return
        self._exit_pending = False
        self._enabled = False
        self._shutdown_timer.stop()
        self._server_retry.stop()
        self._memory_trim_timer.stop()
        if self._trim_connected:
            self._trim_connected = False
            try:
                self.app.lastWindowClosed.disconnect(self._schedule_memory_trim)
            except (RuntimeError, TypeError):
                pass
        self.app.setProperty("_silven_resident", False)
        if getattr(self.app, "_silven_resident_host", None) is self:
            self.app._silven_resident_host = None
        if self.tray is not None:
            self.tray.hide()
        self.app.quit()
