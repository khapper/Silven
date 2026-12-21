"""Главное окно плеера: композиция контроллеров, фасад команд, события Qt и mpv.
Фото и аудио открываются в отдельных процессах (photo.py / audio/)."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import (
    QEvent,
    QRect,
    QSettings,
    Qt,
    QTimer,
    Slot,
)
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from .. import APP_NAME, shortcuts, theme
from ..export import Exporter
from ..export.contracts import ExportResult
from ..keys import key_name
from ..paths import CONFIG_DIR
from ..player import Player
from ..settings import Settings
from ..titlebar import (
    RESIZE_BORDER,
    WindowTitleController,
    window_frame_options,
    apply_custom_frame_margins,
    apply_media_aspect_sizing_msg,
    fit_window_aspect_preserving_size,
    set_dwm_transitions_disabled,
    set_win32_normal_rect,
    setup_window_chrome,
    snap_compact_window,
)
from ..widgets import (
    SPEEDS,
    BottomPanel,
    ClickOverlay,
    ControlBar,
    Placeholder,
    RoundMenu,
    VideoFrame,
    VideoWidget,
    fmt_percent,
    fmt_time,
    set_prop,
)
from .audio_mixer import AudioMixerController
from .common import calc_pip_size, snap_pip_sizing_rect
from .cropping import CropController
from .edit_state import EditState
from .editing import EditController
from .export_context import ExportContext
from .file_actions import QtFileHost
from .files import FileController
from .fullscreen import FullscreenController
from .joining import JoinController
from .playback import PlaybackController
from .ports import PreviewPlaybackActions
from .saving import SaveController


class MainWindow(QMainWindow):
    """Главное окно видеоплеера и редактора (чистая композиция контроллеров)."""

    def __init__(self, files: list[str] | None = None, *, startup_mark: Callable[[str], None] | None = None):
        super().__init__()
        self.settings = QSettings()
        self.cfg = Settings()
        # «Стекло»: как в просмотре фото — размытый рабочий стол за панелями.
        # Прозрачность окна задаётся до его создания (поэтому — после перезапуска).
        self._system_frame = self.cfg.window_frame_mode == "system"
        self.glass = sys.platform == "win32" and self.cfg.glass and not self._system_frame
        self._glass_frame, self._highlight_caption = window_frame_options(self.glass, self.cfg.window_frame_mode)
        from ..widgets.common import apply_tooltip_policy
        apply_tooltip_policy(self.cfg.show_tooltips)
        setup_window_chrome(
            self,
            title=APP_NAME,
            translucent=self.glass,
            accept_drops=True,
            min_size=(560, 340),
        )

        self._init_state()
        self._startup_recent_pending = bool(files)
        self._init_controllers()
        self._init_ui()
        if self._glass_frame:
            apply_custom_frame_margins(self)
        if startup_mark is not None:
            startup_mark("window_ui")
        self._init_player()
        if startup_mark is not None:
            startup_mark("player_init")
        self._wire_bar_signals()
        self._restore_settings(files)

    def _init_state(self):
        self.video_mini_active = False
        self._video_mini_restore = None
        self._mini_moving = False
        self._mini_reflow = QTimer(self, singleShot=True, interval=80)
        self._mini_reflow.timeout.connect(self._settle_video_mini)
        self._mini_handle = None
        QApplication.instance().screenRemoved.connect(self._mini_screen_change)
        self._taskbar = None
        self._closing = False
        self._close_after_export = False
        self._file_dialog_open = False
        self._quit_confirmed = False
        self._pending_resume: tuple[str, float] | None = None
        from .queue_store import VideoQueueStore
        self.queue_store = VideoQueueStore(self.settings)
        self.duration = 0.0
        self.ab = (None, None)
        self.idle = True
        self.fit_pending = False
        self._aspect_sync_pending = False
        self._sizemove_active = False
        self._auto_fit = False  # подгонять окно под видео (только пока размер не задан)
        self._fit_ready = False
        self._user_moved = False
        self._programmatic_move = False
        self.base_speed = 1.0
        self.current_path: str | None = None
        self._paused = True
        self.video_params: dict = {}
        self.video_dec_params: dict = {}

        self.edit_state = EditState()

        self.exporter = Exporter(self)
        self.exporter.progress.connect(self._on_export_progress)  # из фонового потока
        self.exporter.completed.connect(self._on_export_completed)
        self.exporter.encoder_started.connect(self._on_export_encoder_started)

    def _init_controllers(self):
        """Собрать композитные контроллеры окна."""
        self.audio_mixer = AudioMixerController(self)
        self.playback = PlaybackController(self)
        self.editing = EditController(self, PreviewPlaybackActions(
            self.playback.invalidate_speed,
            self.playback.clear_zoom_seek,
            self.playback.reset_end_diagnostics,
        ))
        self.crop_ctrl = CropController(self)
        self.fullscreen = FullscreenController(self)
        self.files = FileController(QtFileHost(self))
        self.saving = SaveController(self)
        self.joining = JoinController(self, self.playback.invalidate_speed)

    def _init_ui(self):
        """Создать виджеты, раскладку центрального блока и шапку окна."""
        self.placeholder = Placeholder(animations=lambda: self.cfg.animations)
        self.placeholder.set_background(self.cfg.background_path())
        self.placeholder.open_clicked.connect(self.open_dialog)
        self.placeholder.recent_clicked.connect(lambda p: self.request_open([p]))
        self.video = VideoWidget()
        self.video_frame = VideoFrame(self.video)  # поля вокруг кадра рисуем сами
        self.stack = QStackedWidget()
        self.stack.addWidget(self.placeholder)
        self.stack.addWidget(self.video_frame)

        self.bar = ControlBar()

        # Нижний блок (панель монтажа + управление). В полноэкранном режиме
        # он становится плавающей полупрозрачной панелью поверх видео.
        self.bottom = BottomPanel()
        self.bottom.set_hud(False)
        bl = QVBoxLayout(self.bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)
        self._bottom_layout = bl
        bl.addWidget(self.bar, 0, Qt.AlignBottom)

        self.central = QWidget(objectName="Central")
        self.central.setAttribute(Qt.WA_StyledBackground)
        set_prop(self.central, "glass", "false")
        self.central.setFocusPolicy(Qt.StrongFocus)
        self.layout_ = QVBoxLayout(self.central)
        self.layout_.setContentsMargins(0, 0, 0, 0)
        self.layout_.setSpacing(0)

        self._titlebar = WindowTitleController(
            self,
            mode="compact",
            glass_frame=self._glass_frame,
            system_frame=self._system_frame,
            highlight_active=self._highlight_caption,
            animations=lambda: self.cfg.animations,
            on_pin=self.toggle_on_top,
            on_queue=self.open_video_queue,
            on_mini=self.toggle_video_mini,
            on_settings=self.open_settings,
            is_busy=lambda: self.crop_ctrl.cropping or self.bar.dragging or QApplication.activePopupWidget() is not None,
        )
        if not self._system_frame:
            self.layout_.addWidget(self._titlebar.compact_bar)
        self.layout_.addWidget(self.stack, 1)
        self.layout_.addWidget(self.bottom)
        self.setCentralWidget(self.central)

    def _init_player(self):
        """Создать экземпляр mpv, оверлей мыши и таймеры скраббинга."""
        self.player = Player(
            self.video.winId(),  # окно должно существовать до создания mpv
            CONFIG_DIR,
            self.cfg.screenshots_path(),
            self.cfg.screenshot_format,
            self,
        )
        self.player.osd_enabled = self.cfg.show_osd
        self.player.prop_changed.connect(self._on_prop)
        self.player.file_loaded.connect(self._on_file_loaded)
        self.player.mouse.connect(self._on_mouse)

        # Мышь над видео ловит невидимый слой поверх окна mpv (см. ClickOverlay).
        ov = self.click_overlay = ClickOverlay(self)
        ov.pressed.connect(self.toggle_pause)
        ov.double_clicked.connect(lambda: self.exit_video_mini() if self.video_mini_active else self.toggle_fullscreen())
        ov.context_menu.connect(self.show_context_menu)
        ov.wheel.connect(lambda d: self.change_volume(d * self.cfg.wheel_volume_step))
        ov.side_button.connect(lambda d: self.playback.seek_relative(10 * d))
        ov.files_dropped.connect(self._drop_paths)
        ov.hovered.connect(self.fullscreen.wake_mini_hud)
        self._overlay_timer = QTimer(self, singleShot=True, interval=0)
        self._overlay_timer.timeout.connect(self._sync_click_overlay)
        self.player.error.connect(self._on_error)

        self._scrub_timer = QTimer(self, singleShot=True, interval=0)
        self._scrub_timer.timeout.connect(self._on_scrub_timeout)
        self._scrub_dragging = False
        self._scrub_paused = False
        self._scrub_was_playing = False
        self._scrub_last_target: float | None = None
        self._scrub_last_time: float = 0.0
        self._scrub_pending: float | None = None

    def _wire_bar_signals(self):
        """Подключить сигналы нижней панели, горячие клавиши и фильтры событий."""
        b = self.bar
        b.play_clicked.connect(self.toggle_pause)
        b.frame_back_clicked.connect(lambda: self.frame_step(back=True))
        b.frame_fwd_clicked.connect(self.frame_step)
        b.seek_pressed.connect(self._on_seek_pressed)
        b.seek_dragged.connect(self._on_seek_dragged)
        b.seek_released.connect(self._on_seek_released)
        b.volume_changed.connect(self.playback.set_volume)
        b.skip_clicked.connect(lambda direction: self.playback.seek_relative(direction * self.cfg.seek_step))
        b.mute_clicked.connect(self.toggle_mute)
        self.audio_mixer.apply_sound()
        b.speed_selected.connect(self.set_speed)
        b.ab_clicked.connect(self.ab_loop)
        b.screenshot_clicked.connect(self.screenshot)
        b.fullscreen_clicked.connect(self.toggle_fullscreen)
        b.edit_clicked.connect(self.toggle_edit)
        b.close_clicked.connect(self.close_video)
        b.subs_clicked.connect(self._subtitles_popup)
        b.audio_clicked.connect(self._audio_popup)
        b.prev_file_clicked.connect(lambda: self.switch_file(-1))
        b.next_file_clicked.connect(lambda: self.switch_file(+1))

        self._reload_bindings()
        # Рамка кадрирования — отдельное окно: двигаем её вслед за плеером.
        self.installEventFilter(self)
        self.video.installEventFilter(self)
        self.video_frame.installEventFilter(self)

    def _restore_settings(self, files: list[str] | None):
        """Восстановить громкость, геометрию окна, недавние файлы и открыть аргументы."""
        try:
            vol = int(self.settings.value("volume", 80))
        except (TypeError, ValueError):
            vol = 80
        if not (0 <= vol <= 100):
            vol = 80
        self.player.set("volume", vol)
        self.bar.set_volume(vol, bool(self.player.get("mute", False)))
        self._apply_audio_output(reload=False, notify=False)
        geometry = self.settings.value("geometry")
        restored = geometry is not None and self.restoreGeometry(geometry)
        saved_scr = QApplication.screenAt(self.frameGeometry().center()) if restored else None
        if self.cfg.video_fit_window or not restored or saved_scr is None:
            self.resize(1120, 700)
            self._auto_fit = True
            scr = saved_scr or QApplication.primaryScreen() or self.screen()
            if scr is not None:
                screen = scr.availableGeometry()
                nx = screen.left() + max(0, (screen.width() - self.width()) // 2)
                ny = screen.top() + max(0, (screen.height() - self.height()) // 2)
                self.move(nx, ny)
        if files:
            self.open_files(files)
            QTimer.singleShot(150, self, self._finish_startup_recents)
        else:
            self._refresh_recent()
            self._update_edit()

    def _finish_startup_recents(self):
        self._startup_recent_pending = False
        if self.idle:
            self._refresh_recent()
            self._update_edit()

    # ======================================================================
    # События Qt
    # ======================================================================
    def eventFilter(self, obj, event):
        return self.fullscreen.eventFilter(obj, event)

    def nativeEvent(self, event_type, message):
        mini = getattr(self, "video_mini_active", False)
        move_sync = False
        aspect_snapped = False
        if (sys.platform == "win32" and QApplication.platformName() == "windows"
                and bytes(event_type) == b"windows_generic_MSG"):
            import ctypes
            from ctypes import wintypes

            msg = wintypes.MSG.from_address(int(message))
            # Qt paints the client area. Avoid a Windows background fill
            # while the native video child and the backing store resize.
            if msg.message == 0x0014 and not getattr(self, "_system_frame", False):  # WM_ERASEBKGND
                return True, 1
            if msg.message == 0x0112:  # WM_SYSCOMMAND
                command = int(msg.wParam) & 0xFFF0
                if command == 0xF030 and mini:
                    QTimer.singleShot(0, self.exit_video_mini)
                    return True, 0
            if msg.message == 0x0231:  # WM_ENTERSIZEMOVE
                self._sizemove_active = True
                if mini:
                    self._mini_moving = True
                    self.fullscreen.freeze_mini_motion()
            if mini and msg.message == 0x0214 and msg.lParam:  # WM_SIZING — держим пропорции PiP
                rect = wintypes.RECT.from_address(int(msg.lParam))
                user32 = ctypes.windll.user32
                get_dpi = getattr(user32, "GetDpiForWindow", None)
                win_dpi = int(get_dpi(wintypes.HWND(msg.hWnd))) if get_dpi is not None else 0
                dpr = (win_dpi / 96.0) if win_dpi > 0 else max(float(self.devicePixelRatioF()), 1.0)
                pad = round(RESIZE_BORDER * 2 * dpr) if self._titlebar.frameless_active else 0
                frame_w = round((self.frameGeometry().width() - self.width()) * dpr) if self._system_frame else 0
                frame_h = round((self.frameGeometry().height() - self.height()) * dpr) if self._system_frame else 0
                nl, nt, nr, nb = snap_pip_sizing_rect(
                    (rect.left, rect.top, rect.right - frame_w, rect.bottom - frame_h),
                    int(msg.wParam),
                    self.video_frame.aspect or 16 / 9,
                    min_w=round(self.minimumWidth() * dpr),
                    min_h=round(self.minimumHeight() * dpr),
                    max_w=round(self.maximumWidth() * dpr),
                    max_h=round(self.maximumHeight() * dpr),
                    pad=pad,
                )
                rect.left, rect.top, rect.right, rect.bottom = nl, nt, nr + frame_w, nb + frame_h
                return True, 1
            if (not mini and msg.message == 0x0214 and msg.lParam
                    and not self.idle and not self._edit_active()
                    and getattr(self.cfg, "video_lock_aspect", False)):
                aspect_snapped = apply_media_aspect_sizing_msg(
                    self,
                    int(message),
                    self.video_frame.aspect,
                    chrome_h=self._media_chrome_height(),
                )
            if mini and msg.message == 0x02E0:  # WM_DPICHANGED — пересчёт лимитов экрана и оверлеев
                self._mini_screen_change()
            if (mini or self.fullscreen._window_hud) and msg.message == 0x0047:  # WM_WINDOWPOSCHANGED (покрывает move и resize без дубля WM_MOVE)
                move_sync = True
            if msg.message == 0x0232:  # WM_EXITSIZEMOVE
                self._sizemove_active = False
                if mini:
                    self._mini_moving = False
                    QTimer.singleShot(0, self, self._snap_video_mini)
                elif not self.idle:
                    self._fit_min_height()
                    if not self._edit_active() and getattr(self.cfg, "video_lock_aspect", False):
                        QTimer.singleShot(0, self, self._sync_locked_aspect)
        taskbar = getattr(self, "_taskbar", None)
        if taskbar is not None:
            handled, res = taskbar.handle_native_event(event_type, message)
            if handled:
                return True, res
        handled, res = self.fullscreen.handle_native_event(event_type, message)
        if handled:
            if move_sync:
                self.fullscreen._sync_click_overlay()
                self.fullscreen.sync_mini_overlays()
                self.fullscreen.sync_window_hud_geometry()
            return True, res
        if aspect_snapped:
            return True, 1
        out = super().nativeEvent(event_type, message)
        if move_sync:
            self.fullscreen._sync_click_overlay()
            self.fullscreen.sync_mini_overlays()
            self.fullscreen.sync_window_hud_geometry()
        return out

    def showEvent(self, e):
        super().showEvent(e)
        handle = self.windowHandle()
        if handle and handle is not self._mini_handle:
            self._mini_handle = handle
            handle.screenChanged.connect(self._mini_screen_change)
        self.fullscreen.on_show()
        self.fullscreen.sync_autohide_mode()
        from ..updater import schedule_update_check

        schedule_update_check(self, self.cfg)
        if not self._fit_ready:
            QTimer.singleShot(0, lambda: setattr(self, "_fit_ready", True))
        if sys.platform == "win32" and QApplication.platformName() == "windows":
            self._sync_taskbar_controls(ensure_hwnd=True)

    def event(self, e):
        if e.type() == QEvent.WinIdChange and getattr(self, "_taskbar", None) is not None:
            QTimer.singleShot(0, lambda: self._sync_taskbar_controls(ensure_hwnd=True))
        return super().event(e)

    def _sync_taskbar_controls(self, *, ensure_hwnd: bool = False) -> None:
        if getattr(self, "_closing", False) or sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        if self._taskbar is None:
            from ..winintegration.taskbar import TaskbarMediaControls

            self._taskbar = TaskbarMediaControls(self, skip_noun="video")
            self._taskbar.command.connect(self._on_taskbar_command)
        if ensure_hwnd and self.isVisible():
            self._taskbar.set_hwnd(int(self.winId()))
            self._sync_taskbar_state()
            self._taskbar.ensure_attached()

    def _sync_taskbar_state(self) -> None:
        tb = getattr(self, "_taskbar", None)
        if tb is None or getattr(self, "_closing", False):
            return
        has_video = not getattr(self, "idle", True) and getattr(self, "current_path", None) is not None
        muted = bool(self.player.get("mute", False)) if hasattr(self, "player") else False
        prev_btn = getattr(self.bar, "prev_file", None)
        next_btn = getattr(self.bar, "next_file", None)
        can_prev = bool(has_video and prev_btn is not None and prev_btn.isEnabled())
        can_next = bool(has_video and next_btn is not None and next_btn.isEnabled())
        tb.update_state(
            paused=bool(getattr(self, "_paused", True)) or not has_video,
            has_track=has_video,
            can_skip=can_prev or can_next,
            can_prev=can_prev,
            can_next=can_next,
            muted=muted,
        )

    def _close_taskbar_controls(self) -> None:
        tb, self._taskbar = getattr(self, "_taskbar", None), None
        if tb is not None:
            try:
                tb.close()
            except (OSError, RuntimeError):
                pass
            tb.deleteLater()

    def _on_taskbar_command(self, command: str) -> None:
        if getattr(self, "_closing", False):
            return
        if command == "previous":
            self.switch_file(-1)
        elif command == "toggle_pause":
            self.toggle_pause()
        elif command == "next":
            self.switch_file(+1)
        elif command == "toggle_mute":
            self.toggle_mute()

    def open_video_queue(self):
        from .video_queue import VideoQueueDialog

        self.persist_playback_position()
        if self.video_mini_active:
            self.fullscreen._hide_mini_hud(animate=False)
        dialog = VideoQueueDialog(self)
        accepted = dialog.exec()
        dialog.deleteLater()
        if accepted and dialog.selection:
            branch_id = dialog.selected_branch_id
            entries = list(zip(dialog.branch_index_map, dialog.selection))
            branch_index = dialog.branch_index
            resume = dialog.resume_without_reload
            position = float(getattr(dialog, "resume_position", 0.0) or 0.0)

            def _start():
                available = [(i, path) for i, path in entries
                             if Path(path).is_file()]
                if not available:
                    QMessageBox.information(self, APP_NAME, "No available videos in this branch.")
                    return
                branch_map, paths = map(list, zip(*available))
                if branch_index not in branch_map:
                    QMessageBox.information(self, APP_NAME, "The selected video is no longer available.")
                    return
                idx = branch_map.index(branch_index)
                if resume:
                    self.queue_store.set_active(branch_id, branch_map[idx])
                    self.sync_queue_branch_around_current(paths, idx, branch_map=branch_map)
                    return
                pos = position
                self.queue_store.set_active(branch_id, branch_map[idx], position=pos)
                self.play_queue_branch(paths, idx, branch_map=branch_map, resume_pos=pos)

            self._guard(_start)
        elif dialog.active_items_modified:
            active = self.queue_store.active_branch()
            if active is not None and not self.idle and self.current_path:
                from .saving import same_file

                available = [(i, p) for i, p in enumerate(active["items"]) if Path(p).is_file()]
                if available:
                    branch_map, paths = map(list, zip(*available))
                    cur_i = next((pos for pos, p in enumerate(paths) if same_file(p, self.current_path)), None)
                    if cur_i is not None:
                        self.sync_queue_branch_around_current(paths, cur_i, branch_map=branch_map)

    def set_pending_resume(self, path: str | None, pos: float | None) -> None:
        if path and pos is not None and float(pos) > 0.0:
            self._pending_resume = (str(path), float(pos))
        else:
            self._pending_resume = None

    def clear_pending_resume(self) -> None:
        self._pending_resume = None

    def persist_playback_position(self) -> None:
        """Сохранить текущую секунду для активной ветки и как последний открытый файл."""
        if getattr(self, "idle", True) or not self.current_path or not hasattr(self, "player"):
            return
        if not getattr(self.cfg, "video_resume_playback", True):
            return
        from .queue_store import normalize_resume_position, save_last_position

        raw_pos = self.player.get("time-pos", None)
        dur = float(getattr(self, "duration", 0.0) or 0.0)
        save_last_position(self.settings, "video", self.current_path, raw_pos, dur)
        if self.queue_store.active_id() is not None:
            self.queue_store.update_active_position(normalize_resume_position(raw_pos, dur))

    def remap_queue_branch(self, branch_id: str, new_indices: dict[int, int]) -> None:
        mapping = getattr(self, "_queue_branch_map", None)
        if mapping is not None and branch_id == self.queue_store.active_id():
            self._queue_branch_map = [new_indices.get(i) if i is not None else None for i in mapping]

    def sync_queue_branch_around_current(
        self,
        paths: list[str],
        start_index: int = 0,
        *,
        branch_map: list[int] | None = None,
    ) -> None:
        """Обновить соседние элементы плейлиста mpv без перезагрузки текущего видео."""
        if not paths:
            return
        self._queue_branch_map = branch_map
        idx = max(0, min(start_index, len(paths) - 1))
        cur_pos = self.player.get("playlist-pos", None)
        count = int(self.player.get("playlist-count", 0) or 0)
        if not isinstance(cur_pos, int) or cur_pos < 0 or cur_pos >= count:
            self.play_queue_branch(paths, idx, branch_map=branch_map)
            return
        for i in range(count - 1, cur_pos, -1):
            self.player.cmd("playlist-remove", i)
        for _ in range(cur_pos):
            self.player.cmd("playlist-remove", 0)
        for p in paths[idx + 1:]:
            self.player.cmd("loadfile", p, "append")
        tail_len = len(paths) - idx
        for i, p in enumerate(paths[:idx]):
            self.player.cmd("loadfile", p, "append")
            self.player.cmd("playlist-move", tail_len + i, i)
        self._update_file_nav()

    def play_queue_branch(
        self,
        paths: list[str],
        start_index: int = 0,
        *,
        branch_map: list[int] | None = None,
        resume_pos: float = 0.0,
    ) -> None:
        """Открыть ветку очереди, начиная с указанного индекса."""
        if not paths:
            return
        self.persist_playback_position()
        self._queue_branch_map = branch_map
        self.files.clear_pending_subtitles()
        idx = max(0, min(start_index, len(paths) - 1))
        first = Path(paths[idx])
        if first.exists():
            self.settings.setValue("last_dir", str(first.parent))
        self.current_path = None
        self.reset_edit()
        self.set_pending_resume(paths[idx], resume_pos)
        if idx == 0:
            self.player.load(paths)
            return
        self.player.cmd("loadfile", paths[idx], "replace")
        for p in paths[idx + 1:]:
            self.player.cmd("loadfile", p, "append")
        tail_len = len(paths) - idx
        for i, p in enumerate(paths[:idx]):
            self.player.cmd("loadfile", p, "append")
            self.player.cmd("playlist-move", tail_len + i, i)

    def leave_video_queue(self) -> None:
        """Выйти из активной ветки очереди, не удаляя её и не прерывая текущее видео."""
        self.persist_playback_position()
        self.queue_store.leave_active()
        self._queue_branch_map = None
        if not self.idle:
            count = self.player.get("playlist-count", 0) or 0
            pos = self.player.get("playlist-pos", 0) or 0
            if count > 1 and isinstance(pos, int) and 0 <= pos < count:
                for i in range(count - 1, pos, -1):
                    self.player.cmd("playlist-remove", i)
                for _ in range(pos):
                    self.player.cmd("playlist-remove", 0)
        self._update_title()
        self._update_file_nav()
        self._sync_taskbar_state()

    def showMinimized(self):
        super().showMinimized()

    def _can_enter_video_mini(self):
        return not self.idle and bool(self.current_path)

    def toggle_video_mini(self):
        if self.video_mini_active:
            self.exit_video_mini()
        elif self._can_enter_video_mini():
            self.enter_video_mini()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() != QEvent.WindowStateChange:
            return
        mini = getattr(self, "video_mini_active", False)
        if mini and self.isMaximized():
            QTimer.singleShot(0, self, lambda: self.exit_video_mini(maximize=True))

    def moveEvent(self, event):
        super().moveEvent(event)
        if (
            self.isVisible()
            and self._fit_ready
            and not self._programmatic_move
            and not self.isMinimized()
            and not self.isFullScreen()
            and not self.isMaximized()
            and not getattr(self, "video_mini_active", False)
        ):
            self._user_moved = True

    def showMaximized(self):
        if self.video_mini_active:
            self.exit_video_mini(maximize=True)
        else:
            super().showMaximized()

    def enter_video_mini(self, previous_state=None):
        if self.video_mini_active or not self._can_enter_video_mini():
            return
        state = self.windowState() if previous_state is None else previous_state
        was_maximized = bool(state & Qt.WindowMaximized)
        was_fullscreen = bool(state & Qt.WindowFullScreen)
        if self.isFullScreen():
            self.exit_fullscreen()
        if self.crop_ctrl.cropping:
            self.cancel_crop()
        self.editing.finish_panel_transition()
        edit = self.editing.existing_panel
        edit_visible = edit is not None and not edit.isHidden()
        is_maximized = self.isMaximized()
        rect = self.normalGeometry() if was_maximized or is_maximized or self.isMinimized() else self.geometry()
        if not rect.isValid():
            rect = self.geometry()
        self._video_mini_restore = (QRect(rect), self.saveGeometry(), self.minimumSize(),
                                    self.maximumSize(), was_maximized, was_fullscreen, edit_visible)
        target, min_w, min_h, max_w, max_h = self._calc_video_mini_layout(rect, restore=True)
        suppress_dwm = is_maximized or was_maximized or was_fullscreen
        if suppress_dwm:
            set_dwm_transitions_disabled(self, True)
        self.setUpdatesEnabled(False)
        try:
            self.video_mini_active = True
            set_prop(self.central, "pip", "true")
            if edit is not None:
                edit.hide()
            self._titlebar.set_mode("pip")
            self._titlebar.sync_title()
            self.fullscreen.enter_mini_hud()
            if is_maximized:
                set_win32_normal_rect(self, target)
            self.showNormal()
            self.setMinimumSize(min_w, min_h)
            self.setMaximumSize(max_w, max_h)
            self.setGeometry(target)
        finally:
            self.setUpdatesEnabled(True)
            if suppress_dwm:
                set_dwm_transitions_disabled(self, False)
        # Синхронизируем слой кликов и HUD уже после setUpdatesEnabled(True),
        # иначе _sync_click_overlay() выходит досрочно и ClickOverlay остаётся старого размера.
        self.fullscreen._sync_click_overlay()
        self.fullscreen.sync_mini_overlays()

    def _mini_screen_key(self):
        import hashlib
        scr = self.screen() or QApplication.primaryScreen()
        identity = "|".join((scr.name(), scr.manufacturer(), scr.model(), scr.serialNumber()))
        return "video_mini/" + hashlib.sha256(identity.encode()).hexdigest()[:20]

    def _remember_mini(self):
        if self.isMinimized() or not self.video_mini_active:
            return
        area = self.screen().availableGeometry()
        rect = self.geometry()
        if not area.intersects(rect):
            return
        x = (rect.x() - area.x()) / max(1, area.width() - rect.width())
        y = (rect.y() - area.y()) / max(1, area.height() - rect.height())
        self.settings.setValue(self._mini_screen_key(), [rect.width(), x, y])
        self.settings.setValue("video_mini_width", rect.width())

    def _calc_video_mini_layout(self, rect, *, restore=False) -> tuple[QRect, int, int, int, int]:
        aspect = self.video_frame.aspect or 16 / 9
        area, min_w, min_h, max_w, max_h = self._mini_size_bounds(aspect)
        pad = RESIZE_BORDER * 2 if self._titlebar.frameless_active else 0
        saved_w = rect.width()
        anchor = None
        if restore:
            try:
                record = self.settings.value(self._mini_screen_key())
                if isinstance(record, (tuple, list)) and len(record) == 3:
                    saved_w = int(record[0])
                    anchor = tuple(min(1., max(0., float(v))) for v in record[1:])
                else:
                    saved_w = int(self.settings.value("video_mini_width", 420))
            except (TypeError, ValueError, OverflowError):
                saved_w = 420
        width, height = calc_pip_size(
            saved_w if saved_w > 0 else 420,
            420,
            aspect,
            min_w=min_w,
            min_h=min_h,
            max_w=max_w,
            max_h=max_h,
            pad=pad,
            by_height=False,
        )
        target = QRect(rect.x(), rect.y(), width, height)
        if anchor:
            target.moveTo(area.x() + round(anchor[0] * (area.width() - width)),
                          area.y() + round(anchor[1] * (area.height() - height)))
        return self._inside_area(target, area), min_w, min_h, max_w, max_h

    def _layout_video_mini(self, rect, *, restore=False):
        target, min_w, min_h, max_w, max_h = self._calc_video_mini_layout(rect, restore=restore)
        self.setMinimumSize(min_w, min_h)
        self.setMaximumSize(max_w, max_h)
        self.setGeometry(target)
        self.fullscreen._sync_click_overlay()
        self.fullscreen.sync_mini_overlays()

    @staticmethod
    def _inside_area(rect, area):
        result = QRect(rect)
        result.moveLeft(max(area.left(), min(rect.left(), area.right() + 1 - rect.width())))
        result.moveTop(max(area.top(), min(rect.top(), area.bottom() + 1 - rect.height())))
        return result

    def exit_video_mini(self, *, maximize: bool = False):
        if not self.video_mini_active:
            return
        self._mini_reflow.stop()
        self._mini_moving = False
        self._remember_mini()
        rect, _, minimum, maximum, maximized, fullscreen, edit_visible = self._video_mini_restore
        self.showNormal()
        self.video_mini_active = False
        set_prop(self.central, "pip", "false")
        self._video_mini_restore = None
        self.fullscreen.exit_mini_hud()
        self.setMinimumSize(0, 0)
        self.setMaximumSize(maximum)
        self.setMinimumSize(minimum)
        self._titlebar.set_glass_frame(self._glass_frame)
        self._titlebar.set_mode("compact")
        self._titlebar.sync_title()
        if self.editing.existing_panel is not None:
            self.editing.existing_panel.setVisible(edit_visible and not self.idle)
        self.fullscreen.sync_autohide_mode()
        if not any(sc.availableGeometry().contains(rect.center()) for sc in QApplication.screens()):
            area = self.screen().availableGeometry()
            rect.setSize(rect.size().boundedTo(area.size()))
            rect = self._inside_area(rect, area)
        self.setGeometry(rect)
        if maximized or maximize:
            super().showMaximized()
        if fullscreen and not maximize and not self.idle:
            self.enter_fullscreen()
        self._fit_min_height()
        self.fullscreen._sync_click_overlay()

    def _mini_size_bounds(self, aspect: float) -> tuple[QRect, int, int, int, int]:
        scr = self.screen() or QApplication.primaryScreen()
        area = scr.availableGeometry()
        min_w, min_h = (280, 160) if aspect >= 1.0 else (240, 180)
        max_w = max(min_w, round(area.width() * 0.78))
        max_h = max(min_h, round(area.height() * 0.78))
        return area, min_w, min_h, max_w, max_h

    def _mini_screen_change(self, *_):
        if self.video_mini_active and not self._closing:
            # Даём Qt завершить смену DPR всех вспомогательных окон.
            self._mini_reflow.start()
            QTimer.singleShot(0, self, self._on_mini_dpi_changed)

    def _on_mini_dpi_changed(self):
        if self.video_mini_active and not self._closing:
            self.fullscreen._sync_click_overlay()
            self.fullscreen.sync_mini_overlays()

    def _settle_video_mini(self):
        if self.video_mini_active and not (self._mini_moving or self._closing or self.isMinimized()):
            self._layout_video_mini(self.geometry())
            self._remember_mini()

    def _snap_video_mini(self):
        if not self.video_mini_active or self._closing:
            return
        self._settle_video_mini()
        snap_compact_window(self)
        self._on_mini_dpi_changed()
        self._mini_reflow.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.video_mini_active:
            self.fullscreen._sync_click_overlay()
            self.fullscreen.sync_mini_overlays()

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.placeholder.set_drop_active(True)

    def dragLeaveEvent(self, e):
        self.placeholder.set_drop_active(False)

    def dropEvent(self, e):
        self.placeholder.set_drop_active(False)
        self._drop_paths([url.toLocalFile() or url.toString() for url in e.mimeData().urls()])

    # ======================================================================
    # Горячие клавиши и мышь
    # ======================================================================
    def _actions(self) -> dict:
        """Что делает каждое действие из shortcuts.ACTIONS."""
        c = self.cfg
        return {
            "play_pause": self.toggle_pause,
            "seek_back": lambda: self.playback.seek_relative(-c.seek_step),
            "seek_fwd": lambda: self.playback.seek_relative(c.seek_step),
            "seek_back_1": lambda: self.playback.seek_relative(-1, exact=True),
            "seek_fwd_1": lambda: self.playback.seek_relative(1, exact=True),
            "seek_back_10": lambda: self.playback.seek_relative(-10),
            "seek_fwd_10": lambda: self.playback.seek_relative(10),
            "seek_back_60": lambda: self.playback.seek_relative(-60),
            "seek_fwd_60": lambda: self.playback.seek_relative(60),
            "go_start": lambda: self.player.seek_percent(0),
            "frame_back": lambda: self.frame_step(back=True),
            "frame_fwd": self.frame_step,
            "speed_down": lambda: self.step_speed(-1),
            "speed_up": lambda: self.step_speed(+1),
            "speed_reset": lambda: self.set_speed(1.0),
            "ab_loop": self.ab_loop,
            "volume_up": lambda: self.change_volume(c.key_volume_step),
            "volume_down": lambda: self.change_volume(-c.key_volume_step),
            "mute": self.toggle_mute,
            "audio_cycle": self.cycle_audio,
            "subs_cycle": self.cycle_subtitles,
            "subs_load": self.load_subtitles_dialog,
            "subs_later": lambda: self.shift_subtitles(+0.1),
            "subs_earlier": lambda: self.shift_subtitles(-0.1),
            "edit_panel": self.toggle_edit,
            "mark_in": self.mark_in,
            "zoom_trim": self.toggle_zoom,
            "mark_out": self.mark_out,
            "cut": self.mark_cut,
            "speed_segment": self.mark_slow,
            "crop": self.toggle_crop,
            "rotate": self.rotate_video,
            "undo": self.undo,
            "reset_all": self.revert_all,
            "save_copy": self.save_copy,
            "replace": self.replace_original,
            "ffmpeg_terminal": self.open_ffmpeg_terminal,
            "join_add": self.add_to_join,
            "join_window": self.open_join,
            "insert_media": self.insert_media,
            "fullscreen": self.toggle_fullscreen,
            "exit_fullscreen": self.exit_fullscreen,
            "on_top": self.toggle_on_top,
            "screenshot": self.screenshot,
            "next_file": lambda: self.switch_file(+1),
            "prev_file": lambda: self.switch_file(-1),
            "open": self.open_dialog,
            "delete_file": self.delete_current_file,
            "close_video": self.close_video,
            "settings": self.open_settings,
            "stats": lambda: self.player.cmd("script-binding", "stats/display-stats-toggle"),
            "help": self.show_hotkeys,
            "quit": self.close,
        }

    _EDIT_PANEL_ACTIONS = frozenset({
        "mark_in",
        "mark_out",
        "zoom_trim",
        "cut",
        "speed_segment",
        "crop",
        "rotate",
        "reset_all",
    })

    def _reload_bindings(self) -> None:
        self.shortcut_map = shortcuts.load()
        self.bindings, self.repeatable = self._make_bindings()
        keys = [shortcuts.display(key) for key in self.shortcut_map.get("ab_loop", ())]
        self.bar.set_ab_shortcuts(keys)
        self.bar.set_seek_step(self.cfg.seek_step)

    def _make_bindings(self):
        """Клавиатура — из настроек (вкладка Shortcuts), мышь и цифры — фиксированные."""
        c = self.cfg
        acts = self._actions()
        bindings, repeatable = {}, set()
        for a in shortcuts.ACTIONS:
            for key in self.shortcut_map.get(a.id, []):
                fn = acts[a.id]
                # Одиночные клавиши монтажа не срабатывают при закрытой панели,
                # чтобы случайное нажатие (напр. X/Ч) во время просмотра не включало редактирование.
                if a.id in self._EDIT_PANEL_ACTIONS and "+" not in key:
                    fn = lambda f=fn: f() if self._edit_wanted() else None
                bindings[key] = fn
                if a.repeat:
                    repeatable.add(key)
        mouse = {
            "MBTN_LEFT": self.toggle_pause,
            "MBTN_LEFT_DBL": self.toggle_fullscreen,
            "MBTN_RIGHT": self.show_context_menu,
            "MBTN_BACK": lambda: self.playback.seek_relative(-10),
            "MBTN_FORWARD": lambda: self.playback.seek_relative(10),
            "WHEEL_UP": lambda: self.change_volume(c.wheel_volume_step),
            "WHEEL_DOWN": lambda: self.change_volume(-c.wheel_volume_step),
        }
        bindings.update(mouse)
        repeatable |= {"WHEEL_UP", "WHEEL_DOWN", "MBTN_BACK", "MBTN_FORWARD"}
        for d in range(10):
            bindings.setdefault(str(d), lambda d=d: self.player.seek_percent(d * 10))
        return bindings, repeatable

    def keyPressEvent(self, e):
        name = key_name(e)
        if self.crop_ctrl.cropping and name in ("ENTER", "ESC"):
            e.accept()
            self.apply_crop() if name == "ENTER" else self.cancel_crop()
            return
        fn = self.bindings.get(name) if name else None
        if fn is None:
            super().keyPressEvent(e)
            return
        e.accept()
        if e.isAutoRepeat() and name not in self.repeatable:
            return
        fn()

    def wheelEvent(self, e):
        if self.idle:
            return
        dy = e.angleDelta().y()
        if dy == 0:
            return
        step = self.cfg.wheel_volume_step
        self.change_volume(step if dy > 0 else -step)
        e.accept()

    def _on_mouse(self, name: str):
        """Мышь над видео (события приходят из mpv)."""
        if name == "MOUSE_MOVE":
            return
        if name.startswith("MBTN"):
            self.activateWindow()
            self.central.setFocus()
        fn = self.bindings.get(name)
        if fn:
            fn()

    # ======================================================================
    # Перемотка и плавный скраббинг
    # ======================================================================
    def _on_seek_pressed(self, seconds: float):
        self.playback.cancel_restart()
        self._scrub_timer.stop()
        self._scrub_dragging = False
        self._scrub_paused = False
        self._scrub_was_playing = not bool(self.player.get("pause", False)) and not self.idle
        self._scrub_last_target = seconds
        self._scrub_last_time = time.monotonic()
        self._scrub_pending = None
        self.playback.clear_cut_seek()
        self.player.seek_to(seconds, fast=False)

    def _on_seek_dragged(self, seconds: float):
        self.playback.clear_cut_seek()
        if not self._scrub_dragging:
            self._scrub_dragging = True
            if self._scrub_was_playing and not self._scrub_paused:
                self._scrub_paused = True
                self.player.set("pause", True)

        self._scrub_pending = seconds
        now = time.monotonic()
        elapsed = now - self._scrub_last_time
        if elapsed >= 0.035:
            self._scrub_timer.stop()
            self._dispatch_scrub_seek(seconds)
        elif not self._scrub_timer.isActive():
            rem_ms = int(max((0.035 - elapsed) * 1000, 1))
            self._scrub_timer.start(rem_ms)

    def _on_scrub_timeout(self):
        if self._scrub_pending is not None:
            t = self._scrub_pending
            self._scrub_pending = None
            self._dispatch_scrub_seek(t)

    def _dispatch_scrub_seek(self, seconds: float):
        self.playback.clear_cut_seek()
        self._scrub_last_time = time.monotonic()
        self._scrub_last_target = seconds
        self.player.seek_to(seconds, fast=False)

    def _on_seek_released(self, seconds: float):
        self._scrub_timer.stop()
        self._scrub_pending = None

        if self._scrub_last_target is None or abs(self._scrub_last_target - seconds) > 0.005:
            self._dispatch_scrub_seek(seconds)

        if self._scrub_paused:
            self.player.set("pause", False)

        self._scrub_dragging = False
        self._scrub_paused = False

    def _reset_scrub(self):
        if hasattr(self, "_scrub_timer"):
            self._scrub_timer.stop()
        self._scrub_dragging = False
        self._scrub_paused = False
        self._scrub_pending = None
        self._scrub_last_target = None

    # ======================================================================
    # Состояние mpv -> интерфейс
    # ======================================================================
    _PROP_DISPATCH = {
        "time-pos": lambda self, _n, v: self._on_time_pos(v),
        "duration": lambda self, _n, v: self._on_duration(v),
        "pause": lambda self, _n, v: self._on_pause_changed(v),
        "eof-reached": lambda self, _n, v: self._on_eof_reached(v),
        "volume": lambda self, n, v: self._on_volume_or_mute(n, v),
        "mute": lambda self, n, v: self._on_volume_or_mute(n, v),
        "speed": lambda self, _n, _v: self.bar.set_speed(self.base_speed),
        "ab-loop-a": lambda self, _n, _v: self._on_ab_loop_changed(),
        "ab-loop-b": lambda self, _n, _v: self._on_ab_loop_changed(),
        "idle-active": lambda self, _n, v: self._on_idle_changed(v),
        "path": lambda self, _n, v: self._on_path_changed(v),
        "video-out-params": lambda self, n, v: self._on_video_geometry(n, v),
        "video-dec-params": lambda self, n, v: self._on_video_geometry(n, v),
        "video-params": lambda self, n, v: self._on_video_geometry(n, v),
        "media-title": lambda self, n, _v: self._on_playlist_or_title(n),
        "playlist-pos": lambda self, n, _v: self._on_playlist_or_title(n),
        "playlist-count": lambda self, n, _v: self._on_playlist_or_title(n),
        "track-list": lambda self, n, _v: self._on_track_event(n),
        "audio-params": lambda self, _n, _v: self.audio_mixer.apply_sound(),
        "sid": lambda self, n, _v: self._on_track_event(n),
    }

    def _on_file_loaded(self) -> None:
        self.files.attach_pending_subtitles(self.player.get("path"))

    def _on_prop(self, name: str, value):
        handler = self._PROP_DISPATCH.get(name)
        if handler is not None:
            handler(self, name, value)

    def _on_time_pos(self, value):
        self.bar.set_position(value)
        if value is not None:
            self._skip_cuts(value)
            self._hold_zoom(value)
            self._hold_end(value)
            self._watch_end_jitter(value)
            self._apply_speed(value)

    def _on_duration(self, value):
        self.duration = value or 0.0
        self.bar.set_duration(value)
        self.saving.update_source_size(self.current_path)
        self._update_edit()
        self._restore_pending_piece()
        self._apply_pending_resume()

    def _apply_pending_resume(self) -> None:
        pending = getattr(self, "_pending_resume", None)
        if pending is None or not self.current_path or self.duration <= 0.0:
            return
        target_path, target_pos = pending
        from .saving import same_file

        if not same_file(self.current_path, target_path):
            return
        self._pending_resume = None
        if target_pos <= 0.0 or target_pos >= self.duration - 2.0 or self._has_unsaved():
            return
        self.player.seek(target_pos, exact=True)
        if getattr(self.cfg, "show_osd", True):
            self.player.osd(f"Resumed at {fmt_time(target_pos)}", 1800)

    def _on_pause_changed(self, value):
        self._paused = bool(value)
        if not self._paused and time.monotonic() < getattr(self.playback, "_frame_step_until", 0.0):
            return
        self.bar.set_paused(self._paused or self.idle)
        self._sync_taskbar_state()

    def _on_eof_reached(self, value):
        if not value:
            return
        count = self.player.get("playlist-count", 0) or 0
        pos = self.player.get("playlist-pos", 0) or 0
        if count <= 1 or pos >= count - 1 or self._has_unsaved():
            if not self._has_unsaved() and self.current_path:
                from .queue_store import save_last_position

                save_last_position(self.settings, "video", self.current_path, 0.0, self.duration)
                if self.queue_store.active_id() is not None:
                    self.queue_store.update_active_position(0.0)
            self.player.set("pause", True)

    def _on_volume_or_mute(self, name: str, value):
        if name == "volume" and value is not None:
            vol = float(value)
        else:
            vol = self.player.get("volume", self.bar.volume.value() or 80)
        if name == "mute" and value is not None:
            muted = bool(value)
        else:
            muted = bool(self.player.get("mute", False))
        self.bar.set_volume(vol, muted)
        self._sync_taskbar_state()

    def _on_ab_loop_changed(self):
        a = self._num(self.player.get("ab-loop-a"))
        bb = self._num(self.player.get("ab-loop-b"))
        self.ab = (a, bb)
        self.bar.set_ab(a, bb)

    def _on_idle_changed(self, value):
        b = self.bar
        self.idle = bool(value)
        self.stack.setCurrentWidget(self.placeholder if self.idle else self.video_frame)
        if self.idle:
            self.video_frame.set_aspect(None)
        b.set_paused(self.idle or bool(self.player.get("pause", False)))
        for w in (b.close_btn, b.edit, b.shot, b.ab, b.speed):
            w.setEnabled(not self.idle)
        if self.idle:
            b.set_duration(0)
            b.set_position(0)
            if not self._startup_recent_pending:
                self._refresh_recent()
        self._update_title()
        self._update_file_nav()
        self._sync_taskbar_state()
        self.fullscreen.sync_autohide_mode()
        self._overlay_timer.start()
        if self.idle:
            self.saving.finish_after_idle()
            if self._close_after_export and not self.saving.busy:
                QTimer.singleShot(0, self.close)

    def _on_path_changed(self, value):
        if not value or value == self.current_path:
            return
        self.playback.cancel_restart()
        self.playback.clear_cut_seek()
        self.current_path = value
        self.duration = 0.0
        self.video_params = {}
        self.video_dec_params = {}
        self.fit_pending = self._auto_fit or bool(self.cfg.video_fit_window)
        self._aspect_sync_pending = bool(getattr(self.cfg, "video_lock_aspect", False))
        self.placeholder.set_error("")
        self.reset_edit()
        self._reset_scrub()
        self.playback.reset_end_diagnostics()
        self._join_path_changed(value)
        if Path(value).is_file():
            self.cfg.add_recent(str(Path(value).resolve()))
        self._update_file_nav()
        vol = self.player.get("volume", self.bar.volume.value() or 80)
        self.bar.set_volume(vol, bool(self.player.get("mute", False)))
        self.playback.show_pending_navigation()

    @staticmethod
    def _oriented_dims(params: dict) -> tuple[int, int] | None:
        dw, dh = params.get("dw"), params.get("dh")
        if not dw or not dh:
            return None
        if int(params.get("rotate") or 0) % 180 == 90:
            dw, dh = dh, dw
        return dw, dh

    def _on_video_geometry(self, name: str, value):
        if not isinstance(value, dict):
            return
        if name == "video-dec-params":
            self.video_dec_params = value
            return
        if name == "video-out-params":
            dims = self._oriented_dims(value)
            if dims is not None:
                prev_aspect = self.video_frame.aspect
                new_aspect = dims[0] / dims[1]
                self.video_frame.set_aspect(new_aspect)
                aspect_changed = prev_aspect is None or abs(prev_aspect - new_aspect) > 1e-3
                if (
                    not self.fit_pending
                    and getattr(self.cfg, "video_lock_aspect", False)
                    and (self._aspect_sync_pending or aspect_changed)
                ):
                    self._aspect_sync_pending = False
                    self._sync_locked_aspect()
            return
        self.video_params = value
        if self.fit_pending:
            dims = self._oriented_dims(value)
            if dims is not None:
                self.fit_pending = False
                self._aspect_sync_pending = False
                self._fit_to_video(*dims)
        elif self._aspect_sync_pending:
            dims = self._oriented_dims(value)
            if dims is not None:
                self._aspect_sync_pending = False
                self.video_frame.set_aspect(dims[0] / dims[1])
                self._sync_locked_aspect()

    def _on_playlist_or_title(self, name: str):
        if name == "playlist-pos" and self.queue_store.active_id() is not None:
            pos = self.player.get("playlist-pos", -1)
            branch = self.queue_store.active_branch()
            if isinstance(pos, int) and pos >= 0 and branch is not None and branch["items"]:
                bmap = getattr(self, "_queue_branch_map", None)
                if bmap is not None and pos < len(bmap):
                    mapped = bmap[pos]
                    if mapped is not None and 0 <= mapped < len(branch["items"]):
                        self.queue_store.update_active_index(mapped)
                else:
                    cur_fn = self.player.get(f"playlist/{pos}/filename", "") or ""
                    if cur_fn:
                        import os

                        cur_norm = os.path.normcase(os.path.abspath(cur_fn))
                        items = branch["items"]
                        matched = None
                        for i, p in enumerate(items):
                            if os.path.normcase(os.path.abspath(p)) == cur_norm:
                                matched = i
                                break
                        if matched is None:
                            cur_name = Path(cur_fn).name.casefold()
                            for i, p in enumerate(items):
                                if Path(p).name.casefold() == cur_name and Path(p).is_file():
                                    matched = i
                                    break
                        if matched is not None:
                            self.queue_store.update_active_index(matched)
                    elif pos < len(branch["items"]):
                        self.queue_store.update_active_index(pos)
        self._update_title()
        if name != "media-title":
            self._update_file_nav()

    def _on_track_event(self, name: str):
        sid = self.player.get("sid")
        self.bar.set_subtitles(bool(self._sub_tracks()), isinstance(sid, int) and not isinstance(sid, bool))
        if name == "track-list":
            self._update_audio_tracks()

    @staticmethod
    def _num(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def _on_error(self, message: str):
        self.placeholder.set_error(message)

    def _refresh_recent(self):
        self.placeholder.set_recent(self.cfg.recent())

    def _update_title(self):
        self._sync_keep_open()
        if self.idle:
            self.setWindowTitle(APP_NAME)
            return
        title = self.player.get("media-title", "")
        count = self.player.get("playlist-count", 0) or 0
        pos = self.player.get("playlist-pos", 0) or 0
        suffix = f"  [{pos + 1}/{count}]" if count > 1 else ""
        dirty = " — Edited" if self._has_unsaved() else ""
        self.setWindowTitle(f"{title}{suffix}{dirty}")

    # ======================================================================
    # Фасад делегатов к контроллерам (для меню, сигналов, портов и тестов)
    # ======================================================================
    # --- Files ---
    def _has_edits(self) -> bool: return self.edit_state.has_edits()
    def _has_unsaved(self) -> bool: return self.edit_state.has_unsaved()
    def _sync_keep_open(self) -> None: self.files._sync_keep_open()
    def _guard(self, action: Callable[[], Any]) -> None: self.files._guard(action)
    def close_video(self) -> None:
        if self.video_mini_active:
            self.exit_video_mini()
        self.files.close_video()
    def _close_video_now(self) -> None: self.files.close_video_now()
    def request_open(self, paths: list[str]) -> None: self.files.request_open(paths)
    def show_main(self) -> None: self.files.show_main()
    def open_dialog(self) -> None: self.files.open_dialog()
    def open_files(self, paths: list[str], *, from_queue: bool = False) -> None:
        self.files.open_files(paths, from_queue=from_queue)
    def reopen_replaced_media(self, source: Path, output: Path) -> None:
        self.files.reopen_replaced_media(source, output)
    def _drop_paths(self, paths: list[str]) -> None: self.files._drop_paths(paths)

    # --- Playback ---
    def _neighbors(self) -> tuple[list, float]: return self.playback._neighbors()
    def _update_file_nav(self) -> None:
        self.playback._update_file_nav()
        self._sync_taskbar_state()
    def switch_file(self, step: int) -> None: self.playback.switch_file(step)

    def delete_current_file(self) -> bool:
        """Перенести текущее видео в Корзину (с подтверждением при первом разе) и перейти к следующему."""
        if self.idle or not self.current_path:
            return False
        if self._export_running():
            self.osd("Cannot delete while exporting")
            return False
        path = Path(self.current_path)
        if not path.is_file():
            return False
        import os
        from ..widgets.common import confirm_move_to_trash
        from ..winintegration.shell import TrashCancelled, move_to_trash

        if not confirm_move_to_trash(self, path, self.cfg):
            return False

        norm_target = os.path.normcase(str(path.resolve()))
        remaining = [f for f in self.files if os.path.normcase(str(Path(f).resolve())) != norm_target]
        next_file = remaining[min(self.file_index, len(remaining) - 1)] if remaining else None

        # Освободить файловый дескриптор libmpv на Windows перед переносом в Корзину
        self.player.cmd("stop")
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            if bool(self.player.get("idle-active", False)) or not self.player.get("path"):
                break
            QApplication.processEvents()
            time.sleep(0.02)

        try:
            move_to_trash(path, hwnd=int(self.winId()))
        except TrashCancelled:
            self.open_files([str(path)])
            return False
        except OSError as exc:
            self.open_files([str(path)])
            self.osd(f"Could not delete: {exc}")
            return False

        if next_file is not None:
            self.open_files([next_file])
        else:
            self.close_video()
        self.osd("Moved to Recycle Bin")
        return True
    def _media_chrome_height(self) -> int:
        if getattr(self, "layout_", None) is not None:
            self.layout_.activate()
        if self.stack.height() > 0 and self.height() >= self.stack.height():
            return max(0, self.height() - self.stack.height())
        tb = getattr(self, "_titlebar", None)
        top_h = tb.compact_height() if (tb is not None and not self._system_frame) else 0
        bot_h = 0
        if self.bottom.parentWidget() is self.central and self.bottom.isVisible():
            bot_h = self.bottom.height() or self.bottom.sizeHint().height()
        return top_h + bot_h

    def _edit_active(self) -> bool:
        return (
            self._edit_visible()
            or self.editing.panel_animating
            or self.bar.edit.isChecked()
        )

    def _sync_locked_aspect(self) -> None:
        if (
            not getattr(self.cfg, "video_lock_aspect", False)
            or self.idle
            or self.video_mini_active
            or self._edit_active()
            or self.isFullScreen()
            or self.isMaximized()
            or getattr(self, "_sizemove_active", False)
        ):
            return
        aspect = self.video_frame.aspect
        if not aspect or aspect <= 0.05:
            return
        fit_window_aspect_preserving_size(
            self,
            aspect,
            chrome_h=self._media_chrome_height(),
        )

    def _fit_to_video(self, dw: int, dh: int) -> None: self.playback._fit_to_video(dw, dh)
    def now(self) -> float: return self.playback.now()
    def toggle_pause(self) -> None: self.playback.toggle_pause()
    def restart_from(self, start: float) -> None: self.playback.restart_from(start)
    def frame_step(self, back: bool = False) -> None: self.playback.frame_step(back=back)
    def change_volume(self, delta: int) -> None: self.playback.change_volume(delta)
    def toggle_mute(self) -> None: self.playback.toggle_mute()
    def set_speed(self, speed: float) -> None: self.playback.set_speed(speed)
    def step_speed(self, direction: int) -> None: self.playback.step_speed(direction)
    def ab_loop(self) -> None: self.playback.ab_loop()
    def screenshot(self) -> None: self.playback.screenshot()
    def _speed_pieces(self): return self.playback._speed_pieces()
    def _speed_factor(self, t: float) -> float: return self.playback._speed_factor(t)
    def _apply_speed(self, t: float, force: bool = False) -> None: self.playback._apply_speed(t, force=force)
    def _skip_cuts(self, t: float) -> None: self.playback._skip_cuts(t)
    def _hold_end(self, t: float) -> None: self.playback._hold_end(t)
    def _zoom_zone(self) -> tuple[float, float] | None: return self.playback._zoom_zone()
    def _hold_zoom(self, t: float) -> None: self.playback._hold_zoom(t)
    def _watch_end_jitter(self, t: float) -> None: self.playback._watch_end_jitter(t)

    # --- Audio & Subtitles ---
    def audio_tracks(self) -> list[dict[str, Any]]: return self.audio_mixer.audio_tracks()
    def _audio_tracks(self) -> list[dict[str, Any]]: return self.audio_mixer._audio_tracks()
    @staticmethod
    def _audio_label(n: int, t: dict[str, Any]) -> str: return AudioMixerController._audio_label(n, t)
    def _update_audio_tracks(self) -> None: self.audio_mixer._update_audio_tracks()
    def _mix_volumes(self) -> list[float]: return self.audio_mixer._mix_volumes()
    def _push_mix(self) -> None: self.audio_mixer._push_mix()
    def _set_mix(self, index: int, on: bool, level: float) -> None: self.audio_mixer._set_mix(index, on, level)
    def _set_solo(self, index: int | None) -> None: self.audio_mixer._set_solo(index)
    def _set_clean(self, index: int, on: bool) -> None: self.audio_mixer._set_clean(index, on)
    def _clean_flags(self, count: int) -> list[bool]: return self.audio_mixer._clean_flags(count)
    def _chosen_aid(self) -> int | None: return self.audio_mixer._chosen_aid()
    def _audio_graph_preview(self) -> str: return self.audio_mixer._audio_graph_preview()
    def _apply_audio_preview(self) -> None: self.audio_mixer._apply_audio_preview()
    def _clear_audio_preview(self) -> None: self.audio_mixer._clear_audio_preview()
    def _select_audio_for_preview(self, aid: Any) -> None: self.audio_mixer.select_audio_for_preview(aid)
    def _restore_audio_mix(self, count: int, volumes: list[float], clean: list[bool]) -> None:
        self.audio_mixer.restore_audio_mix(count, volumes, clean)
    def _reset_file_specific(self) -> None: self.audio_mixer.reset_file_specific()
    def set_audio_track(self, aid: Any) -> None: self.audio_mixer.set_audio_track(aid)
    def cycle_audio(self) -> None: self.audio_mixer.cycle_audio()
    def audio_menu(self, parent): return self.audio_mixer.audio_menu(parent)
    def _audio_popup(self) -> None: self.audio_mixer._audio_popup()
    def _sub_tracks(self) -> list[dict[str, Any]]: return self.audio_mixer._sub_tracks()
    @staticmethod
    def _sub_label(t: dict[str, Any]) -> str: return AudioMixerController._sub_label(t)
    def cycle_subtitles(self) -> None: self.audio_mixer.cycle_subtitles()
    def set_subtitle(self, sid: Any) -> None: self.audio_mixer.set_subtitle(sid)
    def load_subtitles_dialog(self) -> None: self.audio_mixer.load_subtitles_dialog()
    def add_subtitle(self, path: str) -> None: self.audio_mixer.add_subtitle(path)
    def shift_subtitles(self, delta: float) -> None: self.audio_mixer.shift_subtitles(delta)
    def subtitles_menu(self, parent): return self.audio_mixer.subtitles_menu(parent)
    def _subtitles_popup(self) -> None: self.audio_mixer._subtitles_popup()

    # --- Editing ---
    @property
    def edit(self): return self.editing.edit
    def _edit_visible(self) -> bool: return self.editing._edit_visible()
    def _edit_wanted(self) -> bool: return self.editing._edit_wanted()
    def _stop_edit_anim(self) -> None: self.editing.finish_panel_transition()
    def toggle_edit(self) -> None:
        if not self.video_mini_active:
            if not self._edit_wanted() and self.fullscreen._window_hud:
                self.fullscreen._exit_window_hud()
            self.editing.toggle_edit()
            if not self.editing.panel_animating:
                self.fullscreen.sync_autohide_mode()
    def _show_edit(self) -> None:
        if self.video_mini_active:
            self.exit_video_mini()
        if self.fullscreen._window_hud:
            self.fullscreen._exit_window_hud()
        self.editing._show_edit()
        if not self.editing.panel_animating:
            self.fullscreen.sync_autohide_mode()
    def _window_hud_active(self) -> bool:
        return bool(self.fullscreen._window_hud)
    def _sync_edit_hud(self, *, finished: bool = False) -> None:
        if self.isFullScreen() and self.fullscreen._hud_shown():
            self.fullscreen._show_bar_temporarily()
        elif finished:
            self.fullscreen.sync_autohide_mode()
        elif self.fullscreen._window_hud:
            if self.fullscreen._hud_shown():
                self.fullscreen.sync_window_hud_geometry()
    def _preview_on(self) -> bool: return self.editing._preview_on()
    def _preview_changed(self) -> None: self.editing._preview_changed()
    def _clip_range(self) -> tuple[float, float]: return self.editing._clip_range()
    def _snapshot(self) -> tuple: return self.editing._snapshot()
    def _remember(self) -> None: self.editing._remember()
    def _begin_edit(self) -> None: self.editing._begin_edit()
    def _commit_edit(self, *, show_panel: bool = False) -> None: self.editing._commit_edit(show_panel=show_panel)
    def _commit_frame_change(self, *, refresh_thumb: bool = True, show_panel: bool = False) -> None:
        self.editing._commit_frame_change(refresh_thumb=refresh_thumb, show_panel=show_panel)
    def undo(self) -> None: self.editing.undo()
    def revert_all(self) -> None: self.editing.revert_all()
    def reset_edit(self) -> None: self.editing.reset_edit()
    def _update_edit(self) -> None: self.editing._update_edit()
    def _update_crop_card(self, live_norm=None, live_size=None) -> None:
        self.editing._update_crop_card(live_norm, live_size)
    def _update_summary(self) -> None: self.editing._update_summary()
    def _refresh_crop_thumb(self) -> None: self.editing._refresh_crop_thumb()
    def _frame(self) -> float: return self.editing._frame()
    def _norm_in(self, t: float | None) -> float | None: return self.editing._norm_in(t)
    def _norm_out(self, t: float | None) -> float | None: return self.editing._norm_out(t)
    def mark_in(self) -> None: self.editing.mark_in()
    def mark_out(self) -> None: self.editing.mark_out()
    def nudge_point(self, which: str, step: int) -> None: self.editing.nudge_point(which, step)
    def mark_cut(self) -> None: self.editing.mark_cut()
    def mark_slow(self) -> None: self.editing.mark_slow()
    def toggle_zoom(self) -> None: self.editing.toggle_zoom()
    def insert_media(self) -> None: self.editing.insert_media()
    def insert_file(self, t: float) -> None: self.editing.insert_file(t)
    def insert_settings(self) -> None: self.editing.insert_settings()
    def _new_insert(self, t: float, path: str, seconds: float = 0.0, piece=None):
        return self.editing._new_insert(t, path, seconds, piece)
    def _add_insert(self, ins) -> None: self.editing._add_insert(ins)
    def _set_audio_mode(self, mode: str) -> None: self.editing._set_audio_mode(mode)
    def _set_format(self, fmt: str) -> None: self.editing._set_format(fmt)
    def _set_target(self, mb: Any) -> None: self.editing._set_target(mb)
    def _set_mute(self, on: bool) -> None: self.editing._set_mute(on)
    def _set_ramp(self, on: bool) -> None: self.editing._set_ramp(on)
    def rotate_video(self) -> None: self.editing.rotate_video()
    def flip_video(self) -> None: self.editing.flip_video()

    # --- Cropping ---
    def _meta_rotate(self) -> int: return self.crop_ctrl._meta_rotate()
    def oriented_size(self) -> tuple[int, int, int, int]: return self.crop_ctrl._oriented_size()
    def _oriented_size(self) -> tuple[int, int, int, int]: return self.crop_ctrl._oriented_size()
    def toggle_crop(self) -> None: self.crop_ctrl.toggle_crop()
    def start_crop(self) -> None: self.crop_ctrl.start_crop()
    def set_crop_ratio(self, ratio: float | None) -> None: self.crop_ctrl.set_crop_ratio(ratio)
    def apply_crop(self) -> None: self.crop_ctrl.apply_crop()
    def cancel_crop(self) -> None: self.crop_ctrl.cancel_crop()
    def reset_crop(self) -> None: self.crop_ctrl.reset_crop()
    def _hide_crop_overlay(self) -> None: self.crop_ctrl._hide_crop_overlay()
    def _position_crop_overlay(self) -> None: self.crop_ctrl._position_crop_overlay()
    def _preview_crop(self) -> None: self.crop_ctrl._preview_crop()

    # --- Fullscreen / Chrome ---
    def _fit_min_height(self) -> None: self.fullscreen._fit_min_height()
    def _sync_click_overlay(self) -> None: self.fullscreen._sync_click_overlay()
    def toggle_fullscreen(self) -> None:
        if self.video_mini_active:
            self.exit_video_mini()
        else:
            self.fullscreen.toggle_fullscreen()
    def enter_fullscreen(self) -> None: self.fullscreen.enter_fullscreen()
    def exit_fullscreen(self) -> None: self.fullscreen.exit_fullscreen()
    def toggle_on_top(self) -> None:
        self.fullscreen.toggle_on_top()
        if self.video_mini_active:
            self.fullscreen.sync_mini_overlays()
    def _apply_on_top(self) -> None: self.fullscreen._apply_on_top()
    @staticmethod
    def apply_on_top(window, on: bool) -> None: FullscreenController.apply_on_top(window, on)
    def _hud_shown(self) -> bool: return self.fullscreen._hud_shown()
    def _show_bar_temporarily(self) -> None: self.fullscreen._show_bar_temporarily()
    def _animate_hud(self, show: bool) -> None: self.fullscreen._animate_hud(show)

    # --- Saving ---
    def save_copy(self) -> None: self.saving.save_copy()
    def replace_original(self, confirmed: bool = False) -> None: self.saving.replace_original(confirmed=confirmed)
    def open_custom_export(self, allow_idle: bool = False) -> None:
        self.saving.open_custom_export(allow_idle=allow_idle)
    def apply_custom(self, values: dict, fmt: str, audio_mode: str, mute: bool) -> None:
        self.saving.apply_custom(values, fmt, audio_mode, mute)
    def reset_custom(self) -> None: self.saving.reset_custom()
    def save_custom_defaults(self, values: dict, fmt: str, audio_mode: str, mute: bool) -> None:
        self.saving.save_custom_defaults(values, fmt, audio_mode, mute)
    def open_ffmpeg_terminal(self) -> None: self.saving.open_ffmpeg_terminal()
    def make_job(self, src: Path, dst: Path, custom=...): return self.saving._make_job(src, dst, custom)
    def _make_job(self, src: Path, dst: Path, custom=...): return self.saving._make_job(src, dst, custom)
    def output_template(self, dst: Path): return self.saving._output_template(dst)
    def _output_template(self, dst: Path): return self.saving._output_template(dst)
    def _output_name(self, folder: Path, stem: str, ext: str) -> Path:
        return self.saving._output_name(folder, stem, ext)
    def _encoder(self, codec: str) -> str: return self.saving._encoder(codec)
    @staticmethod
    def _missing_codec_message(job, where: str) -> str | None:
        return SaveController._missing_codec_message(job, where)
    def _audio_index(self) -> int | None: return self.saving._audio_index()
    def _custom_changed(self) -> None: self.saving._custom_changed()
    def _apply_custom_preview(self) -> None: self.saving._apply_custom_preview()
    def _clips_folder(self) -> Path | None: return self.saving._clips_folder()
    def _plain_copy(self, job) -> bool: return self.saving._plain_copy(job)
    def _encode_again_if_too_big(self, ctx: dict[str, Any]) -> bool:
        return self.saving._encode_again_if_too_big(ctx)
    def _finish_export_workdir(self, ctx, ok: bool) -> bool: return self.saving._finish_export_workdir(ctx, ok)
    def _on_export_progress(self, fraction: float) -> None: self.saving._on_export_progress(fraction)
    def _export_finished(self, ok: bool, message: str) -> None:
        self._on_export_completed(ExportResult.from_legacy(ok, message))

    def _on_export_completed(self, result: ExportResult) -> None:
        self.saving.on_export_completed(result)
        if self._close_after_export and not self.saving.busy:
            QTimer.singleShot(0, self.close)

    @Slot(str, int)
    def _on_export_encoder_started(self, encoder: str, passes: int) -> None:
        self.saving.show_export_encoder(encoder, passes)

    def _finish_replace(self, ctx) -> None: self.saving._finish_replace(ctx)
    def _replace_risk_ok(self, src: Path, job) -> bool: return self.saving._replace_risk_ok(src, job)
    def _record_saved(self, path: Path, title: str, update_nav: bool = False) -> None:
        self.saving._record_saved(path, title, update_nav=update_nav)

    # --- Joining ---
    def ffmpeg_path(self) -> str | None: return self.joining._ffmpeg_path()
    def _ffmpeg_path(self) -> str | None: return self.joining._ffmpeg_path()
    def reveal_last_saved(self) -> None: self.joining.reveal_last_saved()
    def join_window(self): return self.joining.join_window()
    def open_join(self) -> None: self.joining.open_join()
    def add_to_join(self) -> None: self.joining.add_to_join()
    def edit_join_piece(self, pid: str) -> None: self.joining.edit_join_piece(pid)
    def update_join_piece(self) -> None: self.joining.update_join_piece()
    def save_joined(self) -> None: self.joining.save_joined()
    def _join_pieces(self) -> list: return self.joining._join_pieces()
    def _update_join_link(self) -> None: self.joining._update_join_link()
    def _editing_piece(self): return self.joining._editing_piece()
    def _insert_options(self): return self.joining._insert_options()
    def _restore_pending_piece(self) -> None: self.joining._restore_pending_piece()
    def _restore_pending_audio(self, tracks: list[dict[str, Any]]) -> None:
        self.joining._restore_pending_audio(tracks)
    def _join_path_changed(self, path: str) -> None: self.joining._join_path_changed(path)
    def _join_finished(self, ctx: ExportContext, result: ExportResult) -> None:
        self.joining.on_export_completed(ctx, result)

    # ======================================================================
    # Меню, настройки, справка и закрытие
    # ======================================================================
    def open_settings(self, *, keys: bool = False):
        from ..settings_ui import SettingsDialog

        fit_was_enabled = self.cfg.video_fit_window
        lock_was_enabled = self.cfg.video_lock_aspect
        if self.video_mini_active:
            self.fullscreen._hide_mini_hud(animate=False)
        dlg = SettingsDialog(self.cfg, self, mode="video")
        if keys and hasattr(dlg, "tab_group"):
            dlg.tab_group.button(1).click()
        accepted = dlg.exec()
        dlg.deleteLater()
        if accepted:
            self.apply_settings_change(
                fit_was_enabled=fit_was_enabled,
                lock_was_enabled=lock_was_enabled,
            )

    def apply_settings_change(
        self,
        *,
        fit_was_enabled: bool | None = None,
        lock_was_enabled: bool | None = None,
    ) -> None:
        if fit_was_enabled is None:
            fit_was_enabled = bool(self.cfg.video_fit_window)
        if lock_was_enabled is None:
            lock_was_enabled = bool(self.cfg.video_lock_aspect)
        self.audio_mixer.apply_sound()
        self._apply_audio_output(reload=True, notify=True)
        if self.editing.existing_panel is not None:
            self.editing.existing_panel.set_slow_speed(self.cfg.slow_speed)
        self._reload_bindings()
        self.player.osd_enabled = self.cfg.show_osd
        self.player.set_screenshots(self.cfg.screenshots_path(), self.cfg.screenshot_format)
        self.placeholder.set_background(self.cfg.background_path())
        self.placeholder.sync_animations()
        if self.cfg.video_fit_window and not fit_was_enabled and not self.idle and self.video_params:
            dims = self._oriented_dims(self.video_params)
            if dims is not None:
                self._fit_to_video(*dims)
        elif self.cfg.video_lock_aspect and not lock_was_enabled and not self.idle and not self.video_mini_active:
            self._sync_locked_aspect()
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.set_mode("pip" if self.video_mini_active else "compact")
            self._titlebar.restyle()
            QTimer.singleShot(0, self._fit_min_height)
        self.fullscreen.sync_autohide_mode()
        if self.cfg.video_lock_aspect and not self.idle and not self.video_mini_active:
            QTimer.singleShot(0, self._sync_locked_aspect)

    def _video_menu_qss(self) -> str:
        from ..widgets.common import menu_qss

        return menu_qss(
            theme.ACCENT,
            panel_alpha=getattr(self.cfg, "panel_alpha", theme.PANEL_ALPHA),
        )

    def _style_video_menu(self, menu: RoundMenu, qss: str | None = None) -> RoundMenu:
        from ..widgets.common import style_menu

        return style_menu(menu, qss=qss if qss is not None else self._video_menu_qss())

    def _video_menu(self, title: str = "", *, parent=None, qss: str | None = None) -> RoundMenu:
        menu = RoundMenu(title, parent or self) if title else RoundMenu(parent or self)
        return self._style_video_menu(menu, qss)

    def _action_label(self, label: str, action_id: str) -> str:
        keys = self.shortcut_map.get(action_id, [])
        return f"{label}\t{shortcuts.display(keys[0])}" if keys else label

    def _apply_audio_output(self, *, reload: bool = True, notify: bool = False) -> None:
        from ..sound import apply_audio_output

        connected, _ = apply_audio_output(
            self.player, self.cfg.video_audio_device, self.cfg.video_audio_exclusive, reload=reload,
        )
        if notify and not connected:
            self.osd("Saved audio device disconnected — using System Default")

    def set_video_audio_device(self, device_id: str) -> None:
        from ..sound import AUTO_AUDIO_DEVICE

        dev = str(device_id or AUTO_AUDIO_DEVICE)
        self.cfg.set("video_audio_device", dev)
        self._apply_audio_output(reload=True, notify=True)

    def set_video_audio_exclusive(self, enabled: bool) -> None:
        self.cfg.set("video_audio_exclusive", bool(enabled))
        self._apply_audio_output(reload=True, notify=True)
        self.osd(f"WASAPI Exclusive: {'On' if enabled else 'Off'}")

    def show_context_menu(self):
        qss = self._video_menu_qss()
        m = self._video_menu(qss=qss)
        m.addAction(self._action_label("Open…", "open"), self.open_dialog)
        m.addAction("Video Queue…", self.open_video_queue)
        if self.queue_store.active_id() is not None:
            m.addAction("Leave Video Queue", self.leave_video_queue)
        recent = self._video_menu("Recent", parent=m, qss=qss)
        items = self.cfg.recent()
        for p in items[:8]:
            recent.addAction(Path(p).name.replace("&", "&&"), lambda p=p: self.request_open([p]))
        recent.setEnabled(bool(items))
        m.addMenu(recent)
        close = m.addAction(self._action_label("Close Video", "close_video"), self.close_video)
        close.setEnabled(not self.idle)
        m.addAction(self._action_label("Join Clips…", "join_window"), self.open_join)
        m.addSeparator()
        playing = not self.idle
        play_lbl = "Pause" if not self.player.get("pause") else "Play"
        act = m.addAction(self._action_label(play_lbl, "play_pause"), self.toggle_pause)
        act.setEnabled(playing)
        m.addMenu(self._style_video_menu(self.subtitles_menu(m), qss))
        m.addMenu(self._style_video_menu(self.audio_menu(m), qss))
        out_menu = self._video_menu("Audio Output", parent=m, qss=qss)
        from ..sound import populate_audio_output_menu

        populate_audio_output_menu(
            out_menu,
            self.player,
            device_id=self.cfg.video_audio_device,
            exclusive=self.cfg.video_audio_exclusive,
            on_select_device=self.set_video_audio_device,
            on_toggle_exclusive=self.set_video_audio_exclusive,
        )
        m.addMenu(out_menu)
        speed_menu = self._video_menu(f"Playback Speed ({fmt_percent(self.base_speed)})", parent=m, qss=qss)
        for s in reversed(SPEEDS):
            a = speed_menu.addAction(fmt_percent(s), lambda s=s: self.set_speed(s))
            a.setCheckable(True)
            a.setChecked(abs(s - self.base_speed) < 1e-6)
        m.addMenu(speed_menu)
        for label, action_id, fn in (
            ("Next Frame", "frame_fwd", self.frame_step),
            ("Previous Frame", "frame_back", lambda: self.frame_step(back=True)),
            ("A–B Loop", "ab_loop", self.ab_loop),
            ("Screenshot", "screenshot", self.screenshot),
        ):
            m.addAction(self._action_label(label, action_id), fn).setEnabled(playing)
        m.addSeparator()
        edit = self._video_menu("Edit", parent=m, qss=qss)
        edit.setEnabled(playing)
        for label, action_id, fn in (
            ("Set In Point", "mark_in", self.mark_in),
            ("Set Out Point", "mark_out", self.mark_out),
            ("Speed Segment", "speed_segment", self.mark_slow),
            ("Cut Out Part", "cut", self.mark_cut),
            ("Crop", "crop", self.toggle_crop),
            ("Rotate 90°", "rotate", self.rotate_video),
        ):
            edit.addAction(self._action_label(label, action_id), fn)
        edit.addSeparator()
        join_lbl = "Update Join Piece" if self._editing_piece() is not None else "Add to Join"
        edit.addAction(self._action_label(join_lbl, "join_add"), self.add_to_join)
        edit.addAction(self._action_label("Insert Photo or Video…", "insert_media"), self.insert_media)
        edit.addSeparator()
        edit.addAction(self._action_label("Undo", "undo"), self.undo).setEnabled(bool(self.edit_state.history))
        edit.addAction(self._action_label("Reset All Edits", "reset_all"), self.revert_all).setEnabled(self._has_edits())
        edit.addSeparator()
        edit.addAction(self._action_label("Save Copy", "save_copy"), self.save_copy)
        edit.addAction(self._action_label("Replace Original", "replace"), self.replace_original)
        m.addMenu(edit)
        m.addAction(self._action_label("ffmpeg Terminal…", "ffmpeg_terminal"), self.open_ffmpeg_terminal)
        m.addSeparator()
        fs_lbl, fs_id = ("Exit Full Screen", "exit_fullscreen") if self.isFullScreen() else ("Full Screen", "fullscreen")
        m.addAction(self._action_label(fs_lbl, fs_id), self.toggle_fullscreen)
        top = m.addAction(self._action_label("Always on Top", "on_top"), self.toggle_on_top)
        top.setCheckable(True)
        top.setChecked(self.on_top)
        m.addAction(self._action_label("Settings…", "settings"), self.open_settings)
        m.addAction(self._action_label("Keyboard Shortcuts", "help"), self.show_hotkeys)
        m.addSeparator()
        m.addAction(self._action_label("Quit", "quit"), self.close)
        m.exec(QCursor.pos())
        if isValid(m):
            m.deleteLater()

    def show_hotkeys(self):
        self.open_settings(keys=True)

    def closeEvent(self, e):
        if self.saving.busy:
            e.ignore()
            if self._close_after_export:
                return
            if self.exporter.running:
                r = QMessageBox.question(self, APP_NAME, "A clip is being exported. Stop it and quit?")
                if r != QMessageBox.Yes:
                    return
            self._close_after_export = True
            if self.exporter.running:
                self.exporter.cancel()
                self.player.osd("Stopping export before closing…", 3000)
            elif not self.saving.busy:
                QTimer.singleShot(0, self.close)
            return
        self._close_after_export = False
        if self._has_unsaved() and not self._quit_confirmed and not self.idle:
            e.ignore()

            def quit_now():
                self._quit_confirmed = True
                QTimer.singleShot(0, self.close)

            self._guard(quit_now)
            return
        self._quit_confirmed = False
        self._closing = True
        self._close_taskbar_controls()
        self.fullscreen.shutdown()
        if self.isFullScreen():
            self.exit_fullscreen()
        if self.video_mini_active:
            self._remember_mini()
        geometry = self._video_mini_restore[1] if self.video_mini_active else self.saveGeometry()
        self.settings.setValue("geometry", geometry)
        raw_vol = self.player.get("volume", None)
        vol = int(self.bar.volume.value()) if raw_vol is None else int(round(raw_vol))
        if not (0 <= vol <= 100):
            vol = 80
        self.settings.setValue("volume", vol)
        if self.crop_ctrl.crop_overlay is not None:
            self.crop_ctrl.crop_overlay.close()
        if self.editing.thumbs is not None:
            self.editing.thumbs.shutdown()
        self.joining.shutdown_thumbnails()
        self.persist_playback_position()
        self.player.cmd("stop")
        self.player.terminate()
        super().closeEvent(e)
        app = QApplication.instance()
        if app is not None and not app.property("_silven_resident"):
            QTimer.singleShot(0, app.quit)
