"""Тесты компактного аудиоплеера (--audio), плейлистов .m3u/.m3u8 и редактора тегов/обложек."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from threading import Event

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QAbstractItemView, QFileDialog, QSplitter, QWidget

from silven import theme, winintegration as wi
from silven.audio import ROLE_INDEX, AudioApp, AudioTagDialog
from silven.audiotags import AudioTags, find_folder_cover, read_audio_tags, write_audio_tags
from silven.media import (
    expand_audio_inputs,
    is_audio,
    is_audio_folder,
    is_audio_or_playlist,
    is_playlist,
    read_m3u,
)
from silven.widgets.common import RoundMenu
from tests.conftest import until, wait


def _make_cover_jpg(path: Path, color: str = "#3366cc") -> bytes:
    img = QImage(96, 96, QImage.Format_RGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "JPEG", 92)
    return path.read_bytes()


def _make_audio(
    ffmpeg: str, path: Path, codec: str, title: str = "", artist: str = "", *, duration: float = 0.6,
) -> Path:
    cmd = [
        ffmpeg, "-v", "error", "-y",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}",
        "-c:a", codec,
    ]
    if title:
        cmd += ["-metadata", f"title={title}"]
    if artist:
        cmd += ["-metadata", f"artist={artist}"]
    cmd.append(str(path))
    subprocess.run(cmd, check=True)
    return path


def test_replaygain_applies_to_playing_track_and_uses_track_tags(qapp, quits, ffmpeg, tmp_path):
    from silven.audio.loudness import cached_measure

    plain = _make_audio(ffmpeg, tmp_path / "plain.wav", "pcm_s16le", duration=8)
    tagged = tmp_path / "tagged.flac"
    subprocess.run([
        ffmpeg, "-v", "error", "-i", str(plain), "-c:a", "flac",
        "-metadata", "REPLAYGAIN_TRACK_GAIN=-4.0 dB",
        "-metadata", "REPLAYGAIN_ALBUM_GAIN=+1.0 dB", str(tagged),
    ], check=True)

    app_ctrl = AudioApp()
    app_ctrl.settings = QSettings(str(tmp_path / "audio-player.ini"), QSettings.Format.IniFormat)
    app_ctrl.open([str(plain), str(tagged)])
    w = app_ctrl.window
    try:
        assert until(lambda: w.duration > 0 and not w.engine.get("pause"))
        w.replay.cache = tmp_path / "r128.sqlite"
        w.engine.set("volume", 42)
        w.cfg.set("audio_replaygain", "track")
        w._apply_audio_settings()
        assert until(lambda: w.replay.gain > 0 and not w.replay._ramp.isActive())
        assert w.engine.get("volume-gain") == pytest.approx(w.replay.gain, abs=1e-5)
        # Поправка из кэша округляется до 0,001 дБ при передаче в mpv.
        assert cached_measure(plain, None, w.replay.cache, Event()) == pytest.approx(w.replay.gain, abs=1e-3)
        assert w.engine.get("volume") == 42

        w.play_index(1)
        assert until(lambda: w.duration > 0 and not w.replay._ramp.isActive()
                     and w.engine.get("volume-gain") == pytest.approx(-4.0, abs=1e-5))
        w.cfg.set("audio_replaygain", "no")
        w._apply_audio_settings()
        assert w.replay.gain == 0.0 and w.engine.get("volume-gain") == 0.0
    finally:
        w.cfg.set("audio_replaygain", "no")
        w.close()
        w.deleteLater()


def test_replaygain_starts_with_queue_median_then_refines(qapp, tmp_path, monkeypatch):
    import sqlite3
    from unittest.mock import Mock

    from silven.audio import loudness

    tracks = [tmp_path / f"track{i}.wav" for i in range(3)]
    for path in tracks:
        path.touch()
    cache = tmp_path / "r128.sqlite"
    with sqlite3.connect(cache) as db:
        db.execute("CREATE TABLE gain(path TEXT PRIMARY KEY, bytes INTEGER, mtime INTEGER, db REAL)")
        db.executemany("INSERT INTO gain VALUES(?,?,?,?)", [
            (*loudness._file_key(path), gain) for path, gain in zip(tracks, (-8.0, -12.0))
        ])

    def scan(path, ffmpeg, cache, cancel, *, key, preview):
        assert path == tracks[2]
        preview(-14.0)
        finish.wait(5)
        return -16.0

    finish = Event()
    monkeypatch.setattr(loudness, "cached_measure", scan)
    replay = loudness.ReplayGain(Mock(), tmp_path, None)
    replay.cache = cache
    started = []
    try:
        replay.select(tracks[2], [], "track", lambda: started.append(replay.gain), queue=tracks)
        assert started == [-10.0]
        assert until(lambda: replay.gain == -13.0)
        finish.set()
        assert until(lambda: replay.gain == -16.0 and replay.active is None)

        replay.select(tracks[2], [], "track", lambda: started.append(replay.gain), queue=tracks)
        assert started == [-10.0, -16.0] and replay.active is None
        replay.select(tracks[0], [], "track", queue=tracks)
        assert replay.gain == -8.0 and replay.active is None
    finally:
        finish.set()
        replay.reset()


def test_media_audio_and_m3u_parsing(tmp_path):
    """media.py распознаёт аудиоформаты, чистые аудиопапки и читает .m3u/.m3u8."""
    assert is_audio("song.M4A") and is_audio("book.m4b") and is_audio("track.opus")
    assert not is_audio("clip.mp4") and not is_audio("pic.jpg")
    assert is_playlist("list.m3u8") and is_audio_or_playlist("list.m3u")

    sub = tmp_path / "album"
    sub.mkdir()
    t1 = sub / "2.m4a"; t1.write_bytes(b"a")
    t2 = sub / "10.m4a"; t2.write_bytes(b"b")
    t3 = sub / "1.mp3"; t3.write_bytes(b"c")
    assert is_audio_folder(sub)
    # Если в папке есть видео, она больше не считается «чистой аудиопапкой»
    vid = sub / "bonus.mp4"; vid.write_bytes(b"v")
    assert not is_audio_folder(sub)
    vid.unlink()

    m3u = tmp_path / "playlist.m3u8"
    m3u.write_text(
        "\ufeff#EXTM3U\n"
        "#EXTINF:123,First Track\n"
        '"album/10.m4a"\n'
        "https://example.com/stream.m4a\n"
        "album/missing.m4a\n"
        "album/2.m4a\n"
        f"{t3.resolve().as_uri()}\n",
        encoding="utf-8",
    )
    parsed = read_m3u(m3u)
    assert [p.name for p in parsed] == ["10.m4a", "2.m4a", "1.mp3"]

    expanded = expand_audio_inputs([m3u, sub])
    assert [p.name for p in expanded] == ["10.m4a", "2.m4a", "1.mp3"]


@pytest.mark.parametrize("ext,codec", [
    ("m4a", "aac"),
    ("mp3", "libmp3lame"),
    ("flac", "flac"),
    ("ogg", "libvorbis"),
    ("opus", "libopus"),
])
def test_audiotags_roundtrip_cover_keep_and_remove(ffmpeg, tmp_path, ext, codec):
    """Запись, чтение, сохранение обложки при правке текста и удаление обложки без перекодирования."""
    src = _make_audio(ffmpeg, tmp_path / f"track.{ext}", codec, title="Old", artist="OldArt")
    jpg = _make_cover_jpg(tmp_path / "cover_src.jpg")

    new_tags = AudioTags(
        title="Track One",
        artist="Silven",
        album="Journey's End",
        album_artist="OST Ensemble",
        date="2026",
        track="2/12",
        genre="Soundtrack",
    )
    write_audio_tags(src, new_tags, ffmpeg=ffmpeg, cover_action="set", cover_bytes=jpg)

    got = read_audio_tags(src, ffmpeg=ffmpeg, include_folder_cover=False)
    assert got.title == "Track One"
    assert got.artist == "Silven"
    assert got.album == "Journey's End"
    assert got.album_artist == "OST Ensemble"
    assert got.date.startswith("2026")
    assert got.track.split("/")[0] == "2"
    assert got.genre == "Soundtrack"
    assert got.cover_bytes is not None and len(got.cover_bytes) > 100

    # Правка только текста (album очищаем, cover_action="keep") сохраняет встроенную обложку
    edited = AudioTags(
        title="Renamed Title",
        artist="Silven",
        album="",
        album_artist="OST Ensemble",
        date="2026",
        track="2/12",
        genre="Soundtrack",
    )
    write_audio_tags(src, edited, ffmpeg=ffmpeg, cover_action="keep")
    got2 = read_audio_tags(src, ffmpeg=ffmpeg, include_folder_cover=False)
    assert got2.title == "Renamed Title"
    assert got2.album == ""
    assert got2.cover_bytes is not None

    # Удаление встроенной обложки
    write_audio_tags(src, edited, ffmpeg=ffmpeg, cover_action="remove")
    got3 = read_audio_tags(src, ffmpeg=ffmpeg, include_folder_cover=False)
    assert got3.cover_bytes is None


def test_audiotags_folder_cover_and_wav_guard(qapp, ffmpeg, tmp_path):
    """Если встроенной обложки нет, подхватывается cover.jpg рядом; для WAV обложка запрещена."""
    folder = tmp_path / "ost"
    folder.mkdir()
    m4a = _make_audio(ffmpeg, folder / "01.m4a", "aac", title="Intro")
    _make_cover_jpg(folder / "cover.jpg")
    assert find_folder_cover(m4a) == folder / "cover.jpg"
    tags = read_audio_tags(m4a, ffmpeg=ffmpeg, include_folder_cover=True)
    assert tags.cover_bytes is not None and tags.cover_from_folder is True

    # В диалоге Remove Cover выключен, пока обложка взята только из файла папки
    dlg = AudioTagDialog(m4a, tags)
    assert not dlg.btn_remove.isEnabled()
    dlg.close()
    dlg.deleteLater()
    qapp.processEvents()

    wav = _make_audio(ffmpeg, tmp_path / "plain.wav", "pcm_s16le")
    with pytest.raises(ValueError, match="does not support embedded cover"):
        write_audio_tags(wav, AudioTags(title="X"), ffmpeg=ffmpeg, cover_action="set", cover_bytes=b"123")


def test_winintegration_and_mainwindow_route_audio(make_window, media, tmp_path, audio_player_calls):
    """MainWindow перенаправляет аудио, .m3u8 и чистые аудиопапки в --audio, не трогая видео."""
    assert "--audio" in " ".join(wi.audio_player_command(["a.m4a"]))
    assert wi.launch_command(mode=wi.AUDIO)[0].endswith('--audio "%1"')
    assert ".m4a" in wi.AUDIO_EXTS and ".m3u8" in wi.AUDIO_EXTS

    w = make_window()
    w.open_files([str(media / "1.mp4")])
    assert until(lambda: not w.idle and w.duration > 0)

    audio_dir = tmp_path / "music"
    audio_dir.mkdir()
    m4a = audio_dir / "track.m4a"
    m4a.write_bytes(b"fake")
    m3u = tmp_path / "list.m3u8"
    m3u.write_text(str(m4a), encoding="utf-8")

    w.request_open([str(m4a), str(m3u)])
    w.request_open([str(audio_dir)])
    w.open_files([str(m4a)])
    assert len(audio_player_calls) == 3
    assert str(m4a) in audio_player_calls[0]
    assert audio_player_calls[1] == [str(audio_dir)]
    assert audio_player_calls[2] == [str(m4a)]
    assert w.current_path and Path(w.current_path).name == "1.mp4"


def test_audio_tag_dialog_paste_and_queue_sidebar(qapp, quits, ffmpeg, tmp_path, monkeypatch):
    """Теги/обложка, 0px-стык очереди, мини-обложки, курсор/drag и мини-плеер при сворачивании с Always on Top."""
    img = QImage(64, 64, QImage.Format_RGB32)
    img.fill(QColor("#30d158"))
    qapp.clipboard().setImage(img)

    a1 = _make_audio(ffmpeg, tmp_path / "a.m4a", "aac", title="Alpha", duration=5)
    cov_jpg = _make_cover_jpg(tmp_path / "cov.jpg", "#22aaff")
    write_audio_tags(a1, AudioTags(title="Alpha"), ffmpeg=ffmpeg, cover_action="set", cover_bytes=cov_jpg)
    a2 = _make_audio(ffmpeg, tmp_path / "b.m4a", "aac", title="Beta", duration=5)

    # include_cover=False пропускает байты обложки, но читает текстовые теги
    light = read_audio_tags(a1, include_folder_cover=False, include_cover=False)
    assert light.title == "Alpha" and light.cover_bytes is None

    dlg = AudioTagDialog(a1, AudioTags(title="Alpha"))
    dlg._paste_image()
    tags, action, cov = dlg.result_data()
    assert tags.title == "Alpha"
    assert action == "set" and cov and cov.startswith(b"\xff\xd8\xff")
    dlg.close()
    dlg.deleteLater()

    settings_path = str(tmp_path / "audio-player.ini")
    app_ctrl = AudioApp()
    app_ctrl.settings = QSettings(settings_path, QSettings.Format.IniFormat)
    try:
        app_ctrl.open([str(a1), str(a2)])
        w = app_ctrl.window
        assert w is not None
        assert until(lambda: w.duration > 0 and not w.cover._image.isNull())

        # Нет удалённых контролов скорости / A-B / счётчика Queue, кнопки на иконках, без тултипов и «руки»
        assert not hasattr(w, "ab_btn") and not hasattr(w, "speed_btn") and not hasattr(w, "queue_lbl")
        assert not hasattr(w.cover, "clicked")
        assert w.folder_btn is w.queue_panel.folder_btn and w.folder_btn._kind == "folder"
        assert w.folder_btn.text() == "" and w.tags_btn.text() == "" and w.repeat_btn.text() == "" and w.queue_btn.text() == ""
        assert w.tags_btn.isEnabled() and w._menu_slot.x() < w._top_right_widget.x()
        assert w.folder_btn.geometry().right() < w.queue_panel.header.geometry().left()
        assert w.folder_btn.geometry().right() < w.queue_panel.shuffle_btn.geometry().left()
        assert w.queue_btn.isCheckable() and w.queue_btn.isChecked()
        assert w.tags_btn.geometry().right() < w.title_lbl.geometry().left()
        assert w.favorite_btn.geometry().left() > w.title_lbl.geometry().right()
        assert abs(w.tags_btn.geometry().center().y() - w.title_lbl.geometry().center().y()) <= 4

        # Repeat переключается по кругу с обновлением векторного состояния
        assert w.repeat_mode == "all" and w.repeat_btn._state == "all"
        w.repeat_btn.click()
        assert w.repeat_mode == "one" and w.repeat_btn._state == "one"
        w.repeat_btn.click()
        assert w.repeat_mode == "off" and w.repeat_btn._state == "off"
        w.repeat_btn.click()
        assert w.repeat_mode == "all" and w.repeat_btn._state == "all"
        bad_tips = [
            w_child.toolTip()
            for w_child in w.findChildren(QWidget)
            if (isinstance(w_child, QAbstractButton) or w_child is w.cover or w_child is w.queue_panel.list)
            and w_child.toolTip()
        ]
        assert not bad_tips
        expected_hand = {w.cover_queue, w.seek, w.vol, w.mini_pane.vol, w.mini_pane.progress}
        hand_widgets = {
            w_child
            for w_child in w.findChildren(QWidget)
            if w_child.cursor().shape() == Qt.PointingHandCursor
        }
        assert hand_widgets == expected_hand

        # Очередь встроена справа в едином QSplitter (выдвижная направо), верхняя шапка покрывает всю ширину окна
        assert not w.queue_panel.isWindow()
        assert isinstance(w.splitter, QSplitter) and not w.splitter.childrenCollapsible()
        assert w.splitter.handleWidth() >= 6
        assert w.splitter.widget(0) is w.player_pane and w.splitter.widget(1) is w.queue_panel
        assert w.queue_panel.isVisible() and w.player_pane.isVisible()
        assert w.queue_panel.x() > w.player_pane.x()
        assert w.queue_panel.list.count() == 2
        assert a1 in w.queue_panel._thumbs  # мини-обложка в кэше очереди

        # Скролл вмещается полностью (не подрезается контейнером) и не прилипает к разделителю справа
        assert "paint" in type(w.queue_panel._delegate).__dict__
        sb = w.queue_panel.list.verticalScrollBar()
        assert sb.parent().width() >= sb.width()
        sb_right = sb.mapTo(w.queue_panel, QPoint(sb.width(), 0)).x()
        assert w.queue_panel.width() - sb_right >= 6

        avail = w.screen().availableGeometry()
        w.setGeometry(avail.left() + 40, avail.top() + 40, 680, 520)
        wait(40)
        w.restore_splitter_sizes()
        wait(20)
        g_before = QRect(w.geometry())
        w._titlebar.set_mode("compact")
        wait(20)
        assert w._titlebar.compact_bar.isVisible()
        assert w._titlebar.compact_bar.width() == w.width()
        assert w._titlebar._top_origin()[1] == w.width()
        assert w.geometry() == g_before

        # Перетаскивание окна за обложку и за область над очередью вызывает start_system_drag
        dragged = []
        monkeypatch.setattr("silven.audio.window.start_system_drag", lambda target: dragged.append(target))
        press_body = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPoint(200, 180),
            QPoint(w.geometry().x() + 200, w.geometry().y() + 180),
            Qt.LeftButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        w.mousePressEvent(press_body)
        assert dragged == [w]

        # Масштабирование двух панелей сплиттером сохраняет audio_queue_width и общую геометрию окна
        hw = w.splitter.handleWidth()
        pw = w.width() - 320 - hw
        w.splitter.setSizes([pw, 320])
        w.chrome.on_splitter_moved(pw, 1)
        wait(20)
        assert w.geometry() == g_before
        assert w.queue_panel.width() == 320
        assert app_ctrl.settings.status() == QSettings.Status.NoError
        saved = QSettings(settings_path, QSettings.Format.IniFormat)
        assert until(lambda: saved.value("audio_queue_width", type=int) == 320)

        # Переключение трека освобождает тяжелые full cover_bytes прежнего трека из кэша тегов
        queue_list = w.queue_panel.list
        pos = queue_list.visualItemRect(w.queue_panel.list.item(1)).center()
        assert queue_list.viewport().rect().contains(pos)
        QTest.mouseClick(queue_list.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
        assert w.index == 1 and w.current_path == a2
        assert until(lambda: w.title_lbl.text() == "Beta" and w.cached_tags(a1).cover_bytes is None)

        # Отдельная кнопка мини-плеера на верхней панели -> компактный мини-плеер без шапки
        saved_normal = QRect(w.geometry())
        assert w.mini_btn.isVisible()
        assert w.open_btn.isVisible()
        assert w._titlebar.compact_bar.mini_btn.isHidden()
        assert w._titlebar.compact_bar.settings_btn.isHidden()
        w.mini_btn.click()
        wait(40)
        assert w.is_mini_mode() is True and not w.isMinimized()
        assert w._titlebar.is_suppressed() is True
        assert not w._titlebar.compact_bar.isVisible()
        assert not w._titlebar.overlay_shown()
        assert not w._titlebar._trigger_wanted(w.mapToGlobal(QPoint(20, 4)))
        assert w.mini_pane.isVisible() and not w.splitter.isVisible()
        assert w.mini_pane.geometry() == w.rect()
        assert not hasattr(w.mini_pane, "seek_back_btn") and not hasattr(w.mini_pane, "seek_fwd_btn")
        mini = w.mini_pane
        assert (mini.width(), mini.height()) == (326, 78)
        for child in (
            mini.cover, mini.title_lbl, mini.artist_lbl, mini.time_lbl, mini.pin_btn,
            mini.min_btn, mini.restore_btn, mini.close_btn, mini.prev_btn, mini.play_btn,
            mini.next_btn, mini.repeat_btn, mini.mute_btn, mini.vol, mini.progress,
        ):
            rect = QRect(child.mapTo(mini, QPoint()), child.size())
            assert mini.rect().contains(rect), f"Clipped child: {child}"
        assert mini.prev_btn.x() >= mini.cover.geometry().right() + 8
        assert abs(mini.prev_btn.x() - mini.title_lbl.x()) <= 4
        assert mini.title_lbl.geometry().right() < mini.pin_btn.x()
        assert mini.pin_btn.geometry().right() < mini.time_lbl.x()
        assert mini.min_btn.geometry().right() < mini.restore_btn.x() < mini.close_btn.x()
        assert mini.restore_btn.geometry().right() < mini.close_btn.x()
        assert mini.artist_lbl.geometry().bottom() < mini.play_btn.y()
        assert mini.vol.width() >= 70
        controls = [mini.prev_btn, mini.play_btn, mini.next_btn, mini.repeat_btn, mini.mute_btn, mini.vol]
        assert all(a.geometry().right() < b.x() for a, b in zip(controls, controls[1:]))
        for button in controls:
            assert abs(button.geometry().center().y() - mini.play_btn.geometry().center().y()) <= 1
            assert button.geometry().bottom() < mini.progress.y()
        assert w.compact_geometry() == saved_normal

        # Перемотка вынесена на отдельную полосу, обложка отвечает за избранное, а повтор — отдельная кнопка.
        assert not w.mini_pane.min_btn.toolTip()
        assert not w.queue_panel.folder_btn.toolTip()
        assert not w.queue_panel.shuffle_btn.toolTip()
        assert until(lambda: w.duration > 0)
        w.engine.prop_changed.emit("time-pos", w.duration / 4)
        assert mini.progress.value() == 2500
        QTest.mousePress(mini.progress, Qt.LeftButton, pos=mini.progress.rect().center())
        assert w.playback.scrubbing
        QTest.mouseRelease(mini.progress, Qt.LeftButton, pos=mini.progress.rect().center())
        assert not w.playback.scrubbing and abs(mini.progress.value() - 5000) < 60
        mini_center = mini.cover.rect().center()
        QTest.mouseClick(mini.cover, Qt.LeftButton, Qt.NoModifier, mini_center)
        assert w.favorites.contains(a2)
        assert mini.cover._liked and mini.cover.accessibleName() == "Remove from Favorites"
        assert w.favorite_btn.accessibleName() == "Remove from Favorites"
        assert not mini.cover.grab().isNull()
        QTest.keyClick(w, Qt.Key_F)
        assert not w.favorites.contains(a2)
        assert not mini.cover._liked and mini.cover.accessibleName() == "Add to Favorites"

        assert w.repeat_mode == "all" and mini.repeat_btn._state == "all"
        QTest.mouseClick(mini.repeat_btn, Qt.LeftButton)
        assert w.repeat_mode == "one" and w.repeat_btn._state == "one" and mini.repeat_btn._state == "one"
        assert abs(mini.progress.value() - 5000) < 60
        QTest.mouseClick(mini.repeat_btn, Qt.LeftButton)
        assert w.repeat_mode == "off" and w.repeat_btn._state == "off" and mini.repeat_btn._state == "off"
        QTest.mouseClick(mini.repeat_btn, Qt.LeftButton)
        assert w.repeat_mode == "all" and w.repeat_btn._state == "all" and mini.repeat_btn._state == "all"

        # Кнопки и громкость/мут мини-плеера работают синхронно
        w.mini_pane.prev_btn.click()
        assert w.index == 0 and w.current_path == a1
        w.mini_pane.mute_btn.click()
        assert until(lambda: bool(w.engine.get("mute", False)) is True)
        w.mini_pane.vol.setValue(45)
        assert w.vol.value() == 45 and int(round(w.engine.get("volume", 0))) == 45

        # Булавка, клавиша T и контекстное меню управляют одним состоянием.
        assert not w.on_top and not mini.pin_btn.isChecked()
        QTest.mouseClick(mini.pin_btn, Qt.LeftButton)
        assert w.on_top and mini.pin_btn.isChecked()
        QTest.keyClick(w, Qt.Key_T)
        assert not w.on_top and not mini.pin_btn.isChecked()
        w.toggle_on_top()
        assert mini.pin_btn.isChecked()
        mini.min_btn.click()
        wait(30)
        assert w.on_top and mini.pin_btn.isChecked() and w.isMinimized()
        w.showNormal()
        wait(20)
        assert w.on_top and mini.pin_btn.isChecked() and w.is_mini_mode()
        mini.pin_btn.click()
        assert not w.on_top

        # Возврат к обычному окну восстанавливает размеры, сплиттер и шапку
        w.mini_pane.restore_btn.click()
        assert until(
            lambda: (not w.is_mini_mode())
            and (not w._titlebar.is_suppressed())
            and w.splitter.isVisible()
            and w.queue_panel.isVisible()
            and w.player_pane.isVisible()
        )
        assert w.geometry() == saved_normal
        assert w.queue_panel.width() == 320
        assert w._titlebar.compact_bar.isVisible()

        # Спуск громкости до 0 не дёргает ползунок вправо на 80 и игнорирует эхо во время drag
        w.vol.setSliderDown(True)
        w.vol.setValue(4)
        w.engine.prop_changed.emit("volume", 55.0)
        assert w.vol.value() == 4
        w.vol.setSliderDown(False)
        w.vol.setValue(0)
        assert until(lambda: abs(float(w.engine.get("volume", -1))) < 0.5)
        w.engine.prop_changed.emit("volume", 0.0)
        wait(20)
        assert w.vol.value() == 0 and w.mute_btn.text() == theme.icon("mute")

        # При минимальной высоте обложка не наползает на заголовок трека
        w.resize(*w.FULL_MIN_SIZE)
        wait(20)
        assert w.cover.geometry().bottom() < w.title_lbl.geometry().top()

        # Длинное название течёт и в основном плеере, и в компактном мини-плеере
        w.engine.set("pause", True)
        assert until(lambda: w.playback.paused)
        long_title = "Extremely Long Streaming Track Title That Definitely Overflows Both Players"
        w.set_track_tags_preview(w.current_path, AudioTags(title=long_title, artist="Alpha Artist"))
        wait(40)
        assert w.title_lbl.text() == long_title
        assert w.title_lbl._has_overflow() and w.title_lbl._timer.isActive()
        w.showMinimized()
        assert until(lambda: not w.title_lbl._timer.isActive() and not w.queue_panel._delegate._timer.isActive())
        w.showNormal()
        assert until(lambda: w.title_lbl._timer.isActive())
        w.mini_btn.click()
        wait(40)
        assert w.is_mini_mode() and w.mini_pane.title_lbl.text() == long_title
        assert w.mini_pane.title_lbl._has_overflow() and w.mini_pane.title_lbl._timer.isActive()
        w.mini_pane.restore_btn.click()
        assert until(lambda: not w.is_mini_mode())
        assert not w.mini_pane.title_lbl._timer.isActive()

        # Выдвижной плейлист справа: сворачивание/разворачивание без смещения плеера и сохранение после перезапуска
        avail = w.screen().availableGeometry()
        w.setGeometry(avail.left() + 40, avail.top() + 40, 680, 520)
        wait(30)
        w.restore_splitter_sizes()
        wait(20)
        g_open = QRect(w.geometry())
        pw_open = w.player_pane.width()
        qw_open = w.queue_panel.width()

        w.queue_btn.click()
        assert not w.is_queue_open() and not w.queue_btn.isChecked()
        assert until(lambda: not w.queue_panel.isVisible(), timeout_ms=1000)
        assert not w.queue_panel.isVisible() and w.player_pane.isVisible()
        assert w.geometry().x() == g_open.x() and w.geometry().y() == g_open.y() and w.height() == g_open.height()
        assert w.width() < g_open.width() and abs(w.player_pane.width() - pw_open) <= 2

        w.queue_btn.click()
        wait(30)
        assert w.is_queue_open() and w.queue_btn.isChecked() and w.queue_panel.isVisible()
        assert w.geometry().x() == g_open.x() and w.geometry().y() == g_open.y()
        assert w.player_pane.width() == pw_open and w.queue_panel.width() == qw_open

        ev_l = QKeyEvent(QEvent.Type.KeyPress, Qt.Key_L, Qt.NoModifier, "l")
        w.keyPressEvent(ev_l)
        assert not w.is_queue_open()
        assert until(lambda: not w.queue_panel.isVisible(), timeout_ms=1000)
        w.close()
        wait(80)

        app_ctrl_closed = AudioApp()
        app_ctrl_closed.settings = QSettings(settings_path, QSettings.Format.IniFormat)
        try:
            app_ctrl_closed.open([str(a1), str(a2)])
            wc = app_ctrl_closed.window
            assert wc is not None and not wc.is_queue_open()
            assert not wc.queue_panel.isVisible() and wc.player_pane.isVisible()
            assert wc.width() < wc.FULL_MIN_SIZE[0]
            wc.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key_L, Qt.NoModifier, "l"))
            wait(30)
            assert wc.is_queue_open() and wc.queue_panel.isVisible()
            assert wc.width() >= wc.FULL_MIN_SIZE[0]
        finally:
            if app_ctrl_closed.window is not None:
                app_ctrl_closed.window.close()
            wait(80)

        # Апгрейд старой узкой audio_geometry без очереди в единое широкое окно
        saved.remove("audio_queue_open")
        saved.setValue("audio_geometry", QRect(100, 100, 400, 520))
        saved.sync()
        app_ctrl2 = AudioApp()
        app_ctrl2.settings = QSettings(settings_path, QSettings.Format.IniFormat)
        try:
            app_ctrl2.open([str(a1), str(a2)])
            w2 = app_ctrl2.window
            assert w2 is not None and w2.width() >= w2.FULL_MIN_SIZE[0]
            assert w2.queue_panel.isVisible() and w2.player_pane.isVisible()
        finally:
            if app_ctrl2.window is not None:
                app_ctrl2.window.close()
            wait(80)
    finally:
        if app_ctrl.window is not None:
            app_ctrl.window.close()
        wait(100)


def test_audio_queue_scroll_marquee_reorder_and_folder_persistence(qapp, quits, ffmpeg, tmp_path, monkeypatch):
    """Сохранение скролла при выборе трека, бегущая строка (hover/current), ручной порядок до шафла и папка-плейлист."""
    QSettings().clear()
    dir_a = tmp_path / "dir_a"
    dir_b = tmp_path / "dir_b"
    dir_a.mkdir()
    dir_b.mkdir()

    tracks_a = []
    for i in range(1, 20):
        title = (
            "Very Long Overflowing Song Title For Queue Marquee Behavior Check"
            if i == 1
            else f"Track {i:02d}"
        )
        tracks_a.append(_make_audio(ffmpeg, dir_a / f"{i:02d}.m4a", "aac", title=title, artist=f"Artist {i:02d}"))

    b1 = _make_audio(ffmpeg, dir_b / "01_rock.m4a", "aac", title="Rock One", artist="Band R")
    b2 = _make_audio(ffmpeg, dir_b / "02_jazz.m4a", "aac", title="Jazz Two", artist="Band J")

    app_ctrl = AudioApp()
    app2 = None
    try:
        app_ctrl.open([str(tracks_a[3])])
        w = app_ctrl.window
        assert w is not None
        assert until(lambda: w.cached_tags_count() == len(tracks_a))

        # Кнопка play/pause и обработка медиа-клавиш без AttributeError
        assert w.play_btn.text() == theme.icon("pause")
        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_MediaTogglePlayPause, Qt.KeyboardModifier.NoModifier)
        w.keyPressEvent(ev)
        assert w.play_btn.text() == theme.icon("play")
        w.engine.set("pause", True)

        # Проверяем встроенную очередь (без горизонтального скролла + бегущая строка)
        avail = w.screen().availableGeometry()
        w.setGeometry(avail.left() + 40, avail.top() + 40, 680, 520)
        wait(40)
        assert w.queue_panel.isVisible()
        assert w.queue_panel.list.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        assert w.queue_panel.list.horizontalScrollBar().maximum() == 0

        dlg = w.queue_panel._delegate
        assert "paint" in type(dlg).__dict__
        assert not dlg._timer.isActive()  # короткий трек №4 играет, hover нет
        w.queue_panel.list.scrollToTop()
        wait(40)
        dlg.set_hovered_row(0)
        assert dlg._timer.isActive()
        dlg.set_hovered_row(1)
        assert not dlg._timer.isActive()
        dlg.set_hovered_row(-1)

        # Попиксельный скролл (без дыры внизу списка) и перемотка кликом по линии скроллбара
        assert w.queue_panel.list.verticalScrollMode() == QAbstractItemView.ScrollPerPixel
        sb = w.queue_panel.list.verticalScrollBar()
        assert sb.parent().width() == sb.width()
        assert sb.maximum() > 0

        # Активный длинный трек №1 тоже постоянно течёт даже без наведения
        w.play_index(0, paused=True, ensure_visible=True)
        wait(40)
        assert dlg._timer.isActive() and dlg._needs_animation()
        # Отрисовка очереди через кастомный делегат запрашивает мини-обложки для видимых треков
        w.queue_panel.list.grab()
        assert tracks_a[1] in w.queue_panel._no_cover or tracks_a[1] in w.queue_panel._thumbs or tracks_a[1] in w.queue_panel._pending_thumbs or tracks_a[1] in w.queue_panel._queued_thumb_reqs
        sb.setValue(0)
        wait(20)
        click_y = int(sb.height() * 0.85)
        sb.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPoint(sb.width() // 2, click_y),
            sb.mapToGlobal(QPoint(sb.width() // 2, click_y)),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        ))
        sb.mouseReleaseEvent(QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPoint(sb.width() // 2, click_y),
            sb.mapToGlobal(QPoint(sb.width() // 2, click_y)),
            Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
        ))
        assert sb.value() > sb.maximum() // 2

        # При клике по треку скроллбар не прыгает
        sb.setValue(sb.maximum() // 2)
        wait(40)
        saved_scroll = sb.value()
        mid_item = w.queue_panel.list.itemAt(w.queue_panel.list.viewport().rect().center())
        assert mid_item is not None
        picked_idx = mid_item.data(ROLE_INDEX)
        queue_list = w.queue_panel.list
        pos = queue_list.visualItemRect(mid_item).center()
        assert queue_list.viewport().rect().contains(pos)
        QTest.mouseClick(queue_list.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
        wait(60)
        assert w.index == picked_idx
        assert sb.value() == saved_scroll

        # Поиск по исполнителю и сохранение ROLE_INDEX
        w.queue_panel.search.setText("Artist 02")
        assert w.queue_panel.list.count() == 1
        assert w.queue_panel.list.item(0).data(ROLE_INDEX) == 1
        w.queue_panel.search.clear()

        # Клик строго на большую обложку открывает очередь (если закрыта) и прокручивает ровно к играющему треку
        monkeypatch.setattr("silven.audio.window.start_system_drag", lambda *_a: None)
        w.play_index(16, ensure_visible=False)
        wait(40)
        sb.setValue(0)
        wait(20)
        assert not w.queue_panel._row_fully_visible(16)
        QTest.mouseClick(w.cover, Qt.LeftButton, Qt.NoModifier, w.cover.cover_rect().center().toPoint())
        wait(30)
        assert w.queue_panel._row_fully_visible(16)

        sb.setValue(0)
        wait(20)
        w.set_queue_open(False)
        wait(30)
        QTest.mouseClick(w.cover, Qt.LeftButton, Qt.NoModifier, QPoint(1, 1))  # мимо обложки — очередь не открывается
        wait(20)
        assert not w.is_queue_open()
        QTest.mouseClick(w.cover, Qt.LeftButton, Qt.NoModifier, w.cover.cover_rect().center().toPoint())
        wait(40)
        assert w.is_queue_open() and w.queue_panel.isVisible() and w.queue_panel._row_fully_visible(16)

        # В шафле доступны Play Next и перетаскивание мышкой; после выключения шафла дефолтный порядок неизменен
        orig_a_order = w.ordered_queue()
        w.queue_panel.shuffle_btn.click()
        assert w.queue_panel.list.dragEnabled() is True
        pick_next_idx = next(i for i in range(len(w.queue)) if i != w.index and i != w.index + 1)
        picked_next_path = w.queue[pick_next_idx]
        cur_path_before = w.current_path
        w.play_next_in_queue(pick_next_idx)
        assert w.current_path == cur_path_before and w.queue[w.index + 1] == picked_next_path
        drag_order = list(reversed(range(len(w.queue))))
        drag_expected = [w.queue[i] for i in drag_order]
        w.playback.on_queue_reordered(drag_order)
        assert w.queue == drag_expected and w.ordered_queue() == orig_a_order
        w.queue_panel.shuffle_btn.click()
        assert w.queue == orig_a_order and w.ordered_queue() == orig_a_order

        # Ручная сортировка до шафла и сохранение между перезапусками + папкой
        monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **kw: str(dir_b)))
        assert app_ctrl.open_folder_dialog(w) is True
        assert w.queue == [b1, b2]

        # Ставим b2 первым в дефолтном порядке
        w.move_in_default_order(1, target_pos=0)
        assert w.ordered_queue() == [b2, b1]
        w.queue_panel.shuffle_btn.click()
        assert w.shuffle_enabled is True
        w.queue_panel.shuffle_btn.click()
        assert w.shuffle_enabled is False
        assert w.queue == [b2, b1]
        assert abs(w.queue_panel.shuffle_btn.geometry().right() - w.queue_panel.list.geometry().right()) <= 1
        assert abs(w.queue_panel.search.geometry().right() - w.queue_panel.list.geometry().right()) <= 1

        # Общие действия доступны в обоих режимах очереди.
        common = ["Play Next", "Add to Favorites", "Add to playlist", "Show in Explorer", "Edit Tags", "Copy File Path"]
        captured_menus: list[list[str]] = []
        monkeypatch.setattr(RoundMenu, "exec", lambda self, *_a: captured_menus.append(
            [a.text() for a in self.actions() if not a.isSeparator()]
        ))
        w._show_queue_item_menu(1, QPoint(0, 0))
        assert captured_menus[-1] == common + ["Move to Top", "Move Up", "Move Down", "Move to Bottom", "Remove from Queue"]
        w.queue_panel.shuffle_btn.click()
        other_idx = 1 if w.index == 0 else 0
        w._show_queue_item_menu(other_idx, QPoint(0, 0))
        assert captured_menus[-1] == common + ["Remove from Queue"]
        w.remove_from_queue(other_idx)
        assert len(w.queue) == 1 and w.queue_panel.list.count() == 1 and not w.next_btn.isEnabled()
        # Выключение шафла возвращает даже удалённые в шафле треки в их дефолтный порядок
        w.queue_panel.shuffle_btn.click()
        assert w.shuffle_enabled is False and w.queue == [b2, b1]
        assert w.queue_panel.list.count() == 2 and w.next_btn.isEnabled()

        w.close()
        wait(80)

        # Добавляем новый трек и имитируем перезапуск
        b3 = _make_audio(ffmpeg, dir_b / "03_added.m4a", "aac", title="Added Three", artist="Band N")
        app2 = AudioApp()
        assert app2.restore_playlist() is True
        assert app2.window is not None
        assert app2.window.ordered_queue() == [b2, b1, b3]
    finally:
        if app_ctrl.window is not None:
            app_ctrl.window.close()
        if app2 is not None and app2.window is not None:
            app2.window.close()
        wait(100)


@pytest.mark.parametrize("drop_kind", ["folder", "files", "one_file", "m3u"])
def test_audio_restores_last_dropped_folder(qapp, quits, ffmpeg, tmp_path, drop_kind):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _make_audio(ffmpeg, first / "01.wav", "pcm_s16le", duration=5)
    target_tracks = [_make_audio(ffmpeg, second / f"{n:02}.wav", "pcm_s16le", duration=5) for n in (1, 2)]
    m3u = tmp_path / "mix.m3u8"
    m3u.write_text("second/01.wav\nsecond/02.wav\n", encoding="utf-8")
    ini = str(tmp_path / "playlist-resume.ini")
    app = AudioApp()
    app.settings = QSettings(ini, QSettings.Format.IniFormat)
    restored = AudioApp()
    restored.settings = QSettings(ini, QSettings.Format.IniFormat)

    try:
        app.open([str(first)])
        window = app.window
        assert window is not None
        dropped = {"folder": [second], "files": target_tracks, "one_file": [target_tracks[0]],
                   "m3u": [m3u]}[drop_kind]
        window.paths_dropped.emit([str(p) for p in dropped])
        assert window.ordered_queue() == target_tracks
        window.play_index(1)
        assert window.current_path == target_tracks[1]
        window.close()

        assert restored.restore_playlist()
        assert restored.window.ordered_queue() == target_tracks
        assert restored.window.current_path == target_tracks[1]
    finally:
        for ctrl in (app, restored):
            if ctrl.window is not None:
                ctrl.window.close()


def test_audio_app_queue_and_live_tag_save(qapp, quits, ffmpeg, tmp_path, monkeypatch):
    """AudioApp открывает папку .m4a по порядку, переключает треки и сохраняет теги на играющем файле."""
    folder = tmp_path / "playlist_m4a"
    folder.mkdir()
    a1 = _make_audio(ffmpeg, folder / "1.m4a", "aac", title="Track 1", artist="Artist A")
    a2 = _make_audio(ffmpeg, folder / "2.m4a", "aac", title="Track 2", artist="Artist B")
    a10 = _make_audio(ffmpeg, folder / "10.m4a", "aac", title="Track 10", artist="Artist C")
    jpg = _make_cover_jpg(tmp_path / "new_cover.jpg", "#dd4422")

    routed_vid = []
    routed_pic = []
    monkeypatch.setattr(wi, "open_in_video_player", lambda p: routed_vid.append(list(p)))
    monkeypatch.setattr(wi, "open_in_photo_viewer", lambda p: routed_pic.append(list(p)))

    app_ctrl = AudioApp()
    try:
        # Открываем 2.m4a + постороннее видео -> видео в --video, музыкальная папка в очередь с индекса 1
        app_ctrl.open([str(a2), str(tmp_path / "clip.mp4")])
        assert routed_vid == [[str(tmp_path / "clip.mp4")]]
        w = app_ctrl.window
        assert w is not None
        assert [p.name for p in w.queue] == ["1.m4a", "2.m4a", "10.m4a"]
        assert w.index == 1
        assert until(lambda: w.duration > 0 and w.title_lbl.text() == "Track 2")

        # Переключение вперёд -> 10.m4a
        w.step(+1)
        assert w.index == 2
        assert until(lambda: w.current_path == a10 and w.title_lbl.text() == "Track 10")

        # Сохранение новых тегов и обложки на открытом треке a10 (с освобождением файла в mpv)
        def fake_release():
            w.engine.release_file()

        write_audio_tags(
            a10,
            AudioTags(title="Track 10 Edited", artist="New Artist", album="New Album"),
            ffmpeg=ffmpeg,
            cover_action="set",
            cover_bytes=jpg,
            before_replace=fake_release,
        )
        w.play_index(2, paused=True)
        assert until(lambda: "Track 10 Edited" in w.title_lbl.text() and "New Artist" in w.artist_lbl.text())
        assert not w.cover._pixmap.isNull()
        # Быстрая очередь кликов по всем кнопкам и пустому поиску не вызывает падений
        for _ in range(8):
            w.play_btn.click()
            w.next_btn.click()
            w.prev_btn.click()
            w.repeat_btn.click()
            w.mute_btn.click()
        w.queue_panel.search.setText("nonexistent_track_query")
        wait(20)
        assert w.queue_panel.list.count() == 0
        w.queue_panel.search.clear()
        wait(20)
        assert w.queue_panel.list.count() == 3
        assert a1.exists() and a2.exists()
    finally:
        if app_ctrl.window is not None:
            app_ctrl.window.close()
        wait(100)


def test_audio_start_paused_and_rapid_step_coalescing(qapp, ffmpeg, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    from silven.audio import AudioApp
    from silven.settings import Settings

    music_dir = tmp_path / "album"
    music_dir.mkdir()
    tracks = [music_dir / f"t{i}.m4a" for i in range(4)]
    for i, t in enumerate(tracks):
        _make_audio(ffmpeg, t, "aac", title=f"Track {i}")

    QSettings().clear()
    QSettings().setValue("audio_playlist_dir", str(music_dir))
    QSettings().setValue("audio_playlist_track", str(tracks[1]))
    Settings().set("audio_start_paused", True)

    ctrl = AudioApp(qapp)
    try:
        assert ctrl.restore_playlist() is True
        w = ctrl.window
        assert w is not None
        assert until(lambda: w.current_path == tracks[1])
        assert w.playback.paused is True

        calls = []
        orig_load = w.engine.load_file
        monkeypatch.setattr(w.engine, "load_file", lambda p, *a, **kw: (calls.append(p), orig_load(p, *a, **kw)))

        # Серия быстрых переключений подряд не дёргает mpv на каждый промежуточный трек
        for _ in range(6):
            w.step(1)
        assert until(lambda: len(calls) >= 1 and calls[-1] == w.current_path, 2000)
        assert len(calls) < 6
    finally:
        if ctrl.window is not None:
            ctrl.window.close()
        wait(100)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 resize messages")
def test_audio_resize_flushes_pending_frame_only_for_moving_origin(monkeypatch):
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace

    from silven.audio import chrome

    calls = []
    monkeypatch.setattr(chrome.QApplication, "platformName", lambda: "windows")
    monkeypatch.setattr(chrome.QApplication, "sendPostedEvents", lambda *_: calls.append("paint"))
    monkeypatch.setattr(ctypes.windll.dwmapi, "DwmFlush", lambda: calls.append("flush") or 0)
    host = SimpleNamespace(
        as_widget=lambda: None,
        qsettings=lambda: SimpleNamespace(value=lambda *a: True),
        is_mini_mode=lambda: False,
        is_system_frame=lambda: False,
        is_glass_frame_mode=lambda: False,
        isFullScreen=lambda: False,
        devicePixelRatioF=lambda: 1.0,
        track_meta=SimpleNamespace(refresh_track_labels=lambda: None),
        mini_ctrl=SimpleNamespace(
            maximize_from_mini=lambda: None,
            place_after_drag=lambda: None,
            set_mini_caption=lambda _: None,
        ),
    )
    ctrl = chrome.AudioChromeController(host)
    ctrl._live_resize = True
    ctrl._resize_trace = None
    ctrl._resize_frame_pending = False
    monkeypatch.setattr(ctrl, "set_live_resize", lambda _: None)
    msg = wintypes.MSG()
    for edge in range(1, 9):
        calls.clear()
        msg.wParam = edge
        for message in (0x0047, 0x0214, 0x0214):
            msg.message = message
            ctrl.handle_win_native_event(b"windows_generic_MSG", ctypes.addressof(msg))
        assert calls == (["paint", "flush"] if edge in (1, 3, 4, 5, 7) else [])


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 frame geometry")
@pytest.mark.parametrize("wparam", [0, 1])
def test_audio_frame_glass_extent(monkeypatch, wparam):
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace

    from silven.audio import chrome

    monkeypatch.setattr(chrome.QApplication, "platformName", lambda: "windows")
    rects = (wintypes.RECT * 3)()
    rects[0] = wintypes.RECT(0, 50, 900, 750)

    def default_frame(hwnd, message, wparam_, lparam_):
        rects[0] = wintypes.RECT(8, 82, 892, 742)
        return 0

    monkeypatch.setattr(ctypes.windll.user32, "DefWindowProcW", default_frame)
    monkeypatch.setattr(ctypes.windll.user32, "IsZoomed", lambda _: False)
    msg = wintypes.MSG()
    msg.message, msg.wParam, msg.lParam = chrome._WM_NCCALCSIZE, wparam, ctypes.addressof(rects)
    host = SimpleNamespace(
        as_widget=lambda: None,
        qsettings=lambda: SimpleNamespace(value=lambda *a: True),
        is_mini_mode=lambda: False,
        is_system_frame=lambda: False,
        is_glass_frame_mode=lambda: True,
        isFullScreen=lambda: False,
        devicePixelRatioF=lambda: 1.5,
        track_meta=SimpleNamespace(refresh_track_labels=lambda: None),
        mini_ctrl=SimpleNamespace(
            maximize_from_mini=lambda: None,
            place_after_drag=lambda: None,
            set_mini_caption=lambda _: None,
        ),
    )
    ctrl = chrome.AudioChromeController(host)
    assert ctrl.handle_win_native_event(b"windows_generic_MSG", ctypes.addressof(msg)) == (True, 0)
    r = rects[0]
    assert (r.left, r.top, r.right, r.bottom) == (1, 50, 899, 749)

    # При IsZoomed=True и wparam=1 область урезается на толщину системной рамки
    rects[0] = wintypes.RECT(-8, -8, 1928, 1048)
    monkeypatch.setattr(ctypes.windll.user32, "IsZoomed", lambda _: True)
    monkeypatch.setattr(ctypes.windll.user32, "GetSystemMetrics", lambda idx: 4 if idx in (32, 33, 92) else 0)
    monkeypatch.setattr(ctypes.windll.user32, "MonitorFromWindow", lambda *_: 0)
    msg.wParam = 1
    assert ctrl.handle_win_native_event(b"windows_generic_MSG", ctypes.addressof(msg)) == (True, 0)
    rz = rects[0]
    assert (rz.left, rz.top, rz.right, rz.bottom) == (0, 0, 1920, 1040)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 frame hit test")
def test_audio_frame_resize_handles_on_negative_monitor(monkeypatch):
    import ctypes
    from ctypes import wintypes

    from silven.audio import chrome

    def window_rect(hwnd, pointer):
        rect = ctypes.cast(pointer, ctypes.POINTER(wintypes.RECT)).contents
        rect.left, rect.top, rect.right, rect.bottom = -900, -50, -100, 550
        return 1

    monkeypatch.setattr(ctypes.windll.user32, "GetWindowRect", window_rect)
    monkeypatch.setattr(ctypes.windll.user32, "IsZoomed", lambda _: False)
    msg = wintypes.MSG()
    msg.message = chrome._WM_NCHITTEST
    for (x, y), hit in (
        ((-893, 200), 10), ((-107, 200), 11), ((-500, -43), 12), ((-500, 543), 15),
        ((-893, -43), 13), ((-107, -43), 14), ((-893, 543), 16), ((-107, 543), 17),
        ((-500, 200), 1),
    ):
        msg.lParam = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
        assert chrome.audio_frame_event(msg, 1.5) == (True, hit)


def test_audio_native_client_matches_drawn_surface(qapp):
    if sys.platform != "win32" or qapp.platformName() != "windows":
        pytest.skip("requires the Windows QPA plugin")
    import ctypes
    from ctypes import wintypes

    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    settings = Settings()
    previous_mode = settings.window_frame_mode
    settings.set("window_frame_mode", "native_1px")
    try:
        w = AudioWindow()
        try:
            w.show()
            hwnd = wintypes.HWND(int(w.winId()))
            for opened in (True, False, True):
                w.set_queue_open(opened)
                qapp.processEvents()
                client, frame = wintypes.RECT(), wintypes.RECT()
                user32 = ctypes.windll.user32
                assert user32.GetClientRect(hwnd, ctypes.byref(client))
                assert user32.GetWindowRect(hwnd, ctypes.byref(frame))
                dpr = w.devicePixelRatioF()
                client_w = client.right - client.left
                assert abs(w._titlebar.compact_bar.width() * dpr - client_w) <= 2
                assert abs(w.splitter.width() * dpr - client_w) <= 2
                assert (frame.right - frame.left) - client_w == 2
        finally:
            w.close()
    finally:
        settings.set("window_frame_mode", previous_mode)


def test_audio_volume_gesture_and_mute_sync(qapp, quits, ffmpeg, tmp_path):
    """Клики, микродвижения и перетаскивание mute_btn всегда синхронны с реальным состоянием звука."""
    QSettings().clear()
    track = _make_audio(ffmpeg, tmp_path / "01.m4a", "aac", title="Tone", artist="Test")
    app_ctrl = AudioApp()
    try:
        app_ctrl.open([str(track)])
        w = app_ctrl.window
        assert w is not None
        assert until(lambda: w.duration > 0)
        w.volume_ui.on_slider(50)
        wait(20)
        assert not w.volume_ui.muted and bool(w.engine.get("mute", False)) is False
        assert w.mute_btn.text() == theme.icon("volume")

        # Обычный клик по mute_btn сразу синхронизирует флаг, иконку и оверлей
        QTest.mouseClick(w.mute_btn, Qt.LeftButton)
        wait(30)
        assert w.volume_ui.muted is True and bool(w.engine.get("mute", False)) is True
        assert w.mute_btn.text() == theme.icon("mute")
        assert w.volume_ui.caption.text() == "Muted"
        assert w.volume_ui.panel.height() == 26

        # Микродвижение (< порога) и отпускание чуть у края не теряют клик
        p0 = w.mute_btn.rect().center()
        g0 = w.mute_btn.mapToGlobal(p0)
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseButtonPress, p0, g0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        ))
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseMove, p0 + QPoint(2, 0), g0 + QPoint(2, 0), Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
        ))
        edge_p = w.mute_btn.rect().bottomRight() + QPoint(3, 3)
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseButtonRelease, edge_p, w.mute_btn.mapToGlobal(edge_p),
            Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
        ))
        wait(30)
        assert w.volume_ui.muted is False and bool(w.engine.get("mute", False)) is False
        assert w.mute_btn.text() == theme.icon("volume")
        assert w.volume_ui.caption.text() == "Volume"

        # Двойной клик (MouseButtonDblClick) тоже корректно переключает mute
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseButtonDblClick, p0, g0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        ))
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseButtonRelease, p0, g0, Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
        ))
        wait(30)
        assert w.volume_ui.muted is True and bool(w.engine.get("mute", False)) is True

        # Повышение громкости драгом (> 0%) при активном mute автоматически снимает mute
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseButtonPress, p0, g0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        ))
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseMove, p0 + QPoint(14, 0), g0 + QPoint(14, 0), Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
        ))
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseMove, p0 + QPoint(38, 0), g0 + QPoint(38, 0), Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
        ))
        w.volume_ui.handle_gesture(QMouseEvent(
            QEvent.Type.MouseButtonRelease, p0 + QPoint(38, 0), g0 + QPoint(38, 0),
            Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
        ))
        wait(30)
        assert w.volume_ui.muted is False and bool(w.engine.get("mute", False)) is False
        assert w.vol.value() > 50
        assert w.mute_btn.text() == theme.icon("volume")

        # Снижение громкости до 0% — тишина без флага mute
        w.volume_ui.on_slider(0)
        wait(20)
        assert w.vol.value() == 0
        assert w.volume_ui.muted is False and bool(w.engine.get("mute", False)) is False
        assert w.volume_ui.caption.text() == "Volume" and w.volume_ui.percent.text() == "0%"
        assert w.mute_btn.text() == theme.icon("mute")

        # Плавное появление и плавное затухание плашки после мута (без скачка в 0.08 на старте fade-out)
        w.cfg.set("animations", True)
        w.volume_ui.toggle_mute()
        assert until(lambda: w.volume_ui.alpha >= 0.99, timeout_ms=400)
        w.volume_ui.fade_feedback(False)
        wait(120)
        assert w.volume_ui.alpha > 0.50 and w.volume_ui.wrap.isVisible()
        assert until(lambda: w.volume_ui.alpha == 0.0 and not w.volume_ui.wrap.isVisible(), timeout_ms=800)
    finally:
        if app_ctrl.window is not None:
            app_ctrl.window.close()
        wait(80)


def test_audio_saved_playlists_polish_and_controls(qapp, quits, ffmpeg, tmp_path, monkeypatch):
    """Вкладка Playlists: segmented tabs, масштаб на 210px, 1-клик трека, удаление через меню, поиск и drop."""
    from PySide6.QtCore import QMimeData, QUrl
    from silven.settings import Settings

    QSettings().clear()
    settings = Settings()
    prev_saved = settings.audio_saved_playlists
    settings.set("audio_saved_playlists", True)
    settings.set("audio_start_paused", True)
    music = tmp_path / "music"
    music.mkdir()
    # При явном открытии файла воспроизведение стартует сразу. За время
    # проверки Ctrl+клика короткий трек успевал закончиться на загруженной машине.
    t1 = _make_audio(ffmpeg, music / "01.m4a", "aac", title="Alpha Song", artist="Artist A", duration=8)
    t2 = _make_audio(ffmpeg, music / "02.m4a", "aac", title="Beta Song", artist="Artist B", duration=8)
    extra = _make_audio(ffmpeg, tmp_path / "03_extra.m4a", "aac", title="Gamma Drop", artist="Artist C")

    app_ctrl = AudioApp()
    try:
        app_ctrl.open([str(t1)])
        w = app_ctrl.window
        assert w is not None and w.saved_playlists.pane is not None
        assert until(lambda: w.cached_tags_count() == 2)

        # Вкладки видимы, без дублирования «Queue» в шапке, без тултипов; рука только на ползунках и ручке очереди
        assert w.queue_panel._tabs.isVisible()
        assert w.queue_panel._tabs.currentIndex() == 0
        assert w.queue_panel.header.text() == "2 tracks"
        assert not [
            c.toolTip() for c in w.findChildren(QWidget)
            if isinstance(c, QAbstractButton) and c.toolTip()
        ]
        assert {
            c for c in w.findChildren(QWidget) if c.cursor().shape() == Qt.PointingHandCursor
        } == {w.cover_queue, w.seek, w.vol, w.mini_pane.vol, w.mini_pane.progress}

        # Переходим на Playlists, создаём подборку и проверяем отсутствие скролла / обрезки на узкой ширине
        pane = w.saved_playlists.pane
        pid = pane.store.create("Favorites Mix", [t1, t2])
        w.queue_panel.show_playlists()
        wait(30)
        assert w.queue_panel._tabs.currentIndex() == 1
        assert pane._list.count() == 2
        assert pane._list.item(0).text() == "Favorites"
        assert pane._list.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        assert w.queue_panel._tabs._buttons[1].text() == "Playlists"
        assert pane._overview_title.text() == "1 saved playlist"
        assert pane._overview_search.isHidden()
        pane._search_btn.click()
        assert pane._overview_search.isVisible()
        pane._overview_search.setText("missing")
        assert pane._list.count() == 0
        assert w.queue_panel._tabs._buttons[1].text() == "Playlists"
        assert pane._overview_title.text() == "0 results"
        pane._overview_search.setText("favorites mix")
        assert pane._overview_title.text() == "1 result"
        QTest.keyClick(pane._overview_search, Qt.Key_Escape)
        assert pane._list.count() == 2
        assert pane._overview_title.text() == "1 saved playlist"
        QTest.keyClick(pane._overview_search, Qt.Key_Escape)
        assert pane._overview_search.isHidden()

        w.resize(w.FULL_MIN_SIZE[0], 520)
        w.splitter.setSizes([w.PLAYER_MIN_WIDTH, 210])
        wait(40)
        assert pane._overview_more.geometry().right() <= pane.width()

        # Открываем плейлист и проверяем теги + кнопки шапки на 210px
        pane._show_playlist(pid)
        assert until(lambda: pane._tracks.count() == 2)
        assert pane._detail_more.geometry().right() <= pane.width()
        assert pane._tracks.horizontalScrollBarPolicy() == Qt.ScrollBarAlwaysOff

        # Ctrl+клик только выделяет, не переключая текущий трек
        it2_rect = pane._tracks.visualItemRect(pane._tracks.item(1))
        pos2 = it2_rect.center()
        pane._tracks.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, pos2, pane._tracks.viewport().mapToGlobal(pos2),
            Qt.LeftButton, Qt.LeftButton, Qt.ControlModifier,
        ))
        pane._tracks.mouseReleaseEvent(QMouseEvent(
            QEvent.Type.MouseButtonRelease, pos2, pane._tracks.viewport().mapToGlobal(pos2),
            Qt.LeftButton, Qt.NoButton, Qt.ControlModifier,
        ))
        wait(30)
        assert w.current_path == t1

        # Обычный 1-клик по второму треку сразу запускает его, оставаясь в детальном виде Playlists
        pane._tracks.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, pos2, pane._tracks.viewport().mapToGlobal(pos2),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        ))
        pane._tracks.mouseReleaseEvent(QMouseEvent(
            QEvent.Type.MouseButtonRelease, pos2, pane._tracks.viewport().mapToGlobal(pos2),
            Qt.LeftButton, Qt.NoButton, Qt.NoModifier,
        ))
        assert until(lambda: w.current_path == t2)
        assert w.queue_panel._tabs.currentIndex() == 1
        assert pane._pages.currentIndex() == 1

        # Поиск отключает перетаскивание (чтобы не терять скрытые треки), очистка возвращает
        pane._track_search.setText("Alpha")
        wait(20)
        assert pane._tracks.count() == 1 and not pane._tracks.dragEnabled()
        pane._track_search.clear()
        wait(20)
        assert pane._tracks.count() == 2 and pane._tracks.dragEnabled()

        # Внешний Drag&Drop файла прямо в открытый плейлист добавляет трек
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(extra))])
        from PySide6.QtGui import QDropEvent
        drop_pos = pane._tracks.viewport().rect().center()
        pane._tracks.dropEvent(QDropEvent(
            drop_pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier,
        ))
        assert until(lambda: pane._tracks.count() == 3)

        # Удаление доступно через контекстное меню, без крестика поверх длительности.
        first = pane._tracks.item(0)
        from silven.audio.common import ROLE_PATH
        with monkeypatch.context() as patch:
            def choose_remove(menu, *_):
                next(a for a in menu.actions() if a.text() == "Remove from playlist").trigger()
            patch.setattr(RoundMenu, "exec", choose_remove)
            pane._show_track_menu(QPoint(), first.data(ROLE_PATH))
        wait(30)
        assert pane._tracks.count() == 2
        assert w.current_path == t2

        # Добавление трека в другой плейлист не выбрасывает из открытого плейлиста
        pid2 = pane.store.create("Other & Mix", [])
        pane._add_paths_to(pid2, [t1])
        wait(20)
        assert pane._pages.currentIndex() == 1 and pane._selected == pid

        # Выделение Ctrl+кликом и нажатие Delete в окне удаляет трек из открытого плейлиста
        pane._tracks.clearSelection()
        it_last_rect = pane._tracks.visualItemRect(pane._tracks.item(1))
        pos_last = it_last_rect.center()
        pane._tracks.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, pos_last, pane._tracks.viewport().mapToGlobal(pos_last),
            Qt.LeftButton, Qt.LeftButton, Qt.ControlModifier,
        ))
        pane._tracks.mouseReleaseEvent(QMouseEvent(
            QEvent.Type.MouseButtonRelease, pos_last, pane._tracks.viewport().mapToGlobal(pos_last),
            Qt.LeftButton, Qt.NoButton, Qt.ControlModifier,
        ))
        selected = [r.text() for r in pane._tracks.selectedItems()]
        assert selected
        pane.on_tags_updated()
        assert [r.text() for r in pane._tracks.selectedItems()] == selected
        w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key_Delete, Qt.NoModifier, "", True))
        assert pane._tracks.count() == 2
        w.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key_Delete, Qt.NoModifier))
        wait(30)
        assert pane._tracks.count() == 1

        # Очистка очереди сбрасывает статус активного плейлиста
        while w.queue:
            w.remove_from_queue(0)
        assert w.saved_playlists.active_id is None

        # Выравнивание правой грани карточки при скрытом скроллбаре и мнемоника Edit Tags && Cover
        assert w.queue_panel._tabs.isVisible()
        pane.refresh()
        wait(20)
        row_rect = pane._list.viewport().rect()
        _, more_rect = type(pane._card_delegate).action_rects(row_rect, scrollbar_visible=False)
        assert row_rect.right() - more_rect.right() == 5
        menus = []
        monkeypatch.setattr(RoundMenu, "exec", lambda self, *_a: menus.append(self) or None)
        from PySide6.QtGui import QContextMenuEvent
        w.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(20, 20), w.mapToGlobal(QPoint(20, 20))))
        assert any("Edit Tags && Cover…" in a.text() for a in menus[0].actions())

        # Новые аудио-бинды (repeat/shuffle/seek/volume) работают после назначения, а Ctrl+O работает даже из поиска
        from silven import shortcuts
        b = shortcuts.load(audio=True)
        b["repeat"] = ["Ctrl+r"]
        shortcuts.save(b, audio=True)
        w._apply_audio_settings()
        try:
            prev_rep = w.repeat_mode
            w.queue_panel.search.setFocus()
            qapp.sendEvent(w.queue_panel.search, QKeyEvent(QEvent.KeyPress, Qt.Key_R, Qt.ControlModifier))
            assert w.repeat_mode != prev_rep
        finally:
            shortcuts.save({a.id: list(a.default) for a in shortcuts.AUDIO_ACTIONS}, audio=True)

        # Repeat: One на пропавшем файле на EOF не зацикливает seek/play, а ставит паузу
        missing_track = tmp_path / "gone_repeat.mp3"
        w.queue = [missing_track]
        w.index = 0
        w.current_path = missing_track
        w.repeat_mode = "one"
        pause_calls = []
        orig_set = w.engine.set
        monkeypatch.setattr(w.engine, "set", lambda prop, val: pause_calls.append((prop, val)) or orig_set(prop, val))
        w.playback.on_eof_reached()
        assert ("pause", True) in pause_calls
        assert ("pause", False) not in pause_calls

        # Плейлисты: сохранение выделения и reorder/activate при путях со '/' и сброс _tag_refresh_pending
        slash_a = str(t1).replace("\\", "/")
        slash_b = str(t2).replace("\\", "/")
        pid_slash = pane.store.create("SlashTest", [slash_a, slash_b])
        pane._tag_refresh_pending = True
        pane._show_playlist(pid_slash)
        assert pane._tag_refresh_pending is False
        assert pane._tracks.count() == 2
        pane._tracks.setCurrentRow(1)
        pane._tracks.item(1).setSelected(True)
        pane._refresh_detail_list(preserve_scroll=True)
        assert [pane._tracks.row(it) for it in pane._tracks.selectedItems()] == [1]
        assert pane._tracks.currentRow() == 1

        # Меняем порядок элементов в QListWidget и сохраняем
        moved = pane._tracks.takeItem(1)
        pane._tracks.insertItem(0, moved)
        pane._save_order()
        assert [Path(x) for x in pane.store.get(pid_slash)["tracks"]] == [Path(slash_b), Path(slash_a)]

        # Активация по ROLE_PATH с обратной косой чертой работает даже если в store '/'
        emitted = []
        pane.track_requested.connect(lambda pl_id, raw: emitted.append((pl_id, raw)))
        pid_slash2 = pane.store.create("SlashActivate", [slash_a])
        pane._activate_path(pid_slash2, str(t1))
        assert len(emitted) == 1
    finally:
        settings.set("audio_saved_playlists", prev_saved)
        if app_ctrl.window is not None:
            app_ctrl.window.close()
        wait(80)


def test_early_queue_titles_and_stale_results(qapp, tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer
    from silven.audio.playlist import AudioPlaylist
    from silven.audio.queue_panel import QueueSidebar
    from silven.audio.common import ROLE_TITLE, ROLE_ARTIST

    first, slow, other = [tmp_path / name for name in ("Artist - First.mp3", "Slow.mp3", "Other.mp3")]
    gate = Event()

    def read(path, **kwargs):
        if path == slow:
            gate.wait(5)
        return AudioTags(title=path.stem.split(" - ")[-1], artist="Artist")

    monkeypatch.setattr("silven.audio.playlist.read_audio_tags", read)
    pl = AudioPlaylist(schedule_fn=QTimer.singleShot)
    sidebar = QueueSidebar()
    try:
        pl.load_tracks([first, slow], preserve_order=True)
        sidebar.set_data(pl.queue, 0, pl.tag_cache)
        item = sidebar.list.item(0)
        item.setSelected(True)
        pending = pl.index_queue_tags(pl.queue, on_ready=sidebar.refresh_tag_rows)
        assert until(lambda: item.data(ROLE_TITLE) == "First", timeout_ms=1000)
        assert item.data(ROLE_ARTIST) == "Artist" and item.isSelected()
        assert not pending.done()
        pl.load_tracks([other])
        gate.set()
        pending.result(timeout=2)
        wait(220)
        assert not pl.tag_cache
    finally:
        gate.set()
        pl.shutdown()
        sidebar.deleteLater()


def test_playlist_batch_selection_and_actions(qapp, tmp_path, monkeypatch):
    from PySide6.QtGui import QContextMenuEvent
    from silven.audio.window import AudioWindow
    from silven.audio.common import ROLE_PATH
    from silven.settings import Settings

    cfg = Settings()
    old = cfg.audio_saved_playlists
    cfg.set("audio_saved_playlists", True)
    w = AudioWindow(settings=QSettings(str(tmp_path / "groups.ini"), QSettings.IniFormat))
    paths = [tmp_path / f"song{i}.mp3" for i in range(5)]
    for path in paths:
        path.touch()
    try:
        w.show()
        w.set_queue_open(True)
        pane = w.saved_playlists.pane
        pid = pane.store.create("Test", paths)
        w.queue_panel.show_playlists()
        pane._show_playlist(pid)
        wait(80)
        view = pane._tracks
        vp = view.viewport()

        def center(row):
            return view.visualItemRect(view.item(row)).center()

        def selected():
            return sorted(view.row(it) for it in view.selectedItems())

        def context(row, action=None):
            def choose(menu, *_):
                if action:
                    next(a for a in menu.actions() if a.text() == action).trigger()
            monkeypatch.setattr(RoundMenu, "exec", choose)
            pos = center(row)
            QTest.mouseClick(vp, Qt.RightButton, pos=pos)
            view.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, pos, vp.mapToGlobal(pos)))

        QTest.mouseClick(vp, Qt.LeftButton, Qt.ControlModifier, center(1))
        QTest.mouseClick(vp, Qt.LeftButton, Qt.ShiftModifier, center(3))
        assert selected() == [1, 2, 3]
        context(2)
        assert selected() == [1, 2, 3]
        context(4, "Add to Favorites")
        assert w.favorites.playlist()["tracks"] == [str(paths[4])]
        QTest.mouseClick(w.tech_lbl, Qt.LeftButton)
        assert not selected()
        QTest.keyClick(w, Qt.Key_A, Qt.ControlModifier)
        assert selected() == list(range(5))
        QTest.keyClick(w, Qt.Key_Escape)
        assert not selected()
        view.selectAll()
        blank = QPoint(12, vp.height() - 3)
        assert view.itemAt(blank) is None
        QTest.mouseClick(vp, Qt.LeftButton, pos=blank)
        assert not selected()
        for row in (3, 0, 4):
            QTest.mouseClick(vp, Qt.LeftButton, Qt.ControlModifier, center(row))
        context(0, "Add to Favorites")
        assert w.favorites.playlist()["tracks"] == [str(paths[i]) for i in (0, 3, 4)]
        assert not selected()
        for row in (1, 3, 4):
            QTest.mouseClick(vp, Qt.LeftButton, Qt.ControlModifier, center(row))
        context(1, "Remove from Favorites")
        assert w.favorites.playlist()["tracks"] == [str(paths[0])]
        assert not selected()
        pane._track_search.setText("song2")
        QTest.keyClick(w, Qt.Key_A, Qt.ControlModifier)
        assert [r.data(ROLE_PATH) for r in view.selectedItems()] == [str(paths[2])]
        context(0, "Remove from playlist")
        pane._track_search.clear()
        assert pane.store.get(pid)["tracks"] == [str(p) for p in paths if p != paths[2]]
        assert all(p.exists() for p in paths)
    finally:
        w.close()
        w.deleteLater()
        cfg.set("audio_saved_playlists", old)
        wait(40)


def test_favorites_store_and_mixed_menu(qapp, tmp_path):
    from silven.audio.favorites import FAVORITES_ID
    from silven.audio.saved_playlists import SavedPlaylists
    from PySide6.QtWidgets import QMenu

    settings = QSettings(str(tmp_path / "favorites.ini"), QSettings.IniFormat)
    store = SavedPlaylists(settings)
    first, second = tmp_path / "one.mp3", tmp_path / "two.mp3"
    named = store.create("Favorites", [second])
    store.insert_tracks(FAVORITES_ID, [first, first, str(first).upper()])
    assert store.get(FAVORITES_ID)["tracks"] == [str(first)]
    menu = QMenu()
    store.favorites.populate_menu(menu, [first, second])
    assert [a.text() for a in menu.actions()] == ["Add to Favorites", "Remove from Favorites"]
    menu.actions()[0].trigger()
    assert SavedPlaylists(settings).get(FAVORITES_ID)["tracks"] == [str(second), str(first)]
    store.update(FAVORITES_ID, name="Renamed", cover="test")
    store.remove(FAVORITES_ID)
    assert store.get(FAVORITES_ID)["name"] == "Favorites"
    menu.actions()[1].trigger()
    assert SavedPlaylists(settings).get(FAVORITES_ID)["tracks"] == []
    assert store.all() == [store.get(named)]


def test_favorites_only_startup_and_shortcuts(qapp, tmp_path, monkeypatch):
    from silven import shortcuts
    from silven.audio.favorites import Favorites
    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    settings = QSettings(str(tmp_path / "favorite.ini"), QSettings.IniFormat)
    monkeypatch.setattr(shortcuts, "QSettings", lambda: settings)
    settings.setValue("audio_shortcuts/next", "f")
    bindings = shortcuts.load(audio=True)
    assert bindings["next"] == ["f"] and not bindings["favorite"]
    assert bindings["queue"] == ["l"]
    settings.remove("audio_shortcuts/next")
    assert shortcuts.load(audio=True)["favorite"] == ["f"]
    cfg = Settings()
    old = cfg.audio_saved_playlists
    cfg.set("audio_saved_playlists", False)
    first, second = tmp_path / "gone.mp3", tmp_path / "other.mp3"
    Favorites(settings).add([first])
    w = AudioWindow(settings=settings)
    try:
        w.show()
        w.set_queue_open(True)
        w.queue_panel.show_playlists()
        wait(30)
        pane = w.saved_playlists.pane
        assert pane._tracks.count() == 1 and pane._back_btn.isHidden()
        w.queue_panel.show_queue()
        w.favorites.add([second])
        w.queue_panel.show_playlists()
        wait(30)
        assert pane._tracks.count() == 2
        cfg.set("audio_saved_playlists", True)
        w._apply_audio_settings()
        assert pane._list.item(0).text() == "Favorites"
        assert not pane._back_btn.isHidden()
    finally:
        w.close()
        w.deleteLater()
        cfg.set("audio_saved_playlists", old)
        wait(40)


def test_favorite_clicks_and_playback(qapp, tmp_path, ffmpeg, monkeypatch):
    from silven.audio.favorites import FAVORITES_ID
    from silven.audio.window import AudioWindow
    from silven.audio.saved_playlists import _ConfirmDialog
    from silven.settings import Settings

    cfg = Settings()
    old = cfg.audio_saved_playlists
    cfg.set("audio_saved_playlists", True)
    first = _make_audio(ffmpeg, tmp_path / "one.m4a", "aac", title="First")
    second = _make_audio(ffmpeg, tmp_path / "two.m4a", "aac", title="Second")
    w = AudioWindow(settings=QSettings(str(tmp_path / "favorite.ini"), QSettings.IniFormat))
    try:
        w.show()
        w.set_queue_open(True)
        w.load_tracks([first, second], preserve_order=True, paused=True)
        sidebar = w.queue_panel
        pane = w.saved_playlists.pane
        wait(80)
        picked = []
        sidebar.track_picked.connect(picked.append)
        view = sidebar.list
        row = view.visualItemRect(view.item(0))
        thumb = sidebar._delegate._columns(row)[1].center()
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier, thumb)
        assert not w.favorites.contains(first)
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=thumb)
        assert w.favorites.contains(first)
        assert w.favorite_btn.accessibleName() == "Remove from Favorites"
        assert not picked and w.current_path == first and w.is_paused()
        QTest.keyClick(w, Qt.Key_F)
        assert not w.favorites.contains(first)
        w.favorite_btn.click()
        assert w.favorites.contains(first)
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=row.center())
        assert picked == [0]
        sidebar.show_playlists()
        wait(30)
        assert pane._list.item(0).text() == "Favorites"
        assert sidebar._tabs._buttons[1].text() == "Playlists"
        assert pane._overview_title.text() == "Your library"
        pane._show_playlist(FAVORITES_ID)
        assert pane._tracks.count() == 1
        rect = pane._tracks.visualItemRect(pane._tracks.item(0))
        pos = pane._tracks_delegate._columns(rect)[1].center()
        QTest.mouseClick(pane._tracks.viewport(), Qt.LeftButton, pos=pos)
        assert not w.favorites.contains(first) and pane._tracks.count() == 0
        assert w.queue == [first, second] and w.current_path == first
        pane._insert_and_refresh([first, second])
        assert w.saved_playlists.play_playlist(FAVORITES_ID, paused=True)
        w.favorite_btn.click()
        assert w.current_path == first and w.queue == [first, second] and w.is_paused()
        assert pane._tracks.count() == 1
        cfg.set("audio_saved_playlists", False)
        w._apply_audio_settings()
        assert sidebar._tabs._buttons[1].text() == "Favorites" and pane._back_btn.isHidden()
        assert pane._tracks.count() == 1
        monkeypatch.setattr(_ConfirmDialog, "ask", lambda *args, **kwargs: False)
        pane._clear_favorites()
        assert w.favorites.contains(second)
        monkeypatch.setattr(_ConfirmDialog, "ask", lambda *args, **kwargs: True)
        pane._clear_favorites()
        assert not w.favorites.contains(second) and w.queue == [first, second]
        w.enter_mini_mode()
        QTest.keyClick(w.mini_pane, Qt.Key_F)
        assert w.favorites.contains(first) and w.is_mini_mode()
    finally:
        w.close()
        w.deleteLater()
        cfg.set("audio_saved_playlists", old)
        wait(40)


def test_sidebar_indicator_reverses_and_respects_animation_setting(qapp):
    from PySide6.QtCore import QAbstractAnimation
    from silven.audio.queue_panel import QueueSidebar

    sidebar = QueueSidebar()
    tabs = sidebar._tabs
    slide = tabs._slide
    sidebar.resize(225, 360)
    sidebar.set_playlists_pane(None, True)
    sidebar.show()
    try:
        qapp.processEvents()
        assert slide.currentValue() == 0
        QTest.mouseClick(tabs._buttons[1], Qt.LeftButton)
        assert slide.state() == QAbstractAnimation.Running
        slide.setCurrentTime(slide.duration() // 2)
        assert slide.currentValue() == pytest.approx(0.5)
        sidebar.show_queue()
        assert slide.direction() == QAbstractAnimation.Backward
        assert slide.currentValue() == pytest.approx(0.5)
        assert until(lambda: slide.currentValue() == 0, timeout_ms=1000)

        sidebar.show_playlists()
        slide.setCurrentTime(slide.duration() // 2)
        sidebar.set_autohide_scrollbar(True, animations=False)
        assert slide.state() == QAbstractAnimation.Stopped and slide.currentValue() == 1
        sidebar.show_queue()
        assert slide.currentValue() == 0
        sidebar.set_autohide_scrollbar(False, animations=True)
        sidebar.show_playlists()
        sidebar.hide()
        assert slide.state() == QAbstractAnimation.Stopped and slide.currentValue() == 1
        sidebar.show_queue()
        assert slide.currentValue() == 0
    finally:
        sidebar.close()
        sidebar.deleteLater()


def test_playlist_thumbnail_play_and_equalizer(qapp, tmp_path):
    from silven.audio.queue_panel import QueueSidebar
    from silven.audio.saved_playlists import SavedPlaylists, SavedPlaylistsPane

    sidebar = QueueSidebar()
    store = SavedPlaylists(QSettings(str(tmp_path / "library.ini"), QSettings.IniFormat))
    pid = store.create("Mix", [tmp_path / "one.mp3"])
    store.create("Empty")
    pane = SavedPlaylistsPane(store, list, lambda _: None, lambda: None, sidebar,
                              active_playlist_provider=lambda: pid)
    sidebar.set_playlists_pane(pane, True)
    sidebar.show_playlists()
    sidebar.resize(225, 360)
    sidebar.show()
    try:
        wait(30)
        assert pane._overview_title.text() == "2 saved playlists"
        view = pane._list
        delegate = pane._card_delegate
        played = []
        pane.play_requested.connect(lambda key, shuffle: played.append((key, shuffle)))
        for row in range(view.count()):
            rect = view.visualItemRect(view.item(row))
            thumb, more = delegate.action_rects(rect)
            assert thumb.width() == thumb.height() == 48
            assert thumb.right() < rect.center().x() < more.left()
            if view.item(row).text() in ("Empty", "Favorites"):
                assert view._hit_action(thumb.center())[1] == ""
            else:
                QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=thumb.center())
        assert played == [(pid, False)]
        QTest.mouseMove(sidebar, QPoint(10, 10))
        pane.set_paused(False)
        assert until(delegate._pulse.isActive, timeout_ms=500)
        pane.set_paused(True)
        assert not delegate._pulse.isActive()
        pane.set_autohide_scrollbar(False, animations=False)
        pane.set_paused(False)
        wait(30)
        assert not delegate._pulse.isActive()
    finally:
        pane.shutdown()
        sidebar.close()
        sidebar.deleteLater()
        qapp.processEvents()


def test_audio_autohide_scrollbar_aligns_cards_and_fades(qapp, tmp_path):
    """Скрывающийся скроллбар по умолчанию выключен, а при включении выравнивает карточки со строкой поиска и плавно появляется/исчезает."""
    from PySide6.QtCore import QEasingCurve, QPointF, QSettings
    from PySide6.QtGui import QIcon, QMouseEvent
    from silven.audio.queue_panel import QueueSidebar
    from silven.audio.saved_playlists import SavedPlaylists, SavedPlaylistsPane
    from silven.settings import Settings

    QSettings().clear()
    cfg = Settings()
    assert cfg.audio_autohide_scrollbar is False

    sidebar = QueueSidebar()
    store = SavedPlaylists(cfg.q)
    tracks = [tmp_path / f"track_{i:02d}.mp3" for i in range(25)]
    for p in tracks:
        p.write_bytes(b"")
    pid = store.create("LongList", tracks)
    for i in range(12):
        store.create(f"Playlist {i}", tracks[:2])

    pane = SavedPlaylistsPane(
        store,
        lambda: tracks,
        lambda _p: QIcon(),
        lambda **_kw: None,
        sidebar,
    )
    sidebar.set_playlists_pane(pane, True)
    sidebar.resize(260, 320)
    sidebar.show()
    try:
        sidebar.set_data(tracks, 0, {}, force_rebuild=True)
        wait(30)

        # По умолчанию поведение прежнее: штатный скроллбар зарезервирован
        assert sidebar.list.verticalScrollBarPolicy() == Qt.ScrollBarAsNeeded
        assert not sidebar._overlay_scroll.overlay.isVisible()

        # Включаем скрывающийся скроллбар: во всех 3 списках ScrollBarAlwaysOff и карточки вровень со строкой поиска
        sidebar.set_autohide_scrollbar(True, animations=True)
        wait(30)
        assert sidebar.list.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        assert pane._list.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        assert pane._tracks.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff

        vr = sidebar.list.visualRect(sidebar.list.model().index(0, 0))
        box = sidebar._delegate._box_rect(vr)
        box_left = sidebar.list.viewport().mapTo(sidebar, box.topLeft()).x()
        box_right = sidebar.list.viewport().mapTo(sidebar, box.topRight()).x()
        search_geo = sidebar.search.geometry()
        search_left = sidebar.search.parentWidget().mapTo(sidebar, search_geo.topLeft()).x()
        search_right = sidebar.search.parentWidget().mapTo(sidebar, search_geo.topRight()).x()
        assert box_left == search_left
        assert box_right == search_right

        # То же выравнивание на вкладке Playlists (и на карточках плейлистов, и на списке треков)
        sidebar.show_playlists()
        wait(30)
        p_vr = pane._list.visualRect(pane._list.model().index(0, 0))
        assert not pane._card_delegate._scrollbar_visible()
        assert pane._overview_search.isVisible()
        assert pane._search_btn.isHidden()
        p_search_geo = pane._overview_search.geometry()
        p_box_right = pane._list.viewport().mapTo(pane, p_vr.adjusted(2, 2, 0, -2).topRight()).x()
        p_search_right = pane._overview_search.parentWidget().mapTo(pane, p_search_geo.topRight()).x()
        assert p_box_right == p_search_right

        pane._show_playlist(pid)
        wait(30)
        t_vr = pane._tracks.visualRect(pane._tracks.model().index(0, 0))
        t_box = pane._tracks_delegate._box_rect(t_vr)
        t_box_right = pane._tracks.viewport().mapTo(pane, t_box.topRight()).x()
        t_search_right = pane._track_search.parentWidget().mapTo(pane, pane._track_search.geometry().topRight()).x()
        assert t_box_right == t_search_right

        # Проверка плавной анимации (как громкость: 100ms in / 600ms hold / 500ms out) на Queue
        sidebar.show_queue()
        wait(30)
        ctrl = sidebar._overlay_scroll
        assert not ctrl.overlay.isVisible()
        assert ctrl._anim.easingCurve().type() == QEasingCurve.InOutQuad

        # Прокрутка колёсиком будит скроллбар плавно за 100 мс и ставит его в правом отступе без наезда на карточки
        sidebar.list.verticalScrollBar().setValue(60)
        assert ctrl._anim.duration() == 100
        assert until(lambda: ctrl.overlay.isVisible() and ctrl._alpha >= 0.99, timeout_ms=400)
        assert ctrl.overlay.x() > box_right
        assert ctrl.overlay.geometry().right() < sidebar.rect().right()

        # Через ~600 мс начинается затухание за 500 мс, после чего оверлей прячется
        assert until(lambda: ctrl._anim.duration() == 500 and ctrl._anim.endValue() == 0.0, timeout_ms=900)
        assert until(lambda: not ctrl.overlay.isVisible(), timeout_ms=900)

        # Наведение к правому краю также плавно открывает скроллбар, а перетаскивание меняет scroll
        edge_pos = QPoint(sidebar.list.viewport().width() - 3, 20)
        qapp.sendEvent(
            sidebar.list.viewport(),
            QMouseEvent(
                QEvent.MouseMove,
                QPointF(edge_pos),
                QPointF(sidebar.list.viewport().mapToGlobal(edge_pos)),
                Qt.NoButton,
                Qt.NoButton,
                Qt.NoModifier,
            ),
        )
        assert until(lambda: ctrl._alpha >= 0.99, timeout_ms=400)
        ctrl.overlay.setValue(0)
        assert sidebar.list.verticalScrollBar().value() == 0
    finally:
        sidebar.close()
        wait(20)


def test_saved_playlists_m3u_import_and_export(qapp, quits, ffmpeg, tmp_path, monkeypatch):
    """Меню плейлистов и окна поддерживают явный импорт/экспорт M3U и сохраняют относительные/абсолютные пути."""
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from silven.media import read_m3u, write_m3u
    from silven.settings import Settings
    from silven.widgets.common import RoundMenu

    QSettings().clear()
    settings = Settings()
    prev_saved = settings.audio_saved_playlists
    settings.set("audio_saved_playlists", True)
    settings.set("audio_start_paused", True)

    music = tmp_path / "music"
    music.mkdir()
    t1 = _make_audio(ffmpeg, music / "01.m4a", "aac", title="First Track", artist="Artist One")
    t2 = _make_audio(ffmpeg, music / "02.m4a", "aac", title="Second Track", artist="Artist Two")
    missing = music / "missing.m4a"

    # write_m3u + read_m3u roundtrip с относительными путями
    pl_file = music / "mix.m3u8"
    write_m3u(pl_file, [t1, t2], titles={str(t1): "Artist One - First Track"})
    text = pl_file.read_text(encoding="utf-8")
    assert text.startswith("#EXTM3U\n#EXTINF:-1,Artist One - First Track\n01.m4a\n")
    assert read_m3u(pl_file) == [t1.resolve(), t2.resolve()]

    app_ctrl = AudioApp()
    try:
        app_ctrl.open([str(t1), str(t2)])
        w = app_ctrl.window
        assert w is not None and w.saved_playlists.pane is not None
        pane = w.saved_playlists.pane
        pid = pane.store.create("My Mix", [t1, missing, t2])
        pane.refresh()

        seen_menus = []

        def fake_exec(self_menu, *_args, **_kwargs):
            seen_menus.append([a.text() for a in self_menu.actions() if a.text()])
            return None

        monkeypatch.setattr(RoundMenu, "exec", fake_exec)

        # Проверяем пункты во всех трёх меню SavedPlaylistsPane
        pane._overview_actions()
        assert "Import M3U playlist…" in seen_menus[-1]
        assert "Export queue as M3U…" in seen_menus[-1]

        pane._show_playlist_menu(pid, pane.mapToGlobal(QPoint(10, 10)))
        assert "Export as M3U…" in seen_menus[-1]

        pane._show_playlist(pid)
        pane._show_add_menu()
        assert "Import M3U…" in seen_menus[-1]

        # Экспорт плейлиста в M3U через диалог
        exported_path = tmp_path / "exported.m3u8"
        exported_path.write_bytes(b"existing playlist")
        decisions = []
        monkeypatch.setattr(QMessageBox, "question", lambda *a: decisions.append(a[2]) or QMessageBox.No)
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(
            lambda *a, **k: (str(exported_path.with_suffix(".txt")), "M3U8 playlist (*.m3u8)")
        ))
        pane._export_playlist_m3u(pid)
        assert decisions and str(exported_path) in decisions[-1]
        assert exported_path.read_bytes() == b"existing playlist"
        exported_path.unlink()
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(exported_path), "M3U8 playlist (*.m3u8)")))
        pane._export_playlist_m3u(pid)
        assert exported_path.is_file()
        assert read_m3u(exported_path) == [t1.resolve(), t2.resolve()]

        # Импорт M3U в новый сохранённый плейлист
        before_count = len(pane.store.all())
        messages = []
        monkeypatch.setattr(QMessageBox, "information", lambda *a: messages.append(a[2]))
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(t1), "")))
        pane._import_m3u_to_new()
        assert messages and len(pane.store.all()) == before_count
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(exported_path), "M3U playlists (*.m3u8 *.m3u)")))
        pane._import_m3u_to_new()
        all_pls = pane.store.all()
        assert len(all_pls) == before_count + 1
        assert all_pls[-1]["name"] == "exported"
        assert [Path(p).resolve() for p in all_pls[-1]["tracks"]] == [t1.resolve(), missing.resolve(), t2.resolve()]

        # Экспорт текущей очереди из AudioWindow
        w.play_index(1)
        w.playlist.toggle_shuffle(True)
        assert w.queue == [t2, t1]
        q_out = tmp_path / "queue_out.m3u8"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(q_out), "M3U8 playlist (*.m3u8)")))
        w.export_queue_m3u()
        assert q_out.is_file()
        assert read_m3u(q_out) == [t2.resolve(), t1.resolve()]
        pane_out = tmp_path / "pane_queue_out.m3u8"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(
            lambda *a, **k: (str(pane_out), "M3U8 playlist (*.m3u8)")
        ))
        pane._export_queue_m3u()
        assert read_m3u(pane_out) == read_m3u(q_out)
    finally:
        settings.set("audio_saved_playlists", prev_saved)
        if app_ctrl.window is not None:
            app_ctrl.window.close()
        wait(30)


def test_audiotags_ogg_large_cover_utf8_and_mini_scrub_reset(qapp, quits, ffmpeg, tmp_path):
    """Запись большой обложки (>32КБ) и UTF-8 тегов в OGG не падает по лимиту CLI, а mini-mode сбрасывает _scrubbing."""
    import os
    from silven.audiotags import AudioTags, read_audio_tags, write_audio_tags

    ogg = _make_audio(ffmpeg, tmp_path / "ost.ogg", "libvorbis", title="Init", artist="Init")
    # > 32 КБ PNG-обложка (в Base64 > 44 КБ, раньше ломала CreateProcess WinError 206)
    big_cover = b"\x89PNG\r\n\x1a\n" + os.urandom(36 * 1024)
    write_audio_tags(
        ogg,
        AudioTags(title="曖昧ナ希望 — Тест", artist="SQUARE ENIX"),
        ffmpeg=ffmpeg,
        cover_action="set",
        cover_bytes=big_cover,
    )
    read_back = read_audio_tags(ogg, ffmpeg=ffmpeg, include_cover=True)
    assert read_back.title == "曖昧ナ希望 — Тест"
    assert read_back.artist == "SQUARE ENIX"
    assert read_back.cover_bytes == big_cover

    app_ctrl = AudioApp()
    try:
        app_ctrl.open([str(ogg)])
        w = app_ctrl.window
        assert w is not None
        w.playback.scrubbing = True
        w.enter_mini_mode()
        assert w.playback.scrubbing is False
        w.playback.scrubbing = True
        w.exit_mini_mode()
        assert w.playback.scrubbing is False
    finally:
        if app_ctrl.window is not None:
            app_ctrl.window.close()
        wait(20)


def test_cover_disk_cache_and_scaled_decode(qapp, tmp_path):
    """Быстрый даунскейл обложек через QImageReader и дисковый кэш миниатюр с автоинвалидацией."""
    import threading
    from PySide6.QtGui import QColor, QImage

    from silven.audio.common import (
        decode_cover_image,
        decode_square_thumb,
        image_to_jpeg_bytes,
        load_cached_thumb,
        save_cached_thumb,
    )
    from silven.audio.playlist import AudioPlaylist

    src = QImage(300, 200, QImage.Format_RGB32)
    src.fill(QColor(210, 80, 140))
    raw = image_to_jpeg_bytes(src)
    assert raw

    preview = decode_cover_image(raw, max_side=96)
    assert not preview.isNull() and max(preview.width(), preview.height()) <= 96

    thumb = decode_square_thumb(raw, 64)
    assert not thumb.isNull() and thumb.width() == 64 and thumb.height() == 64
    assert thumb.format() == QImage.Format_ARGB32_Premultiplied

    track = tmp_path / "song.mp3"
    track.write_bytes(b"v1-track-bytes")
    cache_dir = tmp_path / "cache"

    assert load_cached_thumb(track, 64, cache_dir=cache_dir) is None
    save_cached_thumb(track, 64, thumb, cache_dir=cache_dir)
    hit = load_cached_thumb(track, 64, cache_dir=cache_dir)
    assert hit is not None and hit.width() == 64 and hit.height() == 64

    # Изменение файла автоматически меняет ключ кэша (mtime/size)
    track.write_bytes(b"v2-track-bytes-longer")
    assert load_cached_thumb(track, 64, cache_dir=cache_dir) is None

    # AudioPlaylist.request_tags_and_cover выполняет transform в фоновом потоке
    main_tid = threading.get_ident()
    seen: list[tuple[int, object]] = []
    pl = AudioPlaylist()
    try:
        pl.load_tracks([track], 0)
        pl.select_index(0)
        fut = pl.request_tags_and_cover(
            track,
            transform=lambda tags: (threading.get_ident(), tags.title),
            on_loaded=lambda p, tags, extra: seen.append(extra),
        )
        fut.result(timeout=5)
        assert until(lambda: bool(seen), 3000)
        assert seen[0][0] != main_tid
    finally:
        pl.shutdown()


def test_replaygain_db_protection_migration_lru_and_filters(tmp_path, monkeypatch):
    """Защита БД ReplayGain: потолок усиления, миграция, LRU-лимит, чистка удалённых и фильтр мусора."""
    import os
    import sqlite3
    import tempfile
    from contextlib import closing
    from threading import Event

    from silven.audio import loudness

    # 1. Ограничение усиления: +12 dB сверху, -24 dB снизу, true peak -1 dBTP
    assert loudness.gain_db(-45.0, -30.0) == 12.0
    assert loudness.gain_db(-10.0, -1.0, tagged_gain=+25.0) == 0.0
    assert loudness.gain_db(-10.0, -20.0, tagged_gain=+25.0) == 12.0
    assert loudness.gain_db(-10.0, -20.0, tagged_gain=-35.0) == -24.0

    # 2. Миграция старой 4-колоночной таблицы gain -> добавляется last_used
    cache = tmp_path / "r128-legacy.sqlite"
    with sqlite3.connect(cache) as db:
        db.execute("CREATE TABLE gain(path TEXT PRIMARY KEY, bytes INTEGER, mtime INTEGER, db REAL)")
        db.execute("INSERT INTO gain VALUES(?,?,?,?)", ("c:\\old\\a.mp3", 100, 1, -3.5))
    with closing(loudness._open_db(cache)) as db:
        cols = {row[1] for row in db.execute("PRAGMA table_info(gain)")}
        assert "last_used" in cols
        row = db.execute("SELECT db, last_used FROM gain WHERE path=?", ("c:\\old\\a.mp3",)).fetchone()
        assert row == (-3.5, 0)

    # 3. LRU-чистка и удаление мёртвых файлов (без потери отключённых дисков)
    alive = tmp_path / "alive.mp3"
    alive.write_bytes(b"audio")
    dead = tmp_path / "deleted.mp3"
    unmounted_drive = None
    for letter in "ZYXWVUTSRQPONMLKJIHGFED":
        cand = f"{letter}:\\"
        if not os.path.exists(cand):
            unmounted_drive = f"{cand}music\\external.mp3"
            break

    with closing(loudness._open_db(cache)) as db:
        db.execute("DELETE FROM gain")
        db.execute("INSERT INTO gain VALUES(?,?,?,?,?)", (str(alive), 5, 1, -2.0, 100))
        db.execute("INSERT INTO gain VALUES(?,?,?,?,?)", (str(dead), 5, 1, -4.0, 10))
        if unmounted_drive:
            db.execute("INSERT INTO gain VALUES(?,?,?,?,?)", (unmounted_drive, 5, 1, -5.0, 5))
        for i in range(15):
            p = tmp_path / f"keep_{i}.mp3"
            p.write_bytes(b"x")
            db.execute("INSERT INTO gain VALUES(?,?,?,?,?)", (str(p), 1, 1, -1.0, 200 + i))
        loudness._prune_db(db, now=1_000_000, max_entries=10)
        db.commit()
        remaining = {r[0] for r in db.execute("SELECT path FROM gain")}
        assert str(dead) not in remaining
        assert len(remaining) <= 10

    # Проверка сохранения записи с отключённого внешнего диска при чистке мёртвых файлов
    if unmounted_drive:
        with closing(loudness._open_db(cache)) as db:
            db.execute("DELETE FROM gain")
            db.execute("DELETE FROM meta")
            db.execute("INSERT INTO gain VALUES(?,?,?,?,?)", (str(alive), 5, 1, -2.0, 50))
            db.execute("INSERT INTO gain VALUES(?,?,?,?,?)", (str(dead), 5, 1, -4.0, 10))
            db.execute("INSERT INTO gain VALUES(?,?,?,?,?)", (unmounted_drive, 5, 1, -5.0, 5))
            loudness._prune_db(db, now=2_000_000, max_entries=100)
            db.commit()
            remaining = {r[0] for r in db.execute("SELECT path FROM gain")}
            assert str(alive) in remaining
            assert str(dead) not in remaining
            assert unmounted_drive in remaining

    # 4. Фильтр коротких звуков (< 6 с) и временных папок в _should_persist / cached_measure
    sfx = tmp_path / "ping.wav"
    sfx.write_bytes(b"ping")
    fake_report = (
        "Stream mapping:\n"
        "Summary:\n"
        "  Integrated loudness:\n"
        "    I:         -16.0 LUFS\n"
        "  True peak:\n"
        "    Peak:       -2.0 dBFS\n"
    )
    monkeypatch.setattr(loudness, "_scan_stream", lambda *a, **kw: (fake_report, 2.5))
    short_db = tmp_path / "short.sqlite"
    val = loudness.cached_measure(sfx, "ffmpeg", short_db, Event())
    assert val == pytest.approx(-2.0)
    with closing(loudness._open_db(short_db)) as db:
        assert db.execute("SELECT COUNT(*) FROM gain").fetchone()[0] == 0

    temp_file = Path(tempfile.gettempdir()) / "silven-ephemeral-test.mp3"
    separate_cache = Path("C:/nonexistent-cache-dir/r128.sqlite")
    assert loudness._is_ephemeral_path(temp_file) is True
    assert loudness._should_persist(temp_file, separate_cache, 180.0) is False
    assert loudness._should_persist(Path("C:/Music/Album/01.flac"), separate_cache, 180.0) is True






def test_queue_navigation_and_batch_actions(qapp, quits, ffmpeg, tmp_path, monkeypatch):
    paths = [_make_audio(ffmpeg, tmp_path / f"song{i}.wav", "pcm_s16le", duration=8) for i in range(4)]
    ctrl = AudioApp()
    ctrl.settings = QSettings(str(tmp_path / "queue.ini"), QSettings.Format.IniFormat)
    ctrl.open([str(p) for p in paths])
    w = ctrl.window
    try:
        w.load_tracks(paths, preserve_order=True, paused=True)
        w.set_queue_open(True)
        assert until(lambda: w.duration > 3 and w.playback.paused)
        w.play_index(3, paused=True)
        assert until(lambda: w.duration > 3 and w.playback.paused)
        w.playback.on_prop("time-pos", 4)
        w.prev_btn.click()
        assert w.index == 3 and w.seek.value() == 0 and w.playback.paused
        w.prev_btn.click()
        assert w.index == 0 and w.playback.paused
        w.next_btn.click()
        assert w.index == 3 and w.playback.paused
        w.play_index(0, paused=True)
        view = w.queue_panel.list
        view.clearSelection()
        for row in (2, 3):
            QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier,
                             view.visualItemRect(view.item(row)).center())
        assert w.playback.selected_rows() == [2, 3] and w.index == 0
        def choose(menu, *_):
            next(a for a in menu.actions() if a.text() == "Play Next").trigger()
        monkeypatch.setattr(RoundMenu, "exec", choose)
        w._show_queue_item_menu(2, QPoint())
        assert w.queue == [paths[0], paths[2], paths[3], paths[1]]
        assert not w.playback.selected_rows()
        QTest.keyClick(w, Qt.Key_Delete)
        assert len(w.queue) == 4
        for row in (1, 2):
            view.item(row).setSelected(True)
        QTest.keyClick(w, Qt.Key_Delete)
        assert w.queue == paths[:2]
        QTest.keyClick(w, Qt.Key_Z, Qt.ControlModifier)
        assert len(w.queue) == 4 and w.current_path == paths[0]
        view.clearSelection()
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ControlModifier,
                         view.visualItemRect(view.item(1)).center())
        QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ShiftModifier,
                         view.visualItemRect(view.item(3)).center())
        assert w.playback.selected_rows() == [1, 2, 3] and w.index == 0
        QTest.mouseClick(w.tech_lbl, Qt.LeftButton)
        assert not w.playback.selected_rows()
        w.queue_panel.search.setText("song2")
        QTest.keyClick(w, Qt.Key_A, Qt.ControlModifier)
        assert w.playback.selected_rows() == [1]
        w.queue_panel.search.clear()
        missing = tmp_path / "missing.wav"
        w.load_tracks([paths[0], missing], preserve_order=True, paused=True)
        assert until(lambda: missing in w.queue_panel.missing_paths)
        w.playback.remove_unavailable()
        assert until(lambda: w.queue == paths[:1])
        assert w.prev_btn.isEnabled() and not w.next_btn.isEnabled()
        w._undo_notice.click()
        assert w.queue == [paths[0], missing]
    finally:
        w.close()
        wait(80)


def test_queue_context_click_preserves_selection(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from silven.audio.queue_panel import QueueListWidget

    queue = QueueListWidget()
    queue.addItems(["a", "b", "c"])
    queue.show()
    pos = queue.visualItemRect(queue.item(2)).center()
    QTest.mouseClick(queue.viewport(), Qt.RightButton, pos=pos)
    assert not queue.selectedItems()
    queue.item(0).setSelected(True)
    queue.item(1).setSelected(True)
    QTest.mouseClick(queue.viewport(), Qt.RightButton, pos=pos)
    assert sorted(item.text() for item in queue.selectedItems()) == ["a", "b"]
    queue.close()


def test_audio_settings_released_after_close(qapp, quits, monkeypatch):
    from silven.settings_ui import SettingsDialog
    ctrl = AudioApp()
    w = ctrl._ensure_window()
    monkeypatch.setattr(SettingsDialog, "exec", lambda self: 0)
    try:
        for _ in range(3):
            w.open_settings()
            assert until(lambda: not w.findChildren(SettingsDialog))
    finally:
        w.close()
        wait(80)


def test_system_audio_controls(qapp, quits, monkeypatch):
    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    monkeypatch.setattr(Settings, "window_frame_mode", "system", raising=False)
    monkeypatch.setattr(Settings, "audio_large_cover", True, raising=False)
    menus = []
    monkeypatch.setattr(RoundMenu, "exec", lambda menu, *_: menus.append([a.text() for a in menu.actions()]))
    w = AudioWindow()
    try:
        w.show()
        w.setStyleSheet(theme.stylesheet())
        w.tech_lbl.setText("M4A - AAC - 233 kbps - 44.1 kHz")
        qapp.processEvents()
        w.open_btn.click()
        assert len(menus[0]) == 3 and menus[0][2].startswith("Always on Top")
        assert w._titlebar.compact_bar.pin_btn.isHidden()
        assert w.queue_btn.isHidden() and w.cover_queue.isVisible()
        for _ in range(2):
            opened = w.is_queue_open()
            w.cover_queue.click()
            qapp.processEvents()
            assert w.is_queue_open() != opened
            assert w.cover_queue.isChecked() == w.is_queue_open()
            assert w.cover.cover_rect().toRect().contains(w.cover_queue.geometry())
            assert abs(w.tech_lbl.geometry().center().x() - w.player_pane.width() // 2) <= 2
        w.enter_mini_mode()
        m = w.mini_pane
        for width in (350, 240, 310, 520):
            w.resize(width, 66)
            qapp.processEvents()
            assert (w.width(), w.height()) == (350, 66)
            assert m.vol.isVisible()
            assert m.min_btn.isHidden() and m.close_btn.isHidden() and m.title_lbl.isHidden()
            assert m.restore_btn.isVisible() and m.rect().contains(m.restore_btn.geometry())
            assert m.next_btn.geometry().right() < m.mute_btn.x()
            assert m.cover.geometry().bottom() < m.progress.y()
            assert m.vol.geometry().right() < m.pin_btn.x() < m.restore_btn.x()
        assert m.progress.pad >= 8 and m.progress.height() >= 18
        seeks = []
        m.seek_fraction_requested.connect(seeks.append)
        m.set_progress(10, 100)
        assert not seeks
        QTest.mousePress(m.progress, Qt.LeftButton, pos=m.progress.rect().center())
        assert w.playback.scrubbing is True
        QTest.mouseRelease(m.progress, Qt.LeftButton, pos=m.progress.rect().center())
        assert w.playback.scrubbing is False
        assert abs(seeks[-1] - .5) < .02
        repeat = w.repeat_mode
        assert m.repeat_btn.isVisible() and not m.cover.isEnabled()
        QTest.mouseClick(m.repeat_btn, Qt.LeftButton, pos=m.repeat_btn.rect().center())
        qapp.processEvents()
        assert w.is_mini_mode() and w.repeat_mode != repeat
        w.exit_mini_mode()
        w.enter_mini_mode()
        qapp.processEvents()
        assert (w.width(), w.height()) == (350, 66)
        w.exit_mini_mode()
        monkeypatch.setattr(Settings, "audio_large_cover", False, raising=False)
        w._apply_cover_layout()
        qapp.processEvents()
        assert w.queue_btn.isVisible() and not w.cover_queue.isVisible()
        opened = w.is_queue_open()
        w.queue_btn.click()
        assert opened != w.is_queue_open()
        assert w.queue_btn.isChecked() == w.cover_queue.isChecked()
    finally:
        w.close()


def test_wasapi_probe_preserves_gui_com(qapp, tmp_path):
    """После закрытия плеера Qt должен сохранить доступ к OLE в других окнах."""
    if qapp.platformName() != "windows":
        pytest.skip("requires the Windows QPA plugin")
    import ctypes
    from silven.audio.engine import AudioEngine
    from silven.sound import audio_output_devices

    def apartment():
        kind, qualifier = ctypes.c_int(), ctypes.c_int()
        hr = ctypes.windll.ole32.CoGetApartmentType(ctypes.byref(kind), ctypes.byref(qualifier))
        assert hr == 0
        return kind.value

    original = apartment()
    for _ in range(3):
        engine = AudioEngine(tmp_path)
        try:
            assert audio_output_devices(engine)[0][0] == "auto"
        finally:
            engine.terminate()
        assert apartment() == original


def test_audio_output_devices_and_exclusive_mode(qapp):
    """Фильтр устройств (без openal), fallback для отключённого устройства, ao-reload и отдельные ключи video/audio."""
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QMenu
    from silven import sound
    from silven.settings import Settings

    QSettings().clear()

    class FakePlayer:
        def __init__(self, devices, path="song.flac"):
            self.props = {
                "audio-device-list": devices,
                "audio-device": "auto",
                "audio-exclusive": False,
                "path": path,
            }
            self.cmds = []

        def get(self, name, default=None):
            return self.props.get(name, default)

        def set(self, name, value):
            self.props[name] = value

        def cmd(self, *args):
            self.cmds.append(args)
            return True

    devs = [
        {"name": "auto", "description": "Autoselect device"},
        {"name": "wasapi/{1}", "description": "Headphones & DAC"},
        {"name": "wasapi/{2}", "description": "Speakers"},
        {"name": "openal", "description": "Default (openal)"},
    ]
    p = FakePlayer(devs)
    listed = sound.audio_output_devices(p)
    assert [d for d, _ in listed] == ["auto", "wasapi/{1}", "wasapi/{2}"]

    # Выбор подключённого устройства без exclusive не делает ao-reload
    connected, reloaded = sound.apply_audio_output(p, "wasapi/{1}", False, reload=True)
    assert connected and not reloaded and p.props["audio-device"] == "wasapi/{1}"

    # Включение exclusive делает ao-reload
    connected, reloaded = sound.apply_audio_output(p, "wasapi/{1}", True, reload=True)
    assert connected and reloaded and p.props["audio-exclusive"] is True
    assert p.cmds == [("ao-reload",)]

    # Отключённое устройство остаётся в списке с (disconnected), а mpv откатывается на auto
    choices = sound.audio_output_choices(p, "wasapi/{missing}")
    assert ("wasapi/{missing}", "wasapi/{missing} (disconnected)") in choices
    connected, _ = sound.apply_audio_output(p, "wasapi/{missing}", True, reload=True)
    assert not connected and p.props["audio-device"] == "auto"

    # Меню экранирует '&' как '&&' и содержит WASAPI Exclusive Mode
    menu = QMenu()
    picked = []
    toggled = []
    sound.populate_audio_output_menu(
        menu, p, device_id="wasapi/{1}", exclusive=True,
        on_select_device=picked.append, on_toggle_exclusive=toggled.append,
    )
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    assert "Headphones && DAC" in texts
    assert "WASAPI Exclusive Mode" in texts

    # Видео и аудио настройки независимы
    s = Settings()
    assert s.video_audio_device == "auto" and s.audio_device == "auto"
    assert s.video_audio_exclusive is False and s.audio_exclusive is False
    s.set("audio_device", "wasapi/{1}")
    s.set("audio_exclusive", True)
    assert s.video_audio_device == "auto" and s.video_audio_exclusive is False
    assert s.audio_device == "wasapi/{1}" and s.audio_exclusive is True


def test_read_m3u_single_byte_encoding_fallback(tmp_path):
    """M3U без BOM в cp1252 и cp1251 выбирают кодировку по реально существующим файлам."""
    cafe_dir = tmp_path / "Café"
    cafe_dir.mkdir()
    latin_track = cafe_dir / "01 - Été.mp3"
    latin_track.write_bytes(b"latin")
    m3u_1252 = tmp_path / "west.m3u"
    m3u_1252.write_bytes("#EXTM3U\nCafé/01 - Été.mp3\n".encode("cp1252"))
    assert read_m3u(m3u_1252) == [latin_track.resolve()]
    assert read_m3u(m3u_1252, include_missing=True) == [latin_track.resolve()]

    # Для русских M3U без BOM cp1251 по-прежнему работает и остаётся приоритетной при отсутствии файлов
    ru_dir = tmp_path / "Музыка"
    ru_dir.mkdir()
    ru_track = ru_dir / "01 - Тест.mp3"
    ru_track.write_bytes(b"ru")
    m3u_1251 = tmp_path / "ru.m3u"
    m3u_1251.write_bytes("#EXTM3U\nМузыка/01 - Тест.mp3\n".encode("cp1251"))
    assert read_m3u(m3u_1251) == [ru_track.resolve()]

    missing_ru = tmp_path / "ru_missing.m3u"
    missing_ru.write_bytes("#EXTM3U\nМузыка/Нет.mp3\n".encode("cp1251"))
    assert read_m3u(missing_ru, include_missing=True) == [(ru_dir / "Нет.mp3").resolve()]


def test_playlist_thumb_cache_invalidates_on_file_change(qapp, tmp_path):
    """Кэш _playlist_thumbs сбрасывается при замене файла (mtime_ns/size), удалении и clear_thumbs()."""
    import os
    from PySide6.QtGui import QColor, QImage
    from silven.audio.queue_panel import QueueSidebar

    track = tmp_path / "cover_test.mp3"
    track.write_bytes(b"old-audio")

    sidebar = QueueSidebar()
    try:
        img = QImage(32, 32, QImage.Format_ARGB32)
        img.fill(QColor(10, 120, 220))
        sidebar.cache_thumb_image(track, img)

        # Пока файл не менялся — кэш отдаёт превью без повторной постановки в очередь
        assert sidebar.playlist_preview_pixmap(track, fetch=False) is not None
        assert track in sidebar._playlist_thumbs

        # Замена файла с новым размером/mtime_ns должна сбросить устаревшее превью
        old_st = track.stat()
        track.write_bytes(b"replaced-audio-content-longer")
        os.utime(track, ns=(old_st.st_atime_ns, old_st.st_mtime_ns + 5_000_000))
        assert sidebar.playlist_preview_pixmap(track, fetch=False) is None
        assert track not in sidebar._playlist_thumbs
        assert track not in sidebar._thumbs
        assert track not in sidebar._thumb_sigs

        # Повторное кэширование и очистка через clear_thumbs()
        sidebar.cache_thumb_image(track, img)
        assert track in sidebar._playlist_thumbs
        sidebar.clear_thumbs()
        assert sidebar.playlist_preview_pixmap(track, fetch=False) is None
        assert not sidebar._playlist_thumbs
        assert not sidebar._thumb_sigs

        # Удаление файла инвалидирует запись
        sidebar.cache_thumb_image(track, img)
        assert track in sidebar._playlist_thumbs
        track.unlink()
        assert sidebar.playlist_preview_pixmap(track, fetch=False) is None
        assert track not in sidebar._playlist_thumbs
    finally:
        sidebar.shutdown_thumbs()
        sidebar.deleteLater()


def test_saved_playlists_async_drop_respects_target_playlist(qapp, tmp_path, monkeypatch):
    """Фоновый expand_audio_inputs пишет в исходный плейлист и игнорирует удалённый."""
    import threading
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QMenu
    from silven.audio import saved_playlists as sp_mod
    from silven.audio.saved_playlists import SavedPlaylists, SavedPlaylistsPane

    qs = QSettings(str(tmp_path / "async_drop.ini"), QSettings.IniFormat)
    store = SavedPlaylists(qs)
    pane = SavedPlaylistsPane(store, lambda: [], lambda _p: QIcon(), lambda parent=None: QMenu(parent))
    try:
        t1 = tmp_path / "one.mp3"; t1.write_bytes(b"1")
        t2 = tmp_path / "two.mp3"; t2.write_bytes(b"2")
        pid_a = store.create("Playlist A", [])
        pid_b = store.create("Playlist B", [])

        started = threading.Event()
        release = threading.Event()
        real_expand = sp_mod.expand_audio_inputs

        def gated_expand(paths):
            started.set()
            release.wait(2.0)
            return real_expand(paths)

        monkeypatch.setattr(sp_mod, "expand_audio_inputs", gated_expand)

        # Стартуем drop в Playlist A, затем переключаемся на Playlist B до завершения потока
        pane._show_playlist(pid_a)
        pane._on_detail_drop([str(t1)], 0)
        assert started.wait(2.0)
        pane._show_playlist(pid_b)
        release.set()

        for _ in range(100):
            qapp.processEvents()
            if store.get(pid_a)["tracks"]:
                break
            QTest.qWait(15)

        assert [Path(p).resolve() for p in store.get(pid_a)["tracks"]] == [t1.resolve()]
        assert store.get(pid_b)["tracks"] == []

        # Drop в удалённый плейлист безопасно игнорируется
        started.clear()
        release.clear()
        pid_c = store.create("Playlist C", [])
        pane._on_overview_drop(pid_c, [str(t2)])
        assert started.wait(2.0)
        store.remove(pid_c)
        release.set()
        QTest.qWait(80)
        qapp.processEvents()
        assert store.get(pid_c) is None
    finally:
        pane.shutdown()
        pane.deleteLater()


def test_saved_playlists_and_favorites_recover_from_sticky_qsettings_error(qapp, tmp_path):
    """Залипший AccessError и краткая блокировка .ini на Windows не ломают последующие сохранения."""
    import threading
    import time
    from silven.audio.saved_playlists import SavedPlaylists

    ini_path = tmp_path / "sticky.ini"
    qs = QSettings(str(ini_path), QSettings.IniFormat)
    store = SavedPlaylists(qs)
    pid_a = store.create("First", [])
    assert ini_path.is_file()

    # Имитируем блокировку .ini-файла внешним сканером во время постороннего sync():
    # status() у qs навсегда залипает в AccessError.
    with open(ini_path, "rb"):
        qs.setValue("unrelated_probe", "1")
        qs.sync()
    assert qs.status() == QSettings.AccessError

    # Несмотря на залипший статус qs, сохранения плейлистов и избранного проходят штатно.
    t1 = tmp_path / "song.mp3"
    t1.write_bytes(b"mp3")
    pid_b = store.create("Second", [t1])
    store.favorites.add([t1])
    fresh = QSettings(str(ini_path), QSettings.IniFormat)
    saved_names = [item["name"] for item in SavedPlaylists(fresh).all()]
    assert saved_names == ["First", "Second"]
    assert SavedPlaylists(fresh).favorites.contains(t1)

    # Краткая (~25 мс) блокировка файла прямо в момент сохранения успешно пережидается ретраем.
    locked = threading.Event()

    def brief_holder():
        with open(ini_path, "rb"):
            locked.set()
            time.sleep(0.025)

    holder = threading.Thread(target=brief_holder)
    holder.start()
    try:
        assert locked.wait(1.0)
        store.update(pid_a, name="First Renamed")
    finally:
        holder.join(2.0)
    assert SavedPlaylists(QSettings(str(ini_path), QSettings.IniFormat)).get(pid_a)["name"] == "First Renamed"

    # Постоянная блокировка по-прежнему откатывает значение и выбрасывает OSError.
    with open(ini_path, "rb"):
        with pytest.raises(OSError):
            store.create("Blocked", [])
    assert [item["name"] for item in SavedPlaylists(QSettings(str(ini_path), QSettings.IniFormat)).all()] == [
        "First Renamed",
        "Second",
    ]
    assert pid_b


def _syncsafe_bytes(val: int) -> bytes:
    return bytes(((val >> 21) & 0x7F, (val >> 14) & 0x7F, (val >> 7) & 0x7F, val & 0x7F))


def _ogg_page(serial: int, seq: int, payload: bytes, *, header_type: int = 0) -> bytes:
    import struct
    segs = []
    rem = len(payload)
    while rem >= 255:
        segs.append(255)
        rem -= 255
    segs.append(rem)
    header = (
        b"OggS"
        + bytes([0, header_type])
        + struct.pack("<QIII", 0, serial, seq, 0)
        + bytes([len(segs)])
        + bytes(segs)
    )
    return header + payload


def test_audiotags_id3_unsync_and_frame_flags(tmp_path):
    """ID3v2.3 (общий unsync + compressed/grouped/encrypted) и ID3v2.4 (frame unsync + DLI + synchsafe ext)."""
    import struct
    import zlib
    from silven.audiotags import _read_mp3

    # --- ID3v2.3: общий unsynchronisation + zlib + grouping + encrypted (пропуск) ---
    comp_title = zlib.compress(b"\x03V23 Title")
    f_tit2_payload = struct.pack(">I", len(b"\x03V23 Title")) + b"\x07" + comp_title
    # Включаем 0xFF 0x00 чтобы проверить снятие unsync по всему телу
    raw_artist = b"\x00V23 Art"
    f_tpe1 = b"TPE1" + struct.pack(">I", len(raw_artist)) + b"\x00\x00" + raw_artist
    f_tit2 = b"TIT2" + struct.pack(">I", len(f_tit2_payload)) + b"\x00\xa0" + f_tit2_payload
    f_enc = b"TALB" + struct.pack(">I", len(b"\x01secret")) + b"\x00\x40" + b"\x01secret"
    # Вставим APIC с байтами JPEG (0xFF 0xD8 0xFF) под unsync
    apic_raw = b"\x00image/jpeg\x00\x03\x00\xff\xd8\xff\xe0TEST"
    f_apic = b"APIC" + struct.pack(">I", len(apic_raw)) + b"\x00\x00" + apic_raw
    body_v23 = (f_tit2 + f_tpe1 + f_enc + f_apic).replace(b"\xff", b"\xff\x00")
    mp3_v23 = tmp_path / "v23.mp3"
    mp3_v23.write_bytes(b"ID3\x03\x00\x80" + _syncsafe_bytes(len(body_v23)) + body_v23)

    t23 = _read_mp3(mp3_v23, include_cover=True)
    assert t23.title == "V23 Title"
    assert t23.artist == "V23 Art"
    assert t23.album == ""  # зашифрованный фрейм пропущен
    assert t23.cover_bytes == b"\xff\xd8\xff\xe0TEST"

    # --- ID3v2.4: synchsafe extended header + frame unsync + grouping + DLI + zlib ---
    ext_v24 = _syncsafe_bytes(6) + b"\x01\x00"
    raw_v24_title = b"\x03V24 Title"
    comp_v24 = zlib.compress(raw_v24_title)
    f24_tit2_data = (b"\x09" + _syncsafe_bytes(len(raw_v24_title)) + comp_v24).replace(b"\xff", b"\xff\x00")
    f24_tit2 = b"TIT2" + _syncsafe_bytes(len(f24_tit2_data)) + b"\x00\x4b" + f24_tit2_data  # group|zlib|unsync|dli
    f24_enc = b"TALB" + _syncsafe_bytes(5) + b"\x00\x04" + b"\x01data"
    f24_apic_data = b"\x00image/jpeg\x00\x03\x00\xff\xd8\xff\xe1V24".replace(b"\xff", b"\xff\x00")
    f24_apic = b"APIC" + _syncsafe_bytes(len(f24_apic_data)) + b"\x00\x02" + f24_apic_data
    body_v24 = ext_v24 + f24_tit2 + f24_enc + f24_apic
    mp3_v24 = tmp_path / "v24.mp3"
    mp3_v24.write_bytes(b"ID3\x04\x00\x40" + _syncsafe_bytes(len(body_v24)) + body_v24)

    t24 = _read_mp3(mp3_v24, include_cover=True)
    assert t24.title == "V24 Title"
    assert t24.album == ""
    assert t24.cover_bytes == b"\xff\xd8\xff\xe1V24"


def test_audiotags_ogg_ignores_other_logical_streams(tmp_path):
    """Ogg-парсер собирает пакеты строго по серийному номеру первого аудиопотока."""
    import struct
    from silven.audiotags import _read_ogg

    def opus_tags(vendor: str, comments: list[str]) -> bytes:
        vb = vendor.encode("utf-8")
        out = bytearray(b"OpusTags" + struct.pack("<I", len(vb)) + vb + struct.pack("<I", len(comments)))
        for c in comments:
            cb = c.encode("utf-8")
            out += struct.pack("<I", len(cb)) + cb
        return bytes(out)

    # Поток 10 — Skeleton с подложным OpusTags внутри данных;
    # Поток 20 — первый реальный Opus-аудиопоток (пакет комментариев разбит на 2 страницы);
    # Поток 30 — второй Opus-поток с другими тегами (должен игнорироваться).
    fake_skel = b"fishead\x00" + opus_tags("fake", ["TITLE=WRONG_SKELETON"])
    real_tags = opus_tags("silven", ["TITLE=REAL_OPUS", "ARTIST=CORRECT_" + ("A" * 300)])
    other_tags = opus_tags("other", ["TITLE=WRONG_SECOND_STREAM"])

    # Страница 20/1: незавершённый пакет (сегмент 255 -> продолжение на следующей странице 20/2)
    page_20_1 = (
        b"OggS" + bytes([0, 0]) + struct.pack("<QIII", 0, 20, 1, 0) + bytes([1, 255]) + real_tags[:255]
    )
    page_20_2 = _ogg_page(20, 2, real_tags[255:], header_type=0x01)
    data = b"".join([
        _ogg_page(10, 0, fake_skel, header_type=0x02),
        _ogg_page(20, 0, b"OpusHead" + b"\x01\x02\x00\x00\x80\xbb\x00\x00\x00\x00\x00", header_type=0x02),
        _ogg_page(30, 0, b"OpusHead" + b"\x01\x02\x00\x00\x80\xbb\x00\x00\x00\x00\x00", header_type=0x02),
        _ogg_page(30, 1, other_tags, header_type=0x00),
        page_20_1,
        page_20_2,
    ])
    ogg = tmp_path / "multi.opus"
    ogg.write_bytes(data)
    tags = _read_ogg(ogg, include_cover=True)
    assert tags.title == "REAL_OPUS"
    assert tags.artist == "CORRECT_" + ("A" * 300)


def test_audio_marquee_respects_global_animations_and_queue(qapp):
    """Animations — главный рубильник; audio_marquee и audio_queue_marquee раздельно управляют
    заголовками плеера и списком очереди/плейлистов, а audio_marquee_fps меняет интервал таймера."""
    from PySide6.QtCore import QSettings

    from silven import marquee
    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    QSettings().clear()
    s = Settings()
    s.set("animations", True)
    s.set("audio_marquee", True)
    s.set("audio_queue_marquee", True)
    s.set("audio_saved_playlists", True)
    s.set("audio_marquee_fps", 40)
    s.set("audio_live_bitrate", False)
    w = AudioWindow()
    try:
        # 1. Дефолт: всё включено, 40 fps, live bitrate выкл
        assert w.title_lbl._marquee_enabled is True
        assert w.mini_pane.title_lbl._marquee_enabled is True
        assert w._titlebar.compact_bar.title_lbl._marquee_enabled is True
        assert w.queue_panel._delegate._marquee_enabled is True
        assert w.saved_playlists.pane._tracks_delegate._marquee_enabled is True
        assert marquee.get_marquee_fps() == 40
        assert not w.track_meta.live_bitrate_timer.isActive()

        # 2. Выключаем только audio_marquee — очередь и плейлисты продолжают скроллиться
        s.set("audio_marquee", False)
        w.apply_settings_change()
        assert w.title_lbl._marquee_enabled is False
        assert w.mini_pane.title_lbl._marquee_enabled is False
        assert w._titlebar.compact_bar.title_lbl._marquee_enabled is False
        assert w.queue_panel._delegate._marquee_enabled is True
        assert w.saved_playlists.pane._tracks_delegate._marquee_enabled is True

        # 3. Включаем audio_marquee, выключаем audio_queue_marquee и меняем FPS на 60
        s.set("audio_marquee", True)
        s.set("audio_queue_marquee", False)
        s.set("audio_marquee_fps", 60)
        w.apply_settings_change()
        assert w.title_lbl._marquee_enabled is True
        assert w._titlebar.compact_bar.title_lbl._marquee_enabled is True
        assert w.queue_panel._delegate._marquee_enabled is False
        assert w.saved_playlists.pane._tracks_delegate._marquee_enabled is False
        assert not w.queue_panel._delegate._timer.isActive()
        assert not w.saved_playlists.pane._tracks_delegate._timer.isActive()
        assert marquee.get_marquee_fps() == 60

        # 4. Выключаем глобальный animations — главный рубильник останавливает всё
        s.set("audio_queue_marquee", True)
        s.set("animations", False)
        w.apply_settings_change()
        assert w.title_lbl._marquee_enabled is False
        assert w.mini_pane.title_lbl._marquee_enabled is False
        assert w._titlebar.compact_bar.title_lbl._marquee_enabled is False
        assert w.queue_panel._delegate._marquee_enabled is False
        assert w.saved_playlists.pane._tracks_delegate._marquee_enabled is False
    finally:
        marquee.set_marquee_fps(40)
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_audio_player_hover_zones(qapp, monkeypatch):
    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    monkeypatch.setattr(Settings, "animations", False, raising=False)
    monkeypatch.setattr(Settings, "audio_large_cover", True, raising=False)
    w = AudioWindow()
    try:
        w.show()
        w.resize(640, 530)
        w.tags_btn.setEnabled(True)
        w.favorite_btn.setEnabled(True)
        w.title_lbl.setText("I")
        w.artist_lbl.setText("A much longer artist name")
        wait(40)
        pane = w.player_pane
        edge = w.cover_queue
        edge._intro.stop()
        edge._sync_reveal()

        def move(point):
            QTest.mouseMove(pane, point)
            qapp.processEvents()

        def revealed():
            assert w.tags_btn.reveal_opacity() == w.favorite_btn.reveal_opacity()
            return w.tags_btn.reveal_opacity() > 0

        art = w.cover.cover_rect().toRect().translated(w.cover.pos())
        move(art.center())
        assert not edge._hover.currentValue() and not revealed()
        move(QPoint(art.right() - 34, art.center().y()))
        assert edge._hover.currentValue()
        move(QPoint(art.right() - 4, art.center().y()))
        assert edge._hover.currentValue()
        move(QPoint(art.right() - 45, art.center().y()))
        assert not edge._hover.currentValue()
        move(QPoint(art.right() + 5, art.center().y()))
        assert edge._hover.currentValue()
        move(QPoint(art.right() - 8, art.bottom() + 3))
        assert not edge._hover.currentValue()

        title = w.title_lbl.geometry().center()
        artist = w.artist_lbl.geometry().center()
        outside = QPoint(w.favorite_btn.geometry().right() + 18, title.y())
        move(outside)
        assert not revealed()
        move(artist + QPoint(34, 0))
        assert not revealed()
        move(w.tags_btn.geometry().center())
        assert revealed()
        move(outside)
        assert not revealed()
        move(w.favorite_btn.geometry().center())
        assert revealed()
        move(outside)
        assert not revealed()
        for button in (w.tags_btn, w.favorite_btn):
            move(artist)
            assert revealed()
            end = button.geometry().center()
            for step in range(1, 6):
                move(artist + (end - artist) * (step / 5))
                assert revealed()
            assert not button.testAttribute(Qt.WA_TransparentForMouseEvents)
            move(title)
        move(QPoint(12, title.y()))
        assert not revealed()
        w.title_lbl.setText("A very long title with a scrolling marquee " * 5)
        wait(30)
        assert w.title_lbl._has_overflow()
        move(outside)
        assert revealed()
        move(artist + QPoint(70, 0))
        assert revealed()
        w.title_lbl.setText("I")
        wait(30)
        assert not revealed()
        move(title)
        assert revealed()
        move(QPoint(title.x(), w.artist_lbl.geometry().bottom() + 5))
        assert not revealed()
    finally:
        w.close()
        w.deleteLater()
        wait(30)


def test_audio_ui_polish_dynamic_accent_hover_and_two_step_esc(qapp, tmp_path):
    """Выравнивание шапки и таймингов, hover карандаша, динамический акцент, длительность в очереди и 2-шаговый Esc."""
    import struct
    from PySide6.QtCore import QEvent, QSettings, Qt
    from PySide6.QtGui import QColor, QImage, QKeyEvent
    from PySide6.QtWidgets import QApplication

    from silven import theme
    from silven.audiotags import read_audio_tags
    from silven.audio.common import ROLE_DURATION
    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    # Создаём валидный 2-секундный WAV (44100 Hz, 16-bit mono -> byte_rate=88200, data=176400)
    wav_path = tmp_path / "tone.wav"
    sr, ch, bps = 44100, 1, 16
    byte_rate = sr * ch * (bps // 8)
    data_sz = byte_rate * 2
    wav_hdr = (
        b"RIFF" + struct.pack("<I", 36 + data_sz) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, ch, sr, byte_rate, ch * (bps // 8), bps)
        + b"data" + struct.pack("<I", data_sz)
    )
    wav_path.write_bytes(wav_hdr + b"\x00" * data_sz)
    parsed = read_audio_tags(wav_path)
    assert 1.9 <= parsed.duration <= 2.1

    QSettings().clear()
    s = Settings()
    s.set("animations", False)
    s.set("audio_saved_playlists", True)
    s.set("audio_dynamic_accent", True)
    w = AudioWindow()
    try:
        w.show()
        w.resize(660, 520)
        qapp.processEvents()

        # 1. Верхняя ось левой панели и вкладок очереди совпадает
        assert w.player_pane.layout().contentsMargins().top() == 8
        assert w.queue_panel._tabs_layout.contentsMargins().top() == 8
        assert w.seek.parentWidget().layout().spacing() <= 4

        # 2. Карандаш в покое скрыт (opacity 0), при наведении на блок заголовка — проявляется
        w.tags_btn.setEnabled(True)
        assert w.tags_btn.reveal_opacity() == 0.0
        w._set_tags_revealed(True, immediate=True)
        assert w.tags_btn.reveal_opacity() == 1.0
        w._set_tags_revealed(False, immediate=True)
        assert w.tags_btn.reveal_opacity() == 0.0

        # 3. Динамический акцент обложки красит repeat/queue/mini и откатывается при выключении настройки
        warm_img = QImage(32, 32, QImage.Format_RGB32)
        warm_img.fill(QColor(220, 110, 40))
        w.set_cover_accent(warm_img)
        assert w.repeat_btn._accent is not None
        assert w.repeat_btn._accent != QColor(theme.ACCENT)
        assert w.mini_pane.cover._accent != QColor(theme.ACCENT_HI)
        assert w.queue_panel._delegate._accent == w.repeat_btn._accent
        assert w.seek._fill == w.ui_accent_colors()[1]
        assert w.queue_panel._tabs._accent == w.seek._fill

        s.set("audio_dynamic_accent", False)
        w.apply_settings_change()
        assert w.repeat_btn._accent == QColor(theme.ACCENT)
        assert w.mini_pane.cover._accent == QColor(theme.ACCENT_HI)
        assert w.queue_panel._delegate._accent == QColor(theme.ACCENT)
        assert w.seek._fill == QColor(theme.ACCENT_HI)
        assert w.queue_panel._tabs._accent == w.seek._fill

        # 4. Длительность отображается компактно (без ведущего нуля) в нижней строке, не отнимая ширину у названия
        from PySide6.QtCore import QRect
        w.playlist.tag_cache[wav_path] = parsed
        w.queue_panel.set_data([wav_path], 0, w.playlist.tag_cache, force_rebuild=True)
        assert w.queue_panel.list.count() == 1
        assert w.queue_panel.list.item(0).data(ROLE_DURATION) == "0:02"
        _, _, title_w_no_dur, _ = w.queue_panel._delegate._columns(QRect(0, 0, 260, 46), dur_w=0)
        _, _, title_w_with_dur, artist_w_with_dur = w.queue_panel._delegate._columns(QRect(0, 0, 260, 46), dur_w=30)
        assert title_w_with_dur == title_w_no_dur
        assert artist_w_with_dur < title_w_with_dur

        # 5. Двухшаговый Esc в поиске: первый очищает текст, второй снимает фокус
        w.queue_panel.search.setFocus()
        w.queue_panel.search.setText("tone")
        qapp.processEvents()
        esc1 = QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier)
        QApplication.sendEvent(w.queue_panel.search, esc1)
        assert w.queue_panel.search.text() == ""
        assert w.queue_panel.search.hasFocus()
        esc2 = QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier)
        QApplication.sendEvent(w.queue_panel.search, esc2)
        assert not w.queue_panel.search.hasFocus()
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_mini_pin_reverses_and_survives_minimize(qapp):
    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    def is_topmost():
        if sys.platform == "win32" and qapp.platformName() == "windows":
            import ctypes
            from ctypes import wintypes

            # Проверяем реальный WS_EX_TOPMOST в расширенном стиле окна.
            style = ctypes.windll.user32.GetWindowLongW(wintypes.HWND(int(w.winId())), -20)
            return bool(style & 0x8)
        return w.on_top

    QSettings().clear()
    Settings().set("animations", True)
    w = AudioWindow()
    w.setAttribute(Qt.WA_ShowWithoutActivating)
    try:
        w.show()
        w.enter_mini_mode()
        wait(50)
        m = w.mini_pane
        pin = m.pin_btn
        pin.click()
        turn = pin._turn
        turn.setCurrentTime(60)
        halfway = turn.currentValue()
        assert 0 < halfway < 1 and is_topmost()
        pin.click()
        assert turn.currentValue() == pytest.approx(halfway)
        assert until(lambda: turn.currentValue() == 0) and not is_topmost()
        pin.click()
        assert until(lambda: turn.currentValue() == 1) and is_topmost()
        m.min_btn.click()
        assert until(w.isMinimized)
        w.showNormal()
        assert until(lambda: not w.isMinimized() and w.isVisible() and is_topmost())
        assert w.is_mini_mode() and pin.isChecked() and w.on_top
        w.exit_mini_mode()
        assert w.on_top and is_topmost()
        w.toggle_on_top()
        w.enter_mini_mode()
        assert not pin.isChecked() and not is_topmost()
    finally:
        w.close()
        w.deleteLater()
        wait(40)


def test_audio_mini_player_progress_preview_alignment_and_shift_wheel(qapp):
    """Перемотка с предпросмотром и горячие клавиши при отключённых анимациях."""
    from pathlib import Path
    from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
    from PySide6.QtGui import QWheelEvent

    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    QSettings().clear()
    Settings().set("animations", False)
    w = AudioWindow()
    try:
        w.show()
        w.enter_mini_mode()
        w.mini_pane.set_title("DARKSIDE", "Neoni")
        w.mini_pane.set_progress(60.0, 120.0)
        qapp.processEvents()

        # 1. Кнопка Prev выровнена по левому краю блока названия (без левого stretch)
        assert abs(w.mini_pane.prev_btn.geometry().left() - w.mini_pane.title_lbl.geometry().left()) <= 4

        m = w.mini_pane
        assert m.time_lbl.text() == "1:00 / 2:00"
        assert m.progress.cursor().shape() == Qt.PointingHandCursor
        assert m.cover.cursor().shape() != Qt.PointingHandCursor
        QTest.mouseMove(m, QPoint(84, 15))
        assert m._actions.isVisible() and m.time_lbl.isHidden()
        assert m._actions.graphicsEffect() is None and m.time_lbl.graphicsEffect() is None
        QTest.mouseMove(m.progress, QPoint(84, 8))
        assert m.time_lbl.isVisible() and m._actions.isHidden()
        assert m.time_lbl.text() == "0:30 / 2:00" and m.artist_lbl.text() == "Neoni"
        assert m.progress.value() == 5000
        QTest.mouseMove(m, QPoint(82, 15))
        assert m._actions.isVisible() and m.time_lbl.isHidden() and m.time_lbl.text() == "1:00 / 2:00"
        m.pin_btn.click()
        assert m.pin_btn._turn.currentValue() == 1
        m.pin_btn.click()
        assert m.pin_btn._turn.currentValue() == 0

        # 4. Shift + колесо в мини-плеере вызывает перемотку engine.seek вместо громкости
        seeks: list[float] = []
        orig_seek = w.engine.seek
        w.engine.seek = lambda delta: seeks.append(float(delta))
        w.current_path = Path("dummy.mp3")
        try:
            pos = QPointF(w.rect().center())
            we = QWheelEvent(
                pos, w.mapToGlobal(pos.toPoint()).toPointF(),
                QPoint(0, 0), QPoint(0, 120),
                Qt.NoButton, Qt.ShiftModifier, Qt.NoScrollPhase, False,
            )
            w.wheelEvent(we)
            assert seeks == [w.cfg.seek_step]
        finally:
            w.engine.seek = orig_seek
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_audio_queue_drawer_instant_open_and_single_resize(qapp, tmp_path):
    """Очередь открывается и закрывается мгновенно одним ресайзом окна без QGraphicsOpacityEffect."""
    from silven.audio.window import AudioWindow
    from silven.settings import Settings

    QSettings().clear()
    cfg = Settings()
    cfg.set("animations", True)
    ini = QSettings(str(tmp_path / "drawer.ini"), QSettings.IniFormat)
    ini.setValue("audio_queue_open", False)
    ini.setValue("audio_queue_width", 290)
    ini.sync()

    w = AudioWindow(settings=ini)
    try:
        w.setGeometry(120, 120, 400, 560)
        w.show()
        qapp.processEvents()
        assert not w.is_queue_open() and not w.queue_panel.isVisible()
        pw_closed = w.player_pane.width()

        window_widths: list[int] = []
        orig_resize = w.resizeEvent

        def tracked_resize(ev):
            if ev.oldSize().width() != ev.size().width():
                window_widths.append(ev.size().width())
            orig_resize(ev)

        w.resizeEvent = tracked_resize
        w.set_queue_open(True)
        qapp.processEvents()

        assert w.is_queue_open() and w.queue_panel.isVisible()
        assert len(window_widths) == 1
        assert w.player_pane.width() == pw_closed
        assert w.queue_panel.width() == 290
        assert w.queue_panel.graphicsEffect() is None

        w.set_queue_open(False)
        assert not w.queue_panel.isVisible()
        assert len(window_widths) == 2 and window_widths[-1] == pw_closed
        assert abs(w.player_pane.width() - pw_closed) <= 2
        assert w.queue_width() == 290 and w.width() == pw_closed

        w.set_queue_open(True)
        assert w.queue_panel.width() == 290
        w.enter_mini_mode()
        assert w.queue_width() == 290
        w.exit_mini_mode()
    finally:
        cfg.set("animations", True)
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_duration_preserved_across_ffmpeg_fallback_cache_migration_and_unknown_artist(qapp, tmp_path, monkeypatch):
    """Фолбэк ffmpeg не затирает длительность, кэш вычищает старые duration=0, а делегат рисует Unknown artist."""
    import sqlite3
    import wave

    from PySide6.QtWidgets import QListWidget, QListWidgetItem
    from silven import audiotags
    from silven.audio.common import ROLE_ARTIST, ROLE_TITLE
    from silven.audio.playlist import AudioPlaylist
    from silven.audio.queue_delegate import MarqueeItemDelegate
    from silven.audio.tag_cache import TrackCache, _encode, _key, signature
    from silven.cache import CacheManager

    # 1. Файл без текстовых тегов: фолбэк _read_tags_via_ffmpeg не обнуляет duration быстрого парсера.
    wav_path = tmp_path / "notags.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(b"\x00\x00" * 16000)  # 2.0 сек

    monkeypatch.setattr(audiotags, "_read_tags_via_ffmpeg", lambda *_a, **_kw: audiotags.AudioTags())
    parsed = audiotags.read_audio_tags(wav_path, ffmpeg="fake-ffmpeg", include_cover=True)
    assert 1.9 <= parsed.duration <= 2.1

    # 2. update_tags в AudioPlaylist не затирает известную длительность нулём.
    pl = AudioPlaylist()
    try:
        pl.tag_cache[wav_path] = audiotags.AudioTags(duration=113.34)
        pl.update_tags(wav_path, audiotags.AudioTags(title="Track", duration=0.0))
        assert pl.tag_cache[wav_path].duration == 113.34
    finally:
        pl.shutdown()

    # 3. Миграция TrackCache (user_version < 2) удаляет отравленные duration=0.0, сохраняя валидные записи.
    good_path = tmp_path / "good.wav"
    good_path.write_bytes(wav_path.read_bytes())
    mgr = CacheManager(tmp_path / "cache", tmp_path / "covers")
    mgr.root.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(mgr.tags) as db:
        db.execute(
            "CREATE TABLE tracks (path TEXT PRIMARY KEY, bytes INTEGER, mtime INTEGER, "
            "payload TEXT NOT NULL, last_used INTEGER NOT NULL, full INTEGER NOT NULL)"
        )
        sig_bad = signature(wav_path)
        sig_good = signature(good_path)
        assert sig_bad is not None and sig_good is not None
        db.execute(
            "INSERT INTO tracks VALUES (?,?,?,?,?,?)",
            (_key(wav_path), *sig_bad, _encode(audiotags.AudioTags(duration=0.0)), 1_900_000_000, 1),
        )
        db.execute(
            "INSERT INTO tracks VALUES (?,?,?,?,?,?)",
            (_key(good_path), *sig_good, _encode(audiotags.AudioTags(duration=42.5)), 1_900_000_000, 1),
        )
        db.execute("PRAGMA user_version = 1")
        db.commit()

    cache = TrackCache(mgr)
    hits = cache.lookup([wav_path, good_path])
    assert wav_path not in hits
    assert good_path in hits and hits[good_path].duration == 42.5

    # 4. Делегат очереди для трека без артиста возвращает «Unknown artist» (ровная 2-строчная сетка).
    lw = QListWidget()
    delegate = MarqueeItemDelegate(lw)
    try:
        it_empty = QListWidgetItem("Track One")
        it_empty.setData(ROLE_TITLE, "Track One")
        it_empty.setData(ROLE_ARTIST, "")
        lw.addItem(it_empty)
        it_art = QListWidgetItem("Track Two")
        it_art.setData(ROLE_TITLE, "Track Two")
        it_art.setData(ROLE_ARTIST, "Artist Name")
        lw.addItem(it_art)

        t1, a1, ph1 = delegate._row_text(lw.model().index(0, 0), False)
        t2, a2, ph2 = delegate._row_text(lw.model().index(1, 0), False)
        assert (t1, a1, ph1) == ("Track One", "Unknown artist", True)
        assert (t2, a2, ph2) == ("Track Two", "Artist Name", False)
    finally:
        lw.close()
        lw.deleteLater()

    # 5. Подзаголовок под обложкой для трека без артиста тоже показывает «Unknown artist» вместо имени файла.
    from types import SimpleNamespace
    from silven.audio.track_meta import TrackMetaController

    tm = TrackMetaController(SimpleNamespace(as_widget=lambda: None, cfg=SimpleNamespace(audio_show_album=False)))
    assert tm.subtitle_text(AudioTags(), wav_path) == "Unknown artist"
    assert tm.subtitle_text(AudioTags(artist="Artist Name"), wav_path) == "Artist Name"


def test_queue_empty_space_drags_window_aurora_variety_and_open_empty(qapp, tmp_path, monkeypatch):
    """Пустая область списков таскает окно, Aurora даёт разные композиции, а open_empty не открывает проводник."""
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QFileDialog
    from silven import titlebar as tb_mod
    from silven.audio import aurora
    from silven.audio.controller import AudioApp
    from silven.audio.saved_playlists import SavedPlaylists

    # 1. Aurora: детерминированность и реальное разнообразие по разным seed.
    img1 = aurora.aurora_cover(101, small=True)
    img1_again = aurora.aurora_cover(101, small=True)
    img2 = aurora.aurora_cover(404, small=True)
    img3 = aurora.aurora_cover(707, small=True)
    assert not img1.isNull() and img1.size().width() == 96
    assert img1 == img1_again
    assert img1 != img2 and img2 != img3 and img1 != img3

    # 2. open_empty: не зовёт QFileDialog и при наличии плейлиста раскрывает вкладку Playlists.
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("unexpected dialog")))
    qs = QSettings()
    prev_saved = qs.value(SavedPlaylists.KEY, "[]")
    store = SavedPlaylists(qs)
    store.create("My Mix", [])
    ctrl = AudioApp()
    try:
        w = ctrl.open_empty()
        assert w is ctrl.window
        assert w.is_queue_open()
        assert w.queue_panel._tabs.currentIndex() == 1

        # 3. Перетаскивание окна за пустое место в списке очереди (TrackListBase) и карточек плейлистов.
        dragged = []
        monkeypatch.setattr(tb_mod, "start_system_drag", lambda win: dragged.append(win))

        w.queue_panel._tabs.setCurrentIndex(0)
        qapp.processEvents()
        ql = w.queue_panel.list
        empty_pt = QPointF(20.0, max(20.0, ql.height() - 15.0))
        ql.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, empty_pt, empty_pt, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        move_pt = QPointF(empty_pt.x() + 25.0, empty_pt.y() + 25.0)
        ql.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, move_pt, move_pt, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        assert dragged == [w]

        dragged.clear()
        w.queue_panel.show_playlists()
        qapp.processEvents()
        cards = w.queue_panel._playlists_pane._list
        c_empty = QPointF(20.0, max(20.0, cards.height() - 15.0))
        cards.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, c_empty, c_empty, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        c_move = QPointF(c_empty.x() + 25.0, c_empty.y() + 25.0)
        cards.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, c_move, c_move, Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        assert dragged == [w]
    finally:
        if ctrl.window is not None:
            ctrl.window.close()
        qs.setValue(SavedPlaylists.KEY, prev_saved)
        qs.sync()
        qapp.processEvents()
