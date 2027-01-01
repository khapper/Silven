"""Контрактные тесты композитной архитектуры и портов AudioWindow (silven/audio/)."""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QWidget

from silven.audio.chrome import AudioChromeController
from silven.audio.mini_controller import MiniModeController
from silven.audio.playback import AudioPlaybackController
from silven.audio.ports import (
    AudioChromeHost,
    MiniModeHost,
    PlaybackHost,
    SavedPlaylistsHost,
    TagWriterHost,
    TrackMetaHost,
    VolumeOverlayHost,
    WinMediaHost,
)
from silven.audio.saved_playlists_bridge import SavedPlaylistsBridge
from silven.audio.tag_writer import AudioTagWriter
from silven.audio.track_meta import TrackMetaController
from silven.audio.volume_overlay import VolumeOverlayController
from silven.audio.win_media import AudioSystemMediaController
from silven.audio.window import AudioWindow

AUDIO_PORTS = (
    WinMediaHost,
    TagWriterHost,
    VolumeOverlayHost,
    SavedPlaylistsHost,
    MiniModeHost,
    TrackMetaHost,
    PlaybackHost,
    AudioChromeHost,
)


def test_audiowindow_composition_and_ports(qapp, tmp_path):
    """AudioWindow собирается композицией и удовлетворяет всем Protocol-портам silven/audio/ports.py."""
    assert AudioWindow.__bases__ == (QWidget,)

    settings = QSettings(str(tmp_path / "audio_seams.ini"), QSettings.IniFormat)
    w = AudioWindow(settings=settings, lib_dir=tmp_path)
    try:
        assert isinstance(w.win_media, AudioSystemMediaController)
        assert isinstance(w.tag_writer, AudioTagWriter)
        assert isinstance(w.volume_ui, VolumeOverlayController)
        assert isinstance(w.saved_playlists, SavedPlaylistsBridge)
        assert isinstance(w.mini_ctrl, MiniModeController)
        assert isinstance(w.track_meta, TrackMetaController)
        assert isinstance(w.playback, AudioPlaybackController)
        assert isinstance(w.chrome, AudioChromeController)

        for port in AUDIO_PORTS:
            assert inspect.isclass(port)
            for name in port.__annotations__:
                if name == "cover_queue" and not w.is_system_frame():
                    continue
                assert hasattr(w, name), f"Missing {port.__name__} field: {name}"
            for name, val in vars(port).items():
                if name.startswith("__") or name == "_is_protocol":
                    continue
                if callable(val) or isinstance(val, (staticmethod, classmethod, property)):
                    assert hasattr(w, name), f"Missing {port.__name__} member: {name}"
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_win_media_controller_routes_commands_through_port_only():
    """AudioSystemMediaController маршрутизирует команды SMTC/Taskbar только через WinMediaHost."""
    calls: list[tuple[str, object]] = []
    holding = False
    host = SimpleNamespace(
        is_closing=lambda: False,
        tag_writer=SimpleNamespace(is_holding_file=lambda: holding),
        volume_ui=SimpleNamespace(muted=False, toggle_mute=lambda *, show_feedback=True: calls.append(("mute", show_feedback))),
        step=lambda delta: calls.append(("step", delta)),
        toggle_pause=lambda: calls.append(("toggle_pause", None)),
        set_playback_paused=lambda paused: calls.append(("paused", paused)),
    )
    ctrl = AudioSystemMediaController(host)
    ctrl._system_media = SimpleNamespace()  # имитируем активный SMTC
    ctrl._on_system_media_command("next")
    ctrl._on_system_media_command("pause")
    ctrl._on_taskbar_command("toggle_pause")
    ctrl._on_taskbar_command("toggle_mute")
    assert calls == [("step", 1), ("paused", True), ("toggle_pause", None), ("mute", False)]

    calls.clear()
    holding = True
    ctrl._on_system_media_command("next")
    ctrl._on_taskbar_command("toggle_pause")
    assert calls == []


def test_corrupted_volume_setting_falls_back_to_default(qapp, tmp_path):
    """Битое значение volume в QSettings не роняет создание AudioWindow."""
    settings = QSettings(str(tmp_path / "bad_vol.ini"), QSettings.IniFormat)
    settings.setValue("volume", "not-a-number")
    w = AudioWindow(settings=settings, lib_dir=tmp_path)
    try:
        assert w.volume_ui.vol.value() == 80
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_restore_shuffled_queue_survives_resolve_oserror(tmp_path, monkeypatch):
    """_try_restore_shuffled_queue не падает при OSError в Path.resolve()."""
    import json
    from pathlib import Path

    from silven.audio.playlist import AudioPlaylist

    settings = QSettings(str(tmp_path / "bad_shuffle.ini"), QSettings.IniFormat)
    a, b = tmp_path / "a.mp3", tmp_path / "b.mp3"
    a.write_bytes(b"")
    b.write_bytes(b"")
    pl = AudioPlaylist(settings=settings, lib_dir=tmp_path)
    pl.set_shuffle_for_load(True)
    pl.load_tracks([a, b], playlist_folder=tmp_path)

    host = SimpleNamespace(
        as_widget=lambda: None,
        qsettings=lambda: settings,
        playlist=pl,
        saved_playlists=SimpleNamespace(active_id=None),
    )
    ctrl = AudioPlaybackController(host)
    settings.setValue("audio_shuffle_source", ctrl.queue_source_key())
    settings.setValue("audio_shuffle_queue", json.dumps([str(b), str(a)]))

    monkeypatch.setattr(Path, "resolve", lambda _self: (_ for _ in ()).throw(OSError("drive offline")))
    idx = ctrl._try_restore_shuffled_queue(b)
    assert idx == 0
    assert pl.queue == [b, a]


def test_metadata_prop_with_text_only_tags_preserves_existing_cover(qapp, tmp_path):
    """_on_metadata_prop не затирает уже отрисованную обложку, если в кэше только текстовые теги."""
    from PySide6.QtGui import QColor, QImage

    from silven.audiotags import AudioTags

    settings = QSettings(str(tmp_path / "meta_cover.ini"), QSettings.IniFormat)
    w = AudioWindow(settings=settings, lib_dir=tmp_path)
    try:
        track = tmp_path / "song.mp3"
        track.write_bytes(b"")
        w.playlist.queue = [track]
        w.playlist.ordered_queue = [track]
        w.playlist.index = 0
        w.playlist.current_path = track

        img = QImage(32, 32, QImage.Format_ARGB32)
        img.fill(QColor("#3366cc"))
        w.cover.set_cover(None, decoded_image=img)
        assert not w.cover.cover_image().isNull()

        w.playlist.update_tags(track, AudioTags(title="", artist="", cover_bytes=None))
        w.playback._on_metadata_prop({"title": "Stream Title", "artist": "Stream Artist"})

        assert w.title_lbl.text() == "Stream Title"
        assert not w.cover.cover_image().isNull()
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_media_keys_respect_empty_player_stop_reset_and_close_stops_bitrate_timer(qapp, tmp_path):
    """Медиаклавиши идут через AudioPlaybackController, а closeEvent останавливает live_bitrate_timer."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent

    settings = QSettings(str(tmp_path / "media_keys.ini"), QSettings.IniFormat)
    w = AudioWindow(settings=settings, lib_dir=tmp_path)
    try:
        # На пустом плеере Key_MediaPlay не снимает паузу и не трогает engine
        w.playback.set_paused_ui(True)
        w.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_MediaPlay, Qt.NoModifier))
        assert w.playback.paused is True

        # С загруженным треком Key_MediaStop ставит паузу и сразу сбрасывает шкалу и метки времени
        track = tmp_path / "track.mp3"
        track.write_bytes(b"")
        w.playlist.queue = [track]
        w.playlist.ordered_queue = [track]
        w.playlist.index = 0
        w.playlist.current_path = track
        w.playback.duration = 120.0
        w.seek.setRange(0, 120_000)
        w.seek.setValue(45_000)
        w.playback.update_time_labels(45.0)
        w.playback.set_paused_ui(False)
        w.track_meta.live_bitrate_timer.start()

        w.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_MediaStop, Qt.NoModifier))
        assert w.playback.paused is True
        assert w.seek.value() == 0
        assert w.time_l.text() == "00:00"
    finally:
        w.close()
        assert not w.track_meta.live_bitrate_timer.isActive()
        w.deleteLater()
        qapp.processEvents()





def test_audio_window_connects_track_clear_and_volume_updates(qapp, tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(MiniModeController, "sync_from_current", lambda self: events.append("mini"))
    monkeypatch.setattr(AudioSystemMediaController, "sync_taskbar_state", lambda self: events.append("taskbar"))
    w = AudioWindow(settings=QSettings(str(tmp_path / "signals.ini"), QSettings.IniFormat), lib_dir=tmp_path)
    try:
        events.clear()
        w.volume_ui.sync_ui(37, False)
        assert events == ["taskbar"]
        w.playback.clear_loaded_track()
        assert events.count("mini") == 1
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_shuffle_source_key_precedence(tmp_path):
    import os

    from silven.audio.playlist import AudioPlaylist

    playlist = AudioPlaylist()
    saved = SimpleNamespace(active_id=None)
    host = SimpleNamespace(as_widget=lambda: None, playlist=playlist, saved_playlists=saved)
    controller = AudioPlaybackController(host)
    try:
        assert controller.queue_source_key() == ""
        playlist.load_tracks([], playlist_folder=tmp_path)
        assert controller.queue_source_key() == "dir:" + os.path.normcase(str(tmp_path))
        file = tmp_path / "Source.m3u8"
        playlist.load_tracks([], playlist_file=file, playlist_folder=tmp_path)
        assert controller.queue_source_key() == "m3u:" + os.path.normcase(str(file))
        saved.active_id = "123"
        assert controller.queue_source_key() == "saved:123"
    finally:
        playlist.shutdown()
