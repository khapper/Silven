"""Главное окно настроек SettingsDialog."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import shortcuts, theme
from ..backup import ImportResult
from ..cache import LIMITS
from ..settings import Settings
from ..storage_ui import StoragePanel
from ..titlebar import attach_window_chrome, sync_titlebar_on_show
from ..widgets.common import apply_tooltip_policy
from .sections_general import (
    apply_look,
    build_appearance_section,
    build_player_section,
    check_updates,
    commit_scope_edits,
    create_mode_shortcut,
    current_look,
    glass_hint_for,
    make_default,
    on_look_scope_changed,
    on_update_checked,
    refresh_default,
    reset_look,
    save_general_settings,
    unregister_default,
    update_alpha_rows,
)
from .sections_media import (
    build_audio_display_section,
    build_audio_section,
    build_photo_section,
    save_audio_settings,
    save_photo_settings,
    update_marquee_rows,
)
from .sections_video import (
    build_clips_section,
    build_compress_section,
    build_controls_section,
    build_screenshots_section,
    build_slow_section,
    save_video_settings,
)
from .shortcuts_page import ShortcutsPage
from .widgets import Card, _NoWheelCombo, _combo, align_with_scrollbar, audio_device_combo


class SettingsDialog(QDialog):
    MODES = ("general", "video", "audio", "photo")
    _SECTION_TITLES = {
        "general": "General",
        "video": "Video",
        "audio": "Audio",
        "photo": "Photo",
    }
    _update_checked = Signal(object, object)

    def __init__(self, settings: Settings, parent=None, *, mode: str = "video"):
        super().__init__(parent)
        self.s = settings
        self._initial_mode = mode if mode in self.MODES else "video"
        self.mode = self._initial_mode
        self.setObjectName("SettingsDialog")
        from .. import __version__

        self._version = __version__
        self._video_encoders_started = False
        self.resize(700, 740)
        self._titlebar = attach_window_chrome(
            self,
            frame_mode=settings.window_frame_mode,
            title=self._title_for(self.mode),
            translucent=False,
            accept_drops=False,
            init_attrs=False,
            mode="compact",
            animations=lambda: settings.animations,
        )
        self.setWindowModality(Qt.WindowModal)
        self._titlebar.compact_bar.min_btn.hide()
        self._titlebar.compact_bar.max_btn.hide()
        self._titlebar.compact_bar._on_toggle_max = lambda: None

        # Строим отдельные страницы для каждого раздела: General (Appearance + System),
        # Video, Audio, Photo (последние три — с собственной вкладкой Shortcuts).
        self._scrolls: dict[str, QScrollArea] = {}
        self._mode_stacks: dict[str, QStackedWidget] = {}
        self.shortcuts_pages: dict[str, ShortcutsPage] = {}
        self._initial_bindings: dict[str, dict[str, list[str]]] = {}

        general_scroll, general_col = self._make_scroll_page()
        self._build_appearance_section(self._add_section(general_col, "Appearance"), settings)
        self._build_player_section(self._add_section(general_col, "System"), settings)
        storage = self._add_section(general_col, "Storage")
        limits = [("Auto" if n == 0 else "1 GB" if n == 1024 else f"{n} MB", n) for n in LIMITS]
        self.last_import_result: ImportResult | None = None
        self.storage = StoragePanel(
            _combo(limits, settings.cache_limit_mb),
            general_scroll,
            settings=settings,
            on_backup_imported=self._on_backup_imported,
        )
        storage.lay.addWidget(self.storage)
        general_col.addStretch(1)
        self._scrolls["general"] = general_scroll

        video_scroll, video_col = self._make_scroll_page()
        self._build_controls_section(self._add_section(video_col, "Playback & Controls"), settings)
        self._build_clips_section(self._add_section(video_col, "Saving clips"), settings)
        self._build_compress_section(self._add_section(video_col, "Compressing to a size limit"), settings)
        self._build_slow_section(self._add_section(video_col, "Speed segments"), settings)
        self._build_screenshots_section(self._add_section(video_col, "Screenshots"), settings)
        video_col.addStretch(1)
        self._scrolls["video"] = video_scroll

        audio_scroll, audio_col = self._make_scroll_page()
        self._build_audio_section(self._add_section(audio_col, "Audio playback"), settings)
        self._build_audio_display_section(self._add_section(audio_col, "Animations & Live Info"), settings)
        audio_col.addStretch(1)
        self._scrolls["audio"] = audio_scroll

        photo_scroll, photo_col = self._make_scroll_page()
        self._build_photo_section(self._add_section(photo_col, "Photo viewing & saving"), settings)
        photo_col.addStretch(1)
        self._scrolls["photo"] = photo_scroll

        # Общий шаг громкости колесом на вкладках Video и Audio синхронизируется в обе стороны.
        self.video_wheel.valueChanged.connect(lambda v: self._sync_wheel(self.audio_wheel, v))
        self.audio_wheel.valueChanged.connect(lambda v: self._sync_wheel(self.video_wheel, v))

        self.section_stack = QStackedWidget()
        for m in self.MODES:
            stack = QStackedWidget()
            stack.setContentsMargins(0, 0, 8, 0)
            stack.addWidget(self._scrolls[m])
            if m in ("video", "audio", "photo"):
                sp = ShortcutsPage(mode=m)
                self.shortcuts_pages[m] = sp
                self._initial_bindings[m] = {k: list(v) for k, v in sp.bindings.items()}
                stack.addWidget(sp)
            self._mode_stacks[m] = stack
            self.section_stack.addWidget(stack)

        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        done = QPushButton("Done")
        done.setProperty("primary", True)
        done.setDefault(True)
        done.clicked.connect(self._save)
        self._done_btn = done

        footer = QFrame(objectName="SettingsFooter")
        buttons = QHBoxLayout(footer)
        buttons.setContentsMargins(20, 12, 20, 14)
        buttons.setSpacing(10)
        credit = QLabel("Created by a.khapper & AI", objectName="Credit")
        buttons.addWidget(credit, 0, Qt.AlignVCenter)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        buttons.addWidget(done)
        for b in (cancel, done):
            b.setMinimumWidth(96)

        # Верхний переключатель разделов: General | Video | Audio | Photo
        section_bar = QHBoxLayout()
        section_bar.setContentsMargins(20, 12, 20, 4)
        section_bar.addStretch(1)
        sec_seg = QWidget(objectName="Segmented")
        sec_seg.setAttribute(Qt.WA_StyledBackground)
        sec_h = QHBoxLayout(sec_seg)
        sec_h.setContentsMargins(2, 2, 2, 2)
        sec_h.setSpacing(2)
        self.section_group = QButtonGroup(self)
        self._section_buttons: dict[str, QPushButton] = {}
        for i, m in enumerate(self.MODES):
            b = QPushButton(self._SECTION_TITLES[m], objectName="SegmentButton")
            b.setCheckable(True)
            b.setChecked(m == self.mode)
            b.setFocusPolicy(Qt.NoFocus)
            b.setMinimumWidth(96)
            self.section_group.addButton(b, i)
            self._section_buttons[m] = b
            sec_h.addWidget(b)
        self.section_group.idClicked.connect(lambda idx: self.set_section(self.MODES[idx]))
        section_bar.addWidget(sec_seg)
        section_bar.addStretch(1)

        # Подпереключатель Settings | Shortcuts (виден на Video / Audio / Photo)
        self.subtabs_wrap = QWidget()
        sub_row = QHBoxLayout(self.subtabs_wrap)
        sub_row.setContentsMargins(20, 4, 20, 4)
        sub_row.addStretch(1)
        sub_seg = QWidget(objectName="SubSegmented")
        sub_seg.setAttribute(Qt.WA_StyledBackground)
        sub_h = QHBoxLayout(sub_seg)
        sub_h.setContentsMargins(2, 2, 2, 2)
        sub_h.setSpacing(2)
        self.tab_group = QButtonGroup(self)
        for i, name in enumerate(("Settings", "Shortcuts")):
            b = QPushButton(name, objectName="SegmentButton")
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.setFocusPolicy(Qt.NoFocus)
            b.setMinimumWidth(104)
            self.tab_group.addButton(b, i)
            sub_h.addWidget(b)
        self.tab_group.idClicked.connect(self._switch_tab)
        sub_row.addWidget(sub_seg)
        sub_row.addStretch(1)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self._titlebar.compact_bar)
        lay.addLayout(section_bar)
        lay.addWidget(self.subtabs_wrap)
        lay.addWidget(self.section_stack, 1)
        lay.addWidget(footer)

        self.set_section(self.mode)

    @staticmethod
    def _make_scroll_page() -> tuple[QScrollArea, QVBoxLayout]:
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(20, 8, 20, 18)
        col.setSpacing(6)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        scroll.setFrameShape(QFrame.NoFrame)
        align_with_scrollbar(scroll, col)
        return scroll, col

    @staticmethod
    def _sync_wheel(target: QSpinBox, value: int) -> None:
        if target.value() != value:
            target.blockSignals(True)
            target.setValue(value)
            target.blockSignals(False)

    @property
    def wheel(self) -> QSpinBox:
        return self.audio_wheel if self.mode == "audio" else self.video_wheel

    @property
    def pages(self) -> QStackedWidget:
        return self._mode_stacks[self.mode]

    @property
    def general_scroll(self) -> QScrollArea:
        return self._scrolls[self.mode]

    @property
    def shortcuts_page(self) -> ShortcutsPage:
        return self.shortcuts_pages.get(self.mode, self.shortcuts_pages["video"])

    def _title_for(self, mode: str) -> str:
        return f"Settings — {self._SECTION_TITLES.get(mode, 'Video')}  ·  v{self._version}"

    def set_section(self, mode: str) -> None:
        if mode not in self.MODES:
            return
        self.mode = mode
        btn = self._section_buttons.get(mode)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
        stack = self._mode_stacks[mode]
        self.section_stack.setCurrentWidget(stack)
        self.setWindowTitle(self._title_for(mode))
        has_subtabs = mode in ("video", "audio", "photo")
        self.subtabs_wrap.setVisible(has_subtabs)
        if has_subtabs:
            idx = stack.currentIndex()
            sub_btn = self.tab_group.button(idx)
            if sub_btn is not None:
                sub_btn.setChecked(True)
            if idx == 1:
                self.shortcuts_pages[mode].ensure_built()
        if mode == "video":
            self._ensure_video_encoders_ready()

    def _ensure_video_encoders_ready(self) -> None:
        if self._video_encoders_started:
            return
        self._video_encoders_started = True
        self.encoder_choices.changed.connect(self._sync_done_enabled)
        self.encoder_choices.refresh()
        self._sync_done_enabled()

    def _sync_done_enabled(self) -> None:
        self._done_btn.setEnabled(
            not self._video_encoders_started
            or self.encoder_choices.valid
            or self.encoder_choices.scan_failed
        )

    def _switch_tab(self, index: int) -> None:
        if self.mode not in ("video", "audio", "photo"):
            return
        if index == 1:
            self.shortcuts_pages[self.mode].ensure_built()
        self._mode_stacks[self.mode].setCurrentIndex(index)
        sub_btn = self.tab_group.button(index)
        if sub_btn is not None and not sub_btn.isChecked():
            sub_btn.setChecked(True)

    def showEvent(self, e):
        super().showEvent(e)
        sync_titlebar_on_show(self)

    def nativeEvent(self, event_type, message):
        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            handled, res = tb.handle_native_event(event_type, message)
            if handled:
                return True, res
        return super().nativeEvent(event_type, message)

    @staticmethod
    def _add_section(col: QVBoxLayout, title: str) -> Card:
        if col.count():
            col.addSpacing(14)
        col.addWidget(QLabel(title.upper(), objectName="SectionTitle"))
        card = Card()
        col.addWidget(card)
        return card

    @staticmethod
    def _audio_device_combo(backend, saved_id: str) -> _NoWheelCombo:
        return audio_device_combo(backend, saved_id)

    def _mpv_audio_backend(self, preferred: str):
        """Найти живой экземпляр libmpv (player или engine) для списка аудиоустройств."""
        parent = self.parent()
        first = getattr(parent, preferred, None)
        if first is not None:
            return first
        other = "engine" if preferred == "player" else "player"
        second = getattr(parent, other, None)
        if second is not None:
            return second
        app = QApplication.instance()
        host = getattr(app, "_silven_resident_host", None) if app is not None else None
        if host is None:
            return None
        vwin = getattr(host, "_video_win", None)
        if vwin is not None and getattr(vwin, "player", None) is not None:
            return vwin.player
        aapp = getattr(host, "_audio_app", None)
        awin = getattr(aapp, "window", None) if aapp is not None else None
        if awin is not None and getattr(awin, "engine", None) is not None:
            return awin.engine
        return None

    # --- делегаты построения секций -----------------------------------------
    def _build_controls_section(self, card: Card, settings: Settings):
        build_controls_section(self, card, settings)

    def _build_clips_section(self, card: Card, settings: Settings):
        build_clips_section(self, card, settings)

    def _build_compress_section(self, card: Card, settings: Settings):
        build_compress_section(self, card, settings)

    def _build_slow_section(self, card: Card, settings: Settings):
        build_slow_section(self, card, settings)

    def _build_screenshots_section(self, card: Card, settings: Settings):
        build_screenshots_section(self, card, settings)

    def _build_audio_section(self, card: Card, settings: Settings) -> None:
        build_audio_section(self, card, settings)

    def _build_audio_display_section(self, card: Card, settings: Settings) -> None:
        build_audio_display_section(self, card, settings)

    def _update_marquee_rows(self):
        update_marquee_rows(self)

    def _build_photo_section(self, card: Card, settings: Settings) -> None:
        build_photo_section(self, card, settings)

    @staticmethod
    def _glass_hint_for(scope: str) -> str:
        return glass_hint_for(scope)

    def _build_appearance_section(self, card: Card, settings: Settings):
        build_appearance_section(self, card, settings)

    def _build_player_section(self, card: Card, settings: Settings):
        build_player_section(self, card, settings)

    # --- действия System / Appearance ---------------------------------------
    def _check_updates(self):
        check_updates(self)

    def _on_update_checked(self, info, exc):
        on_update_checked(self, info, exc)

    def _create_mode_shortcut(self, target_mode: str | None = None):
        create_mode_shortcut(self, target_mode)

    def _refresh_default(self):
        refresh_default(self)

    def _make_default(self):
        make_default(self)

    def _unregister(self):
        unregister_default(self)

    def _commit_scope_edits(self, *, only_changed: bool = False) -> None:
        commit_scope_edits(self, only_changed=only_changed)

    def _on_look_scope_changed(self, *_):
        on_look_scope_changed(self)

    def _current_look(self) -> dict:
        return current_look(self)

    def _schedule_preview(self, *_):
        self._preview_timer.start()

    def _apply_look(self, look: dict) -> None:
        apply_look(self, look)

    def _preview(self):
        self._apply_look(self._current_look())

    def _update_alpha_rows(self, *_):
        update_alpha_rows(self)

    def _reset_look(self):
        reset_look(self)

    def reject(self):
        self._preview_timer.stop()
        if self._applied_look != self._look0:
            theme.customize(**self._look0)
            theme.restyle(QApplication.instance())
            if getattr(self, "_titlebar", None) is not None:
                self._titlebar.restyle()
            self._applied_look = dict(self._look0)
        super().reject()

    def _on_backup_imported(self, result: ImportResult) -> None:
        """Применить импортированные настройки к открытым окнам и закрыть диалог без перезаписи старыми виджетами."""
        self.last_import_result = result
        self._preview_timer.stop()
        active_look_mode = "video" if self._initial_mode == "general" else self._initial_mode
        look = dict(self.s.look(active_look_mode))
        self._look0 = dict(look)
        self._apply_look(look)
        apply_tooltip_policy(self.s.show_tooltips)
        app = QApplication.instance()
        host = getattr(app, "_silven_resident_host", None) if app is not None else None
        if host is not None and hasattr(host, "apply_settings_to_open_windows"):
            host.apply_settings_to_open_windows(exclude=self.parent())  # type: ignore[attr-defined]
        QDialog.accept(self)

    def _save(self):
        s = self.s
        if self._video_encoders_started and not (self.encoder_choices.valid or self.encoder_choices.scan_failed):
            return

        save_video_settings(self, s)
        save_audio_settings(self, s)
        save_photo_settings(self, s)
        host, warmup_on, isolated = save_general_settings(self, s)

        for m, page in self.shortcuts_pages.items():
            if page.bindings != self._initial_bindings[m]:
                shortcuts.save(page.bindings, mode=m)
        app = QApplication.instance()
        if host is not None and hasattr(host, "apply_settings_to_open_windows"):
            host.apply_settings_to_open_windows(exclude=self.parent())  # type: ignore[attr-defined]
        if host is not None:
            host.set_enabled(warmup_on)  # type: ignore[attr-defined]
        elif app is not None and not isolated:
            app.setProperty("_silven_spawn_warmup_on_quit", bool(warmup_on))
        self.accept()
