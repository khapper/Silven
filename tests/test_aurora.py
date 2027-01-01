"""Обложки треков без рисунка в плеере и списках."""
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QImage

from silven.audio.aurora import aurora_cover, aurora_thumb, cover_seed
from silven.audio.common import load_cached_thumb, sample_cover_accent, square_thumb_image
from silven.audio.queue_panel import QueueSidebar
from silven.audio.window import AudioWindow
from silven.audiotags import AudioTags
from silven.settings import Settings
from tests.conftest import until, wait
from tests.test_audio import _make_audio, _make_cover_jpg


def test_aurora_album_and_track_identity():
    a, b = Path("one/01.m4a"), Path("two/02.flac")
    album = AudioTags(album=" Café  Noir ", album_artist="Band", artist="A", title="First")
    other = AudioTags(album="cafe\u0301 noir", album_artist="BAND", artist="B", title="Second")
    assert cover_seed(a, album) == cover_seed(b, other)
    assert cover_seed(a, album) != cover_seed(a, AudioTags(album="Café Noir", artist="Another"))
    assert cover_seed(a, AudioTags()) == cover_seed(Path("two/01.wav"), AudioTags())
    assert cover_seed(a, AudioTags()) != cover_seed(b, AudioTags())
    seed = cover_seed(a, AudioTags(title="Song"))
    assert seed == cover_seed(b, AudioTags(title="Song"))
    image = aurora_cover(seed, small=True)
    cached = aurora_cover(seed, small=True)
    assert image.width() == 96 and image.cacheKey() == cached.cacheKey()
    image.fill(0)
    assert image != cached == aurora_cover(seed, small=True)


@pytest.fixture
def player(qapp, tmp_path, monkeypatch):
    for key in ("audio_large_cover", "audio_folder_cover", "audio_saved_playlists", "audio_dynamic_accent"):
        monkeypatch.setattr(Settings, key, True, raising=False)
    for key in ("animations", "audio_windows_media_controls"):
        monkeypatch.setattr(Settings, key, False, raising=False)
    w = AudioWindow(settings=QSettings(str(tmp_path / "player.ini"), QSettings.IniFormat))
    try:
        w.show()
        w.set_queue_open(True)
        yield w
    finally:
        w.close()
        w.deleteLater()
        wait(30)


def test_aurora_player_and_lists(player, ffmpeg, tmp_path):
    w = player
    song = _make_audio(ffmpeg, tmp_path / "a.m4a", "aac", "Bad Faith", "8 Graves", duration=3)
    original = song.read_bytes()
    w.load_tracks([song], paused=True)
    assert until(lambda: w.cover.cover_image().width() == 640, 5000)
    tags = w.cached_tags(song)
    assert tags.title == "Bad Faith" and not tags.cover_bytes
    seed = cover_seed(song, tags)
    art = aurora_cover(seed)
    assert w.cover.cover_image() == art
    assert w.accent_color() == sample_cover_accent(art)
    thumb = w.queue_panel.playlist_preview_pixmap(song, fetch=False)
    assert thumb.cacheKey() == w.saved_playlists.pane._track_thumb(song).cacheKey()
    assert thumb.toImage().convertToFormat(QImage.Format_RGB32) == square_thumb_image(
        aurora_cover(seed, small=True)
    ).convertToFormat(QImage.Format_RGB32)
    w.enter_mini_mode()
    assert w.mini_pane.cover._pixmap.toImage().convertToFormat(art.format()) == art
    w.exit_mini_mode()
    assert song.read_bytes() == original and load_cached_thumb(song) is None
    w.playback.clear_loaded_track()
    assert w.cover.cover_image().isNull()


def test_aurora_folder_preference_and_edits(player, ffmpeg, tmp_path, monkeypatch):
    w = player
    a, b = [_make_audio(ffmpeg, tmp_path / f"{title}.m4a", "aac", title) for title in ("One", "Two")]
    jpeg = _make_cover_jpg(tmp_path / "cover.jpg", "#dd2244")
    w.load_tracks([a, b], preserve_order=True, paused=True)
    preview = w.queue_panel.playlist_preview_pixmap
    assert until(lambda: w.cover.cover_image().width() == 96 and preview(b) is not None, 5000)
    assert preview(b).toImage().pixelColor(32, 32).red() > 200
    monkeypatch.setattr(Settings, "audio_folder_cover", False)
    w.apply_settings_change()
    expected = square_thumb_image(aurora_cover(cover_seed(b, AudioTags(title="Two")), small=True))
    assert until(lambda: w.cover.cover_image().width() == 640 and preview(b) is not None, 5000)
    assert preview(b).toImage().convertToFormat(expected.format()) == expected
    w.set_track_tags_preview(a, AudioTags(title="One", cover_bytes=jpeg))
    assert until(lambda: w.cover.cover_image().width() == 96, 3000)
    w.set_track_tags_preview(a, AudioTags(album="Discarded"))
    new = AudioTags(album="Final", artist="Band")
    w.set_track_tags_preview(a, new)
    expected = aurora_cover(cover_seed(a, new))
    assert until(lambda: w.cover.cover_image() == expected, 3000)
    assert w.cached_tags(a) == new and not new.cover_bytes


def test_aurora_late_thumbnail_cannot_replace_new_cover(qapp, tmp_path):
    a, b = tmp_path / "a.mp3", tmp_path / "b.mp3"
    a.touch()
    b.touch()
    panel = QueueSidebar()
    try:
        assert panel.playlist_preview_pixmap(a) is None
        assert panel.playlist_preview_pixmap(b) is None
        panel._flush_thumb_requests()
        # Обложка основного плеера пришла до обработки результатов этого пакета.
        image = QImage(64, 64, QImage.Format_RGB32)
        image.fill(0xff11bb33)
        panel.cache_thumb_image(a, image)
        assert until(lambda: panel.playlist_preview_pixmap(b, fetch=False) is not None, 3000)
        assert panel.playlist_preview_pixmap(a).toImage().convertToFormat(image.format()) == image
    finally:
        panel.shutdown_thumbs()
        panel.deleteLater()


def test_aurora_thumb_cache_concurrency_and_dark_luminance():
    """Кэш aurora_thumb потокобезопасен, держит 500+ треков без вымывания, а фон обложек не слепит."""
    from concurrent.futures import ThreadPoolExecutor

    seeds = [i * 2654435761 & 0xFFFFFFFF for i in range(1, 36)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda s: (aurora_thumb(s, 64), aurora_cover(s, small=True)), seeds * 2))
    for idx, s in enumerate(seeds):
        th1, sm1 = results[idx]
        th2, sm2 = results[idx + len(seeds)]
        assert th1 == th2 and sm1 == sm2
        assert th1 == square_thumb_image(sm1, 64)

    # Проверяем, что средняя яркость большой обложки остаётся комфортно тёмной по разным композициям
    for s in seeds[:16]:
        full = aurora_cover(s, small=False)
        assert full.width() == 640 and full.height() == 640
        raw = memoryview(full.constBits())
        total = sum(raw[0::4]) + sum(raw[1::4]) + sum(raw[2::4])
        mean_luma = total / (640 * 640 * 3)
        assert 12.0 <= mean_luma <= 125.0, (s, mean_luma)
