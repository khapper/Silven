"""Главное окно компактного аудиоплеера (Silven --audio)."""
from __future__ import annotations

import logging
import os
import random
import sys
import time
from collections import deque
from concurrent.futures import Future
from pathlib import Path
from threading import Thread

from PySide6.QtCore import (
    QAbstractAnimation, QEasingCurve, QEvent, QPoint, QRect, QSettings, QSignalBlocker, Qt, QTimer, QVariantAnimation, Signal,
)
from PySide6.QtGui import QColor, QCursor, QDragEnterEvent, QDropEvent, QFont, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSizePolicy,
    QSlider,
    QSpacerItem,
    QSplitter,
    QStackedLayout,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, shortcuts, theme
from ..audiotags import AudioTags, read_audio_tags, write_audio_tags
from ..keys import key_name
from ..media import find_ffmpeg
from ..paths import CONFIG_DIR, LIB_DIR
from ..settings import Settings
from .loudness import ReplayGain
from ..titlebar import (
    RESIZE_BORDER,
    _WM_DWMCOMPOSITIONCHANGED,
    _WM_NCACTIVATE,
    _WM_NCCALCSIZE,
    _WM_NCHITTEST,
    _WM_STYLECHANGING,
    _WM_THEMECHANGED,
    _signed_short,
    WindowTitleController,
    window_frame_options,
    _strip_caption_on_stylechanging,
    apply_backdrop,
    apply_custom_frame_margins,
    apply_on_top,
    calc_hit_test,
    handle_frameless_nc_message,
    handle_glass_nc_activate,
    handle_glass_nc_calcsize,
    refresh_window_frame,
    setup_window_chrome,
    snap_compact_window,
    start_system_drag,
    sync_titlebar_on_show,
)
from ..widgets.common import PlaybackButton, RoundMenu, fmt_time
from ..widgets.sliders import SeekSlider
from ..winintegration import reveal_in_explorer
from .common import (
    ROLE_INDEX,
    TRANSLUCENT,
    AudioVectorButton,
    QueueEdgeButton,
    MarqueeLabel,
    decode_cover_image,
    dropped_image_path,
    export_m3u_dialog,
    log,
    sample_cover_accent,
    save_cached_thumb,
    square_thumb_image,
    thumb_cache_key,
)
from .engine import AudioEngine
from .mini import MiniPlayerBar
from .playlist import AudioPlaylist
from .queue_panel import THUMB_DECODE_PX, QueueSidebar
from .tag_dialog import AudioTagDialog, CoverArtCard


def _audio_frame_event(msg, device_pixel_ratio):
    """Геометрия обычного окна: нативная рамка 1px против тряски и hit-test по границам окна."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    hwnd = wintypes.HWND(msg.hWnd)
    if msg.message == _WM_NCCALCSIZE and msg.lParam:
        return handle_glass_nc_calcsize(msg)
    if msg.message == _WM_NCHITTEST:
        x = _signed_short(msg.lParam)
        y = _signed_short(msg.lParam >> 16)
        wr = wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(wr)) and wr.left <= x < wr.right and wr.top <= y < wr.bottom:
            edge = calc_hit_test(x, y, (wr.left, wr.top, wr.right, wr.bottom),
                                 border=round(RESIZE_BORDER * device_pixel_ratio),
                                 maximized=bool(user32.IsZoomed(hwnd)))
            return True, edge or 1  # HTCLIENT: кнопки и перетаскивание обрабатывает Qt
    return None


class _ResizeTrace:
    """Замеры одного ручного ресайза для --debug. Пишем в лог после отпускания мыши."""

    def __init__(self, edge, hwnd):
        import ctypes
        from ctypes import wintypes

        self.edge = edge
        self.hwnd = wintypes.HWND(hwnd)
        self.rect = wintypes.RECT()
        self.read_rect = ctypes.windll.user32.GetWindowRect
        self.ptr = ctypes.byref(self.rect)
        self.origin = self.bounds()
        self.drift = [0] * 4
        self.steps = self.samples = self.flushes = self.paints = 0

    def bounds(self):
        if self.read_rect(self.hwnd, self.ptr):
            r = self.rect
            return r.left, r.top, r.right, r.bottom
        return None

    def sample(self):
        bounds = self.bounds()
        if bounds is not None and self.origin is not None:
            self.samples += 1
            for i, (start, now) in enumerate(zip(self.origin, bounds)):
                self.drift[i] = max(self.drift[i], abs(now - start))

    def report(self):
        log.debug("audio-resize edge=%s steps=%d samples=%d max_delta_px(L,T,R,B)=%s "
                  "dwm_flushes=%d paints=%d", self.edge, self.steps, self.samples,
                  self.drift, self.flushes, self.paints)


class AudioWindow(QWidget):
    """Компактный полупрозрачный аудиоплеер со встроенной очередью, обложкой, мини-режимом и редактором тегов."""

    FULL_MIN_SIZE = (560, 520)
    COVERLESS_MIN_HEIGHT = 280
    COVERLESS_HEIGHT = 300
    PLAYER_MIN_WIDTH = 329
    QUEUE_DEFAULT_WIDTH = 280
    QUEUE_MIN_WIDTH = 225
    QUEUE_MAX_WIDTH = 560

    open_files_requested = Signal()
    open_folder_requested = Signal()
    paths_dropped = Signal(list)
    closing = Signal(object)
    _tag_replace_requested = Signal(object)
    _tag_write_finished = Signal(object, object)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: QSettings | None = None,
        lib_dir: Path | None = None,
    ):
        super().__init__(parent, Qt.Window)
        self._closing = False
        self._tag_write_path: Path | None = None
        self._close_after_tag_write = False
        self._tag_resume: tuple[float, bool] | None = None
        self._tag_replace_requested.connect(self._release_tag_file, Qt.QueuedConnection)
        self._tag_write_finished.connect(self._finish_tag_write, Qt.QueuedConnection)
        self._mini_mode = False
        self._live_resize = False
        self._resize_frame_pending = False
        self._resize_trace = None
        self._mini_saved_geometry: QRect | None = None
        self._mini_was_maximized = False
        self._large_cover_visible = None
        self._system_media = None
        self._system_media_failed = False
        self._system_media_cover_path = None
        self._identified_hwnd: int | None = None
        self._taskbar = None
        self._settings = settings if settings is not None else QSettings()
        self._playlists_pane = None
        self._active_saved_playlist = None
        self.cfg = Settings()
        self._system_frame = self.cfg.window_frame_mode == "system"
        self._glass_frame_mode, self._classic_caption = window_frame_options(True, self.cfg.window_frame_mode)
        if "--audio-native-frame" in sys.argv:
            self._glass_frame_mode = self._classic_caption = False
        if sys.platform == "win32" and QApplication.platformName() == "windows":
            app = QApplication.instance()
            if app is None or not app.property("_silven_resident"):
                from ..winintegration.smtc import set_process_app_id

                set_process_app_id()
        self._lib_dir = Path(lib_dir) if lib_dir is not None else LIB_DIR
        self._queue_open = self._load_queue_open()

        from ..widgets.common import apply_tooltip_policy
        apply_tooltip_policy(self.cfg.show_tooltips)
        setup_window_chrome(
            self,
            title=APP_NAME,
            # Альфа-канал нужен до создания HWND, в том числе если стекло
            # впервые включат из настроек уже открытого плеера.
            translucent=TRANSLUCENT and not self._system_frame,
            accept_drops=True,
            min_size=self._min_window_size(),
            init_attrs=True,
        )
        self._apply_custom_frame_margins()
        self.setMouseTracking(True)

        self.playlist = AudioPlaylist(
            settings=self._settings,
            lib_dir=self._lib_dir,
            schedule_fn=QTimer.singleShot,
        )
        self.duration = 0.0
        self.repeat_mode = "all"  # off | all | one
        self._paused = True
        self._muted = False
        self._scrubbing = False
        self._scrub_was_playing = False
        self._pending_restore: tuple[float, bool] | None = None
        self._startup_resume_eligible = True
        self._back_tracks = deque(maxlen=500)
        self._forward_tracks = deque(maxlen=500)
        self._undo_queue = deque(maxlen=10)
        self._restart_until = 0.0
        self._file_check = 0
        self._pending_track_load: tuple[Path, float | None, bool] | None = None
        self._last_track_switch_ts = 0.0
        self._track_load_timer = QTimer(self, singleShot=True, interval=55)
        self._track_load_timer.timeout.connect(self._flush_track_load)
        self._accent = QColor(theme.ACCENT)
        self._bg_cache: QPixmap | None = None
        self._bg_cache_key: tuple | None = None
        self._track_bitrate_kbps: int | None = None
        self._track_bitrate_path: Path | None = None

        self.engine = AudioEngine(CONFIG_DIR, self)
        self.replay = ReplayGain(self.engine, self._lib_dir, self)
        self.engine.prop_changed.connect(self._on_prop)
        self.engine.error.connect(self._on_error)

        self._titlebar = WindowTitleController(
            self,
            mode="compact",
            system_frame=self._system_frame,
            native_frame=(
                sys.platform == "win32"
                and QApplication.platformName() == "windows"
                and (self._glass_frame_mode or "--audio-native-frame" in sys.argv)
            ),
            tooltips=False,
            highlight_active=self._classic_caption,
            animations=lambda: self.cfg.animations,
            marquee_enabled=lambda: bool(self.cfg.animations and self.cfg.audio_marquee),
            on_pin=self.toggle_on_top,
            on_mini=self.toggle_mini_mode,
            on_settings=self.open_settings,
            is_busy=lambda: self._mini_mode or QApplication.activePopupWidget() is not None,
        )

        self._layout_refresh_timer = QTimer(self, singleShot=True, interval=45)
        self._layout_refresh_timer.timeout.connect(self._refresh_track_labels)
        self._queue_width_timer = QTimer(self, singleShot=True, interval=150)
        self._queue_width_timer.timeout.connect(self._persist_queue_width)
        self._live_bitrate_timer = QTimer(self, interval=1000)
        self._live_bitrate_timer.timeout.connect(self._refresh_tech_label)
        self._init_ui()
        self._apply_audio_settings()
        QApplication.instance().installEventFilter(self)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFocus(Qt.OtherFocusReason)

        self._set_paused_ui(bool(self.engine.get("pause", True)))
        vol = max(0, min(100, int(self._settings.value("volume", 80))))
        self._muted = bool(self.engine.get("mute", False))
        self._sync_volume_ui(vol, self._muted)
        self.engine.set("volume", vol)

    # --- свойства модели плейлиста ------------------------------------------
    def is_mini_mode(self) -> bool:
        """Открыт ли сейчас компактный мини-плеер поверх всех окон."""
        return self._mini_mode

    def has_tracks(self) -> bool:
        """Есть ли в очереди хотя бы один трек."""
        return self.playlist.has_tracks()

    def ordered_queue(self) -> list[Path]:
        """Текущий порядок треков до перемешивания (шафла)."""
        return list(self.playlist.ordered_queue)

    def cached_tags(self, path: Path) -> AudioTags | None:
        """Вернуть закэшированные теги для трека, если они уже прочитаны."""
        return self.playlist.tag_cache.get(path)

    def cached_tags_count(self) -> int:
        """Число треков, для которых уже проиндексированы теги."""
        return len(self.playlist.tag_cache)

    def set_track_tags_preview(self, path: Path, tags: AudioTags) -> None:
        """Обновить теги трека в кэше и в текущем отображении плеера."""
        self.playlist.update_tags(path, tags)
        if self.current_path == path:
            self._apply_tags_to_ui(path, tags)
        if self._playlists_pane is not None:
            self._playlists_pane.on_tags_updated()

    @property
    def queue(self) -> list[Path]:
        return self.playlist.queue

    @queue.setter
    def queue(self, value: list[Path]) -> None:
        self.playlist.queue = value

    @property
    def _ordered_queue(self) -> list[Path]:
        return self.playlist.ordered_queue

    @_ordered_queue.setter
    def _ordered_queue(self, value: list[Path]) -> None:
        self.playlist.ordered_queue = value

    @property
    def shuffle_enabled(self) -> bool:
        return self.playlist.shuffle_enabled

    @shuffle_enabled.setter
    def shuffle_enabled(self, value: bool) -> None:
        self.playlist.shuffle_enabled = bool(value)

    @property
    def index(self) -> int:
        return self.playlist.index

    @index.setter
    def index(self, value: int) -> None:
        self.playlist.index = int(value)

    @property
    def current_path(self) -> Path | None:
        return self.playlist.current_path

    @current_path.setter
    def current_path(self, value: Path | None) -> None:
        self.playlist.current_path = value

    @property
    def _tag_cache(self) -> dict[Path, AudioTags]:
        return self.playlist.tag_cache

    # --- построение интерфейса ----------------------------------------------
    def _tool_btn(self, icon_name: str, size: float = 12, fixed: int = 32) -> QToolButton:
        b = QToolButton()
        b.setObjectName("AudioToolBtn")
        b.setProperty("btnSize", str(fixed))
        f = theme.icon_font(size)
        if f is not None:
            b.setFont(f)
        b.setText(theme.icon(icon_name))
        b.setFixedSize(fixed, fixed)
        b.setFocusPolicy(Qt.NoFocus)
        return b

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        if not self._system_frame:
            outer.addWidget(self._titlebar.compact_bar)
        self._build_splitter(outer)
        self._build_mini_bar(outer)

    def _build_splitter(self, outer: QVBoxLayout):
        # Единый сплиттер [Плеер | Очередь]: справа выдвигается плейлист
        self.splitter = QSplitter(Qt.Horizontal, self)
        self.splitter.setObjectName("AudioSplitter")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(6)

        self.queue_panel = QueueSidebar(self)
        self._undo_notice = QToolButton(self)
        self._undo_notice.setObjectName("AudioUndoNotice")
        self._undo_notice.hide()
        self._undo_notice.clicked.connect(self._undo_removal)
        self._notice_timer = QTimer(self, singleShot=True, interval=5000)
        self._notice_timer.timeout.connect(self._undo_notice.hide)
        self.folder_btn = self.queue_panel.folder_btn
        self.queue_panel.folder_requested.connect(self.open_folder_requested.emit)
        self.queue_panel.track_picked.connect(lambda idx: self.play_index(idx, ensure_visible=False))
        saved_shuffle = str(self._settings.value("audio_shuffle", "false")).lower() in ("true", "1")
        self.playlist.shuffle_enabled = saved_shuffle
        _blk = self.queue_panel.shuffle_btn.blockSignals(True)
        self.queue_panel.shuffle_btn.setChecked(saved_shuffle)
        self.queue_panel.shuffle_btn.blockSignals(_blk)
        self.queue_panel.shuffle_toggled.connect(self._toggle_shuffle)
        self.queue_panel.reordered.connect(self._on_queue_reordered)
        self.queue_panel.item_menu_requested.connect(self._show_queue_item_menu)

        self.player_pane = QWidget(self)
        self.player_pane.setMinimumWidth(self.PLAYER_MIN_WIDTH)
        self.player_pane.setMouseTracking(True)
        self._build_player_area()

        self.splitter.addWidget(self.player_pane)
        self.splitter.addWidget(self.queue_panel)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.queue_panel.setVisible(self._queue_open)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        outer.addWidget(self.splitter, 1)
        self._sync_splitter_handle()

    def _build_player_area(self):
        root = QVBoxLayout(self.player_pane)
        root.setContentsMargins(18, 12, 18, 16)
        root.setSpacing(10)

        self._build_top_bar(root)

        # В режиме без большой обложки верхний и нижний спейсеры центрируют плеер по вертикали.
        self._coverless_top_space = QSpacerItem(0, 0, QSizePolicy.Minimum, QSizePolicy.Fixed)
        root.addItem(self._coverless_top_space)

        # Обложка (клик строго по ней — показать играющий трек в очереди; мимо/перетаскивание — двигать окно)
        self.cover = CoverArtCard(self)
        if self._system_frame:
            self.cover_queue = QueueEdgeButton(self.cover, lambda: self.cfg.animations)
            self.cover_queue.setChecked(self._queue_open)
            self.cover_queue.clicked.connect(self.toggle_queue)
        self.cover.image_dropped.connect(lambda p: self.open_tag_editor(staged_image=p))
        self.cover.locate_requested.connect(self.locate_current_track)
        root.addWidget(self.cover, 1)

        self._build_metadata_area(root)
        self._build_seek_area(root)
        self._build_transport_bar(root)
        # Высокая очередь оставляет свободную высоту под блоком плеера.
        self._coverless_space = QSpacerItem(0, 0, QSizePolicy.Minimum, QSizePolicy.Fixed)
        root.addItem(self._coverless_space)

    def _build_top_bar(self, root: QVBoxLayout):
        # Верхняя строка плеера: открыть файл слева | тех-инфо по центру | кнопка плейлиста справа
        top = QHBoxLayout()
        top.setSpacing(6)
        self.tech_lbl = QLabel("")
        self.tech_lbl.setObjectName("AudioTechLabel")
        self.tech_lbl.setAlignment(Qt.AlignCenter)
        self.tech_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.tech_lbl.setMouseTracking(True)
        self.queue_btn = AudioVectorButton("queue_toggle", fixed=(32, 28), parent=self)
        self.queue_btn.setAccessibleName("Show or Hide Playlist")
        if self._system_frame:
            self.open_btn = AudioVectorButton("more", fixed=(30, 28), parent=self)
            self.open_btn.setAccessibleName("Open file, settings and always on top")
            self.open_btn.setToolTip("Open file, settings and always on top")
            self.open_btn.clicked.connect(self._show_file_menu)
            actions = self._titlebar.compact_bar
            actions.settings_btn.hide()
            actions.pin_btn.hide()
            actions.use_actions(inline=True)
            self._menu_slot = QWidget()
            left = QHBoxLayout(self._menu_slot)
            left.setContentsMargins(0, 0, 0, 0)
            left.addWidget(self.open_btn, 0, Qt.AlignLeft)
            top.addWidget(self._menu_slot)
            top.addWidget(self.tech_lbl, 1)
            top.addWidget(actions)
            top.addWidget(self.queue_btn)
        else:
            self.open_btn = self._tool_btn("open", 11, 28)
            self.open_btn.setAccessibleName("Open Audio or Playlist")
            self.open_btn.clicked.connect(self.open_files_requested.emit)
            top.addWidget(self.open_btn)
            top.addWidget(self.tech_lbl, 1)
            top.addWidget(self.queue_btn)
        self.queue_btn.setCheckable(True)
        self.queue_btn.setChecked(self._queue_open)
        self.queue_btn.clicked.connect(self.toggle_queue)
        root.addLayout(top)

    def _show_file_menu(self):
        menu = self._audio_menu()
        menu.addAction(self._action_label("Open Audio / Playlist…", "open"), self.open_files_requested.emit)
        menu.addAction(self._action_label("Settings…", "settings"), self.open_settings)
        pin = menu.addAction(self._action_label("Always on Top", "on_top"), self.toggle_on_top)
        pin.setCheckable(True)
        pin.setChecked(self.on_top)
        menu.exec(self.open_btn.mapToGlobal(QPoint(0, self.open_btn.height() + 4)))
        menu.deleteLater()

    def _place_queue_handle(self):
        art = self.cover.cover_rect()
        width = 24
        self.cover_queue.setGeometry(round(art.right()) - width, round(art.top()), width, round(art.height()))

    def _build_metadata_area(self, root: QVBoxLayout):
        # Метаданные трека (+ малозаметный карандаш редактирования тегов рядом с названием)
        meta = QVBoxLayout()
        meta.setContentsMargins(0, 4, 0, 0)
        meta.setSpacing(3)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(4)
        self.title_lbl = MarqueeLabel(
            "No audio loaded",
            align=Qt.AlignCenter,
            font_px=15,
            weight=theme.SEMIBOLD,
            color=theme.TEXT,
            parent=self,
        )
        self.title_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self._title_press_pos: QPoint | None = None

        self.tags_btn = AudioVectorButton("pencil", fixed=(22, 22), parent=self)
        self.tags_btn.setAccessibleName("Edit Tags & Cover")
        self.tags_btn.setEnabled(False)
        self.tags_btn.clicked.connect(lambda: self.open_tag_editor())

        # Равный отступ слева (22 + 4 = 26 px) удерживает короткие названия ровно по центру
        title_row.addSpacing(26)
        title_row.addStretch(1)
        title_row.addWidget(self.title_lbl)
        title_row.addWidget(self.tags_btn)
        title_row.addStretch(1)
        meta.addLayout(title_row)

        self.artist_lbl = QLabel("")
        self.artist_lbl.setObjectName("AudioArtistLabel")
        self.artist_lbl.setAlignment(Qt.AlignCenter)
        self.artist_lbl.setMouseTracking(True)
        meta.addWidget(self.artist_lbl)
        root.addLayout(meta)

    def _build_seek_area(self, root: QVBoxLayout):
        # Полоса перемотки и время
        area = QWidget(self.player_pane)
        area.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        stack = QStackedLayout(area)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setStackingMode(QStackedLayout.StackAll)
        timeline = QWidget(area)
        timeline_layout = QVBoxLayout(timeline)
        timeline_layout.setContentsMargins(0, 0, 0, 0)
        timeline_layout.setSpacing(root.spacing())
        self.seek = SeekSlider(self)
        self.seek.unsetCursor()
        self.seek.sliderPressed.connect(self._on_seek_press)
        self.seek.sliderMoved.connect(self._on_seek_move)
        self.seek.sliderReleased.connect(self._on_seek_release)
        timeline_layout.addWidget(self.seek)

        times = QHBoxLayout()
        self.time_l = QLabel("0:00")
        self.time_r = QLabel("0:00")
        tfont = QFont(theme.UI_FAMILY)
        tfont.setPixelSize(11)
        tfont.setHintingPreference(QFont.PreferNoHinting)
        if hasattr(QFont, "Tag"):
            tfont.setFeature(QFont.Tag("tnum"), 1)
        for lbl in (self.time_l, self.time_r):
            lbl.setObjectName("AudioTimeLabel")
            lbl.setMouseTracking(True)
            lbl.setFont(tfont)
        times.addWidget(self.time_l)
        times.addStretch(1)
        times.addWidget(self.time_r)
        timeline_layout.addLayout(times)
        stack.addWidget(timeline)
        self._build_volume_feedback(stack, timeline)
        root.addWidget(area)

    def _build_volume_feedback(self, stack: QStackedLayout, timeline: QWidget):
        self._volume_wrap = QWidget()
        wrap_lay = QVBoxLayout(self._volume_wrap)
        wrap_lay.setContentsMargins(0, 0, 0, 0)
        wrap_lay.setSpacing(0)

        self._volume_panel = QWidget(self._volume_wrap)
        self._volume_panel.setObjectName("AudioVolumeFeedback")
        self._volume_panel.setAttribute(Qt.WA_StyledBackground)
        self._volume_panel.setFixedHeight(26)
        self._restyle_volume_feedback()
        row = QHBoxLayout(self._volume_panel)
        row.setContentsMargins(10, 0, 10, 0)
        row.setSpacing(8)
        self.vol = QSlider(Qt.Horizontal)
        self.vol.setFocusPolicy(Qt.NoFocus)
        self.vol.setRange(0, 100)
        self.vol.valueChanged.connect(self._on_volume_slider)
        self.vol.sliderPressed.connect(self._hold_volume_feedback)
        self.vol.sliderReleased.connect(self._release_volume_slider)

        vfont = QFont(theme.UI_FAMILY)
        vfont.setPixelSize(11)
        vfont.setHintingPreference(QFont.PreferNoHinting)
        pfont = QFont(vfont)
        if hasattr(QFont, "Tag"):
            pfont.setFeature(QFont.Tag("tnum"), 1)

        self._volume_percent = QLabel()
        self._volume_percent.setFont(pfont)
        self._volume_percent.setFixedWidth(self._volume_percent.fontMetrics().horizontalAdvance("100%") + 4)
        self._volume_percent.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._volume_caption = QLabel("Volume")
        self._volume_caption.setFont(vfont)
        fm = self._volume_caption.fontMetrics()
        self._volume_caption.setFixedWidth(max(fm.horizontalAdvance("Volume"), fm.horizontalAdvance("Muted")) + 4)
        row.addWidget(self._volume_caption)
        row.addWidget(self.vol, 1)
        row.addWidget(self._volume_percent)
        wrap_lay.addStretch(1)
        wrap_lay.addWidget(self._volume_panel)
        wrap_lay.addStretch(1)
        stack.addWidget(self._volume_wrap)

        self._timeline_opacity = QGraphicsOpacityEffect(timeline)
        self._volume_opacity = QGraphicsOpacityEffect(self._volume_wrap)
        timeline.setGraphicsEffect(self._timeline_opacity)
        self._volume_wrap.setGraphicsEffect(self._volume_opacity)
        self._volume_alpha = 0.0
        self._volume_animation = QVariantAnimation(self)
        self._volume_animation.setEasingCurve(QEasingCurve.InOutQuad)
        self._volume_animation.valueChanged.connect(self._set_volume_alpha)
        self._volume_hold = QTimer(self, singleShot=True, interval=600)
        self._volume_hold.timeout.connect(lambda: self._fade_volume_feedback(False))
        self._volume_watch = QTimer(self, interval=16)
        self._volume_watch.setTimerType(Qt.PreciseTimer)
        self._volume_watch.timeout.connect(self._check_volume_gesture)
        self._sample_volume_cursor = sys.platform == "win32" and QApplication.platformName() == "windows"
        self._set_volume_alpha(0.0)

    def _restyle_volume_feedback(self):
        accent = self._accent
        rgb = f"{accent.red()}, {accent.green()}, {accent.blue()}"
        fill = accent.lighter(145).name()
        thumb = accent.lighter(175).name()
        self._volume_panel.setStyleSheet(
            f"QWidget#AudioVolumeFeedback {{ background: rgba({rgb}, 84); "
            f"border: 1px solid rgba({rgb}, 135); border-radius: 8px; }}"
            "QSlider::groove:horizontal { background: rgba(255, 255, 255, 40); height: 4px; border-radius: 2px; }"
            f"QSlider::sub-page:horizontal {{ background: {fill}; border-radius: 2px; }}"
            f"QSlider::handle:horizontal {{ background: {thumb}; width: 10px; height: 10px; margin: -3px 0; border-radius: 5px; }}"
        )

    def _set_cover_accent(self, image, *, precomputed=None):
        accent = precomputed if precomputed is not None else sample_cover_accent(image)
        if accent != self._accent:
            self._accent = accent
            self._restyle_volume_feedback()
            self.update()

    def _hold_volume_feedback(self):
        self._volume_hold.stop()
        self._fade_volume_feedback(True)

    def _release_volume_slider(self):
        self._volume_hold.stop()
        self._fade_volume_feedback(False)

    def _cancel_volume_gesture(self, *, immediate=False, fade=True):
        self._volume_watch.stop()
        if fade or immediate:
            self._volume_hold.stop()
        self._volume_press = None
        self._volume_dragging = False
        self._volume_up_ts = 0.0
        if QWidget.mouseGrabber() is self.mute_btn:
            self.mute_btn.releaseMouse()
        self.mute_btn.setDown(False)
        self.vol.setRepeatAction(QSlider.SliderAction.SliderNoAction)
        self.vol.setSliderDown(False)
        if fade or immediate:
            self._fade_volume_feedback(False, immediate=immediate)

    def _check_volume_gesture(self):
        if self._sample_volume_cursor:
            import ctypes

            user32 = ctypes.windll.user32
            left = 0x02 if user32.GetSystemMetrics(23) else 0x01
            # Lightshot может забрать отпускание мыши до того, как его увидит Qt.
            down = bool(user32.GetAsyncKeyState(left) & 0x8000)
        else:
            down = bool(QApplication.mouseButtons() & Qt.LeftButton)
        if down:
            self._volume_up_ts = 0.0
            if self._sample_volume_cursor and self._volume_press is not None:
                self._apply_volume_drag(float(QCursor.pos().x()))
        elif self._volume_press is not None and not self._volume_dragging:
            # Даём обычному MouseButtonRelease достаточное окно, чтобы короткий клик не терялся.
            now = time.monotonic()
            if self._volume_up_ts == 0.0:
                self._volume_up_ts = now
            if now - self._volume_up_ts < 0.12:
                return
            self._cancel_volume_gesture(fade=False)
        else:
            self._cancel_volume_gesture()

    def _set_volume_alpha(self, alpha: float):
        self._volume_alpha = alpha
        # Надписи времени и громкости не должны проступать друг сквозь друга.
        self._timeline_opacity.setOpacity(max(0.0, 1.0 - 4.0 * alpha))
        self._volume_opacity.setOpacity(max(0.0, (alpha - 0.25) / 0.75))
        if alpha > 0.25 and self._volume_wrap.isHidden():
            self._volume_wrap.show()
            self._volume_wrap.raise_()
        elif alpha <= 0.25:
            self._volume_wrap.hide()

    def _fade_volume_feedback(self, show: bool, *, immediate=False):
        target = float(show)
        if (not immediate and self._volume_animation.endValue() == target
                and self._volume_animation.state() == QAbstractAnimation.State.Running):
            return
        self._volume_animation.stop()
        start = self._volume_alpha
        if immediate or not self.cfg.animations or abs(target - start) < 1e-4:
            self._set_volume_alpha(target)
            return
        with QSignalBlocker(self._volume_animation):
            self._volume_animation.setCurrentTime(0)
            self._volume_animation.setDuration(100 if show else 500)
            self._volume_animation.setStartValue(start)
            self._volume_animation.setEndValue(target)
        self._volume_animation.start()

    def _build_transport_bar(self, root: QVBoxLayout):
        # Крайние кнопки совпадают с краями шкалы, центральная группа симметрична.
        transport = QHBoxLayout()
        transport.setSpacing(16)
        self.prev_btn = self._tool_btn("prev_file", 14, 38)
        self.prev_btn.clicked.connect(lambda: self.step(-1))

        self.play_btn = PlaybackButton()
        self.play_btn.setObjectName("AudioPlayBtn")
        f = theme.icon_font(15)
        if f is not None:
            self.play_btn.setFont(f)
        self.play_btn.setText(theme.icon("play"))
        self.play_btn.setFixedSize(48, 48)
        self.play_btn.setFocusPolicy(Qt.NoFocus)
        self.play_btn.clicked.connect(self.toggle_pause)

        self.next_btn = self._tool_btn("next_file", 14, 38)
        self.next_btn.clicked.connect(lambda: self.step(+1))

        self.repeat_btn = AudioVectorButton("repeat", fixed=(28, 28), parent=self)
        self.repeat_btn.set_state(self.repeat_mode)
        self.repeat_btn.setAccessibleName("Repeat: All")
        self.repeat_btn.clicked.connect(self._cycle_repeat)

        self.mute_btn = self._tool_btn("volume", 12.5, 28)
        self.mute_btn.clicked.connect(lambda: self._toggle_mute())
        self._volume_press = None
        self._volume_dragging = False
        self._volume_up_ts = 0.0
        transport.addWidget(self.repeat_btn)
        transport.addStretch(1)
        transport.addWidget(self.prev_btn)
        transport.addWidget(self.play_btn)
        transport.addWidget(self.next_btn)
        transport.addStretch(1)
        transport.addWidget(self.mute_btn)
        root.addLayout(transport)

    def _build_mini_bar(self, outer: QVBoxLayout):
        # Минималистичная компактная полоса (при сворачивании с Always on Top)
        self.mini_pane = MiniPlayerBar(self, single_row=self._system_frame)
        self.mini_pane.hide()
        self.mini_pane.minimize_clicked.connect(self.minimize_from_mini)
        self.mini_pane.restore_clicked.connect(self.exit_mini_mode)
        self.mini_pane.close_clicked.connect(self.close)
        self.mini_pane.prev_clicked.connect(lambda: self.step(-1))
        self.mini_pane.play_clicked.connect(self.toggle_pause)
        self.mini_pane.next_clicked.connect(lambda: self.step(+1))
        self.mini_pane.repeat_clicked.connect(self._cycle_repeat)
        self.mini_pane.seek_fraction_requested.connect(self._seek_fraction)
        self.mini_pane.scrub_started.connect(self._on_mini_scrub_start)
        self.mini_pane.scrub_finished.connect(self._on_mini_scrub_end)
        self.mini_pane.mute_clicked.connect(lambda: self._toggle_mute(show_feedback=False))
        self.mini_pane.volume_changed.connect(self._on_volume_slider)
        outer.addWidget(self.mini_pane)

    # --- пропорции встроенной очереди и сплиттера --------------------------
    def queue_width(self) -> int:
        """Вернуть сохранённую ширину панели очереди в допустимых границах."""
        try:
            w = int(self._settings.value("audio_queue_width", self.QUEUE_DEFAULT_WIDTH))
        except Exception:
            w = self.QUEUE_DEFAULT_WIDTH
        return max(self.QUEUE_MIN_WIDTH, min(self.QUEUE_MAX_WIDTH, w))

    def is_queue_open(self) -> bool:
        return bool(getattr(self, "_queue_open", True))

    def _load_queue_open(self) -> bool:
        raw = self._settings.value("audio_queue_open", True)
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        return str(raw).strip().lower() not in ("0", "false", "no", "off", "")

    def _min_window_size(self, queue_open: bool | None = None) -> tuple[int, int]:
        opened = self.is_queue_open() if queue_open is None else bool(queue_open)
        width = self.FULL_MIN_SIZE[0] if opened else self.PLAYER_MIN_WIDTH
        height = self.FULL_MIN_SIZE[1] if self.cfg.audio_large_cover else self.COVERLESS_MIN_HEIGHT
        return width, height

    def geometry_setting_key(self) -> str:
        return "audio_geometry" if self.cfg.audio_large_cover else "audio_coverless_geometry"

    def default_window_height(self) -> int:
        return 580 if self.cfg.audio_large_cover else self.COVERLESS_HEIGHT

    def toggle_queue(self):
        self.set_queue_open(not self.is_queue_open())

    def set_queue_open(self, opened: bool):
        opened = bool(opened)
        changed = opened != self.is_queue_open()
        self._queue_open = opened
        self._settings.setValue("audio_queue_open", opened)
        self._settings.sync()
        if hasattr(self, "queue_btn"):
            self.queue_btn.setChecked(opened)
            if self._system_frame:
                self.cover_queue.setChecked(opened)
        if not hasattr(self, "splitter") or not hasattr(self, "queue_panel"):
            return

        hw = self.splitter.handleWidth()
        if self._mini_mode:
            # Корректируем сохранённую полную геометрию, чтобы при выходе из мини-режима ширина совпала
            if changed and self._mini_saved_geometry is not None and not self._mini_was_maximized:
                qw = max(self.queue_panel.minimumWidth(), self.queue_width())
                g = QRect(self._mini_saved_geometry)
                if opened:
                    scr = self.screen() or QApplication.primaryScreen()
                    avail = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
                    nw = max(self.FULL_MIN_SIZE[0], min(avail.width(), g.width() + hw + qw))
                    nx = max(avail.left(), min(g.x(), avail.right() + 1 - nw))
                    g.setX(nx)
                    g.setWidth(nw)
                else:
                    g.setWidth(max(self.PLAYER_MIN_WIDTH, g.width() - (hw + qw)))
                self._mini_saved_geometry = g
            return

        if not opened and self.queue_panel.isVisible():
            self._persist_queue_width()
        self._persist_queue_state()

        sizes = self.splitter.sizes()
        cur_qw = sizes[1] if (len(sizes) >= 2 and self.queue_panel.isVisible() and sizes[1] > 0) else self.queue_width()
        if not changed and self.queue_panel.isVisible() == opened:
            return

        if self.isMaximized() or self.isFullScreen():
            self.queue_panel.setVisible(opened)
            self.setMinimumSize(*self._min_window_size(opened))
            if opened:
                self.restore_splitter_sizes()
            self._refresh_track_labels()
            self.update()
            return

        if opened:
            cur_g = QRect(self.geometry())
            cur_pw = max(self.PLAYER_MIN_WIDTH, cur_g.width())
            qw = max(self.queue_panel.minimumWidth(), self.queue_width())
            scr = self.screen() or QApplication.primaryScreen()
            avail = scr.availableGeometry() if scr is not None else QRect(0, 0, 1920, 1080)
            new_w = max(self.FULL_MIN_SIZE[0], min(avail.width(), cur_pw + hw + qw))
            nx = max(avail.left(), min(cur_g.x(), avail.right() + 1 - new_w))
            self.queue_panel.show()
            self.setMinimumSize(*self._min_window_size(True))
            if nx == cur_g.x():
                self.resize(new_w, cur_g.height())
            else:
                self.setGeometry(nx, cur_g.y(), new_w, cur_g.height())
            self.restore_splitter_sizes()
        else:
            cur_g = QRect(self.geometry())
            drop_w = hw + max(self.queue_panel.minimumWidth(), cur_qw)
            new_w = max(self.PLAYER_MIN_WIDTH, cur_g.width() - drop_w)
            self.queue_panel.hide()
            self.setMinimumSize(*self._min_window_size(False))
            self.resize(new_w, cur_g.height())

        self._refresh_track_labels()
        self.update()

    def restore_splitter_sizes(self):
        if not hasattr(self, "splitter") or self._mini_mode or not self.is_queue_open():
            return
        total = max(self.width(), self.FULL_MIN_SIZE[0])
        hw = self.splitter.handleWidth()
        pmin = self.player_pane.minimumWidth()
        qmin = self.queue_panel.minimumWidth()
        avail = max(qmin + pmin, total - hw)
        qw = max(qmin, min(self.queue_width(), avail - pmin))
        self.splitter.setSizes([avail - qw, qw])
        self._sync_splitter_handle()

    def _sync_splitter_handle(self) -> None:
        """Включать перетаскивание и подсветку разделителя только когда есть заметный запас ширины."""
        if not hasattr(self, "splitter") or not hasattr(self, "queue_panel"):
            return
        handle = self.splitter.handle(1)
        if handle is None:
            return
        if self._mini_mode or not self.is_queue_open():
            can_drag = False
        else:
            total = self.splitter.width() or self.width()
            slack = total - self.splitter.handleWidth() - self.player_pane.minimumWidth() - self.queue_panel.minimumWidth()
            can_drag = slack >= 16
        if handle.isEnabled() != can_drag:
            handle.setEnabled(can_drag)

    def _persist_queue_width(self):
        if not hasattr(self, "splitter") or self._mini_mode or not self.is_queue_open():
            return
        if not self.queue_panel.isVisible():
            return
        sizes = self.splitter.sizes()
        if len(sizes) >= 2 and sizes[1] >= self.QUEUE_MIN_WIDTH:
            self._settings.setValue("audio_queue_width", int(sizes[1]))
            self._settings.sync()

    def _on_splitter_moved(self, _pos: int, _index: int):
        self._queue_width_timer.start()
        self._layout_refresh_timer.start()
        self.update()

    # --- минималистичный режим -----------------------------------------------
    def showMinimized(self):
        super().showMinimized()

    def toggle_mini_mode(self):
        if self._mini_mode:
            self.exit_mini_mode()
        else:
            self.enter_mini_mode()

    def _apply_audio_output(self, *, reload: bool = True) -> None:
        from ..sound import apply_audio_output

        apply_audio_output(
            self.engine, self.cfg.audio_device, self.cfg.audio_exclusive, reload=reload,
        )

    def set_audio_device(self, device_id: str) -> None:
        from ..sound import AUTO_AUDIO_DEVICE

        dev = str(device_id or AUTO_AUDIO_DEVICE)
        self.cfg.set("audio_device", dev)
        self._apply_audio_output(reload=True)

    def set_audio_exclusive(self, enabled: bool) -> None:
        self.cfg.set("audio_exclusive", bool(enabled))
        self._apply_audio_output(reload=True)

    def _sync_live_bitrate_timer(self) -> None:
        want = (
            bool(self.cfg.audio_live_bitrate)
            and self.current_path is not None
            and not self._paused
            and not self._closing
        )
        if want:
            if not self._live_bitrate_timer.isActive():
                self._live_bitrate_timer.start()
        else:
            self._live_bitrate_timer.stop()

    def _apply_audio_settings(self):
        from ..marquee import set_marquee_fps

        set_marquee_fps(self.cfg.audio_marquee_fps)
        self._apply_cover_layout()
        self._audio_bindings = shortcuts.load(audio=True)
        self._shortcuts = self._build_shortcuts()
        self._apply_saved_playlists()
        self._apply_audio_output(reload=True)
        self.queue_panel.set_autohide_scrollbar(
            self.cfg.audio_autohide_scrollbar, animations=self.cfg.animations,
        )
        mode = self.cfg.audio_replaygain
        if self.replay.mode != mode:
            self.replay.select(self.current_path, self._upcoming_tracks(),
                               mode, queue=self.playlist.ordered_queue)
        title_marquee = bool(self.cfg.animations and self.cfg.audio_marquee)
        queue_marquee = bool(self.cfg.animations and self.cfg.audio_queue_marquee)
        self.title_lbl.set_marquee_enabled(title_marquee)
        self.mini_pane.title_lbl.set_marquee_enabled(title_marquee)
        self.queue_panel.set_marquee_enabled(queue_marquee)
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.restyle()
        self._refresh_track_labels()
        self._refresh_tech_label()
        self._sync_live_bitrate_timer()
        self._system_media_failed = False
        self._sync_system_media()

    def _saved_playlists(self):
        from .saved_playlists import SavedPlaylists

        return SavedPlaylists(self._settings)

    def _apply_saved_playlists(self):
        enabled = self.cfg.audio_saved_playlists
        if enabled and self._playlists_pane is None:
            from .saved_playlists import SavedPlaylistsPane

            self._playlists_pane = SavedPlaylistsPane(
                self._saved_playlists(),
                self.ordered_queue,
                self.queue_panel.playlist_preview,
                self._audio_menu,
                self.queue_panel,
                thumb_provider=self.queue_panel.playlist_preview_pixmap,
                tag_provider=self.cached_tags,
                current_path_provider=lambda: self.current_path,
                active_playlist_provider=lambda: self._active_saved_playlist,
                queue_export_paths=lambda: self.queue,
            )
            self._playlists_pane.play_requested.connect(self._start_saved_playlist)
            self._playlists_pane.track_requested.connect(
                lambda playlist_id, path: self._start_saved_playlist(playlist_id, resume=path, switch_tab=False)
            )
            self._playlists_pane.append_requested.connect(self._append_saved_playlist)
            self._playlists_pane.append_tracks_requested.connect(self._append_tracks_to_queue)
            self._playlists_pane.playlist_deleted.connect(self._on_saved_playlist_deleted)
        self.queue_panel.set_playlists_pane(self._playlists_pane, enabled)

    def _add_to_saved_playlist(self, paths):
        if self._playlists_pane is not None and self.cfg.audio_saved_playlists:
            self._playlists_pane.add_to_playlist(paths)

    def _populate_add_playlist_menu(self, parent_menu, paths):
        from .saved_playlists import _norm_key

        sub = self._audio_menu(parent=parent_menu)
        sub.setTitle("Add to playlist")
        store = self._saved_playlists()
        playlists = store.all()
        norm_targets = {_norm_key(p) for p in paths}
        for item in playlists:
            pid = item["id"]
            existing = {_norm_key(t) for t in item["tracks"]}
            already = bool(norm_targets) and norm_targets.issubset(existing)
            label = f"✓  {item['name']}" if already else item["name"]
            act = sub.addAction(label.replace("&", "&&"), lambda p=pid: self._add_paths_to_saved_playlist(p, paths))
            if already:
                act.setEnabled(False)
        if playlists:
            sub.addSeparator()
        sub.addAction("New playlist…", lambda: self._create_saved_playlist_from_paths(paths))
        parent_menu.addMenu(sub)

    def _add_paths_to_saved_playlist(self, playlist_id: str, paths):
        if self._playlists_pane is not None and self.cfg.audio_saved_playlists:
            self._playlists_pane._add_paths_to(playlist_id, paths)
        else:
            try:
                self._saved_playlists().update(playlist_id, add=paths)
            except OSError as exc:
                QMessageBox.warning(self, APP_NAME, str(exc))

    def _create_saved_playlist_from_paths(self, paths):
        if self._playlists_pane is not None and self.cfg.audio_saved_playlists:
            self._playlists_pane.create_with_tracks(paths)

    def _on_saved_playlist_deleted(self, playlist_id: str):
        if self._active_saved_playlist == playlist_id:
            self._active_saved_playlist = None
            if self._playlists_pane is not None:
                self._playlists_pane.set_playback_state()

    def _available_playlist_tracks(self, playlist_id):
        item = self._saved_playlists().get(playlist_id)
        if item is None:
            return []
        return [path for value in item["tracks"] if (path := Path(value)).is_file()]

    def _play_saved_playlist(
        self,
        playlist_id,
        shuffle=False,
        *,
        resume="",
        paused=False,
        switch_tab=False,
        restore_shuffled: bool = False,
    ):
        tracks = self._available_playlist_tracks(playlist_id)
        if not tracks:
            return False
        last = Path(resume) if resume else None
        if (
            self._active_saved_playlist == playlist_id
            and not shuffle
            and last is not None
            and self.playlist.ordered_queue == tracks
            and last in self.queue
        ):
            return self.play_index(self.queue.index(last), paused=paused, ensure_visible=False)
        start = tracks.index(last) if last in tracks else (random.randrange(len(tracks)) if shuffle else 0)
        self.playlist.shuffle_enabled = bool(shuffle)
        button = self.queue_panel.shuffle_btn
        blocked = button.blockSignals(True)
        button.setChecked(bool(shuffle))
        button.blockSignals(blocked)
        if switch_tab:
            self.queue_panel.show_queue()
        self.load_tracks(
            tracks,
            start,
            preserve_order=True,
            paused=paused,
            saved_playlist_id=playlist_id,
            restore_shuffled=restore_shuffled,
        )
        return True

    def _start_saved_playlist(self, playlist_id, shuffle=False, *, resume="", switch_tab=False):
        if not self._play_saved_playlist(playlist_id, shuffle, resume=resume, switch_tab=switch_tab):
            QMessageBox.information(self, APP_NAME, "This playlist has no available audio files.")

    def restore_saved_playlist(self):
        if not self.cfg.audio_saved_playlists:
            return False
        playlist_id, last = self._saved_playlists().resume()
        saved_shuffle = str(self._settings.value("audio_shuffle", "false")).lower() in ("true", "1")
        return bool(playlist_id and self._play_saved_playlist(
            playlist_id,
            shuffle=saved_shuffle,
            resume=last,
            paused=bool(self.cfg.audio_start_paused),
            restore_shuffled=True,
        ))

    def _append_tracks_to_queue(self, raw_paths):
        tracks = [p for value in raw_paths if (p := Path(value)).is_file()]
        if not tracks:
            return
        if not self.queue:
            self.load_tracks(tracks, preserve_order=True, paused=True)
            return
        added = self.playlist.append_tracks(tracks)
        if added:
            self._reset_removals()
            multi = len(self.queue) > 1
            self.prev_btn.setEnabled(multi or self.current_path is not None)
            self.next_btn.setEnabled(multi)
            self.mini_pane.set_nav_enabled(multi, has_track=self.current_path is not None)
            self._index_queue_tags(self.queue)
            self._sync_queue_sidebar(force_rebuild=True)

    def _append_saved_playlist(self, playlist_id):
        tracks = self._available_playlist_tracks(playlist_id)
        if not tracks:
            QMessageBox.information(self, APP_NAME, "This playlist has no available audio files.")
            return
        self._append_tracks_to_queue(tracks)

    def _sync_system_media(self):
        if self._closing:
            return
        if not self.cfg.audio_windows_media_controls:
            self._close_system_media()
            return
        if (self._system_media_failed or not self.isVisible()
                or QApplication.platformName() != "windows"):
            return
        try:
            if self._system_media is None:
                from ..winintegration.smtc import MediaControls

                self._system_media = MediaControls(self)
                self._system_media.command.connect(self._on_system_media_command)
            self._system_media.bind(int(self.winId()))
        except (AttributeError, ImportError, OSError, RuntimeError, TypeError):
            self._system_media_error()
            return
        self._publish_system_media()

    def _publish_system_media(self):
        if self._system_media is None:
            return
        path = self.current_path
        tags = self._tag_cache.get(path) if path is not None else None
        title = (tags.title if tags else "") or (path.stem if path is not None else "")
        cover = self.cover._image if path is not None and path == self._system_media_cover_path else None
        try:
            self._system_media.publish(
                path, title,
                tags.artist if tags else "", tags.album if tags else "",
                paused=self._paused, can_skip=len(self.queue) > 1, can_prev=path is not None, cover=cover,
            )
        except (AttributeError, OSError, RuntimeError, TypeError):
            self._system_media_error()

    def _system_media_error(self):
        self._system_media_failed = True
        log.warning("Windows media controls unavailable", exc_info=True)
        self._close_system_media()

    def _close_system_media(self):
        media, self._system_media = self._system_media, None
        if media is not None:
            try:
                media.close()
            except (OSError, RuntimeError):
                log.debug("Could not close Windows media controls", exc_info=True)
            media.deleteLater()

    def _on_system_media_command(self, command: str):
        if self._closing or self._system_media is None or self._tag_resume is not None:
            return
        if command in ("next", "previous"):
            self.step(1 if command == "next" else -1)
        elif command in ("play", "pause"):
            self._set_playback_paused(command == "pause")

    def _sync_taskbar_controls(self, *, ensure_hwnd: bool = False):
        if self._closing or sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        if self._taskbar is None:
            from ..winintegration.taskbar import TaskbarMediaControls

            self._taskbar = TaskbarMediaControls(self)
            self._taskbar.command.connect(self._on_taskbar_command)
        if ensure_hwnd and self.isVisible():
            self._taskbar.set_hwnd(int(self.winId()))
            self._sync_taskbar_state()
            self._taskbar.ensure_attached()

    def _sync_taskbar_state(self):
        tb = getattr(self, "_taskbar", None)
        if tb is None or self._closing:
            return
        has_track = bool(getattr(self, "queue", None)) and getattr(self, "current_path", None) is not None
        tb.update_state(
            paused=bool(getattr(self, "_paused", True)),
            has_track=has_track,
            can_skip=len(getattr(self, "queue", ())) > 1,
            muted=bool(getattr(self, "_muted", False)),
            **({"can_prev": True} if has_track and len(self.queue) == 1 else {}),
        )

    def _close_taskbar_controls(self):
        tb, self._taskbar = getattr(self, "_taskbar", None), None
        if tb is not None:
            try:
                tb.close()
            except (OSError, RuntimeError):
                log.debug("Could not close taskbar media controls", exc_info=True)
            tb.deleteLater()

    def _on_taskbar_command(self, command: str):
        if self._closing or self._tag_resume is not None:
            return
        if command in ("next", "previous"):
            self.step(1 if command == "next" else -1)
        elif command == "toggle_pause":
            self.toggle_pause()
        elif command == "toggle_mute":
            self._toggle_mute(show_feedback=False)

    def _apply_cover_layout(self):
        show = self.cfg.audio_large_cover
        previous = self._large_cover_visible
        if show == previous:
            return
        self._large_cover_visible = show
        if previous is not None:
            old_key = "audio_geometry" if previous else "audio_coverless_geometry"
            self._settings.setValue(old_key, self.compact_geometry())
        self.cover.setVisible(show)
        if self._system_frame:
            self.queue_btn.setVisible(not show)
            right = self._titlebar.compact_bar.width()
            if not show:
                right += self.queue_btn.width() + 6
            self._menu_slot.setFixedWidth(max(self.open_btn.width(), right))
            self._place_queue_handle()
        space_policy = QSizePolicy.Fixed if show else QSizePolicy.Expanding
        self._coverless_top_space.changeSize(0, 0, QSizePolicy.Minimum, space_policy)
        self._coverless_space.changeSize(0, 0, QSizePolicy.Minimum, space_policy)
        self.player_pane.layout().invalidate()
        self._cancel_volume_gesture(immediate=True)
        if not self._mini_mode:
            self.setMinimumSize(*self._min_window_size())
        if previous is not None:
            saved = self._settings.value(self.geometry_setting_key())
            height = saved.height() if isinstance(saved, QRect) and saved.isValid() else self.default_window_height()
            height = max(self._min_window_size()[1], height)
            if self._mini_mode and self._mini_saved_geometry is not None:
                self._mini_saved_geometry.setHeight(height)
            elif not self.isMaximized():
                self.resize(self.width(), height)

    def _upcoming_tracks(self):
        if self.repeat_mode == "one" or self.index < 0:
            return []
        paths = []
        for offset in range(1, min(3, len(self.queue))):
            i = self.index + offset
            if i >= len(self.queue) and self.repeat_mode != "all":
                break
            path = self.queue[i % len(self.queue)]
            if path != self._tag_write_path and path not in paths:
                paths.append(path)
        return paths

    def open_settings(self, *, keys=False):
        from ..settings_ui import SettingsDialog

        dlg = SettingsDialog(self.cfg, self, mode="audio")
        if keys:
            dlg.tab_group.button(1).click()
        accepted = dlg.exec()
        dlg.deleteLater()
        if accepted:
            self.apply_settings_change()

    def apply_settings_change(self) -> None:
        self._apply_audio_settings()
        if self.cfg.audio_glass:
            apply_backdrop(self, enabled=TRANSLUCENT, on_applied=self.update)
        else:
            self.backdrop = False
            apply_backdrop(self, enabled=False, on_applied=self.update)
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.restyle()
        self.update()
        self.mini_pane.update()
        if self.current_path is not None:
            self._request_tags_and_cover(self.current_path)

    def minimize_from_mini(self):
        """Свернуть плеер из мини-режима: выключить Always on Top и свернуть в панель задач."""
        if self.on_top:
            self.on_top = False
            apply_on_top(self, False, sync_titlebar=True)
        super().showMinimized()

    def enter_mini_mode(self):
        if self._mini_mode or self._closing:
            return
        self._mini_was_maximized = self.isMaximized()
        self._mini_saved_geometry = QRect(self.normalGeometry() if self._mini_was_maximized else self.geometry())
        self._persist_queue_width()
        self._persist_queue_state()
        self._scrubbing = False
        self._mini_mode = True
        self.unsetCursor()

        if self.isMaximized() or self.isFullScreen():
            self.showNormal()

        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            tb.set_suppressed(True)

        self.splitter.hide()
        self.mini_pane.show()
        self._sync_mini_from_current()

        if self._system_frame:
            mw = max(240, min(520, int(self._settings.value("audio_mini_width", 350, type=int))))
            mh = 66
            self.setMinimumSize(240, mh)
            self.setMaximumSize(520, mh)
        else:
            hint = self.mini_pane.sizeHint()
            mw = max(self.mini_pane.MINI_SIZE[0], hint.width())
            mh = max(self.mini_pane.MINI_SIZE[1], hint.height())
            self.setFixedSize(mw, mh)
        scr = self.screen() or QApplication.primaryScreen()
        avail = scr.availableGeometry()
        nx = max(avail.left(), min(self._mini_saved_geometry.x(), avail.right() + 1 - mw))
        ny = max(avail.top(), min(self._mini_saved_geometry.y(), avail.bottom() + 1 - mh))
        self.setGeometry(nx, ny, mw, mh)
        self._set_mini_caption(False)
        if self.on_top:
            apply_on_top(self, True)
        self.update()

    def exit_mini_mode(self):
        if not self._mini_mode or self._closing:
            return
        saved_g = QRect(self._mini_saved_geometry) if self._mini_saved_geometry is not None else QRect(500, 150, 680, 580)
        was_max = self._mini_was_maximized
        self._scrubbing = False
        self._mini_mode = False
        if self._system_frame:
            self._settings.setValue("audio_mini_width", self.width())
            self.mini_pane.cancel_scrub()

        self.mini_pane.hide()
        self.splitter.show()
        self.queue_panel.setVisible(self.is_queue_open())
        min_w, min_h = self._min_window_size()
        self.setMinimumSize(min_w, min_h)
        self.setMaximumSize(16777215, 16777215)
        self._set_mini_caption(True)

        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            tb.set_suppressed(False)

        if self.layout() is not None:
            self.layout().activate()
        if was_max:
            self.setGeometry(saved_g)
            self.showMaximized()
        else:
            scr = self.screen() or QApplication.primaryScreen()
            avail = scr.availableGeometry()
            w = max(min_w, saved_g.width())
            h = max(min_h, saved_g.height())
            nx = max(avail.left(), min(saved_g.x(), avail.right() + 1 - w))
            ny = max(avail.top(), min(saved_g.y(), avail.bottom() + 1 - h))
            self.setGeometry(nx, ny, w, h)
        if self.is_queue_open():
            self.restore_splitter_sizes()

        sync_titlebar_on_show(self, mini_mode=False)
        if self.on_top:
            apply_on_top(self, True)
        self._refresh_track_labels()
        self.update()

    def _sync_mini_from_current(self):
        self.mini_pane.set_paused(self._paused)
        self.mini_pane.set_nav_enabled(len(self.queue) > 1, has_track=self.current_path is not None)
        self.mini_pane.set_repeat_mode(self.repeat_mode, flash=False)
        vol = self._read_volume(self.vol.value())
        muted = bool(self.engine.get("mute", False))
        self.mini_pane.set_volume_state(vol, muted)
        if self.current_path is not None:
            tags = self._tag_cache.get(self.current_path)
            title = (tags.title if tags and tags.title else "") or self.current_path.stem
            self.mini_pane.set_title(title)
            self.mini_pane.cover.set_image(self.cover._image)
            pos = float(self.engine.get("time-pos", 0.0) or 0.0)
            self.mini_pane.set_progress(pos, self.duration)
        else:
            self.mini_pane.set_title("No audio loaded")
            self.mini_pane.cover.set_image(None)
            self.mini_pane.set_progress(0.0, 0.0)

    def _place_mini_after_drag(self):
        if not self._mini_mode or self._closing:
            return
        snap_compact_window(self)

    def _maximize_from_mini(self):
        if self._mini_mode and not self._closing:
            self._mini_was_maximized = True
            self.showNormal()
            self.exit_mini_mode()

    # --- окно, мышь и стеклянный фон ----------------------------------------
    def _apply_custom_frame_margins(self) -> None:
        """Задаёт _q_windowsCustomMargins до создания QWindowsWindow, чтобы клиентская область Qt совпадала с 1px рамкой Win32."""
        if not self._glass_frame_mode:
            return
        apply_custom_frame_margins(self, border_px=1)

    def _set_mini_caption(self, enabled: bool):
        """Переключить системную рамку на Windows без пересоздания HWND."""
        if self._system_frame or sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        try:
            hwnd = int(self.winId())
            if not hwnd:
                return
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            gwl_style = -16
            frame_style = 0x00C40000  # WS_CAPTION | WS_THICKFRAME
            style = user32.GetWindowLongW(wintypes.HWND(hwnd), gwl_style)
            if not enabled:
                desired = 0
            elif "--audio-native-frame" in sys.argv or not self._glass_frame_mode:
                desired = frame_style
            else:
                # Оставляем только WS_THICKFRAME без WS_CAPTION, чтобы при развороте/свороте Windows не рисовала ─ □ ✕
                desired = 0x00040000
            new_style = (style & ~frame_style) | desired
            if new_style != style:
                user32.SetWindowLongW(wintypes.HWND(hwnd), gwl_style, new_style)
            tb = getattr(self, "_titlebar", None)
            frameless = True if not enabled else (tb.frameless_active if tb is not None else True)
            refresh_window_frame(self, frameless)
            # На Windows 11 гарантируем отсутствие системной заливки заголовка (35 = DWMWA_COLOR_NONE),
            # чтобы верхняя половина мини-плеера не отличалась по цвету от нижней.
            if sys.getwindowsversion().build >= 22000:
                dwm = ctypes.windll.dwmapi
                no_caption_fill = ctypes.c_uint(0xFFFFFFFE)  # DWMWA_COLOR_NONE
                dwm.DwmSetWindowAttribute(
                    wintypes.HWND(hwnd), 35, ctypes.byref(no_caption_fill), ctypes.sizeof(no_caption_fill)
                )
        except Exception:
            pass

    def nativeEvent(self, event_type, message):
        mini = bool(getattr(self, "_mini_mode", False))
        is_win_msg = (
            sys.platform == "win32"
            and QApplication.platformName() == "windows"
            and bytes(event_type) == b"windows_generic_MSG"
        )
        if is_win_msg:
            from ctypes import wintypes

            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0214 and not mini:  # WM_SIZING
                if not self._live_resize and log.isEnabledFor(logging.DEBUG):
                    self._resize_trace = _ResizeTrace(int(msg.wParam), msg.hWnd)
                if self._resize_trace is not None:
                    self._resize_trace.steps += 1
                self._set_live_resize(True)
                # WMSZ_LEFT/TOP/TOPLEFT/TOPRIGHT/BOTTOMLEFT меняют начало окна.
                if self._resize_frame_pending and int(msg.wParam) in (1, 3, 4, 5, 7):
                    import ctypes

                    self._resize_frame_pending = False
                    # Отправляем отложенную отрисовку предыдущего размера до того,
                    # как Windows передвинет окно ещё раз. Остальные события не запускаем.
                    QApplication.sendPostedEvents(self, QEvent.UpdateRequest)
                    result = ctypes.windll.dwmapi.DwmFlush()
                    if self._resize_trace is not None and result == 0:
                        self._resize_trace.flushes += 1
            elif msg.message == 0x0047 and getattr(self, "_live_resize", False):  # WM_WINDOWPOSCHANGED
                self._resize_frame_pending = True
                if self._resize_trace is not None:
                    self._resize_trace.sample()
            elif msg.message == 0x0232:  # WM_EXITSIZEMOVE
                if self._resize_trace is not None:
                    self._resize_trace.report()
                    self._resize_trace = None
                elif not mini and log.isEnabledFor(logging.DEBUG):
                    log.debug("audio-resize end without WM_SIZING (move or unobserved resize)")
                self._set_live_resize(False)
                self._resize_frame_pending = False
            glass_frame = getattr(self, "_glass_frame_mode", True)
            if (not mini and glass_frame and msg.message == _WM_STYLECHANGING
                    and "--audio-native-frame" not in sys.argv and not self.isFullScreen()):
                _strip_caption_on_stylechanging(msg)
                return False, 0
            if (not mini and glass_frame and msg.message in (_WM_NCACTIVATE, _WM_NCCALCSIZE, _WM_NCHITTEST)
                    and "--audio-native-frame" not in sys.argv and not self.isFullScreen()):
                if msg.message == _WM_NCACTIVATE:
                    return handle_glass_nc_activate(msg)
                frame_event = _audio_frame_event(msg, self.devicePixelRatioF())
                if frame_event is not None:
                    return frame_event
            if mini and not self._system_frame and msg.message == _WM_STYLECHANGING and msg.lParam:
                import ctypes

                if ctypes.c_int32(int(msg.wParam)).value == -16:  # GWL_STYLE
                    class _STYLESTRUCT(ctypes.Structure):
                        _fields_ = [("styleOld", wintypes.DWORD), ("styleNew", wintypes.DWORD)]

                    st = _STYLESTRUCT.from_address(msg.lParam)
                    st.styleNew &= ~0x00C40000
                return False, 0
            if mini and not self._system_frame:
                if msg.message == 0x0112 and (int(msg.wParam) & 0xFFF0) == 0xF030:
                    QTimer.singleShot(0, self._maximize_from_mini)
                    return True, 0
                if msg.message == 0x0232:  # WM_EXITSIZEMOVE
                    QTimer.singleShot(0, self._place_mini_after_drag)
                nc = handle_frameless_nc_message(msg, allow_maximized_adjust=False)
                if nc is not None:
                    return nc
                if msg.message in (_WM_THEMECHANGED, _WM_DWMCOMPOSITIONCHANGED):
                    QTimer.singleShot(0, lambda: self._set_mini_caption(False) if getattr(self, "_mini_mode", False) else None)
                    return False, 0
                # В компактном мини-режиме считаем всю область клиентской, убирая рамки ресайза и нативные кнопки
                if msg.message == _WM_NCHITTEST:
                    return True, 1

        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            handled, res = tb.handle_native_event(event_type, message)
            if handled:
                return True, res
        taskbar = getattr(self, "_taskbar", None)
        if taskbar is not None:
            handled, res = taskbar.handle_native_event(event_type, message)
            if handled:
                return True, res
        return super().nativeEvent(event_type, message)

    def _ensure_window_app_id(self) -> None:
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            return
        hwnd = int(self.winId())
        if not hwnd or hwnd == self._identified_hwnd:
            return
        from ..winintegration.smtc import identify_audio_window

        if identify_audio_window(hwnd):
            self._identified_hwnd = hwnd

    def showEvent(self, e):
        self._ensure_window_app_id()
        super().showEvent(e)
        mini = bool(getattr(self, "_mini_mode", False))
        self._set_mini_caption(not mini)
        apply_backdrop(self, enabled=TRANSLUCENT and self.cfg.audio_glass, on_applied=self.update)
        from ..updater import schedule_update_check

        schedule_update_check(self, self.cfg)
        sync_titlebar_on_show(self, mini_mode=mini)
        if not mini:
            self.restore_splitter_sizes()
        if sys.platform == "win32" and QApplication.platformName() == "windows":
            self._sync_taskbar_controls(ensure_hwnd=True)
        if self.cfg.audio_windows_media_controls:
            QTimer.singleShot(0, self._sync_system_media)

    def event(self, e):
        if (e.type() == QEvent.WindowActivate and hasattr(self, "queue_panel")
                and self.queue and not self._closing):
            self._check_files()
        if e.type() == QEvent.WinIdChange:
            self._identified_hwnd = None
            self._ensure_window_app_id()
            if getattr(self, "_system_media", None) is not None:
                QTimer.singleShot(0, self._sync_system_media)
            if getattr(self, "_taskbar", None) is not None:
                QTimer.singleShot(0, lambda: self._sync_taskbar_controls(ensure_hwnd=True))
        elif e.type() in (QEvent.WindowDeactivate, QEvent.Hide) and hasattr(self, "mute_btn"):
            self._cancel_volume_gesture(immediate=True)
        return super().event(e)

    def changeEvent(self, e):
        super().changeEvent(e)
        if getattr(self, "_mini_mode", False) and e.type() == QEvent.WindowStateChange and not self.isMinimized():
            if self.isMaximized():
                QTimer.singleShot(0, self._maximize_from_mini)
            else:
                self._set_mini_caption(False)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._sync_splitter_handle()
        timer = getattr(self, "_layout_refresh_timer", None)
        if timer is not None and not self._mini_mode and not self._live_resize:
            timer.start()

    def _set_live_resize(self, active: bool) -> None:
        if self._live_resize == active:
            return
        self._live_resize = active
        if active:
            self._layout_refresh_timer.stop()
        else:
            self._layout_refresh_timer.start()

    def eventFilter(self, watched, e):
        if self._system_frame and e.type() == QEvent.Resize:
            if watched is self.cover:
                self._place_queue_handle()
            elif watched is self.tech_lbl:
                self._fit_tech_label()
        if (e.type() == QEvent.MouseButtonPress and e.button() == Qt.LeftButton
                and isinstance(watched, QWidget) and watched.window() is self
                and not self._closing and self.queue_panel.list.isVisible()):
            tracks = self.queue_panel.list
            if watched is tracks.viewport():
                if tracks.itemAt(e.position().toPoint()) is None:
                    tracks.clearSelection()
            elif (not tracks.isAncestorOf(watched) and watched is not tracks
                  and not isinstance(watched, (QToolButton, QLineEdit, QSlider))
                  and watched.childAt(e.position().toPoint()) is None):
                tracks.clearSelection()
        if e.type() == QEvent.KeyPress and isinstance(watched, QWidget) and watched.window() is self and not self._closing:
            if isinstance(watched, QLineEdit):
                name = key_name(e)
                is_text_chord = name in {
                    "Ctrl+a", "Ctrl+c", "Ctrl+v", "Ctrl+x", "Ctrl+z", "Ctrl+y",
                    "Ctrl+LEFT", "Ctrl+RIGHT", "Ctrl+BS", "Ctrl+DEL",
                }
                is_global_nav = bool(name) and (
                    e.modifiers() & (Qt.ControlModifier | Qt.AltModifier)
                    or Qt.Key_F1 <= e.key() <= Qt.Key_F12
                )
                if is_global_nav and not is_text_chord and self._run_audio_shortcut(e):
                    return True
            elif self._run_audio_shortcut(e):
                return True
        if watched is self.queue_panel.search and e.type() == QEvent.KeyPress and e.key() == Qt.Key_Escape:
            self.setFocus(Qt.ShortcutFocusReason)
            return True
        if watched is getattr(self, "vol", None):
            kind = e.type()
            if kind == QEvent.Wheel and self._wheel_volume(e.angleDelta().y()):
                e.accept()
                return True
            if kind == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
                self._hold_volume_feedback()
            elif kind == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
                if not self.vol.isSliderDown():
                    self._release_volume_slider()
            elif kind in (QEvent.Hide, QEvent.UngrabMouse) and self._volume_watch.isActive():
                self._cancel_volume_gesture()
            elif kind == QEvent.MouseMove and e.buttons() & Qt.LeftButton and not self.vol.isSliderDown():
                return True
        if watched is getattr(self, "mute_btn", None):
            if self._handle_volume_gesture(e):
                return True
        if watched is getattr(self, "title_lbl", None):
            kind = e.type()
            if kind in (QEvent.Hide, QEvent.UngrabMouse):
                self._title_press_pos = None
            elif not self.cfg.audio_large_cover and self.current_path is not None:
                if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and e.button() == Qt.LeftButton:
                    self._title_press_pos = e.position().toPoint()
                    return True
                if self._title_press_pos is not None:
                    if kind == QEvent.MouseMove and e.buttons() & Qt.LeftButton:
                        distance = (e.position().toPoint() - self._title_press_pos).manhattanLength()
                        if distance >= QApplication.startDragDistance():
                            self._title_press_pos = None
                            if not self.isFullScreen():
                                start_system_drag(self)
                        return True
                    if kind == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
                        self._title_press_pos = None
                        if watched.rect().contains(e.position().toPoint()):
                            self.locate_current_track()
                        return True
        return super().eventFilter(watched, e)

    def _handle_volume_gesture(self, e):
        kind = e.type()
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and e.button() == Qt.LeftButton:
            self._volume_hold.stop()
            x = float(e.globalPosition().x())
            self._volume_press = (x, x, float(self.vol.value()))
            self._volume_dragging = False
            self._volume_up_ts = 0.0
            self.mute_btn.setDown(True)
            self.mute_btn.grabMouse()
            self._volume_watch.start()
            return True
        if self._volume_press is None:
            return False
        if kind == QEvent.MouseMove:
            self._apply_volume_drag(float(e.globalPosition().x()))
            return True
        elif kind == QEvent.MouseButtonRelease and e.button() == Qt.LeftButton:
            was_dragging = self._volume_dragging
            if was_dragging:
                self._apply_volume_drag(float(e.globalPosition().x()))
            in_hit = self.mute_btn.rect().adjusted(-12, -12, 12, 12).contains(e.position().toPoint())
            self._cancel_volume_gesture(fade=was_dragging)
            if not was_dragging and in_hit:
                self.mute_btn.click()
            return True
        elif kind in (QEvent.Hide, QEvent.UngrabMouse):
            self._cancel_volume_gesture()
        return False

    def _apply_volume_drag(self, x: float):
        if self._volume_press is None:
            return
        start_x, last_x, level = self._volume_press
        if not self._volume_dragging:
            threshold = max(6, QApplication.startDragDistance())
            if abs(x - start_x) < threshold:
                return
            self._volume_dragging = True
            self.mute_btn.setDown(False)
            self._volume_hold.stop()
            if not self._scrubbing:
                self._fade_volume_feedback(True, immediate=True)
            # Начинаем отсчёт изменения громкости с точки порога, без скачка
            self._volume_press = (start_x, x, level)
            return
        dx = x - last_x
        # Храним дробный шаг и обрезаем его на границах, чтобы обратное
        # движение начиналось сразу, даже если курсор вышел далеко за шкалу.
        level = max(0.0, min(100.0, level + dx * 100 / 160))
        self._volume_press = (start_x, x, level)
        volume = round(level)
        if volume != self.vol.value() or (volume > 0 and self._muted):
            self._on_volume_slider(volume)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and not self.isFullScreen():
            start_system_drag(self)
            e.accept()
            return
        super().mousePressEvent(e)

    def wheelEvent(self, e):
        if (not self._mini_mode and hasattr(self, "queue_panel")
                and self.queue_panel.isVisible()):
            qp_pos = self.queue_panel.mapFrom(self, e.position().toPoint())
            if self.queue_panel.rect().contains(qp_pos):
                super().wheelEvent(e)
                return
        if self._wheel_volume(e.angleDelta().y()):
            e.accept()
            return
        super().wheelEvent(e)

    def _wheel_volume(self, delta: int) -> bool:
        if not delta:
            return False
        step = self.cfg.wheel_volume_step * (1 if delta > 0 else -1)
        self._on_volume_slider(self.vol.value() + step)
        if not self._mini_mode and not self._scrubbing:
            self._fade_volume_feedback(True)
            if not self._volume_watch.isActive():
                self._volume_hold.start()
        return True

    def closeEvent(self, e):
        if self._tag_write_path is not None:
            self._close_after_tag_write = True
            QToolTip.showText(self.mapToGlobal(self.rect().center()),
                              "Saving audio tags. The window will close when finished.", self)
            e.ignore()
            return
        self._closing = True
        if self._system_frame and self._mini_mode:
            self._settings.setValue("audio_mini_width", self.width())
        QApplication.instance().removeEventFilter(self)
        self._cancel_volume_gesture(immediate=True)
        self._close_system_media()
        self._close_taskbar_controls()
        vol = self._read_volume(self.vol.value())
        if 0 <= vol <= 100:
            self._settings.setValue("volume", vol)
        self._persist_queue_width()
        self._persist_queue_state()
        self._queue_width_timer.stop()
        self._layout_refresh_timer.stop()
        if self._playlists_pane is not None:
            self._playlists_pane.shutdown()
        self.queue_panel.shutdown_thumbs()
        if (self.current_path is not None and getattr(self.cfg, "audio_resume_playback", False)
                and self._pending_track_load is None
                and self._same_track_path(self.engine.get("path", None), self.current_path)):
            from ..window.queue_store import save_last_position

            cur_pos = self.engine.get("time-pos", None)
            save_last_position(self._settings, "audio", self.current_path, cur_pos, self.duration)
        self.playlist.remember_current_track()
        self.queue_panel._delegate.sync()
        self.playlist.shutdown()
        self._track_load_timer.stop()
        self._pending_track_load = None
        self.replay.reset()
        self.engine.terminate()
        super().closeEvent(e)
        self.closing.emit(self)

    def compact_geometry(self) -> QRect:
        """Вернуть геометрию полного плеера (даже если закрыт в мини-режиме) для сохранения."""
        if self._mini_mode and self._mini_saved_geometry is not None and self._mini_saved_geometry.isValid():
            return self._mini_saved_geometry
        return self.normalGeometry() if self.isMaximized() else self.geometry()

    def _meta_max_widths(self) -> tuple[int, int]:
        qw = self.queue_width() if self.is_queue_open() else 0
        pane_w = (
            self.player_pane.width()
            if hasattr(self, "player_pane") and self.player_pane.width() > 0
            else max(self.width() - qw, self.PLAYER_MIN_WIDTH)
        )
        return max(pane_w - 96, 140), max(pane_w - 44, 180)

    def _subtitle_text(self, tags: AudioTags, path: Path) -> str:
        parts = [tags.artist, tags.album] if self.cfg.audio_show_album else [tags.artist]
        return "  ·  ".join(x for x in parts if x) or path.name

    def _refresh_track_labels(self):
        title_w, artist_w = self._meta_max_widths()
        self.title_lbl.set_max_text_width(title_w)
        if self.current_path is None:
            return
        tags = self._tag_cache.get(self.current_path)
        if tags is None:
            return
        self.title_lbl.setText(tags.title or self.current_path.stem)
        self.artist_lbl.setText(self._elide(self.artist_lbl, self._subtitle_text(tags, self.current_path), artist_w))

    def _ensure_bg_cache(self) -> QPixmap | None:
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return None
        dpr = max(1.0, float(self.devicePixelRatioF()))
        glass_on = bool(TRANSLUCENT and self.cfg.audio_glass and self.backdrop)
        translucent_glass = bool(
            TRANSLUCENT and self.cfg.audio_glass and self.testAttribute(Qt.WA_TranslucentBackground)
        )
        pane = (
            QRect(self.player_pane.mapTo(self, QPoint(0, 0)), self.player_pane.size())
            if not self._mini_mode and hasattr(self, "player_pane") and self.player_pane.width() > 0
            else self.rect()
        )
        key = (
            w,
            h,
            round(dpr, 3),
            self._mini_mode,
            glass_on,
            translucent_glass,
            self.cfg.audio_tint_alpha,
            pane.x(),
            pane.y(),
            pane.width(),
            pane.height(),
            self._accent.rgba(),
        )
        if self._bg_cache is not None and self._bg_cache_key == key:
            return self._bg_cache

        pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        bp = QPainter(pm)
        bp.setRenderHint(QPainter.Antialiasing)
        bp.setCompositionMode(QPainter.CompositionMode_Source)
        if self._mini_mode:
            if glass_on:
                bp.fillRect(self.rect(), theme.tint_color(0.55, tint_alpha=self.cfg.audio_tint_alpha))
            elif translucent_glass:
                bg = QColor(theme.SURFACE)
                bg.setAlphaF(0.76)
                bp.fillRect(self.rect(), bg)
            else:
                bp.fillRect(self.rect(), QColor(theme.SURFACE))
        elif translucent_glass:
            bp.fillRect(self.rect(), theme.tint_color(1.0, tint_alpha=self.cfg.audio_tint_alpha))
        else:
            bp.fillRect(self.rect(), QColor(theme.SURFACE))
        bp.setCompositionMode(QPainter.CompositionMode_SourceOver)

        glow = QRadialGradient(
            pane.center().x(),
            pane.top() + pane.height() * 0.34,
            max(pane.width(), pane.height()) * 0.7,
        )
        c1 = QColor(self._accent)
        c1.setAlpha(44 if self._mini_mode else 72)
        c0 = QColor(self._accent)
        c0.setAlpha(0)
        glow.setColorAt(0.0, c1)
        glow.setColorAt(1.0, c0)
        bp.fillRect(self.rect(), glow)
        bp.end()
        self._bg_cache = pm
        self._bg_cache_key = key
        return pm

    def paintEvent(self, e):
        if self._resize_trace is not None:
            self._resize_trace.paints += 1
        pm = self._ensure_bg_cache()
        if pm is None:
            return
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.drawPixmap(0, 0, pm)
        p.end()

    # --- очередь, перемешивание и поиск -------------------------------------
    def _set_paused_ui(self, paused: bool):
        self._paused = bool(paused)
        self.play_btn.setText(theme.icon("play" if self._paused else "pause"))
        if hasattr(self, "mini_pane"):
            self.mini_pane.set_paused(self._paused)
        if hasattr(self, "_live_bitrate_timer"):
            self._sync_live_bitrate_timer()
        self._publish_system_media()
        self._sync_taskbar_state()

    def _read_volume(self, fallback: int = 80) -> int:
        # Не используем `or fallback`, потому что громкость 0 — валидное значение
        raw = self.engine.get("volume", None)
        if raw is None:
            return max(0, min(100, int(fallback)))
        return max(0, min(100, int(round(float(raw)))))

    def _sync_volume_ui(self, vol: int, muted: bool):
        if self.vol.value() != vol:
            blocked = self.vol.blockSignals(True)
            self.vol.setValue(vol)
            self.vol.blockSignals(blocked)
        self._volume_caption.setText("Muted" if muted else "Volume")
        self._volume_percent.setText(f"{vol}%")
        self.mute_btn.setText(theme.icon("mute" if muted or vol == 0 else "volume"))
        if hasattr(self, "mini_pane"):
            self.mini_pane.set_volume_state(vol, muted)
        self._sync_taskbar_state()

    def _toggle_mute(self, *, show_feedback: bool = True):
        new_muted = not self._muted
        self._muted = new_muted
        self._sync_volume_ui(self.vol.value(), new_muted)
        self.engine.set("mute", new_muted)
        if show_feedback and not self._mini_mode and not self._scrubbing:
            self._fade_volume_feedback(True)
            if not self._volume_watch.isActive():
                self._volume_hold.start()

    def _on_volume_slider(self, vol: int):
        v = max(0, min(100, int(vol)))
        if v > 0 and self._muted:
            self._muted = False
            self.engine.set("mute", False)
        self._sync_volume_ui(v, self._muted)
        self.engine.set("volume", v)

    def _queue_source_key(self) -> str:
        if self._active_saved_playlist:
            return f"saved:{self._active_saved_playlist}"
        if self.playlist._playlist_file is not None:
            return f"m3u:{os.path.normcase(str(self.playlist._playlist_file))}"
        if self.playlist._playlist_folder is not None:
            return f"dir:{os.path.normcase(str(self.playlist._playlist_folder))}"
        return ""

    def _persist_queue_state(self) -> None:
        import json

        self._settings.setValue("audio_shuffle", bool(self.shuffle_enabled))
        src = self._queue_source_key()
        if self.shuffle_enabled and self.queue and src:
            self._settings.setValue("audio_shuffle_source", src)
            self._settings.setValue(
                "audio_shuffle_queue",
                json.dumps([str(p) for p in self.queue], ensure_ascii=False),
            )
        elif not self.shuffle_enabled:
            self._settings.remove("audio_shuffle_source")
            self._settings.remove("audio_shuffle_queue")

    def _try_restore_shuffled_queue(self, target_track: Path | None) -> int | None:
        import json

        src = self._queue_source_key()
        if not (self.playlist.shuffle_enabled and src and self.playlist.ordered_queue):
            return None
        if str(self._settings.value("audio_shuffle_source", "")) != src:
            return None
        raw = self._settings.value("audio_shuffle_queue", "")
        if not isinstance(raw, str) or not raw:
            return None
        try:
            saved_paths = json.loads(raw)
        except (ValueError, TypeError):
            return None
        if not isinstance(saved_paths, list) or not saved_paths:
            return None
        by_key = {os.path.normcase(str(p.resolve())): p for p in self.playlist.ordered_queue}
        restored: list[Path] = []
        seen: set[str] = set()
        for item in saved_paths:
            if not isinstance(item, str) or not item:
                continue
            key = os.path.normcase(str(Path(item).resolve()))
            if key in by_key and key not in seen:
                seen.add(key)
                restored.append(by_key[key])
        if not restored:
            return None
        for p in self.playlist.ordered_queue:
            key = os.path.normcase(str(p.resolve()))
            if key not in seen:
                seen.add(key)
                restored.append(p)
        self.playlist.queue = restored
        if target_track is not None:
            tkey = os.path.normcase(str(target_track.resolve()))
            for idx, p in enumerate(restored):
                if os.path.normcase(str(p.resolve())) == tkey:
                    return idx
        return 0

    def load_tracks(
        self,
        tracks: list[Path],
        start_index: int = 0,
        *,
        preserve_order: bool = False,
        paused: bool = False,
        saved_playlist_id: str | None = None,
        playlist_file: Path | None = None,
        playlist_folder: Path | None = None,
        restore_shuffled: bool = False,
    ):
        self._back_tracks.clear()
        self._forward_tracks.clear()
        self._reset_removals()
        self.queue_panel.list.clearSelection()
        self.queue_panel.missing_paths.clear()
        self._active_saved_playlist = saved_playlist_id
        if saved_playlist_id is None and self.cfg.audio_saved_playlists:
            self._saved_playlists().remember(None)
        target_track = tracks[start_index] if 0 <= start_index < len(tracks) else None
        chosen = self.playlist.load_tracks(tracks, start_index, preserve_order=preserve_order,
                                           playlist_file=playlist_file, playlist_folder=playlist_folder)
        if restore_shuffled and self.playlist.shuffle_enabled:
            restored_idx = self._try_restore_shuffled_queue(target_track)
            if restored_idx is not None:
                chosen = restored_idx
        self._persist_queue_state()
        if hasattr(self, "queue_panel"):
            self.queue_panel.clear_thumbs()
            self.queue_panel.set_reorder_enabled(True)
            if self.queue_panel.search.text():
                self.queue_panel.search.blockSignals(True)
                self.queue_panel.search.clear()
                self.queue_panel.search.blockSignals(False)
        if chosen >= 0:
            self._index_queue_tags(self.playlist.ordered_queue)
            if self._play_first_available(range(chosen, len(self.queue)), paused=paused):
                return
            if self._play_first_available(range(chosen), paused=paused):
                return
        self._clear_loaded_track()

    def _toggle_shuffle(self, on: bool):
        was_empty = self.current_path is None
        self._reset_removals()
        self.playlist.toggle_shuffle(on)
        self._persist_queue_state()
        if hasattr(self, "queue_panel"):
            self.queue_panel.set_reorder_enabled(True)
        multi = len(self.queue) > 1
        self.prev_btn.setEnabled(multi or self.current_path is not None)
        self.next_btn.setEnabled(multi)
        self.mini_pane.set_nav_enabled(multi, has_track=self.current_path is not None)
        if not on and was_empty and self.queue:
            self._sync_queue_sidebar(force_rebuild=True, ensure_visible=True)
            self._play_first_available(range(len(self.queue)), paused=True)
            return
        self._sync_queue_sidebar(force_rebuild=True, ensure_visible=True)

    def _sync_queue_sidebar(self, *, ensure_visible: bool = False, force_rebuild: bool = False):
        self._publish_system_media()
        self._sync_taskbar_state()
        if self.replay.current == self.current_path and self.current_path is not None:
            self.replay.update_following(self._upcoming_tracks(), queue=self.playlist.ordered_queue)
        if hasattr(self, "queue_panel"):
            self.queue_panel.set_data(
                self.queue,
                self.index,
                self._tag_cache,
                ensure_visible=ensure_visible,
                force_rebuild=force_rebuild,
            )
        if self._playlists_pane is not None:
            self._playlists_pane.set_playback_state()

    def _on_queue_reordered(self, order: list[int]):
        """Применить новый порядок треков после перетаскивания."""
        self._reset_removals()
        self.playlist.reorder_from_indices(order)
        self._persist_queue_state()
        self._sync_queue_sidebar(force_rebuild=True)

    def move_in_default_order(self, queue_idx: int, *, target_pos: int | None = None, delta: int | None = None):
        """Переместить трек в дефолтном порядке (до шафла) и сохранить на диск."""
        if self.playlist.move_in_default_order(queue_idx, target_pos=target_pos, delta=delta):
            self._reset_removals()
            self._sync_queue_sidebar(force_rebuild=True)

    def play_next_in_queue(self, queue_idx: int):
        self._play_next_many([queue_idx])

    def _play_next_many(self, indices):
        if self.playlist.play_next_many(indices):
            self.queue_panel.list.clearSelection()
            self._reset_removals()
            self._forward_tracks.clear()
            self._persist_queue_state()
            self._sync_queue_sidebar(force_rebuild=True)

    def _reset_removals(self):
        self._undo_queue.clear()
        self._undo_notice.hide()

    def _undo_removal(self):
        if not self._undo_queue:
            return
        self._undo_notice.hide()
        current = self.current_path
        pl = self.playlist
        pl.queue, pl.ordered_queue, old, active = self._undo_queue.pop()
        self._active_saved_playlist = active
        if active and self.cfg.audio_saved_playlists:
            self._saved_playlists().remember(active, current or old)
        self._persist_queue_state()
        self._index_queue_tags(pl.queue)
        if current in pl.queue:
            pl.index = pl.queue.index(current)
            multi = len(pl.queue) > 1
            self.prev_btn.setEnabled(True)
            self.next_btn.setEnabled(multi)
            self.mini_pane.set_nav_enabled(multi, has_track=True)
            self._sync_queue_sidebar(force_rebuild=True)
        elif old not in pl.queue or not self.play_index(pl.queue.index(old), paused=True):
            self._clear_loaded_track()

    def remove_from_queue(self, queue_idx: int):
        self._remove_many([queue_idx])

    def _remove_many(self, indices):
        rows = sorted({i for i in indices if 0 <= i < len(self.queue)}, reverse=True)
        if not rows:
            return
        self.queue_panel.list.clearSelection()
        self._undo_queue.append((list(self.queue), list(self._ordered_queue),
                                 self.current_path, self._active_saved_playlist))
        _, was_current = self.playlist.remove_rows(rows)
        self._persist_queue_state()
        notice = self._undo_notice
        notice.setText(("Track removed" if len(rows) == 1 else f"{len(rows)} tracks removed") + "    Undo")
        notice.adjustSize()
        notice.move(max(0, (self.width() - notice.width()) // 2), max(0, self.height() - notice.height() - 12))
        notice.show()
        notice.raise_()
        self._notice_timer.start()
        if not self.queue:
            self._active_saved_playlist = None
            if self.cfg.audio_saved_playlists:
                self._saved_playlists().remember(None)
            self._clear_loaded_track()
            return
        multi = len(self.queue) > 1
        self.prev_btn.setEnabled(multi or self.current_path is not None)
        self.next_btn.setEnabled(multi)
        self.mini_pane.set_nav_enabled(multi, has_track=self.current_path is not None)
        if was_current:
            indices = ((self.index + offset) % len(self.queue) for offset in range(len(self.queue)))
            if not self._play_first_available(indices, paused=self._paused):
                self._clear_loaded_track()
        else:
            self._sync_queue_sidebar(force_rebuild=True)

    def _clear_loaded_track(self):
        self.playlist.clear_current_track()
        self._pending_track_load = self._pending_restore = None
        self._track_load_timer.stop()
        self.replay.reset()
        self.engine.cmd("stop")
        self.duration = 0.0
        self.seek.setRange(0, 0)
        self._update_time_labels(0.0)
        self.tags_btn.setEnabled(False)
        self.prev_btn.setEnabled(bool(self.queue))
        self.next_btn.setEnabled(bool(self.queue))
        self.title_lbl.setText("No audio loaded")
        self.artist_lbl.setText("")
        self.tech_lbl.setToolTip("")
        self.tech_lbl.setText("")
        self._system_media_cover_path = None
        self._set_cover_accent(self.cover.set_cover(None))
        self._set_paused_ui(True)
        self.setWindowTitle("Audio")
        self._sync_mini_from_current()
        self._sync_queue_sidebar(force_rebuild=True)

    def _show_queue_item_menu(self, queue_idx: int, global_pos: QPoint):
        if not (0 <= queue_idx < len(self.queue)):
            return
        m = self._audio_menu()
        path = self.queue[queue_idx]
        selected = self._selected_rows()
        rows = selected if queue_idx in selected else [queue_idx]
        paths = [self.queue[i] for i in rows]
        if len(rows) > 1:
            m.triggered.connect(lambda _action: self.queue_panel.list.clearSelection())
        snapshot = tuple(self.queue)

        def apply_to_track(action, **kwargs):
            if tuple(self.queue) == snapshot:
                action(queue_idx, **kwargs)

        def apply_many(action):
            if tuple(self.queue) == snapshot:
                action(rows)

        act = m.addAction("Play Next", lambda: apply_many(self._play_next_many))
        act.setEnabled(self.index >= 0 and any(i not in (self.index, self.index + 1) for i in rows))
        if self.cfg.audio_saved_playlists:
            self._populate_add_playlist_menu(m, paths)
        m.addSeparator()
        available = path.is_file()
        if len(rows) == 1:
            m.addAction("Show in Explorer", lambda: reveal_in_explorer(path)).setEnabled(available)
            m.addAction("Edit Tags", lambda: self.open_tag_editor(path=path)).setEnabled(
                available and self._tag_write_path is None)
        m.addAction("Copy File Path" if len(rows) == 1 else "Copy File Paths",
                    lambda: QApplication.clipboard().setText("\n".join(map(str, paths))))
        m.addSeparator()
        if not self.shuffle_enabled and len(rows) == 1:
            if path not in self._ordered_queue:
                return
            ord_pos = self._ordered_queue.index(path)
            last_pos = len(self._ordered_queue) - 1
            act_top = m.addAction("Move to Top", lambda: apply_to_track(self.move_in_default_order, target_pos=0))
            act_top.setEnabled(ord_pos > 0)
            act_up = m.addAction("Move Up", lambda: apply_to_track(self.move_in_default_order, delta=-1))
            act_up.setEnabled(ord_pos > 0)
            m.addSeparator()
            act_down = m.addAction("Move Down", lambda: apply_to_track(self.move_in_default_order, delta=+1))
            act_down.setEnabled(ord_pos < last_pos)
            act_bot = m.addAction("Move to Bottom", lambda: apply_to_track(self.move_in_default_order, target_pos=-1))
            act_bot.setEnabled(ord_pos < last_pos)
            m.addSeparator()
        m.addAction("Remove from Queue", lambda: apply_many(self._remove_many))
        if self.queue_panel.missing_paths.intersection(self.queue) or not available:
            m.addAction("Remove Unavailable Tracks", self._remove_unavailable)
        m.exec(global_pos)
        from shiboken6 import isValid

        if isValid(m):
            m.deleteLater()

    def _selected_rows(self):
        return sorted(it.data(ROLE_INDEX) for it in self.queue_panel.list.selectedItems())

    def _remove_unavailable(self):
        self._check_files(remove=True)

    def _check_files(self, *, remove=False):
        self._file_check += 1
        token = self._file_check
        paths = tuple(self.queue)

        def ready(missing):
            if (not remove and token != self._file_check) or tuple(self.queue) != paths:
                return
            if not remove and missing == self.queue_panel.missing_paths:
                return
            self.queue_panel.missing_paths = missing
            if remove and missing:
                self._remove_many([i for i, p in enumerate(paths) if p in missing])
            else:
                self._sync_queue_sidebar()

        self.playlist.check_files(paths, ready, explicit=remove)

    def _on_queue_tags_indexed(self):
        if not self._closing and hasattr(self, "queue_panel") and self.queue_panel.isVisible():
            self._sync_queue_sidebar()
        if not self._closing and self._playlists_pane is not None:
            self._playlists_pane.on_tags_updated()

    def _index_queue_tags(self, paths: list[Path]):
        """Быстро проиндексировать только текстовые теги всей очереди в фоне (0 байт картинок в кэше)."""
        self._check_files()
        self.playlist.index_queue_tags(paths, on_ready=self._on_queue_tags_indexed)

    def play_index(self, idx: int, *, start: float | None = None, paused: bool = False, ensure_visible: bool = True, navigating=False) -> bool:
        if not (0 <= idx < len(self.queue)) or not self.queue[idx].is_file():
            return False
        if self._tag_resume is not None and self.queue[idx] == self._tag_write_path:
            return False
        previous = self.current_path
        p = self.playlist.select_index(idx)
        if p is None:
            return False
        if previous is not None and previous != p and not navigating and previous in self.queue:
            self._back_tracks.append(previous)
            self._forward_tracks.clear()
        self._restart_until = 0.0
        if self.cfg.audio_saved_playlists and self._active_saved_playlist:
            from .saved_playlists import _norm_key

            store = self._saved_playlists()
            active_item = store.get(self._active_saved_playlist)
            if active_item is not None and _norm_key(p) in {_norm_key(t) for t in active_item["tracks"]}:
                store.remember(self._active_saved_playlist, p)
        self.replay.discard_track()
        self._scrubbing = False
        self._pending_restore = None
        if hasattr(self, "mini_pane") and hasattr(self.mini_pane, "cover"):
            self.mini_pane.cancel_scrub()
        self.duration = 0.0
        self.seek.setRange(0, 0)
        self.time_l.setText("0:00")
        self.time_r.setText("0:00")
        self.tags_btn.setEnabled(True)
        multi = len(self.queue) > 1
        self.prev_btn.setEnabled(multi or self.current_path is not None)
        self.next_btn.setEnabled(multi)
        self.mini_pane.set_nav_enabled(multi, has_track=self.current_path is not None)
        self.mini_pane.set_progress(0.0, 0.0)
        self._set_track_caption(p.stem)
        self.mini_pane.set_title(p.stem)
        self._set_paused_ui(paused)
        self._sync_queue_sidebar(ensure_visible=ensure_visible)
        if start is None and getattr(self, "_startup_resume_eligible", False):
            self._startup_resume_eligible = False
            if getattr(self.cfg, "audio_resume_playback", False):
                from ..window.queue_store import load_last_position

                saved = load_last_position(self._settings, "audio", p)
                if saved > 0.0:
                    start = saved
        else:
            self._startup_resume_eligible = False
        now = time.monotonic()
        if now - self._last_track_switch_ts >= 0.09 and not self._track_load_timer.isActive():
            self._last_track_switch_ts = now
            self._commit_track_load(p, start=start, paused=paused)
        else:
            self._last_track_switch_ts = now
            self._pending_track_load = (p, start, paused)
            self._track_load_timer.start()
        return True

    def _flush_track_load(self):
        pending, self._pending_track_load = self._pending_track_load, None
        if pending is None or self._closing:
            return
        p, start, paused = pending
        self._commit_track_load(p, start=start, paused=paused)

    def _commit_track_load(self, p: Path, *, start: float | None = None, paused: bool = False):
        if self._closing:
            return
        self._request_tags_and_cover(p)
        def load():
            if not self._closing and self.current_path == p:
                self.engine.load_file(p, start=start, paused=paused)

        if self.cfg.audio_replaygain != "no" and self.engine.get("path"):
            self.engine.cmd("stop")
        self.replay.select(p, self._upcoming_tracks(), self.cfg.audio_replaygain, load,
                           queue=self.playlist.ordered_queue)

    def step(self, delta: int):
        if delta < 0 and self.current_path is not None and self._pending_track_load is None:
            now = time.monotonic()
            if len(self.queue) == 1 or (self.seek.value() >= 3000 and now >= self._restart_until):
                self._restart_until = now + 0.6
                self.engine.seek_to(0.0)
                self._on_prop("time-pos", 0.0)
                return
        source, target = self._back_tracks, self._forward_tracks
        if delta > 0:
            source, target = target, source
        current = self.current_path
        while source:
            path = source.pop()
            if path != current and path in self.queue and self.play_index(
                    self.queue.index(path), paused=self._paused, navigating=True):
                if current is not None:
                    target.append(current)
                return
        nxt = self.playlist.step_index(delta)
        if nxt is not None:
            direction = 1 if delta >= 0 else -1
            indices = ((nxt + offset * direction) % len(self.queue) for offset in range(len(self.queue)))
            for idx in indices:
                if self.play_index(idx, paused=self._paused, navigating=True):
                    if current is not None and current != self.current_path:
                        target.append(current)
                    break

    def _play_first_available(self, indices, *, paused: bool = False) -> bool:
        return any(self.play_index(idx, paused=paused) for idx in indices)

    # --- чтение обложки и тегов в фоне -------------------------------------
    def _request_tags_and_cover(self, path: Path):
        allow_folder = bool(self.cfg.audio_folder_cover)
        preview_only = not bool(self.cfg.audio_large_cover)
        p_key = thumb_cache_key(path, THUMB_DECODE_PX)

        def _prepare(tags: AudioTags):
            cover_bytes = tags.cover_bytes
            if tags.cover_from_folder and not allow_folder:
                cover_bytes = None
            img = decode_cover_image(cover_bytes, max_side=96 if preview_only else 1024)
            accent = sample_cover_accent(img)
            thumb = square_thumb_image(img, THUMB_DECODE_PX) if not img.isNull() else None
            if thumb is not None and not thumb.isNull() and not tags.cover_from_folder:
                save_cached_thumb(path, THUMB_DECODE_PX, thumb, expected_key=p_key)
            return img, accent, thumb

        self.playlist.request_tags_and_cover(
            path,
            on_loaded=self._apply_tags_to_ui,
            transform=_prepare,
        )

    def _apply_tags_to_ui(self, path: Path, tags: AudioTags, prepared=None):
        cover_bytes = tags.cover_bytes
        from_folder = tags.cover_from_folder
        if from_folder and not self.cfg.audio_folder_cover:
            cover_bytes = None
            from_folder = False
        decoded_img, precomputed_accent, precomputed_thumb = (
            prepared if prepared is not None else (None, None, None)
        )
        img = self.cover.set_cover(cover_bytes, from_folder=from_folder,
                                   preview_only=not self.cfg.audio_large_cover,
                                   decoded_image=decoded_img)
        self._system_media_cover_path = path
        self.mini_pane.cover.set_image(img)
        if hasattr(self, "queue_panel"):
            self.queue_panel.cache_thumb_image(path, precomputed_thumb if precomputed_thumb is not None else img)
        self._set_cover_accent(img, precomputed=precomputed_accent)
        title = tags.title or path.stem
        title_w, artist_w = self._meta_max_widths()
        self.title_lbl.set_max_text_width(title_w)
        self.title_lbl.setText(title)
        self.mini_pane.set_title(title)
        self.artist_lbl.setText(self._elide(self.artist_lbl, self._subtitle_text(tags, path), artist_w))
        self._set_track_caption(title, tags.artist)
        self._refresh_tech_label()
        self._publish_system_media()
        if hasattr(self, "queue_panel") and self.queue_panel.isVisible():
            self._sync_queue_sidebar()

    @staticmethod
    def _elide(label: QLabel, text: str, max_px: int) -> str:
        return label.fontMetrics().elidedText(text, Qt.ElideRight, max_px)

    def _set_track_caption(self, title: str, artist: str = ""):
        caption = f"{title} — {artist}" if artist else title
        if self._classic_caption and self.duration > 0:
            caption = f"{caption} · {fmt_time(self.duration)}"
        self.setWindowTitle(caption)

    def _resolve_track_bitrate_kbps(self) -> int | None:
        path = self.current_path
        if path is None:
            self._track_bitrate_kbps = None
            self._track_bitrate_path = None
            return None
        if self.cfg.audio_live_bitrate:
            br = self.engine.get("audio-bitrate")
            if isinstance(br, (int, float)) and br > 0:
                return int(round(br / 1000))
        if self._track_bitrate_path == path and self._track_bitrate_kbps is not None:
            return self._track_bitrate_kbps

        # 1. Средний битрейт аудиодорожки из заголовка контейнера (без веса обложки)
        tracks = self.engine.get("track-list")
        if isinstance(tracks, list):
            audio_tracks = [t for t in tracks if isinstance(t, dict) and t.get("type") == "audio"]
            selected = next((t for t in audio_tracks if t.get("selected")), audio_tracks[0] if audio_tracks else None)
            if isinstance(selected, dict):
                br = selected.get("demux-bitrate")
                if isinstance(br, (int, float)) and br > 0:
                    kbps = int(round(br / 1000))
                    self._track_bitrate_path = path
                    self._track_bitrate_kbps = kbps
                    return kbps

        # 2. Общий средний битрейт по размеру файла (за вычетом встроенной обложки) и длительности
        if self.duration > 0.5:
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            if size > 0:
                tags = self._tag_cache.get(path)
                if tags is not None and tags.cover_bytes and not tags.cover_from_folder:
                    size = max(0, size - len(tags.cover_bytes))
                if size > 0:
                    kbps = int(round((size * 8.0) / self.duration / 1000.0))
                    if kbps > 0:
                        self._track_bitrate_path = path
                        self._track_bitrate_kbps = kbps
                        return kbps

        # 3. Фолбэк до прихода duration: одноразовое чтение audio-bitrate без подписки
        br = self.engine.get("audio-bitrate")
        if isinstance(br, (int, float)) and br > 0:
            return int(round(br / 1000))
        return None

    def _refresh_tech_label(self):
        if self.current_path is None:
            self._track_bitrate_kbps = None
            self._track_bitrate_path = None
            if self.tech_lbl.toolTip():
                self.tech_lbl.setToolTip("")
            if self.tech_lbl.text():
                self.tech_lbl.setText("")
            return
        parts = [self.current_path.suffix.lstrip(".").upper()]
        codec = str(self.engine.get("audio-codec-name") or "").upper()
        if codec and codec != parts[0]:
            parts.append(codec)
        kbps = self._resolve_track_bitrate_kbps()
        if kbps:
            parts.append(f"{kbps} kbps")
        ap = self.engine.get("audio-params")
        if isinstance(ap, dict) and ap.get("samplerate"):
            parts.append(f"{ap['samplerate'] / 1000:g} kHz")
        if self._system_frame:
            tip = " · ".join(parts)
            if self.tech_lbl.toolTip() != tip:
                self.tech_lbl.setToolTip(tip)
            self._fit_tech_label()
        else:
            text = "  ·  ".join(parts)
            if self.tech_lbl.text() != text:
                self.tech_lbl.setText(text)

    def _fit_tech_label(self):
        full = self.tech_lbl.toolTip()
        elided = self._elide(self.tech_lbl, full, self.tech_lbl.width())
        if self.tech_lbl.text() != elided:
            self.tech_lbl.setText(elided)

    # --- события mpv --------------------------------------------------------
    def _on_prop(self, name: str, value):
        if self._closing:
            return
        if self.current_path is None and name in ("time-pos", "duration", "pause", "eof-reached"):
            return
        if name == "time-pos":
            if not self._scrubbing and value is not None:
                if self.isMinimized():
                    return
                pos = float(value)
                if self._mini_mode:
                    self.mini_pane.set_progress(pos, self.duration)
                    return
                target_ms = int(round(pos * 1000))
                dur_ms = max(1, self.seek.maximum())
                seek_w = max(1, self.seek.width())
                subpx_steps = max(4, int(round(self.devicePixelRatioF() * 4)))
                step_ms = max(1, int(dur_ms / (seek_w * subpx_steps)))
                cur_ms = self.seek.value()
                if abs(target_ms - cur_ms) >= step_ms or target_ms == 0 or target_ms >= dur_ms:
                    self.seek.blockSignals(True)
                    self.seek.setValue(target_ms)
                    self.seek.blockSignals(False)
                self._update_time_labels(pos)
        elif name == "duration":
            self.duration = float(value or 0.0)
            if self._classic_caption and self.current_path is not None:
                tags = self._tag_cache.get(self.current_path)
                self._set_track_caption(tags.title if tags and tags.title else self.current_path.stem,
                                        tags.artist if tags else "")
            self.seek.setRange(0, int(round(self.duration * 1000)))
            cur_pos = min(self.duration, max(0.0, self.seek.value() / 1000.0)) if self.duration > 0 else 0.0
            self._update_time_labels(cur_pos)
            self.mini_pane.set_progress(cur_pos, self.duration)
            self._refresh_tech_label()
            if self._pending_restore is not None:
                restore_path, pos, was_paused = self._pending_restore
                self._pending_restore = None
                if restore_path == self.current_path:
                    if pos > 0.2 and self.duration > 0:
                        self.engine.seek_to(min(pos, max(self.duration - 0.1, 0.0)))
                    self.engine.set("pause", was_paused)
        elif name == "pause":
            self._set_paused_ui(bool(value))
        elif name == "eof-reached" and value:
            self._on_eof_reached()
        elif name == "mute":
            actual = self.engine.get("mute", None)
            self._muted = bool(value if actual is None else actual)
            self._sync_volume_ui(self.vol.value(), self._muted)
        elif name == "volume":
            if (not self._volume_dragging and not self.vol.isSliderDown()
                    and not self.mini_pane.vol.isSliderDown()):
                shown = self.vol.value()
                if value is not None and abs(float(value) - shown) >= 0.5:
                    self._sync_volume_ui(self._read_volume(shown), self._muted)
        elif name in ("audio-codec-name", "audio-params"):
            self._refresh_tech_label()
        elif name == "metadata" and isinstance(value, dict) and self.current_path is not None:
            self._on_metadata_prop(value)

    @staticmethod
    def _same_track_path(a: Path | str | None, b: Path | str | None) -> bool:
        if not a or not b:
            return False
        try:
            return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
        except OSError:
            return os.path.normcase(str(a)) == os.path.normcase(str(b))

    def _on_eof_reached(self):
        if self._pending_track_load:
            return
        if self._tag_resume is not None and self.current_path == self._tag_write_path:
            return
        eng_path = self.engine.get("path")
        if eng_path and self.current_path is not None and not self._same_track_path(eng_path, self.current_path):
            return
        if self.repeat_mode == "one" or (self.repeat_mode == "all" and len(self.queue) == 1):
            if self.current_path is not None and self.current_path.is_file():
                self.engine.seek_to(0.0)
                self.engine.set("pause", False)
            else:
                self.engine.set("pause", True)
                self._set_paused_ui(True)
                self._sync_queue_sidebar()
            return
        if self._play_first_available(range(self.index + 1, len(self.queue))):
            return
        if self.repeat_mode == "all":
            if self._play_first_available(range(self.index)):
                return
            if self.current_path is not None and self.current_path.is_file():
                self.engine.seek_to(0.0)
                self.engine.set("pause", False)
                return
        self.engine.set("pause", True)

    def _on_metadata_prop(self, value: dict):
        if self.current_path is None:
            return
        cached = self._tag_cache.get(self.current_path)
        if cached is not None and not cached.title:
            lower = {str(k).lower(): str(v) for k, v in value.items() if v is not None}
            if lower.get("title"):
                cached.title = lower["title"]
                cached.artist = cached.artist or lower.get("artist", "")
                cached.album = cached.album or lower.get("album", "")
                self._apply_tags_to_ui(self.current_path, cached)

    def _on_error(self, msg: str):
        log.warning("Audio player error: %s", msg)

    def _update_time_labels(self, pos: float):
        pos = max(pos, 0.0)
        rem = max(self.duration - pos, 0.0)
        left = fmt_time(pos)
        right = "-" + fmt_time(rem) if self.duration > 0 else "0:00"
        if self.time_l.text() != left:
            self.time_l.setText(left)
        if self.time_r.text() != right:
            self.time_r.setText(right)

    # --- управление воспроизведением ----------------------------------------
    def toggle_pause(self):
        if self.current_path is None:
            return
        if self._pending_track_load is not None:
            self._set_playback_paused(not self._pending_track_load[2])
            return
        at_end = bool(self.engine.get("eof-reached", False))
        paused = bool(self.engine.get("pause", self._paused))
        self._set_playback_paused(not paused and not at_end)

    def _set_playback_paused(self, paused: bool):
        if self.current_path is None:
            return
        if self._pending_track_load is not None:
            path, start, _ = self._pending_track_load
            self._pending_track_load = (path, start, paused)
            self._set_paused_ui(paused)
            return
        at_end = bool(self.engine.get("eof-reached", False))
        if not paused and at_end:
            self.engine.seek_to(0.0)
        if paused != bool(self.engine.get("pause", self._paused)) or (not paused and at_end):
            self.engine.set("pause", paused)
        self._set_paused_ui(paused)

    def _on_seek_press(self):
        self._scrubbing = True
        self._cancel_volume_gesture(immediate=True)
        self._scrub_was_playing = not self._paused
        if self._scrub_was_playing:
            self.engine.set("pause", True)
        self.engine.seek_to(self.seek.value() / 1000.0)

    def _on_seek_move(self, ms: int):
        t = ms / 1000.0
        self._update_time_labels(t)
        self.mini_pane.set_progress(t, self.duration)
        self.engine.seek_to(t)

    def _seek_fraction(self, frac: float):
        if self.duration <= 0:
            return
        t = max(0.0, min(self.duration, float(frac) * self.duration))
        self._update_time_labels(t)
        self.engine.seek_to(t)

    def _on_mini_scrub_start(self):
        self._scrubbing = True
        self._cancel_volume_gesture(immediate=True)
        self._scrub_was_playing = not self._paused
        if self._scrub_was_playing:
            self.engine.set("pause", True)

    def _on_mini_scrub_end(self):
        if self._scrub_was_playing:
            self.engine.set("pause", False)
        self._scrubbing = False

    def _on_seek_release(self):
        self.engine.seek_to(self.seek.value() / 1000.0)
        if self._scrub_was_playing:
            self.engine.set("pause", False)
        self._scrubbing = False

    def locate_current_track(self):
        """Открыть очередь (если закрыта) и прокрутить ровно к играющему треку."""
        if self.current_path is None or not self.has_tracks():
            return
        opened_now = not self.is_queue_open()
        if opened_now:
            self.set_queue_open(True)
        self.queue_panel.show_queue()
        if self.layout() is not None:
            self.layout().activate()
        self.queue_panel.scroll_to_current()
        if opened_now:
            QTimer.singleShot(0, self._scroll_queue_if_open)

    def _scroll_queue_if_open(self):
        if not self._closing and self.is_queue_open() and self.queue_panel.isVisible():
            self.queue_panel.scroll_to_current()

    def _cycle_repeat(self):
        order = ("all", "one", "off")
        self.repeat_mode = order[(order.index(self.repeat_mode) + 1) % len(order)]
        self.replay.update_following(self._upcoming_tracks(), queue=self.playlist.ordered_queue)
        self.repeat_btn.set_state(self.repeat_mode)
        self.repeat_btn.setAccessibleName(
            {"all": "Repeat: All", "one": "Repeat: Track", "off": "Repeat: Off"}[self.repeat_mode]
        )
        if hasattr(self, "mini_pane"):
            self.mini_pane.set_repeat_mode(self.repeat_mode, flash=self._mini_mode)

    def toggle_on_top(self):
        self.on_top = not self.on_top
        apply_on_top(self, self.on_top, sync_titlebar=True)

    # --- редактор тегов и обложки -------------------------------------------
    def open_tag_editor(self, staged_image: Path | None = None, *, path=None):
        path = path or self.current_path
        if self._tag_write_path is not None or path is None or not path.is_file():
            return
        ff = find_ffmpeg(self._lib_dir)
        if not ff:
            QMessageBox.warning(
                self, APP_NAME,
                "ffmpeg was not found. Run setup.bat again — it is required to save tags and covers.",
            )
            return
        cached = self._tag_cache.get(path)
        tags = cached if (cached is not None and cached.cover_bytes is not None) else read_audio_tags(path, ffmpeg=ff)
        dlg = AudioTagDialog(path, tags, staged_image=staged_image, parent=self)
        try:
            if not dlg.exec():
                return
            new_tags, cover_action, cover_bytes = dlg.result_data()
            changed_fields = dlg.changed_fields()
        finally:
            dlg.deleteLater()
        self._tag_write_path = path
        self.tags_btn.setEnabled(False)

        def release():
            ready = Future()
            self._tag_replace_requested.emit(ready)
            try:
                ready.result(timeout=3)
            except TimeoutError:
                ready.cancel()
                raise

        def worker():
            try:
                write_audio_tags(path, new_tags, ffmpeg=ff, cover_action=cover_action,
                                 cover_bytes=cover_bytes, before_replace=release,
                                 fields=changed_fields)
                refreshed = read_audio_tags(path, ffmpeg=ff)
            except Exception as exc:
                self._tag_write_finished.emit(None, exc)
            else:
                self._tag_write_finished.emit(refreshed, None)

        Thread(target=worker, daemon=True).start()

    def _release_tag_file(self, ready: Future) -> None:
        if ready.cancelled():
            return
        if self.replay.active == self._tag_write_path:
            self.replay.reset()
        eng_path = self.engine.get("path")
        holds_target = bool(eng_path) and self._same_track_path(eng_path, self._tag_write_path)
        if holds_target:
            if self.current_path == self._tag_write_path:
                self._tag_resume = (float(self.engine.get("time-pos", 0.0) or 0.0), self._paused)
            self.engine.cmd("stop")
        deadline = time.monotonic() + 1.2

        def check_idle():
            if ready.cancelled():
                return
            cur_eng = self.engine.get("path")
            still_held = bool(cur_eng) and self._same_track_path(cur_eng, self._tag_write_path)
            released = (not still_held) or bool(self.engine.get("idle-active", False))
            if released and self.replay.active != self._tag_write_path:
                ready.set_result(None)
            elif time.monotonic() >= deadline:
                ready.set_exception(TimeoutError("The player did not release the audio file"))
            else:
                QTimer.singleShot(20, self, check_idle)

        check_idle()

    def _finish_tag_write(self, refreshed, error) -> None:
        path, self._tag_write_path = self._tag_write_path, None
        resume, self._tag_resume = self._tag_resume, None
        if refreshed is not None:
            self.playlist.update_tags(path, refreshed)
            self._sync_queue_sidebar()
            if self._playlists_pane is not None:
                self._playlists_pane.on_tags_updated()
        if self.current_path == path:
            if refreshed is not None:
                self._apply_tags_to_ui(path, refreshed)
            if resume is not None and self.engine.get("idle-active", False):
                self._pending_restore = (path, resume[0], resume[1])
                self._commit_track_load(path, start=resume[0], paused=resume[1])
        self.tags_btn.setEnabled(self.current_path is not None)
        if error is not None:
            QMessageBox.critical(self, APP_NAME, f"Could not save tags to {path.name}:\n\n{error}")
        if self._close_after_tag_write:
            self._close_after_tag_write = False
            QTimer.singleShot(0, self.close)

    # --- клавиши, меню, drag&drop ------------------------------------------
    def _build_shortcuts(self):
        repeat_ids = {a.id for a in shortcuts.AUDIO_ACTIONS if a.repeat}
        actions = {
            "play_pause": self.toggle_pause,
            "next": lambda: self.step(+1),
            "previous": lambda: self.step(-1),
            "seek_back": lambda: self.engine.seek(-self.cfg.seek_step),
            "seek_fwd": lambda: self.engine.seek(+self.cfg.seek_step),
            "volume_up": lambda: self._wheel_volume(120),
            "volume_down": lambda: self._wheel_volume(-120),
            "mute": lambda: self._toggle_mute(),
            "repeat": self._cycle_repeat,
            "shuffle": lambda: self.queue_panel.shuffle_btn.toggle(),
            "queue": self.toggle_queue,
            "edit_tags": self.open_tag_editor,
            "mini": self.toggle_mini_mode,
            "on_top": self.toggle_on_top,
            "open": self.open_files_requested.emit,
            "folder": self.open_folder_requested.emit,
            "settings": self.open_settings,
            "help": self.show_keys,
            "close": self.close,
        }
        return {
            key: (actions[action], action in repeat_ids)
            for action, keys in self._audio_bindings.items()
            if action in actions
            for key in keys
        }

    def _run_audio_shortcut(self, e):
        entry = self._shortcuts.get(key_name(e))
        if entry is None:
            return False
        action, allow_repeat = entry
        e.accept()
        if allow_repeat or not e.isAutoRepeat():
            action()
        return True

    def keyPressEvent(self, e):
        if not isinstance(QApplication.focusWidget(), QLineEdit):
            if (e.modifiers() == Qt.ControlModifier and e.key() == Qt.Key_Z and self._undo_queue
                    and (not self.is_queue_open() or self.queue_panel._tabs.currentIndex() == 0)):
                if not e.isAutoRepeat():
                    self._undo_removal()
                e.accept()
                return
            if self.is_queue_open() and self.queue_panel._tabs.currentIndex() == 0:
                if e.modifiers() == Qt.ControlModifier and e.key() == Qt.Key_A:
                    self.queue_panel.list.selectAll()
                    e.accept()
                    return
                if e.key() == Qt.Key_Delete and not e.modifiers():
                    if not e.isAutoRepeat():
                        self._remove_many(self._selected_rows())
                    e.accept()
                    return
        media_keys = {
            Qt.Key.Key_MediaTogglePlayPause: self.toggle_pause,
            Qt.Key.Key_MediaPlay: lambda: (self.engine.set("pause", False), self._set_paused_ui(False)),
            Qt.Key.Key_MediaPause: lambda: (self.engine.set("pause", True), self._set_paused_ui(True)),
            Qt.Key.Key_MediaStop: lambda: (self.engine.set("pause", True), self._set_paused_ui(True), self.engine.seek_to(0.0)),
            Qt.Key.Key_MediaNext: lambda: self.step(+1),
            Qt.Key.Key_MediaPrevious: lambda: self.step(-1),
        }
        m_fn = media_keys.get(e.key())
        if m_fn is not None:
            m_fn()
            e.accept()
            return

        if (
            e.key() in (Qt.Key_Delete, Qt.Key_Backspace)
            and self.cfg.audio_saved_playlists
            and self._playlists_pane is not None
            and self.is_queue_open()
            and self.queue_panel._tabs.currentIndex() == 1
            and self._playlists_pane.handle_delete_key(e.isAutoRepeat())
        ):
            e.accept()
            return
        if not self._run_audio_shortcut(e):
            super().keyPressEvent(e)

    def _audio_menu(self, *, parent=None):
        from ..widgets.common import style_menu

        menu = RoundMenu(parent or self)
        return style_menu(menu, accent=self._accent, panel_alpha=self.cfg.audio_panel_alpha)

    def _action_label(self, label, action):
        keys = self._audio_bindings.get(action, [])
        return f"{label}	{shortcuts.display(keys[0])}" if keys else label

    def contextMenuEvent(self, e):
        m = self._audio_menu()
        top = m.addAction(self._action_label("Always on Top", "on_top"), self.toggle_on_top)
        top.setCheckable(True)
        top.setChecked(self.on_top)
        if not self._mini_mode:
            ql = m.addAction(self._action_label("Show Queue", "queue"), self.toggle_queue)
            ql.setCheckable(True)
            ql.setChecked(self.is_queue_open())
        if self._mini_mode:
            m.addAction("Expand Player", self.exit_mini_mode)
            if self._system_frame:
                m.addAction(self._action_label("Cycle Repeat", "repeat"), self._cycle_repeat)
        out_menu = self._audio_menu(parent=m)
        out_menu.setTitle("Audio Output")
        from ..sound import populate_audio_output_menu

        populate_audio_output_menu(
            out_menu,
            self.engine,
            device_id=self.cfg.audio_device,
            exclusive=self.cfg.audio_exclusive,
            on_select_device=self.set_audio_device,
            on_toggle_exclusive=self.set_audio_exclusive,
        )
        m.addMenu(out_menu)
        m.addSeparator()
        edit_act = m.addAction(self._action_label("Edit Tags && Cover…", "edit_tags"), lambda: self.open_tag_editor())
        edit_act.setEnabled(self.current_path is not None)
        rev = m.addAction("Show in Explorer", self._reveal)
        rev.setEnabled(self.current_path is not None)
        if self.cfg.audio_saved_playlists and self.current_path is not None:
            self._populate_add_playlist_menu(m, [self.current_path])
        m.addSeparator()
        m.addAction(self._action_label("Select Playlist Folder…", "folder"), self.open_folder_requested.emit)
        m.addAction(self._action_label("Open Audio / Playlist…", "open"), self.open_files_requested.emit)
        export_m3u = m.addAction("Export Queue as M3U…", self.export_queue_m3u)
        export_m3u.setEnabled(self.has_tracks())
        m.addSeparator()
        m.addAction(self._action_label("Keyboard Shortcuts", "help"), self.show_keys)
        m.addAction(self._action_label("Close", "close"), self.close)
        m.exec(e.globalPos())
        from shiboken6 import isValid

        if isValid(m):
            m.deleteLater()

    def _reveal(self):
        if self.current_path is not None:
            reveal_in_explorer(self.current_path)

    def export_queue_m3u(self):
        tracks = list(self.queue)
        if not tracks:
            return
        directories = (
            self._settings.value("audio_playlist_dialog_dir"),
            self._settings.value("audio_last_dir"),
        )
        fallback = self.current_path.parent if self.current_path is not None else Path.home()
        start_dir = next((Path(p) for p in directories if p and Path(p).is_dir()), fallback)
        dst = export_m3u_dialog(self, start_dir, "Queue", tracks, self.cached_tags)
        if dst is not None:
            self._settings.setValue("audio_playlist_dialog_dir", str(dst.parent))

    def show_keys(self):
        self.open_settings(keys=True)

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e: QDropEvent):
        paths = [u.toLocalFile() or u.toString() for u in e.mimeData().urls()]
        if not paths:
            return
        if len(paths) == 1 and self.current_path is not None:
            img_path = dropped_image_path(e.mimeData(), existing_only=False)
            if img_path is not None:
                self.open_tag_editor(staged_image=img_path)
                return
        self.paths_dropped.emit(paths)
