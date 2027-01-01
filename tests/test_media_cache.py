"""Дисковый кэш Silven, повторное открытие и интерфейс очистки."""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from threading import Event

import pytest
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QMessageBox

from silven import storage_ui
from silven.audio import playlist
from silven.audio.tag_cache import TrackCache, signature
from silven.audiotags import AudioTags
from silven.cache import CacheManager, MB
from tests.conftest import until


@pytest.fixture
def manager(tmp_path):
    return CacheManager(tmp_path / "cache", tmp_path / "cover_cache")


def _run(manager, paths):
    model = playlist.AudioPlaylist(schedule_fn=QTimer.singleShot, disk_tags=TrackCache(manager))
    try:
        model.load_tracks(paths, preserve_order=True)
        job = model.index_queue_tags(paths)
        job.result(timeout=5)
        assert until(lambda: len(model.tag_cache) == len(paths), timeout_ms=1500)
        return model.tag_cache
    finally:
        model.shutdown()


def test_reopen_only_reparses_changed_tracks(qapp, tmp_path, manager, monkeypatch):
    paths = [tmp_path / f"Трек {i}.mp3" for i in range(532)]
    for p in paths:
        p.write_bytes(b"v1")
    calls = []

    def read(p, **kwargs):
        calls.append(p)
        return AudioTags(title=p.stem, artist="Group", album="Album", album_artist="Band",
                         duration=153.7, track="1/2", date="2026", genre="Pop", cover_bytes=b"secret-cover")

    monkeypatch.setattr(playlist, "read_audio_tags", read)
    _run(manager, paths)
    assert len(calls) == 532
    calls.clear()
    fresh = CacheManager(manager.root, manager.covers)
    tracks = _run(fresh, paths)
    assert not calls
    assert tracks[paths[0]].title == paths[0].stem
    assert tracks[paths[0]].album_artist == "Band"
    assert tracks[paths[0]].duration == 153.7
    assert tracks[paths[0]].cover_bytes is None
    assert b"secret-cover" not in manager.tags.read_bytes()
    paths[1].write_bytes(b"changed")
    os.utime(paths[2], (1_600_000_000, 1_600_000_000))
    _run(fresh, paths)
    assert calls == paths[1:3]


def test_shared_real_metadata(qapp, ffmpeg, tmp_path, manager, monkeypatch):
    from tests.test_audio import _make_audio
    from silven.audio import saved_playlists as saved
    from silven.audio.favorites import FAVORITES_ID
    from silven.audio.common import ROLE_DURATION, ROLE_TITLE
    from silven.audiotags import write_audio_tags

    song = _make_audio(ffmpeg, tmp_path / "song.m4a", "aac", title="First", artist="Artist", duration=3)
    tags = _run(manager, [song])[song]
    assert tags.title == "First" and tags.duration > 2.9
    write_audio_tags(song, AudioTags(title="Second"), ffmpeg=ffmpeg, fields={"title"})
    assert _run(manager, [song])[song].title == "Second"
    reads = []
    monkeypatch.setattr(playlist, "read_audio_tags", lambda p, **kw: reads.append(p) or AudioTags())
    monkeypatch.setattr(saved, "media_cache", lambda: manager)
    store = saved.SavedPlaylists(QSettings(str(tmp_path / "lists.ini"), QSettings.IniFormat))
    pid = store.create("Local", [song])
    store.favorites.add([song])
    for key in (pid, FAVORITES_ID):
        pane = saved.SavedPlaylistsPane(store, list, lambda p: None, lambda: None)
        try:
            pane._show_playlist(key)
            assert until(lambda: pane._local_tags.get(song) is not None, timeout_ms=1000)
            pane._refresh_detail_list()
            assert pane._tracks.item(0).data(ROLE_TITLE) == "Second"
            assert pane._tracks.item(0).data(ROLE_DURATION)
        finally:
            pane.shutdown()
            pane.deleteLater()
    assert not reads
    manager.clear()
    assert store.get(pid)["tracks"] == [str(song)]
    assert store.favorites.contains(song) and song.exists()


def test_clear_during_index_and_recovery(qapp, tmp_path, manager, monkeypatch):
    p = tmp_path / "music.mp3"
    p.write_bytes(b"track")
    gate, entered = Event(), Event()

    def read(*args, **kwargs):
        entered.set()
        gate.wait(5)
        return AudioTags(title="Track")

    monkeypatch.setattr(playlist, "read_audio_tags", read)
    model = playlist.AudioPlaylist(disk_tags=TrackCache(manager))
    try:
        model.load_tracks([p])
        job = model.index_queue_tags([p])
        assert entered.wait(1)
        manager.clear("tags")
        gate.set()
        job.result(timeout=3)
        assert not manager.tags.exists()
    finally:
        gate.set()
        model.shutdown()

    manager.root.mkdir(exist_ok=True)
    manager.tags.write_bytes(b"not a SQLite database")
    _run(manager, [p])
    disk = TrackCache(manager)
    assert disk.lookup([p])[p].title == "Track"
    with closing(sqlite3.connect(manager.tags)) as db:
        db.execute("UPDATE tracks SET payload='invalid'")
        db.commit()
    assert not disk.lookup([p])
    _run(manager, [p])
    assert disk.lookup([p])[p].title == "Track"


def test_full_tags_and_file_race(manager, tmp_path):
    disk = TrackCache(manager)
    path = tmp_path / "song.flac"
    path.touch()
    stamp = signature(path)
    disk.save([(path, stamp, AudioTags(title="Edited", duration=12))], 0, full=True)
    disk.save([(path, stamp, AudioTags(title="Old"))], 0)
    assert disk.lookup([path])[path].title == "Edited"
    path.write_bytes(b"replacement")
    disk.save([(path, stamp, AudioTags(title="Stale"))], 0, full=True)
    assert not disk.lookup([path])
    disk.save([(path, signature(path), AudioTags(title="New"))], 0)
    assert disk.lookup([path])[path].title == "New"
    path.unlink()
    assert not disk.lookup([path])


def test_selective_clear_and_limit(manager, tmp_path):
    manager.root.mkdir()
    manager.covers.mkdir()
    user_files = [manager.root / "join.json", manager.root / "favorites.sqlite",
                  manager.covers / "photo.jpg", tmp_path / "track.mp3"]
    for path in user_files:
        path.write_bytes(b"untouched")
    oldest = manager.covers / ("0" * 24 + ".jpg")
    newest = manager.covers / ("1" * 24 + ".jpg")
    oldest.write_bytes(bytes(750_000))
    newest.write_bytes(bytes(750_000))
    os.utime(oldest, (1_600_000_000, 1_600_000_000))
    manager.gain.write_bytes(b"volume")
    manager.tags.write_bytes(b"tags")
    assert manager.sizes() == {"tags": 4, "gain": 6, "covers": 1_500_000}
    manager.limit_mb = 1
    manager.maintain(force=True)
    assert newest.exists() and not oldest.exists()
    assert sum(manager.sizes().values()) < MB
    assert manager.clear("gain") == {"tags": 4, "gain": 0, "covers": 750_000}
    assert not any(manager.clear().values())
    assert all(p.read_bytes() == b"untouched" for p in user_files)


def test_storage_panel(qapp, manager, monkeypatch, tmp_path):
    from silven.settings import Settings
    from silven.settings_ui import SettingsDialog

    manager.root.mkdir()
    manager.tags.write_bytes(b"fake")
    manager.gain.write_bytes(b"gain")
    monkeypatch.setattr(storage_ui, "media_cache", lambda: manager)
    cfg = Settings()
    cfg.q = QSettings(str(tmp_path / "storage.ini"), QSettings.IniFormat)
    dlg = SettingsDialog(cfg, mode="general")
    try:
        dlg.show()
        panel = dlg.storage
        assert until(lambda: panel.summary.text() == "8 B on disk")
        assert panel.details.isHidden()
        panel.manage.click()
        assert panel.details.isVisible()
        assert until(lambda: panel.buttons["tags"].isEnabled())
        assert not panel.buttons["covers"].isEnabled()
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.No)
        panel.buttons["tags"].click()
        assert manager.tags.exists()
        monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
        panel.buttons["tags"].click()
        assert until(lambda: panel.summary.text() == "4 B on disk")
        assert manager.gain.exists() and not manager.tags.exists()
        panel.buttons[None].click()
        assert until(lambda: panel.summary.text() == "Cache is empty")
        panel.limit.setCurrentIndex(panel.limit.findData(500))
        assert not cfg.cache_limit_mb
        panel.save_limit(cfg)
        assert cfg.cache_limit_mb == manager.limit_mb == 500
        panel.manage.click()
        assert panel.details.isHidden()
    finally:
        dlg.close()
        dlg.deleteLater()
        qapp.processEvents()

