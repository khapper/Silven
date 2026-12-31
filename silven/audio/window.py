"""Главное окно компактного аудиоплеера (Silven --audio)."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve, QEvent, QPoint, QRect, QSettings, Qt, QTimer, QVariantAnimation, Signal,
)
from PySide6.QtGui import QColor, QCursor, QDragEnterEvent, QDropEvent, QFont
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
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
from ..audiotags import AudioTags
from ..keys import key_name
from ..paths import CONFIG_DIR, LIB_DIR
from ..settings import Settings
from .loudness import ReplayGain
from ..titlebar import (
    WindowTitleController,
    window_frame_options,
    apply_backdrop,
    apply_custom_frame_margins,
    apply_on_top,
    setup_window_chrome,
    start_system_drag,
    sync_titlebar_on_show,
)
from ..widgets.common import PlaybackButton, RoundMenu, fmt_time
from ..widgets.sliders import SeekSlider
from ..winintegration import reveal_in_explorer
from .chrome import AudioChromeController
from .common import (
    TRANSLUCENT,
    AudioVectorButton,
    QueueEdgeButton,
    MarqueeLabel,
    derive_ui_accent,
    dropped_image_path,
    export_m3u_dialog,
    sample_cover_accent,
)
from .engine import AudioEngine
from .mini import MiniPlayerBar
from .mini_controller import MiniModeController
from .playback import AudioPlaybackController
from .playlist import AudioPlaylist
from ..cache import media_cache
from .tag_cache import TrackCache
from .queue_panel import QueueSidebar
from .favorites import _norm_key
from .saved_playlists_bridge import SavedPlaylistsBridge
from .tag_dialog import CoverArtCard
from .tag_writer import AudioTagWriter
from .track_meta import TrackMetaController
from .volume_overlay import VolumeOverlayController
from .win_media import AudioSystemMediaController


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

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        settings: QSettings | None = None,
        lib_dir: Path | None = None,
    ):
        super().__init__(parent, Qt.Window)
        self._closing = False
        self._large_cover_visible = None
        self._settings = settings if settings is not None else QSettings()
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
        self._accent = QColor(theme.ACCENT)
        # При создании HWND обработчик рамки уже обращается к mini_ctrl.
        self.mini_ctrl = MiniModeController(self)
        self.chrome = AudioChromeController(self)

        from ..widgets.common import apply_tooltip_policy
        apply_tooltip_policy(self.cfg.show_tooltips)
        setup_window_chrome(
            self,
            title=APP_NAME,
            # Альфа-канал нужен до создания HWND, в том числе если стекло
            # впервые включат из настроек уже открытого плеера.
            translucent=TRANSLUCENT and not self._system_frame,
            accept_drops=True,
            min_size=self.chrome.min_window_size(),
            init_attrs=True,
        )
        self._apply_custom_frame_margins()
        self.setMouseTracking(True)

        self.playlist = AudioPlaylist(
            settings=self._settings,
            lib_dir=self._lib_dir,
            schedule_fn=QTimer.singleShot,
            disk_tags=TrackCache(media_cache()),
        )

        self.engine = AudioEngine(CONFIG_DIR, self)
        self.replay = ReplayGain(self.engine, self._lib_dir, self)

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
            on_mini=self.toggle_mini_mode if self._system_frame else None,
            on_settings=None,
            is_busy=lambda: self.is_mini_mode() or QApplication.activePopupWidget() is not None,
        )

        self.win_media = AudioSystemMediaController(self)
        self.tag_writer = AudioTagWriter(self)
        self.volume_ui = VolumeOverlayController(self)
        self.saved_playlists = SavedPlaylistsBridge(self)
        self.favorites = self.saved_playlists.store().favorites
        self.favorites.changed.connect(self.sync_favorite)
        self.track_meta = TrackMetaController(self)
        self.playback = AudioPlaybackController(self)
        self.playback.track_cleared.connect(self.mini_ctrl.sync_from_current)
        self.volume_ui.volume_changed.connect(self.win_media.sync_taskbar_state)

        self.engine.prop_changed.connect(self.playback.on_prop)
        self.engine.error.connect(self.playback.on_error)

        self._init_ui()
        self._apply_audio_settings()
        QApplication.instance().installEventFilter(self)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFocus(Qt.OtherFocusReason)

        self.playback.set_paused_ui(bool(self.engine.get("pause", True)))
        try:
            raw_vol = int(self._settings.value("volume", 80))
        except (TypeError, ValueError):
            raw_vol = 80
        vol = max(0, min(100, raw_vol))
        self.volume_ui.init_from_engine(vol)

    # --- хост-методы для контроллеров и переходные прокси -------------------
    def as_widget(self) -> QWidget:
        return self

    def lib_dir(self) -> Path:
        return self._lib_dir

    def qsettings(self) -> QSettings:
        return self._settings

    def is_closing(self) -> bool:
        return self._closing

    def is_paused(self) -> bool:
        return self.playback.paused

    def is_scrubbing(self) -> bool:
        return self.playback.scrubbing

    def is_system_frame(self) -> bool:
        return self._system_frame

    def is_glass_frame_mode(self) -> bool:
        return self._glass_frame_mode

    def is_classic_caption(self) -> bool:
        return self._classic_caption

    def min_window_size(self) -> tuple[int, int]:
        return self.chrome.min_window_size()

    def titlebar_controller(self) -> WindowTitleController | None:
        return getattr(self, "_titlebar", None)

    def persist_queue_width(self) -> None:
        self.chrome.persist_queue_width()

    def minimize_native(self) -> None:
        super().showMinimized()

    def accent_color(self) -> QColor:
        return self._accent

    def restart_track_marquees(self) -> None:
        # Два разных файла могут иметь одинаковые названия и исполнителя.
        for label in (self.title_lbl, self.mini_pane.title_lbl, self.mini_pane.artist_lbl,
                      self._titlebar.compact_bar.title_lbl):
            label.restart_scroll()

    def set_cover_accent(self, image, *, precomputed=None) -> None:
        self._set_cover_accent(image, precomputed=precomputed)

    def undo_notice_widget(self) -> QToolButton:
        return self._undo_notice

    def notice_timer(self) -> QTimer:
        return self._notice_timer

    def audio_menu(self, *, parent: QWidget | None = None) -> RoundMenu:
        return self._audio_menu(parent=parent)

    def set_playback_paused(self, paused: bool) -> None:
        self.playback.set_playback_paused(paused)

    def sync_queue_sidebar(self, *, force_rebuild: bool = False) -> None:
        self.playback.sync_queue_sidebar(force_rebuild=force_rebuild)

    def apply_tags_to_ui(self, path: Path, tags: AudioTags) -> None:
        self.track_meta.apply_tags_to_ui(path, tags)

    def resume_after_tag_write(self, path: Path, pos: float, paused: bool) -> None:
        self.playback.resume_after_tag_write(path, pos, paused)

    def reset_removals(self) -> None:
        self.playback.reset_removals()

    def index_queue_tags(self, paths: list[Path]) -> None:
        self.playback.index_queue_tags(paths)

    @property
    def duration(self) -> float:
        return self.playback.duration

    @duration.setter
    def duration(self, value: float) -> None:
        self.playback.duration = float(value)

    @property
    def repeat_mode(self) -> str:
        return self.playback.repeat_mode

    @repeat_mode.setter
    def repeat_mode(self, value: str) -> None:
        self.playback.repeat_mode = value

    # --- свойства модели плейлиста ------------------------------------------
    def is_mini_mode(self) -> bool:
        """Открыт ли сейчас компактный мини-плеер поверх всех окон."""
        ctrl = getattr(self, "mini_ctrl", None)
        return ctrl.active if ctrl is not None else False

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
        self.queue_panel.invalidate_thumb(path)
        if self.current_path == path:
            self.track_meta.apply_tags_to_ui(path, tags)
        self.saved_playlists.on_tags_updated()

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
        self.playlist.set_shuffle_for_load(value)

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
        self.sync_favorite()

    def _build_splitter(self, outer: QVBoxLayout):
        # Единый сплиттер [Плеер | Очередь]: справа выдвигается плейлист
        self.splitter = QSplitter(Qt.Horizontal, self)
        self.splitter.setObjectName("AudioSplitter")
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(6)

        self.queue_panel = QueueSidebar(self)
        self.queue_panel.bind_favorites(self.favorites)
        self._undo_notice = QToolButton(self)
        self._undo_notice.setObjectName("AudioUndoNotice")
        self._undo_notice.hide()
        self._undo_notice.clicked.connect(self.playback.undo_removal)
        self._notice_timer = QTimer(self, singleShot=True, interval=5000)
        self._notice_timer.timeout.connect(self._undo_notice.hide)
        self.folder_btn = self.queue_panel.folder_btn
        self.queue_panel.folder_requested.connect(self.open_folder_requested.emit)
        self.queue_panel.track_picked.connect(lambda idx: self.play_index(idx, ensure_visible=False))
        saved_shuffle = str(self._settings.value("audio_shuffle", "false")).lower() in ("true", "1")
        self.playlist.set_shuffle_for_load(saved_shuffle)
        _blk = self.queue_panel.shuffle_btn.blockSignals(True)
        self.queue_panel.shuffle_btn.setChecked(saved_shuffle)
        self.queue_panel.shuffle_btn.blockSignals(_blk)
        self.queue_panel.shuffle_toggled.connect(self.playback.toggle_shuffle)
        self.queue_panel.reordered.connect(self.playback.on_queue_reordered)
        self.queue_panel.item_menu_requested.connect(self._show_queue_item_menu)

        self.player_pane = QWidget(self)
        self.player_pane.setMinimumWidth(self.PLAYER_MIN_WIDTH)
        self.player_pane.setMouseTracking(True)
        # HoverMove приходит панели и при движении над её дочерними виджетами.
        self.player_pane.setAttribute(Qt.WA_Hover)
        self._build_player_area()

        self.splitter.addWidget(self.player_pane)
        self.splitter.addWidget(self.queue_panel)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.queue_panel.setVisible(self.is_queue_open())
        self.splitter.splitterMoved.connect(self.chrome.on_splitter_moved)
        outer.addWidget(self.splitter, 1)
        self.chrome.sync_splitter_handle()

    def _build_player_area(self):
        root = QVBoxLayout(self.player_pane)
        root.setContentsMargins(18, 8, 18, 16)
        root.setSpacing(10)

        self._build_top_bar(root)

        # В режиме без большой обложки верхний и нижний спейсеры центрируют плеер по вертикали.
        self._coverless_top_space = QSpacerItem(0, 0, QSizePolicy.Minimum, QSizePolicy.Fixed)
        root.addItem(self._coverless_top_space)

        # Обложка (клик строго по ней — показать играющий трек в очереди; мимо/перетаскивание — двигать окно)
        self.cover = CoverArtCard(self)
        self.cover_queue = QueueEdgeButton(self.cover, lambda: self.cfg.animations)
        self.cover_queue.setChecked(self.is_queue_open())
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
        # Единая верхняя строка плеера во всех режимах рамки: меню «…» слева | тех-инфо по центру | mini (+ очередь без обложки) справа
        top = QHBoxLayout()
        top.setSpacing(6)
        self.tech_lbl = QLabel("")
        self.tech_lbl.setObjectName("AudioTechLabel")
        self.tech_lbl.setAlignment(Qt.AlignCenter)
        self.tech_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.tech_lbl.setMouseTracking(True)
        self.queue_btn = AudioVectorButton("queue_toggle", fixed=(32, 28), parent=self)
        self.queue_btn.setAccessibleName("Show or Hide Playlist")

        self.open_btn = AudioVectorButton("more", fixed=(30, 28), parent=self)
        self.open_btn.setAccessibleName("Open file, settings and always on top")
        self.open_btn.clicked.connect(self._show_file_menu)
        self._menu_slot = QWidget()
        left = QHBoxLayout(self._menu_slot)
        left.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self.open_btn, 0, Qt.AlignLeft)
        top.addWidget(self._menu_slot)
        top.addWidget(self.tech_lbl, 1)

        if self._system_frame:
            actions = self._titlebar.compact_bar
            actions.settings_btn.hide()
            actions.pin_btn.hide()
            actions.use_actions(inline=True)
            self._top_right_widget = actions
            top.addWidget(actions)
        else:
            self.mini_btn = self._tool_btn("mini", 10.5, 28)
            self.mini_btn.setAccessibleName("Mini player")
            self.mini_btn.clicked.connect(self.toggle_mini_mode)
            self._top_right_widget = self.mini_btn
            top.addWidget(self.mini_btn)

        top.addWidget(self.queue_btn)
        self.queue_btn.setCheckable(True)
        self.queue_btn.setChecked(self.is_queue_open())
        self.queue_btn.clicked.connect(self.toggle_queue)
        root.addLayout(top)

    def _show_file_menu(self):
        menu = self._audio_menu()
        menu.addAction(self._action_label("Settings…", "settings"), self.open_settings)
        menu.addAction(self._action_label("Open Audio / Playlist…", "open"), self.open_files_requested.emit)
        if self._system_frame:
            pin = menu.addAction(self._action_label("Always on Top", "on_top"), self.toggle_on_top)
            pin.setCheckable(True)
            pin.setChecked(self.on_top)
        menu.exec(self.open_btn.mapToGlobal(QPoint(0, self.open_btn.height() + 4)))
        from shiboken6 import isValid

        if isValid(menu):
            menu.deleteLater()

    def _place_queue_handle(self):
        art = self.cover.cover_rect()
        width = 28
        self.cover_queue.setGeometry(round(art.right()) - width, round(art.top()), width, round(art.height()))

    def _build_metadata_area(self, root: QVBoxLayout):
        # Метаданные трека (+ карандаш редактирования тегов, проявляющийся при наведении на блок заголовка)
        meta = QVBoxLayout()
        meta.setContentsMargins(0, 4, 0, 0)
        meta.setSpacing(3)

        self._title_row = QHBoxLayout()
        self._title_row.setContentsMargins(0, 0, 0, 0)
        self._title_row.setSpacing(4)
        self.title_lbl = MarqueeLabel(
            "No audio loaded",
            align=Qt.AlignCenter,
            font_px=15,
            weight=theme.SEMIBOLD,
            color=theme.TEXT,
            parent=self,
        )
        self.title_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        # Не оставляем стандартный для бегущей строки минимум 80 px вокруг коротких названий.
        self.title_lbl.setMinimumWidth(24)
        self._title_press_pos: QPoint | None = None

        self.tags_btn = AudioVectorButton("pencil", fixed=(22, 22), parent=self)
        self.tags_btn.setAccessibleName("Edit Tags & Cover")
        self.tags_btn.setEnabled(False)
        self.tags_btn.set_reveal(0.0)
        self.tags_btn.clicked.connect(lambda: self.open_tag_editor())
        self._title_actions_shown = False
        self._tags_reveal_anim = QVariantAnimation(self)
        self._tags_reveal_anim.setDuration(150)
        self._tags_reveal_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._tags_reveal_anim.valueChanged.connect(self._set_title_actions_opacity)
        self.favorite_btn = AudioVectorButton("favorite", fixed=(22, 22), parent=self)
        self.favorite_btn.clicked.connect(self.toggle_favorite)
        self.favorite_btn.set_reveal(0.0)

        # Симметричные кнопки удерживают название по центру.
        self._title_row.addStretch(1)
        self._title_row.addWidget(self.tags_btn)
        self._title_row.addWidget(self.title_lbl)
        self._title_row.addWidget(self.favorite_btn)
        self._title_row.addStretch(1)
        meta.addLayout(self._title_row)

        self.artist_lbl = QLabel("")
        self.artist_lbl.setObjectName("AudioArtistLabel")
        self.artist_lbl.setAlignment(Qt.AlignCenter)
        self.artist_lbl.setMouseTracking(True)
        meta.addWidget(self.artist_lbl)
        root.addLayout(meta)

    def toggle_favorite(self):
        self.favorites.toggle(self, self.current_path)

    def sync_favorite(self, added_key: str = ""):
        path = self.current_path
        animate = bool(added_key and path and added_key == _norm_key(path) and self.cfg.animations)
        liked = self.favorites.contains(path)
        self.favorite_btn.setEnabled(path is not None)
        self.favorite_btn.set_favorite(liked, animate=animate and self.favorite_btn.isVisible())
        self.mini_pane.set_favorite(liked, has_track=path is not None, animate=animate and self.mini_pane.isVisible())
        self._sync_title_hits()

    def _sync_title_hits(self):
        # Скрытые кнопки не должны реагировать на прямой вход с пустых полей.
        hidden = not self._title_actions_shown
        self.tags_btn.setAttribute(Qt.WA_TransparentForMouseEvents, hidden)
        self.favorite_btn.setAttribute(
            Qt.WA_TransparentForMouseEvents, hidden and not self.favorites.contains(self.current_path),
        )

    def _set_title_actions_opacity(self, value: float):
        self.tags_btn.set_reveal(value)
        self.favorite_btn.set_reveal(value)

    def _title_hover_contains(self, pos: QPoint) -> bool:
        title = self.title_lbl.geometry()
        artist = self.artist_lbl.geometry()
        if not title.isValid() or not (title.top() <= pos.y() <= artist.bottom()):
            return False
        buttons = self.tags_btn.geometry().united(self.favorite_btn.geometry())
        # Наведение прямо на скрытую кнопку (или в полосу заголовка между кнопками) тоже проявляет их.
        if pos.y() <= title.bottom() and buttons.contains(pos):
            return True
        if self._title_actions_shown:
            # Из строки исполнителя до кнопки можно дойти и по диагонали.
            buttons.setBottom(artist.center().y())
            if buttons.contains(pos):
                return True
        # У бегущей строки учитываем только видимую часть текста.
        width = min(title.width(), self.title_lbl.sizeHint().width())
        return abs(pos.x() - title.center().x()) <= width // 2 + 5

    def _update_player_hover(self, pos: QPoint):
        edge = self.cover_queue.geometry().adjusted(-12, 0, 12, 0)
        self.cover_queue.set_cover_hovered(
            self.cover.isVisible() and edge.contains(pos - self.cover.pos())
        )
        self._set_tags_revealed(self._title_hover_contains(pos))

    def _refresh_player_hover(self):
        if self.player_pane.isVisible() and self.player_pane.underMouse():
            self._update_player_hover(self.player_pane.mapFromGlobal(QCursor.pos()))

    def _set_tags_revealed(self, shown: bool, *, immediate: bool = False) -> None:
        shown = shown and self.tags_btn.isEnabled()
        if shown == self._title_actions_shown and not immediate:
            return
        self._title_actions_shown = shown
        self._sync_title_hits()
        target = float(shown)
        cur = self.tags_btn.reveal_opacity()
        self._tags_reveal_anim.stop()
        if immediate or not self.cfg.animations or abs(target - cur) < 1e-3:
            self._set_title_actions_opacity(target)
            return
        self._tags_reveal_anim.setStartValue(cur)
        self._tags_reveal_anim.setEndValue(target)
        self._tags_reveal_anim.start()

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
        timeline_layout.setSpacing(3)
        self.seek = SeekSlider(self)
        self.seek.show_hover_dot = True
        self.seek.hovered.connect(self._on_seek_hover)
        self.seek.sliderPressed.connect(self._hide_seek_tip)
        self.seek.sliderPressed.connect(self.playback.on_seek_press)
        self.seek.sliderMoved.connect(self.playback.on_seek_move)
        self.seek.sliderReleased.connect(self.playback.on_seek_release)
        timeline_layout.addWidget(self.seek)

        self._seek_tip = QLabel("", self.player_pane)
        self._seek_tip.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._seek_tip.setAlignment(Qt.AlignCenter)
        tip_font = QFont(theme.UI_FAMILY)
        tip_font.setPixelSize(11)
        tip_font.setWeight(theme.SEMIBOLD)
        tip_font.setHintingPreference(QFont.PreferNoHinting)
        if hasattr(QFont, "Tag"):
            tip_font.setFeature(QFont.Tag("tnum"), 1)
        self._seek_tip.setFont(tip_font)
        self._seek_tip.setObjectName("AudioSeekTip")
        self._seek_tip.hide()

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
        self.volume_ui.build(stack, timeline)
        self.vol = self.volume_ui.vol
        root.addWidget(area)

    def _hide_seek_tip(self) -> None:
        tip = getattr(self, "_seek_tip", None)
        if tip is not None and tip.isVisible():
            tip.hide()

    def _on_seek_hover(self, x: float, sec: float) -> None:
        tip = getattr(self, "_seek_tip", None)
        if tip is None:
            return
        if (
            x < 0
            or self.duration <= 0
            or self.seek.isSliderDown()
            or self.is_mini_mode()
            or self.volume_ui.alpha > 0.05
        ):
            tip.hide()
            return
        text = fmt_time(max(0.0, min(self.duration, sec)))
        if tip.text() != text:
            tip.setText(text)
            tip.adjustSize()
            tip.resize(tip.width() + 12, max(20, tip.height() + 4))
        seek_pos = self.seek.mapTo(self.player_pane, QPoint(round(x), 0))
        tx = max(8, min(self.player_pane.width() - tip.width() - 8, seek_pos.x() - tip.width() // 2))
        ty = max(4, seek_pos.y() - tip.height() - 2)
        tip.move(tx, ty)
        if tip.isHidden():
            tip.show()
        tip.raise_()

    def ui_accent_colors(self) -> tuple[QColor, QColor]:
        if self.cfg.audio_dynamic_accent:
            return derive_ui_accent(self._accent)
        return QColor(theme.ACCENT), QColor(theme.ACCENT_HI)

    def _apply_dynamic_accent(self) -> None:
        acc, acc_hi = self.ui_accent_colors()
        self.volume_ui.restyle(acc)
        self.seek.set_fill_color(acc_hi)
        self.seek.set_hover_animation(self.cfg.animations)
        if hasattr(self, "repeat_btn"):
            self.repeat_btn.set_accent(acc, acc_hi)
        if hasattr(self, "queue_btn"):
            self.queue_btn.set_accent(acc, acc_hi)
        if hasattr(self, "queue_panel"):
            self.queue_panel.set_accent(acc, acc_hi)
        if hasattr(self, "mini_pane"):
            self.mini_pane.set_accent(acc, acc_hi)
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.set_accent(acc_hi)

    def _set_cover_accent(self, image, *, precomputed=None):
        accent = precomputed if precomputed is not None else sample_cover_accent(image)
        if accent != self._accent:
            self._accent = accent
            self._apply_dynamic_accent()
            self.update()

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
        self.repeat_btn.clicked.connect(self.playback.cycle_repeat)

        self.mute_btn = self._tool_btn("volume", 12.5, 28)
        self.mute_btn.clicked.connect(lambda: self.volume_ui.toggle_mute())
        transport.addWidget(self.repeat_btn)
        transport.addStretch(1)
        transport.addWidget(self.prev_btn)
        transport.addWidget(self.play_btn)
        transport.addWidget(self.next_btn)
        transport.addStretch(1)
        transport.addWidget(self.mute_btn)
        root.addLayout(transport)

    def _build_mini_bar(self, outer: QVBoxLayout):
        self.mini_pane = MiniPlayerBar(self, single_row=self._system_frame)
        self.mini_pane.hide()
        self.mini_pane.pin_btn.clicked.connect(self.toggle_on_top)
        self.mini_pane.favorite_clicked.connect(self.toggle_favorite)
        self.mini_pane.minimize_clicked.connect(self.minimize_from_mini)
        self.mini_pane.restore_clicked.connect(self.exit_mini_mode)
        self.mini_pane.close_clicked.connect(self.close)
        self.mini_pane.prev_clicked.connect(lambda: self.step(-1))
        self.mini_pane.play_clicked.connect(self.toggle_pause)
        self.mini_pane.next_clicked.connect(lambda: self.step(+1))
        self.mini_pane.repeat_clicked.connect(self.playback.cycle_repeat)
        self.mini_pane.seek_fraction_requested.connect(self.playback.seek_fraction)
        self.mini_pane.scrub_started.connect(self.playback.on_mini_scrub_start)
        self.mini_pane.scrub_finished.connect(self.playback.on_mini_scrub_end)
        self.mini_pane.mute_clicked.connect(lambda: self.volume_ui.toggle_mute(show_feedback=False))
        self.mini_pane.volume_changed.connect(self.volume_ui.on_slider)
        outer.addWidget(self.mini_pane)

    # --- пропорции встроенной очереди и сплиттера --------------------------
    def queue_width(self) -> int:
        return self.chrome.queue_width()

    def is_queue_open(self) -> bool:
        return self.chrome.is_queue_open()

    def _min_window_size(self, queue_open: bool | None = None) -> tuple[int, int]:
        return self.chrome.min_window_size(queue_open)

    def geometry_setting_key(self) -> str:
        return self.chrome.geometry_setting_key()

    def default_window_height(self) -> int:
        return self.chrome.default_window_height()

    def toggle_queue(self):
        self.chrome.toggle_queue()

    def set_queue_open(self, opened: bool):
        self.chrome.set_queue_open(opened)

    def restore_splitter_sizes(self):
        self.chrome.restore_splitter_sizes()

    # --- минималистичный режим и настройки -----------------------------------
    def showMinimized(self):
        super().showMinimized()

    def toggle_mini_mode(self):
        self.mini_ctrl.toggle()

    def minimize_from_mini(self):
        self.mini_ctrl.minimize_from_mini()

    def enter_mini_mode(self):
        self.mini_ctrl.enter()

    def exit_mini_mode(self):
        self.mini_ctrl.exit()

    def compact_geometry(self) -> QRect:
        """Вернуть геометрию полного плеера (даже если закрыт в мини-режиме) для сохранения."""
        return self.mini_ctrl.compact_geometry()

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

    def _apply_audio_settings(self):
        from ..marquee import set_marquee_fps, set_marquee_speed

        set_marquee_speed(self.cfg.audio_marquee_speed)
        set_marquee_fps(self.cfg.audio_marquee_fps)
        self._apply_cover_layout()
        self._audio_bindings = shortcuts.load(audio=True)
        self._shortcuts = self._build_shortcuts()
        self.queue_panel.set_folder_covers_enabled(self.cfg.audio_folder_cover)
        self.saved_playlists.apply_setting()
        self._apply_audio_output(reload=True)
        self.queue_panel.set_autohide_scrollbar(
            self.cfg.audio_autohide_scrollbar, animations=self.cfg.animations,
        )
        mode = self.cfg.audio_replaygain
        if self.replay.mode != mode:
            self.replay.select(self.current_path, self.playback.upcoming_tracks(),
                               mode, queue=self.playlist.ordered_queue)
        title_marquee = bool(self.cfg.animations and self.cfg.audio_marquee)
        queue_marquee = bool(self.cfg.animations and self.cfg.audio_queue_marquee)
        self.title_lbl.set_marquee_enabled(title_marquee)
        self.mini_pane.set_animations(self.cfg.animations)
        self.mini_pane.title_lbl.set_marquee_enabled(title_marquee)
        self.mini_pane.artist_lbl.set_marquee_enabled(title_marquee)
        self.queue_panel.set_marquee_enabled(queue_marquee)
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.restyle()
        self.track_meta.refresh_track_labels()
        self.track_meta.refresh_tech_label()
        self.track_meta.sync_live_bitrate_timer()
        self._apply_dynamic_accent()
        self.win_media.reset_failed()
        self.win_media.sync_system_media()

    def restore_saved_playlist(self) -> bool:
        return self.saved_playlists.restore_last()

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
        self.queue_btn.setVisible(not show)
        right = self._top_right_widget.width()
        if not show:
            right += self.queue_btn.width() + 6
        self._menu_slot.setFixedWidth(max(self.open_btn.width(), right))
        self._place_queue_handle()
        space_policy = QSizePolicy.Fixed if show else QSizePolicy.Expanding
        self._coverless_top_space.changeSize(0, 0, QSizePolicy.Minimum, space_policy)
        self._coverless_space.changeSize(0, 0, QSizePolicy.Minimum, space_policy)
        self.player_pane.layout().invalidate()
        self.volume_ui.cancel_gesture(immediate=True)
        if not self.is_mini_mode():
            self.setMinimumSize(*self._min_window_size())
        if previous is not None:
            saved = self._settings.value(self.geometry_setting_key())
            height = saved.height() if isinstance(saved, QRect) and saved.isValid() else self.default_window_height()
            height = max(self._min_window_size()[1], height)
            if not self.mini_ctrl.update_saved_height(height) and not self.isMaximized():
                self.resize(self.width(), height)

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
            self.track_meta.request_tags_and_cover(self.current_path)

    # --- окно, мышь и стеклянный фон ----------------------------------------
    def _apply_custom_frame_margins(self) -> None:
        """Задаёт _q_windowsCustomMargins до создания QWindowsWindow, чтобы клиентская область Qt совпадала с 1px рамкой Win32."""
        if not self._glass_frame_mode:
            return
        apply_custom_frame_margins(self, border_px=1)

    def nativeEvent(self, event_type, message):
        chrome = getattr(self, "chrome", None)
        if chrome is not None:
            res = chrome.handle_win_native_event(event_type, message)
            if res is not None:
                return res
        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            handled, res = tb.handle_native_event(event_type, message)
            if handled:
                return True, res
        win_media = getattr(self, "win_media", None)
        if win_media is not None:
            handled, res = win_media.handle_native_event(event_type, message)
            if handled:
                return True, res
        return super().nativeEvent(event_type, message)

    def showEvent(self, e):
        self.win_media.ensure_window_app_id()
        super().showEvent(e)
        mini = self.is_mini_mode()
        self.mini_ctrl.set_mini_caption(not mini)
        apply_backdrop(self, enabled=TRANSLUCENT and self.cfg.audio_glass, on_applied=self.update)
        from ..updater import schedule_update_check

        schedule_update_check(self, self.cfg)
        sync_titlebar_on_show(self, mini_mode=mini)
        if not mini:
            self.restore_splitter_sizes()
        if sys.platform == "win32" and QApplication.platformName() == "windows":
            self.win_media.sync_taskbar_controls(ensure_hwnd=True)
        if self.cfg.audio_windows_media_controls:
            QTimer.singleShot(0, self.win_media.sync_system_media)

    def event(self, e):
        if (e.type() == QEvent.WindowActivate and hasattr(self, "queue_panel")
                and self.queue and not self._closing):
            self.playback.check_files()
        if e.type() == QEvent.WinIdChange:
            win_media = getattr(self, "win_media", None)
            if win_media is not None:
                win_media.on_win_id_change()
        elif e.type() in (QEvent.WindowDeactivate, QEvent.Hide) and hasattr(self, "mute_btn"):
            self.volume_ui.cancel_gesture(immediate=True)
            self._hide_seek_tip()
            if hasattr(self, "_tags_reveal_anim"):
                self._set_tags_revealed(False, immediate=True)
        return super().event(e)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange and hasattr(self, "track_meta"):
            self.track_meta.sync_live_bitrate_timer()
        if self.is_mini_mode() and e.type() == QEvent.WindowStateChange and not self.isMinimized():
            if self.isMaximized():
                QTimer.singleShot(0, self.mini_ctrl.maximize_from_mini)
            else:
                self.mini_ctrl.set_mini_caption(False)
                if self.on_top and e.oldState() & Qt.WindowMinimized:
                    apply_on_top(self, True)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        chrome = getattr(self, "chrome", None)
        if chrome is not None:
            chrome.on_resize_event()

    def eventFilter(self, watched, e):
        if watched is self.tech_lbl and e.type() in (QEvent.Show, QEvent.Hide):
            self.track_meta.sync_live_bitrate_timer()
        if watched is self.player_pane:
            if e.type() in (QEvent.HoverMove, QEvent.HoverEnter):
                self._update_player_hover(e.position().toPoint())
            elif e.type() in (QEvent.HoverLeave, QEvent.Hide):
                self.cover_queue.set_cover_hovered(False)
                self._set_tags_revealed(False, immediate=e.type() == QEvent.Hide)
            elif e.type() == QEvent.LayoutRequest and self.player_pane.underMouse():
                # Фильтр видит LayoutRequest до перерасчёта геометрии при смене трека.
                QTimer.singleShot(0, self, self._refresh_player_hover)
        elif watched is self.tags_btn and e.type() == QEvent.EnabledChange and not watched.isEnabled():
            self._set_tags_revealed(False, immediate=True)
        elif watched is self.cover and e.type() == QEvent.Hide:
            self.cover_queue.set_cover_hovered(False)
        if e.type() == QEvent.Resize:
            if watched is self.cover:
                self._place_queue_handle()
            elif watched is self.tech_lbl:
                self.track_meta.fit_tech_label()
        if (e.type() == QEvent.MouseButtonPress and e.button() == Qt.LeftButton
                and isinstance(watched, QWidget) and watched.window() is self
                and not self._closing and self.queue_panel.isVisible()):
            tracks = self.queue_panel.visible_track_list()
            if tracks is not None:
                pos = e.position().toPoint()
                if watched is tracks.viewport():
                    if tracks.itemAt(pos) is None:
                        tracks.selectionModel().clear()
                elif (not tracks.isAncestorOf(watched) and watched is not tracks
                      and not isinstance(watched, (QToolButton, QLineEdit, QSlider))
                      and watched.childAt(pos) is None):
                    tracks.selectionModel().clear()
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
            elif e.key() in (Qt.Key_Escape, Qt.Key_A):
                tracks = self.queue_panel.visible_track_list()
                if tracks is not None:
                    if e.key() == Qt.Key_Escape and not e.modifiers() and tracks.selectedItems():
                        tracks.selectionModel().clear()
                        return True
                    if e.key() == Qt.Key_A and e.modifiers() == Qt.ControlModifier:
                        tracks.selectAll()
                        return True
        if watched is self.queue_panel.search and e.type() == QEvent.KeyPress and e.key() == Qt.Key_Escape:
            if self.queue_panel.search.text():
                self.queue_panel.search.clear()
            else:
                self.setFocus(Qt.ShortcutFocusReason)
            return True
        if watched is getattr(self, "vol", None):
            if self.volume_ui.handle_slider_event(e):
                return True
        if watched is getattr(self, "mute_btn", None):
            if self.volume_ui.handle_gesture(e):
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

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and not self.isFullScreen():
            start_system_drag(self)
            e.accept()
            return
        super().mousePressEvent(e)

    def wheelEvent(self, e):
        if self.is_mini_mode() and (e.modifiers() & Qt.ShiftModifier) and self.current_path is not None:
            dy = e.angleDelta().y()
            if dy != 0:
                step = self.cfg.seek_step if dy > 0 else -self.cfg.seek_step
                self.engine.seek(step)
                e.accept()
                return
        if (not self.is_mini_mode() and hasattr(self, "queue_panel")
                and self.queue_panel.isVisible()):
            qp_pos = self.queue_panel.mapFrom(self, e.position().toPoint())
            if self.queue_panel.rect().contains(qp_pos):
                super().wheelEvent(e)
                return
        if self.volume_ui.wheel_volume(e.angleDelta().y()):
            e.accept()
            return
        super().wheelEvent(e)

    def closeEvent(self, e):
        if self.tag_writer.request_close_when_done():
            QToolTip.showText(self.mapToGlobal(self.rect().center()),
                              "Saving audio tags. The window will close when finished.", self)
            e.ignore()
            return
        self._closing = True
        self.mini_ctrl.save_width_on_close()
        QApplication.instance().removeEventFilter(self)
        self.volume_ui.cancel_gesture(immediate=True)
        self.win_media.close()
        vol = self.volume_ui.read_volume(self.vol.value())
        if 0 <= vol <= 100:
            self._settings.setValue("volume", vol)
        self.chrome.persist_queue_width()
        self.playback.persist_queue_state()
        self.chrome.stop_timers()
        self.track_meta.shutdown()
        self.saved_playlists.shutdown()
        self.queue_panel.shutdown_thumbs()
        self.playback.save_resume_position_on_close()
        self.playlist.remember_current_track()
        self.queue_panel.sync_delegate()
        self.playlist.shutdown()
        self.playback.shutdown()
        self.replay.reset()
        self.engine.terminate()
        super().closeEvent(e)
        self.closing.emit(self)

    def paintEvent(self, e):
        self.chrome.paint_background()

    # --- фасад очереди и воспроизведения ------------------------------------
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
        self.playback.load_tracks(
            tracks,
            start_index,
            preserve_order=preserve_order,
            paused=paused,
            saved_playlist_id=saved_playlist_id,
            playlist_file=playlist_file,
            playlist_folder=playlist_folder,
            restore_shuffled=restore_shuffled,
        )

    def move_in_default_order(self, queue_idx: int, *, target_pos: int | None = None, delta: int | None = None):
        """Переместить трек в дефолтном порядке (до шафла) и сохранить на диск."""
        self.playback.move_in_default_order(queue_idx, target_pos=target_pos, delta=delta)

    def play_next_in_queue(self, queue_idx: int):
        self.playback.play_next_in_queue(queue_idx)

    def remove_from_queue(self, queue_idx: int):
        self.playback.remove_from_queue(queue_idx)

    def _show_queue_item_menu(self, queue_idx: int, global_pos: QPoint):
        if not (0 <= queue_idx < len(self.queue)):
            return
        m = self._audio_menu()
        path = self.queue[queue_idx]
        selected = self.playback.selected_rows()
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

        act = m.addAction("Play Next", lambda: apply_many(self.playback.play_next_many))
        act.setEnabled(self.index >= 0 and any(i not in (self.index, self.index + 1) for i in rows))
        self.favorites.populate_menu(m, paths)
        if self.cfg.audio_saved_playlists:
            self.saved_playlists.populate_add_menu(m, paths)
        m.addSeparator()
        available = path.is_file()
        if len(rows) == 1:
            m.addAction("Show in Explorer", lambda: reveal_in_explorer(path)).setEnabled(available)
            m.addAction("Edit Tags", lambda: self.open_tag_editor(path=path)).setEnabled(
                available and not self.tag_writer.is_busy())
        m.addAction("Copy File Path" if len(rows) == 1 else "Copy File Paths",
                    lambda: QApplication.clipboard().setText("\n".join(map(str, paths))))
        m.addSeparator()
        if not self.shuffle_enabled and len(rows) == 1 and path in self._ordered_queue:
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
        m.addAction("Remove from Queue", lambda: apply_many(self.playback.remove_many))
        if self.queue_panel.missing_paths.intersection(self.queue) or not available:
            m.addAction("Remove Unavailable Tracks", self.playback.remove_unavailable)
        m.exec(global_pos)
        from shiboken6 import isValid

        if isValid(m):
            m.deleteLater()

    def play_index(
        self,
        idx: int,
        *,
        start: float | None = None,
        paused: bool = False,
        ensure_visible: bool = True,
        navigating: bool = False,
    ) -> bool:
        return self.playback.play_index(
            idx,
            start=start,
            paused=paused,
            ensure_visible=ensure_visible,
            navigating=navigating,
        )

    def step(self, delta: int):
        self.playback.step(delta)

    def toggle_pause(self):
        self.playback.toggle_pause()

    def locate_current_track(self):
        """Открыть очередь (если закрыта) и прокрутить ровно к играющему треку."""
        self.playback.locate_current_track()

    def toggle_on_top(self):
        self.on_top = not self.on_top
        self.mini_pane.pin_btn.setChecked(self.on_top)
        apply_on_top(self, self.on_top, sync_titlebar=True)

    # --- редактор тегов и обложки -------------------------------------------
    def open_tag_editor(self, staged_image: Path | None = None, *, path: Path | None = None):
        self.tag_writer.open_editor(staged_image=staged_image, path=path)

    # --- клавиши, меню, drag&drop ------------------------------------------
    def _build_shortcuts(self):
        repeat_ids = {a.id for a in shortcuts.AUDIO_ACTIONS if a.repeat}
        actions = {
            "play_pause": self.toggle_pause,
            "next": lambda: self.step(+1),
            "previous": lambda: self.step(-1),
            "seek_back": lambda: self.engine.seek(-self.cfg.seek_step),
            "seek_fwd": lambda: self.engine.seek(+self.cfg.seek_step),
            "volume_up": lambda: self.volume_ui.wheel_volume(120),
            "volume_down": lambda: self.volume_ui.wheel_volume(-120),
            "mute": lambda: self.volume_ui.toggle_mute(),
            "repeat": self.playback.cycle_repeat,
            "shuffle": lambda: self.queue_panel.shuffle_btn.toggle(),
            "queue": self.toggle_queue,
            "favorite": self.toggle_favorite,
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
            if (e.modifiers() == Qt.ControlModifier and e.key() == Qt.Key_Z and self.playback.has_undo()
                    and (not self.is_queue_open() or self.queue_panel.is_queue_tab())):
                if not e.isAutoRepeat():
                    self.playback.undo_removal()
                e.accept()
                return
            if self.is_queue_open() and self.queue_panel.is_queue_tab():
                if e.key() == Qt.Key_Delete and not e.modifiers():
                    if not e.isAutoRepeat():
                        self.playback.remove_many(self.playback.selected_rows())
                    e.accept()
                    return
        media_keys = {
            Qt.Key.Key_MediaTogglePlayPause: self.toggle_pause,
            Qt.Key.Key_MediaPlay: lambda: self.playback.set_playback_paused(False),
            Qt.Key.Key_MediaPause: lambda: self.playback.set_playback_paused(True),
            Qt.Key.Key_MediaStop: self.playback.stop_playback,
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
            and self.is_queue_open()
            and self.queue_panel.is_playlists_tab()
            and self.saved_playlists.handle_delete_key(e.isAutoRepeat())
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
        return f"{label}\t{shortcuts.display(keys[0])}" if keys else label

    def contextMenuEvent(self, e):
        m = self._audio_menu()
        m.addAction(self._action_label("Settings…", "settings"), self.open_settings)
        top = m.addAction(self._action_label("Always on Top", "on_top"), self.toggle_on_top)
        top.setCheckable(True)
        top.setChecked(self.on_top)
        if not self.is_mini_mode():
            ql = m.addAction(self._action_label("Show Queue", "queue"), self.toggle_queue)
            ql.setCheckable(True)
            ql.setChecked(self.is_queue_open())
        if self.is_mini_mode():
            m.addAction("Expand Player", self.exit_mini_mode)
            if self._system_frame:
                m.addAction(self._action_label("Cycle Repeat", "repeat"), self.playback.cycle_repeat)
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
        edit_act.setEnabled(self.current_path is not None and not self.tag_writer.is_busy())
        rev = m.addAction("Show in Explorer", self._reveal)
        rev.setEnabled(self.current_path is not None)
        if self.current_path is not None:
            self.favorites.populate_menu(m, [self.current_path])
        if self.cfg.audio_saved_playlists and self.current_path is not None:
            self.saved_playlists.populate_add_menu(m, [self.current_path])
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
