"""Тесты резервного копирования (.silvenbackup / .json), диалогов Storage и попутных фиксов Фазы 3."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QColor, QDropEvent, QImage, QImageReader
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from silven import APP_NAME, backup, shortcuts, theme
from silven.audio.saved_playlists import SavedPlaylists, SavedPlaylistsPane
from silven.audio.saved_playlists_widgets import _PlaylistOverviewList, _TrackList
from silven.backup_dialog import BackupExportDialog, BackupImportDialog
from silven.images import IMAGE_ALLOCATION_LIMIT_MB
from silven.settings import BACKGROUND_NONE, DEFAULTS, Settings
from silven.settings_ui import SettingsDialog
from silven.settings_ui.widgets import BackgroundPicker


def _make_png(path: Path, color: str = "#336699", size: tuple[int, int] = (24, 16)) -> Path:
    img = QImage(size[0], size[1], QImage.Format_ARGB32)
    img.fill(QColor(color))
    assert img.save(str(path), "PNG")
    return path


@pytest.fixture
def clean_profile(qapp, tmp_path, monkeypatch):
    """Изолированный профиль QSettings и data_dir для тестов бэкапа."""
    q = QSettings()
    q.clear()
    q.sync()
    data_root = tmp_path / "appdata"
    data_root.mkdir()
    monkeypatch.setattr("silven.settings.data_dir", lambda: data_root)
    monkeypatch.setattr("silven.backup.data_dir", lambda: data_root)
    saved_look = (theme.ACCENT, theme.TINT, theme.TINT_ALPHA, theme.PANEL, theme.PANEL_ALPHA)
    try:
        yield Settings(), data_root
    finally:
        q.clear()
        q.sync()
        theme.customize(
            accent=saved_look[0],
            tint=saved_look[1],
            tint_alpha=saved_look[2],
            panel=saved_look[3],
            panel_alpha=saved_look[4],
        )


def test_backup_roundtrip_all_sections_and_assets(clean_profile, tmp_path):
    cfg, data_root = clean_profile
    bg_src = _make_png(tmp_path / "custom_bg.png", "#22aa88")
    cover_src = _make_png(tmp_path / "pl_cover.png", "#aa3344", (32, 32))

    # Настройки (включая разные прозрачности по режимам + машинные ключи)
    cfg.set("accent", "#4fa3f7")
    cfg.set("tint_alpha", 0.55)
    cfg.set("audio_tint_alpha", 0.72)
    cfg.set("photo_panel_alpha", 0.88)
    cfg.set("audio_glass", False)
    cfg.set("crf", 22)
    cfg.set("background_warmup", True)
    cfg.set("audio_device", "wasapi/{local-id}")
    cfg.set("clips_dir", str(tmp_path / "local-clips"))
    cfg.set("update_last_check", 123456.0)
    cfg.set_background(bg_src)

    # Хоткеи: переопределение + явно отключённый хоткей []
    vid = shortcuts.load(mode="video")
    vid["play_pause"] = ["p"]
    vid["mute"] = []  # явно отключено
    shortcuts.save(vid, mode="video")

    aud = shortcuts.load(mode="audio")
    aud["favorite"] = ["g"]
    shortcuts.save(aud, mode="audio")

    # Favorites и Saved playlists с кастомной обложкой
    store = SavedPlaylists(cfg.q)
    t1 = str((tmp_path / "a.mp3").resolve())
    t2 = str((tmp_path / "b.flac").resolve())
    t3 = str((tmp_path / "c.m4a").resolve())
    store.favorites.replace([t1, t2])
    pid = store.create("Night Drive", [t2, t3])
    store.update(pid, cover=str(cover_src))

    arc = tmp_path / "export.silvenbackup"
    summary = backup.export_backup(cfg, arc)
    assert arc.is_file()
    assert summary.sections == backup.BACKUP_SECTIONS
    assert summary.counts.favorites == 2
    assert summary.counts.saved_playlists == 1
    assert summary.counts.playlist_tracks == 2
    assert summary.counts.shortcuts == 3
    assert summary.has_start_background is True
    assert summary.playlist_cover_count == 1

    # Проверяем, что машинные ключи не попали в settings.json
    with zipfile.ZipFile(arc, "r") as zf:
        raw_settings = json.loads(zf.read("settings.json").decode("utf-8"))
        for excluded in backup.EXCLUDED_SETTINGS:
            assert excluded not in raw_settings

    # Имитируем чистый другой ПК (другой data_dir и чистый QSettings)
    cfg.q.clear()
    cfg.q.sync()
    cfg._cache.clear()
    cfg.set("background_warmup", False)
    cfg.set("audio_device", "wasapi/{other-pc}")
    cfg.set("clips_dir", str(tmp_path / "other-clips"))

    other_data = tmp_path / "other_pc_appdata"
    other_data.mkdir()

    data = backup.inspect_backup(arc)
    res = backup.apply_backup(cfg, data, mode="replace", base_data_dir=other_data)
    assert res.mode == "replace"
    assert res.safety_snapshot is not None and res.safety_snapshot.is_file()

    # Переносимые настройки и прозрачности восстановлены
    fresh = Settings()
    assert fresh.accent == "#4fa3f7"
    assert abs(fresh.tint_alpha - 0.55) < 1e-6
    assert abs(fresh.audio_tint_alpha - 0.72) < 1e-6
    assert abs(fresh.photo_panel_alpha - 0.88) < 1e-6
    assert fresh.audio_glass is False
    assert fresh.crf == 22

    # Машинные ключи на целевом ПК НЕ затёрлись
    assert fresh.background_warmup is False
    assert fresh.audio_device == "wasapi/{other-pc}"
    assert fresh.clips_dir == str(tmp_path / "other-clips")

    # Фон восстановлен из архива
    bg_restored = fresh.background_path()
    assert bg_restored is not None and bg_restored.is_file()

    # Хоткеи восстановлены, включая явно пустой mute == []
    vid_after = shortcuts.load(mode="video")
    assert vid_after["play_pause"] == ["p"]
    assert vid_after["mute"] == []
    assert shortcuts.load(mode="audio")["favorite"] == ["g"]

    # Favorites и плейлисты + обложка восстановлены
    store2 = SavedPlaylists(fresh.q)
    assert store2.favorites.playlist()["tracks"] == [t1, t2]
    pls = store2.all()
    assert len(pls) == 1
    assert pls[0]["id"] == pid
    assert pls[0]["name"] == "Night Drive"
    assert pls[0]["tracks"] == [t2, t3]
    restored_cover = Path(pls[0]["cover"])
    assert restored_cover.is_file()
    assert other_data in restored_cover.parents


def test_backup_merge_and_replace_semantics(clean_profile, tmp_path):
    cfg, _ = clean_profile
    store = SavedPlaylists(cfg.q)
    t1 = str((tmp_path / "1.mp3").resolve())
    t2 = str((tmp_path / "2.mp3").resolve())
    t3 = str((tmp_path / "3.mp3").resolve())
    t4 = str((tmp_path / "4.mp3").resolve())

    # Готовим бэкап: Favorites [t2, t3], 2 плейлиста (pid_same и pid_other с таким же именем)
    store.favorites.replace([t2, t3])
    pid_same = store.create("Chill (from backup)", [t2, t3])
    pid_other = store.create("Same Name", [t4])
    arc = tmp_path / "src.silvenbackup"
    backup.export_backup(cfg, arc, sections=("favorites", "saved_playlists"))

    # Меняем локальное состояние: свой порядок Favorites, локальное имя у pid_same,
    # и другой плейлист с тем же именем "Same Name" (но другим id!)
    store.favorites.replace([t1, t2])
    store.update(pid_same, name="Chill Local", tracks=[t1, t2])
    store.remove(pid_other)
    pid_local_dupname = store.create("Same Name", [t1])

    # Merge: сохраняет локальные элементы/имена, дописывает треки, НЕ сливает разные id по имени
    data = backup.inspect_backup(arc)
    res_merge = backup.apply_backup(cfg, data, mode="merge", create_snapshot=False)
    assert res_merge.favorites_added == 1
    assert res_merge.playlists_updated == 1
    assert res_merge.playlists_added == 1

    store_after = SavedPlaylists(cfg.q)
    assert store_after.favorites.playlist()["tracks"] == [t1, t2, t3]
    pls = store_after.all()
    assert len(pls) == 3
    by_id = {p["id"]: p for p in pls}
    assert by_id[pid_same]["name"] == "Chill Local"
    assert by_id[pid_same]["tracks"] == [t1, t2, t3]
    assert by_id[pid_local_dupname]["tracks"] == [t1]
    assert by_id[pid_other]["name"] == "Same Name"
    assert by_id[pid_other]["tracks"] == [t4]

    # Повторный Merge идемпотентен
    res_merge2 = backup.apply_backup(cfg, data, mode="merge", create_snapshot=False)
    assert res_merge2.favorites_added == 0
    assert res_merge2.playlists_added == 0
    assert res_merge2.playlists_updated == 0

    # Replace только с отсутствующей секцией settings НЕ затирает settings
    cfg.set("crf", 26)
    res_rep = backup.apply_backup(cfg, data, mode="replace", create_snapshot=False)
    assert res_rep.applied_sections == ("favorites", "saved_playlists")
    assert Settings().crf == 26
    assert SavedPlaylists(cfg.q).favorites.playlist()["tracks"] == [t2, t3]
    assert [p["id"] for p in SavedPlaylists(cfg.q).all()] == [pid_same, pid_other]


def test_backup_empty_section_flag_and_partial_replace(clean_profile, tmp_path):
    cfg, _ = clean_profile
    arc = tmp_path / "empty_favs.silvenbackup"
    # Экспортируем пустой список Favorites
    summary = backup.export_backup(cfg, arc, sections=("favorites",))
    assert "favorites" in summary.empty_sections
    assert "saved_playlists" not in summary.sections

    store = SavedPlaylists(cfg.q)
    t1 = str((tmp_path / "keep.mp3").resolve())
    store.favorites.replace([t1])
    pid = store.create("Untouched", [t1])

    data = backup.inspect_backup(arc)
    backup.apply_backup(cfg, data, mode="replace", create_snapshot=False)
    # Явно пустой Favorites очищен, а отсутствующий saved_playlists не тронут
    assert SavedPlaylists(cfg.q).favorites.count == 0
    assert [p["id"] for p in SavedPlaylists(cfg.q).all()] == [pid]


def test_remap_path_prefix_and_import_relink(clean_profile, tmp_path):
    assert backup.remap_path_prefix(r"D:\Music\Rock\song.mp3", r"D:\Music", r"E:\Audio") == r"E:\Audio\Rock\song.mp3"
    assert backup.remap_path_prefix(r"d:/music/pop/a.flac", r"D:\Music\\", r"E:\Audio\\") == r"E:\Audio\pop\a.flac"
    # Соседняя папка Music2 НЕ должна попасть под правило для Music
    assert backup.remap_path_prefix(r"D:\Music2\song.mp3", r"D:\Music", r"E:\Audio") == r"D:\Music2\song.mp3"
    # Корень диска
    assert backup.remap_path_prefix(r"D:\Tracks\x.mp3", r"D:\\", r"F:\\") == r"F:\Tracks\x.mp3"

    cfg, _ = clean_profile
    raw_json = tmp_path / "legacy.json"
    raw_json.write_text(
        json.dumps(
            {
                "app": APP_NAME,
                "schema": 1,
                "app_version": "1.3.1",
                "exported_at": "2026-12-30T10:00:00Z",
                "favorites": [r"D:\Music\a.mp3", r"D:\Music2\b.mp3"],
                "saved_playlists": [
                    {"id": "pl1", "name": "Mix", "tracks": [r"D:\Music\sub\c.mp3"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    data = backup.inspect_backup(raw_json)
    res = backup.apply_backup(
        cfg,
        data,
        mode="replace",
        remap_from=r"D:\Music",
        remap_to=r"E:\Audio",
        create_snapshot=False,
    )
    assert res.remapped_paths == 2
    store = SavedPlaylists(cfg.q)
    favs = store.favorites.playlist()["tracks"]
    assert any(p.lower().endswith(r"e:\audio\a.mp3") for p in favs)
    assert any(p.lower().endswith(r"d:\music2\b.mp3") for p in favs)
    assert store.all()[0]["tracks"][0].lower().endswith(r"e:\audio\sub\c.mp3")


def test_backup_rejects_corrupted_incompatible_and_unsafe_archives(tmp_path):
    # Битый JSON
    bad_json = tmp_path / "broken.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(backup.BackupError):
        backup.inspect_backup(bad_json)

    # Чужое приложение
    other_app = tmp_path / "other.json"
    other_app.write_text(json.dumps({"app": "OtherPlayer", "schema": 1, "favorites": []}), encoding="utf-8")
    with pytest.raises(backup.BackupError, match="not a Silven backup"):
        backup.inspect_backup(other_app)

    # Несовместимая версия схемы
    future_schema = tmp_path / "future.json"
    future_schema.write_text(json.dumps({"app": APP_NAME, "schema": 99, "favorites": []}), encoding="utf-8")
    with pytest.raises(backup.BackupError, match="Unsupported backup schema"):
        backup.inspect_backup(future_schema)

    # Zip Slip (../evil.txt)
    slip = tmp_path / "slip.silvenbackup"
    with zipfile.ZipFile(slip, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"app": APP_NAME, "schema": 1}))
        zf.writestr("../evil.txt", "boom")
    with pytest.raises(backup.BackupError, match="Unsafe archive entry"):
        backup.inspect_backup(slip)

    # Абсолютный путь в ZIP
    abs_zip = tmp_path / "abs.silvenbackup"
    with zipfile.ZipFile(abs_zip, "w") as zf:
        zf.writestr("/etc/passwd", "x")
    with pytest.raises(backup.BackupError, match="Invalid archive entry"):
        backup.inspect_backup(abs_zip)

    # Симлинк в ZIP
    sym_zip = tmp_path / "sym.silvenbackup"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"app": APP_NAME, "schema": 1, "sections": ["settings"]}))
        info = zipfile.ZipInfo("assets/link.png")
        info.external_attr = 0o120777 << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(backup.BackupError, match="Symbolic links"):
        backup.inspect_backup(sym_zip)

    # Отсутствует manifest.json
    no_manifest = tmp_path / "nomanifest.silvenbackup"
    with zipfile.ZipFile(no_manifest, "w") as zf:
        zf.writestr("settings.json", "{}")
    with pytest.raises(backup.BackupError, match="missing manifest.json"):
        backup.inspect_backup(no_manifest)


def test_settings_dialog_import_does_not_overwrite_with_stale_widgets(clean_profile, tmp_path, monkeypatch):
    cfg, _ = clean_profile
    cfg.set("accent", "#3fc3a0")
    cfg.set("crf", 26)
    cfg.set("start_background", BACKGROUND_NONE)
    arc = tmp_path / "ui_test.silvenbackup"
    backup.export_backup(cfg, arc)

    # Возвращаем настройки к другим значениям и открываем SettingsDialog
    cfg.set("accent", DEFAULTS["accent"])
    cfg.set("crf", 16)
    cfg.set("start_background", "default")

    dlg = SettingsDialog(cfg, mode="general")
    try:
        # Пользователь меняет виджеты в диалоге (не сохраняя), затем импортирует бэкап
        dlg.quality.setCurrentIndex(0)
        dlg.accent.set_color("#f2a33a")
        dlg._preview()
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_kw: (str(arc), ""))
        monkeypatch.setattr(QMessageBox, "information", lambda *_a, **_kw: QMessageBox.Ok)
        monkeypatch.setattr(BackupImportDialog, "exec", lambda self: QDialog.Accepted)

        dlg.storage._import_backup()

        assert dlg.result() == QDialog.Accepted
        assert dlg.last_import_result is not None
        assert Settings().accent == "#3fc3a0"
        assert Settings().crf == 26
        assert Settings().start_background == BACKGROUND_NONE
        assert theme.ACCENT == "#3fc3a0"
    finally:
        dlg.deleteLater()


def test_backup_dialogs_state_and_audio_favorites_reload(clean_profile, tmp_path):
    cfg, _ = clean_profile
    exp = BackupExportDialog(cfg)
    try:
        assert exp.selected_sections() == backup.BACKUP_SECTIONS
        for cb in exp.checks.values():
            cb.setChecked(False)
        assert not exp.export_btn.isEnabled()
    finally:
        exp.deleteLater()

    # Экспортируем пустой Favorites и проверяем предупреждение при выборе Replace
    arc = tmp_path / "empty.silvenbackup"
    backup.export_backup(cfg, arc, sections=("favorites",))
    data = backup.inspect_backup(arc)
    imp = BackupImportDialog(cfg, data)
    try:
        assert imp.import_mode() == "merge"
        assert imp.selected_sections() == ("favorites",)
        assert not imp.checks["settings"].isEnabled()
        imp.replace_btn.click()
        assert imp.import_mode() == "replace"
        assert "clear your existing entries" in imp.warning_lbl.text()
    finally:
        imp.deleteLater()

    # Favorites.reload() и SavedPlaylistsPane.reload_data() подхватывают импорт
    store = SavedPlaylists(cfg.q)
    pane = SavedPlaylistsPane(store, lambda: [], lambda _p: None, lambda parent=None: None)
    try:
        assert store.favorites.count == 0
        t1 = str((tmp_path / "reloaded.mp3").resolve())
        import_json = tmp_path / "imp.json"
        import_json.write_text(
            json.dumps(
                {
                    "app": APP_NAME,
                    "schema": 1,
                    "favorites": [t1],
                    "saved_playlists": [{"id": "p1", "name": "Imported Mix", "tracks": [t1]}],
                }
            ),
            encoding="utf-8",
        )
        backup.apply_backup(cfg, backup.inspect_backup(import_json), mode="replace", create_snapshot=False)
        assert store.favorites.reload() is True
        assert store.favorites.contains(t1)
        pane.reload_data()
        assert pane._list.count() == 2  # Favorites + Imported Mix
    finally:
        pane.close()
        pane.deleteLater()


def test_bug1_playlist_dnd_uses_is_local_file_without_fs_exists(qapp, tmp_path, monkeypatch):
    """Баг #1: drag-and-drop в плейлистах не вызывает синхронный Path.exists() и отсекает не-локальные URL."""
    overview = _PlaylistOverviewList()
    track_list = _TrackList()
    try:
        # Запрещаем Path.exists в процессе drag-проверки: его вообще не должно быть
        def forbid_exists(self):
            raise AssertionError("Path.exists() must not be called in drag events")

        monkeypatch.setattr(Path, "exists", forbid_exists)

        # HTTP URL отклоняются
        web_mime = QMimeData()
        web_mime.setUrls([QUrl("https://example.com/track.mp3")])
        assert _PlaylistOverviewList._has_external_urls(web_mime) is False
        assert _TrackList._has_external_urls(web_mime) is False

        # Локальный файл принимается БЕЗ проверки существования на диске
        local_path = tmp_path / "nonexistent_network_track.mp3"
        local_mime = QMimeData()
        local_mime.setUrls([QUrl("https://example.com/ignore"), QUrl.fromLocalFile(str(local_path))])
        assert _PlaylistOverviewList._has_external_urls(local_mime) is True
        assert _TrackList._has_external_urls(local_mime) is True

        # dropEvent передаёт ТОЛЬКО локальные пути, отбрасывая https://
        overview_dropped: list[tuple[str, list[str]]] = []
        overview.files_dropped.connect(lambda pid, paths: overview_dropped.append((pid, paths)))
        ev1 = QDropEvent(QPointF(5, 5), Qt.CopyAction, local_mime, Qt.LeftButton, Qt.NoModifier)
        overview.dropEvent(ev1)
        assert ev1.isAccepted()
        assert len(overview_dropped) == 1
        assert overview_dropped[0][1] == [local_path.as_posix()] or [Path(p) for p in overview_dropped[0][1]] == [local_path]

        tracks_dropped: list[tuple[list[str], int]] = []
        track_list.files_dropped.connect(lambda paths, idx: tracks_dropped.append((paths, idx)))
        ev2 = QDropEvent(QPointF(5, 5), Qt.CopyAction, local_mime, Qt.LeftButton, Qt.NoModifier)
        track_list.dropEvent(ev2)
        assert ev2.isAccepted()
        assert len(tracks_dropped) == 1
        assert [Path(p) for p in tracks_dropped[0][0]] == [local_path]
    finally:
        overview.deleteLater()
        track_list.deleteLater()


def test_bug3_background_picker_uses_image_reader_content_detection_and_limit(clean_profile, tmp_path, monkeypatch):
    """Баг #3: BackgroundPicker._choose проверяет картинку по содержимому через QImageReader с лимитом >= 1 ГБ."""
    cfg, _ = clean_profile
    picker = BackgroundPicker(cfg)
    try:
        # Создаём валидный PNG, но сохраняем его с расширением .jpg (несовпадающее расширение)
        png_bytes = _make_png(tmp_path / "real.png", "#5588cc").read_bytes()
        mismatched = tmp_path / "mismatched.jpg"
        mismatched.write_bytes(png_bytes)

        bad_file = tmp_path / "not_an_image.png"
        bad_file.write_bytes(b"definitely not an image")

        warnings: list[str] = []
        monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, msg: warnings.append(msg))

        # Сбрасываем лимит ниже целевого и проверяем, что _choose его поднимает
        QImageReader.setAllocationLimit(128)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_kw: (str(mismatched), ""))
        picker._choose()
        assert QImageReader.allocationLimit() >= IMAGE_ALLOCATION_LIMIT_MB
        assert picker.choice == str(mismatched)
        assert warnings == []

        # Невалидный файл отклоняется с предупреждением, выбор не меняется
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a, **_kw: (str(bad_file), ""))
        picker._choose()
        assert picker.choice == str(mismatched)
        assert len(warnings) == 1
    finally:
        picker.deleteLater()
