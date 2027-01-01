"""Просмотр фото — отдельная программа (Silven.exe --photo): свои окна, свой процесс,
плеер отдаёт ему фото и дальше не вмешивается."""
import os
import subprocess
import sys
import uuid
from pathlib import Path

from conftest import ROOT, until, wait
from test_player import open_video
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from silven import winintegration as wi
from silven.images import read_image as _read_image


def test_photo_repaint_reuses_alpha_check_until_pixels_change(qapp, monkeypatch):
    from PySide6.QtGui import QImage

    from silven import photo

    calls = []
    check = photo.has_transparent_pixels

    def count_check(image):
        calls.append(image.cacheKey())
        return check(image)

    monkeypatch.setattr(photo, "has_transparent_pixels", count_check)
    view = photo.PhotoView()
    view.resize(100, 80)
    view.image = QImage(40, 30, QImage.Format_ARGB32_Premultiplied)
    view.image.fill(Qt.red)
    base = view.editor.ensure_base(view.image)
    view.fit_view()
    view.toggle_editor(True)
    try:
        view.grab()
        view.grab()
        assert len(calls) == 1
        assert view.canvas_painter.checker_brush is None

        base.setPixelColor(2, 2, Qt.transparent)
        view.grab()
        pixel = view.camera.to_screen(QPointF(2, 2)).toPoint()
        checker_color = view.grab().toImage().pixelColor(pixel)
        assert len(calls) == 2 and calls[0] != calls[1]
        assert view.canvas_painter.checker_brush is not None
        view.toggle_editor(False)
        assert view.grab().toImage().pixelColor(pixel) != checker_color
        assert base.pixelColor(2, 2).alpha() == 0
        view.toggle_editor(True)
        assert view.grab().toImage().pixelColor(pixel) == checker_color
        assert len(calls) == 2
    finally:
        view._prefetch.shutdown()
        view.close()


def test_region_worker_result_checks_layer_revision_and_image_size(qapp):
    from threading import Event

    from PySide6.QtGui import QImage

    from silven.photo import PhotoView
    from silven.photo.regions import RegionTools

    started, release = Event(), Event()
    calls = []

    def candidate(image, seed, tolerance, *, cancel=None):
        calls.append(seed)
        if len(calls) == 1:
            wrong_size = QImage(10, 10, QImage.Format_ARGB32)
            wrong_size.fill(Qt.transparent)
            return wrong_size
        started.set()
        release.wait(3.0)
        return image.copy()

    view = PhotoView()
    view.regions = RegionTools(view, color_eraser=candidate)
    view.image = QImage(40, 30, QImage.Format_ARGB32)
    view.image.fill(Qt.red)
    assert view.add_overlay_image(view.image.copy())
    view.set_tool("magic_erase")
    view.set_active_layer("base")
    regions = view.regions
    completions = []
    regions._finished.connect(lambda *_: completions.append(True))
    try:
        regions.press(QPointF(5, 5))
        assert until(lambda: len(completions) == 1)
        assert regions.preview.isNull()

        regions.press(QPointF(5, 5))
        assert started.wait(2.0)
        view.set_active_layer("overlay")
        release.set()
        assert until(lambda: len(completions) == 2)
        assert regions.preview.isNull()
        assert view.editor.active_layer == "overlay"
        assert view.image.pixelColor(5, 5) == Qt.red
    finally:
        release.set()
        view._prefetch.shutdown()
        view.close()


def test_crop_keeps_visible_part_of_rotated_overlay(qapp):
    from PySide6.QtCore import QRect, QRectF
    from PySide6.QtGui import QImage

    from silven.photo.editor import OverlayLayer

    image = QImage(40, 100, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.red)
    overlay = OverlayLayer(image, QRectF(80, 50, 40, 100), angle=90)
    crop = QRect(55, 90, 15, 20)

    assert overlay.crop_to_base_rect(crop)
    assert overlay.angle == 0
    assert abs(overlay.rect.left() - crop.left()) < 0.001
    assert abs(overlay.rect.top() - crop.top()) < 0.001
    assert overlay.image.pixelColor(5, 5) == Qt.red


def test_image_formats(qapp, media):
    for f in sorted((media / "photos").iterdir()):
        img, err = _read_image(f)
        assert not img.isNull(), f"{f.name}: {err}"


# --- плеер: фото отдаёт просмотру фото ----------------------------------------------
def test_player_hands_photos_to_viewer(make_window, media, photo_viewer_calls):
    w = make_window()
    open_video(w, media / "1.mp4")
    w.player.set("pause", False)
    w.mark_in()
    t0 = w.now()
    photo = str(media / "photos" / "1.jpg")
    w.request_open([photo])  # без вопроса о правках: видео не трогаем
    assert photo_viewer_calls == [[photo]]
    assert w.edit_state.trim_in is not None and w.current_path.endswith("1.mp4")
    branch = w.queue_store.create_branch("Test", [w.current_path])
    w.queue_store.set_active(branch["id"])
    w.open_files([photo])
    assert photo_viewer_calls == [[photo], [photo]]
    assert w.queue_store.active_id() == branch["id"]
    assert until(lambda: w.now() > t0 + 0.3), "видео должно продолжать играть"


def test_dropping_photo_and_video(make_window, media, photo_viewer_calls):
    w = make_window()
    photo, video = str(media / "photos" / "2.png"), str(media / "2.mp4")
    w._drop_paths([photo, video])
    assert photo_viewer_calls == [[photo]]
    assert until(lambda: not w.idle and (w.current_path or "").endswith("2.mp4"))


def test_open_dialog_offers_only_video(make_window, monkeypatch):
    w = make_window()
    seen = []

    def fake_dialog(parent, title, start, filters):
        seen.append(filters)
        return [], ""

    monkeypatch.setattr("PySide6.QtWidgets.QFileDialog.getOpenFileNames", fake_dialog)
    w.open_dialog()
    assert seen and "*.mp4" in seen[0]
    assert "*.jpg" not in seen[0] and "Photos" not in seen[0]


def test_recent_list_drops_photos(make_window, media):
    w = make_window()
    video, photo = str(media / "1.mp4"), str(media / "photos" / "1.jpg")
    w.cfg.q.setValue("recent", [photo, video])
    assert w.cfg.recent() == [video]
    stored = w.cfg.q.value("recent")
    assert photo not in (stored if isinstance(stored, list) else [stored]), "фото убраны насовсем"
    w.cfg.add_recent(video)
    assert w.cfg.recent() == [video]


# --- просмотр фото сам по себе --------------------------------------------------------
def test_photo_window_has_alpha_when_started_without_glass(photo_app, media):
    from silven.settings import Settings

    Settings().set("photo_glass", False)
    photo_app.open([str(media / "photos" / "1.jpg")])
    window = photo_app.windows[0]
    assert not window.cfg.photo_glass
    assert window.testAttribute(Qt.WA_TranslucentBackground)


def test_photo_viewer_windows(photo_app, media, quits):
    photos = sorted((media / "photos").iterdir())
    photo_app.open([str(photos[0])])
    photo_app.open([str(photos[1])])
    wait(200)
    p1, p2 = photo_app.windows
    assert p1.isVisible() and p2.isVisible()
    off = p2.geometry().topLeft() - p1.geometry().topLeft()
    assert (off.x(), off.y()) == (32, 32)  # новое окно — лесенкой от предыдущего
    # Ctrl+O / перетаскивание внутри окна — в этом же окне
    photo_app.open([str(photos[2])], p2)
    wait(200)
    assert len(photo_app.windows) == 2 and p2.view.path == photos[2]
    # не фото — в окне фото не открывается
    photo_app.open([str(media / "1.mp4")], p2)
    assert len(photo_app.windows) == 2 and p2.view.path == photos[2]
    # «домика» больше нет: ни кнопки, ни Backspace
    assert not hasattr(p2.bar, "home")
    QTest.keyClick(p2, Qt.Key_Backspace)
    wait(200)
    assert p2.isVisible() and photo_app.windows == [p1, p2]
    # закрыли все окна — просмотр фото завершается
    p2.close()
    wait(100)
    assert photo_app.windows == [p1] and not quits
    p1.close()
    assert until(lambda: bool(quits), 2000)


def test_photo_finishes_stroke_on_old_layer_and_crops_outside_canvas(photo_app, tmp_path):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage

    p = tmp_path / "base.png"
    base = QImage(100, 100, QImage.Format_ARGB32)
    base.fill(Qt.white)
    assert base.save(str(p))
    photo_app.open([p])
    view = photo_app.windows[0].view
    assert until(lambda: not view.image.isNull())
    layer = QImage(30, 30, QImage.Format_ARGB32)
    layer.fill(Qt.blue)
    assert view.add_overlay_image(layer)
    point = view.editor.overlay.rect.center()
    view.editor.begin_brush_stroke(view.image)
    view.editor.brush_segment(point, point, view.image)
    assert view.add_overlay_image(layer)
    assert view.editor._stroke_buf is None
    assert view.editor.overlay.image.pixelColor(15, 15) == Qt.blue
    assert view.image.pixelColor(50, 50) == Qt.white

    view.editor.overlay.rect.translate(80, 0)
    view.start_crop()
    view.crop_rect = QRectF(117, 40, 10, 10)
    view.finish_crop()
    assert view.editor.overlay.rect == QRectF(117, 40, 10, 10)
    assert view.image.size() == QSize(100, 100)
    photo_app.windows[0].view.remove_overlay()


def test_photo_navigation_skips_deleted_files_and_ignores_stale_decode(photo_app, tmp_path):
    from PySide6.QtGui import QImage

    first, middle, last = (tmp_path / f"{n}.png" for n in range(3))
    image = QImage(40, 30, QImage.Format_RGB32)
    image.fill(Qt.red)
    for path in (first, middle, last):
        assert image.save(str(path))

    photo_app.open([first])
    view = photo_app.windows[0].view
    stale_load = view._load_id
    for job in view._prefetch._jobs.values():
        job.result(timeout=3)
    middle.unlink()
    view.step(1)
    assert view.path == last
    view.step(-1)
    assert view.path == first
    stale = image.copy()
    stale.fill(Qt.blue)
    view._on_prefetch_ready(stale_load, stale, "")
    assert until(lambda: not view.image.isNull())
    assert view.image.pixelColor(0, 0) == Qt.red

    win = photo_app.windows[0]
    existing = tmp_path / "0_rotated.png"
    existing.write_bytes(b"keep this file")
    view.rotate(90)
    assert win.save_copy(None)
    assert existing.read_bytes() == b"keep this file"
    assert view.path == tmp_path / "0_rotated 2.png"


def test_photo_unsaved_navigation_and_pure_close(photo_app, tmp_path, monkeypatch):
    from PySide6.QtGui import QImage

    first, second = tmp_path / "1.png", tmp_path / "2.png"
    image = QImage(40, 30, QImage.Format_ARGB32)
    image.fill(Qt.red)
    assert image.save(str(first)) and image.save(str(second))
    photo_app.open([str(first)])
    window = photo_app.windows[0]
    view = window.view
    modified = image.copy()
    modified.setPixelColor(2, 2, Qt.transparent)
    view.apply_region_result(modified)

    prompts = []

    def cancel(*args):
        prompts.append(args)
        return QMessageBox.Cancel

    monkeypatch.setattr(QMessageBox, "question", cancel)
    QTest.keyClick(view, Qt.Key_Home)
    assert view.editor.can_undo() and view.image.pixelColor(2, 2).alpha() == 0
    assert not prompts
    window.bar.next.click()
    assert view.path == first and len(prompts) == 1
    assert not window.close()
    assert view.path == first and view.editor.dirty

    window.enter_pure_mode()
    pure = window.display_window()
    assert pure is not window and not pure.close()
    assert pure.isVisible() and window.is_pure_mode()
    window.exit_pure_mode()

    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Save)
    window.bar.next.click()
    assert view.path == second and not view.editor.dirty
    assert QImage(str(tmp_path / "1_edit.png")).pixelColor(2, 2).alpha() == 0


def test_photo_reactivation_preserves_maximized_state(photo_app, media):
    photo_app.open([str(media / "photos" / "1.jpg")])
    window = photo_app.windows[0]
    window.showMaximized()
    window.showMinimized()
    assert window.isMinimized() and window.isMaximized()
    photo_app.open([])
    assert window.isMaximized() and not window.isMinimized()


def test_picture_only_restores_clickable_controls(photo_app, media, monkeypatch):
    photo_app.open([str(next((media / "photos").iterdir()))])
    w = photo_app.windows[0]
    assert until(lambda: not w.view.image.isNull())
    monkeypatch.setattr(w.cfg, "animations", False)
    monkeypatch.setattr(w.bar_autohide, "bar_wanted", lambda: True)
    for auto in (False, True):
        monkeypatch.setattr(w.cfg, "photo_autohide_bar", auto)
        w.enter_pure_mode()
        w.exit_pure_mode()
        assert until(w.bar.isVisible)
        hit = w.childAt(w.bar.geometry().center())
        assert hit is w.bar or w.bar.isAncestorOf(hit)


def test_photo_pure_mode_and_fullscreen_restore(photo_app, media, quits):
    """Enter включает режим «только картинка» без фона/панели/рамок и без растяжения >100%;
    повторный Enter или Esc возвращает окно (с сохранением maximized/on_top), Q закрывает."""
    photos = sorted((media / "photos").iterdir())
    photo_app.open([str(photos[0])])
    wait(120)
    pw = photo_app.windows[0]
    assert not pw.is_pure_mode()
    assert pw.view.camera.fit_zoom() <= 1.0

    # Вход по Enter (даже при зажатой ЛКМ) сбрасывает зажатие и открывает прозрачный экранный холст
    pw.view.interaction.drag = (QPointF(10, 10), QPointF(20, 20))
    QTest.keyClick(pw.view, Qt.Key_Return)
    assert until(lambda: pw.is_pure_mode())
    pure = pw.display_modes.pure_win
    assert pw.view.interaction.drag is None
    assert pure is not None and pure.isVisible()
    assert not pw.isVisible()
    assert pure.pure_mode is True and pure.backdrop is False
    assert bool(pure.windowFlags() & Qt.FramelessWindowHint)
    assert pure.testAttribute(Qt.WA_TranslucentBackground)
    assert pw.view.window() is pure
    assert pw.view.zoom <= 1.0  # мелкие картинки не растягиваются
    screen_geo = pw.display_modes.pure_canvas_rect(pure.screen().geometry())
    assert pure.geometry() == screen_geo

    # Зум и сдвиг внутри чистого режима не меняют геометрию HWND и удерживаются ровно в краях экрана
    fit_zoom = pw.view.zoom
    pw.view.zoom_at(0.5, QPointF(pure.width() / 2, pure.height() / 2))
    wait(30)
    assert pw.view.zoom < fit_zoom and pure.geometry() == screen_geo

    # Перетаскивание уменьшенной картинки свободно двигает её до края экрана и не отталкивает при зуме у края
    QTest.mousePress(pw.view, Qt.LeftButton, Qt.NoModifier, QPoint(pure.width() // 2, pure.height() // 2))
    QTest.mouseMove(pw.view, QPoint(pure.width() // 2 + 2000, pure.height() // 2 + 2000))
    QTest.mouseRelease(pw.view, Qt.LeftButton, Qt.NoModifier, QPoint(pure.width() // 2 + 2000, pure.height() // 2 + 2000))
    wait(20)
    mid = pw.view.camera.to_screen(pw.view.content_rect().center())
    assert pure.width() / 2 < mid.x() <= pure.width() + 0.5
    assert pure.height() / 2 < mid.y() <= pure.height() + 0.5

    # При зуме с зажатой ЛКМ около левого края картинка уходит краем за экран, точка под курсором не съезжает и _drag не прыгает
    QTest.keyClick(pw.view, Qt.Key_0)
    wait(20)
    pw.view.zoom_at(0.5, QPointF(pure.width() / 2, pure.height() / 2))
    QTest.mousePress(pw.view, Qt.LeftButton, Qt.NoModifier, QPoint(pure.width() // 2, pure.height() // 2))
    QTest.mouseMove(pw.view, QPoint(pure.width() // 2 - 200, pure.height() // 2))
    QTest.mouseRelease(pw.view, Qt.LeftButton, Qt.NoModifier, QPoint(pure.width() // 2 - 200, pure.height() // 2))
    wait(20)
    anchor = QPoint(240, pure.height() // 2)
    pw.view.interaction.drag = (QPointF(anchor), QPointF(pw.view.center))
    img_pt = pw.view.camera.to_image(QPointF(anchor))
    pw.view.zoom_at(1.5, QPointF(anchor))
    wait(20)
    after_screen = pw.view.camera.to_screen(img_pt)
    assert abs(after_screen.x() - anchor.x()) < 1.0 and abs(after_screen.y() - anchor.y()) < 1.0
    assert pw.view.interaction.drag[0] == QPointF(anchor) and pw.view.interaction.drag[1] == pw.view.center
    pw.view.interaction.drag = None

    QTest.keyClick(pw.view, Qt.Key_0)
    wait(30)
    assert pw.view.fit is True and abs(pw.view.zoom - fit_zoom) < 1e-4

    # PNG с широкими прозрачными полями можно довести по содержимому вплотную к краю
    from PySide6.QtGui import QColor as _QColor, QImage as _QImage
    from silven.photo import _content_bounds
    alpha_img = _QImage(400, 400, _QImage.Format_ARGB32)
    alpha_img.fill(_QColor(0, 0, 0, 0))
    for ax in range(150, 250):
        for ay in range(100, 300):
            alpha_img.setPixelColor(ax, ay, _QColor(255, 80, 80, 255))
    bounds = _content_bounds(alpha_img)
    assert bounds.left() >= 140 and bounds.right() <= 260 and bounds.top() >= 90 and bounds.bottom() <= 310

    # Приближение >100% не ресайзит HWND, горизонтальный и вертикальный сдвиг работают свободно
    pw.view.zoom_at(2.0, QPointF(pure.width() / 2, pure.height() / 2))
    wait(30)
    assert pw.view.zoom > fit_zoom and pure.geometry() == screen_geo
    c_before = QPointF(pw.view.center)
    QTest.mousePress(pw.view, Qt.LeftButton, Qt.NoModifier, QPoint(pure.width() // 2, pure.height() // 2))
    QTest.mouseMove(pw.view, QPoint(pure.width() // 2 - 45, pure.height() // 2 - 30))
    QTest.mouseRelease(pw.view, Qt.LeftButton, Qt.NoModifier, QPoint(pure.width() // 2 - 45, pure.height() // 2 - 30))
    wait(20)
    assert pw.view.center.x() != c_before.x() and pw.view.center.y() != c_before.y()

    # Повторные двойные клики детерминированно чередуют zoom ↔ fit без изменения HWND
    QTest.keyClick(pw.view, Qt.Key_0)
    wait(30)
    for _ in range(2):
        QTest.mouseDClick(pw.view, Qt.LeftButton, Qt.NoModifier, QPoint(pure.width() // 2, pure.height() // 2))
        wait(30)
        assert pw.view.fit is False and pw.view.zoom > fit_zoom and pure.geometry() == screen_geo
        QTest.mouseDClick(pw.view, Qt.LeftButton, Qt.NoModifier, QPoint(pure.width() // 2, pure.height() // 2))
        wait(30)
        assert pw.view.fit is True and abs(pw.view.zoom - fit_zoom) < 1e-4 and pure.geometry() == screen_geo

    # Зажатие внутри чистого режима также забывается при выходе по Esc
    pw.view.interaction.drag = (QPointF(10, 10), QPointF(20, 20))
    QTest.keyClick(pw.view, Qt.Key_Right)
    wait(80)
    assert pure.geometry() == screen_geo and pw.view.zoom <= 1.0
    QTest.keyClick(pw.view, Qt.Key_Escape)
    assert until(lambda: not pw.is_pure_mode() and pw.isVisible())
    assert pw.view.window() is pw
    assert pw.view.interaction.drag is None

    # Повторный Enter включает и выключает режим
    QTest.keyClick(pw.view, Qt.Key_Return)
    assert until(lambda: pw.is_pure_mode())
    QTest.keyClick(pw.view, Qt.Key_Return)
    assert until(lambda: not pw.is_pure_mode() and pw.isVisible())

    # Правка №4: выход из обычного fullscreen возвращает maximized
    pw.showMaximized()
    wait(80)
    pw.enter_fullscreen()
    wait(80)
    assert pw.display_modes.was_maximized is True
    pw.exit_fullscreen()
    wait(80)
    assert not pw.isFullScreen()
    assert pw.isMaximized()

    # Закрытие из чистого режима (Q) завершает окно и приложение
    QTest.keyClick(pw.view, Qt.Key_Return)
    assert until(lambda: pw.is_pure_mode())
    QTest.keyClick(pw.view, Qt.Key_Q)
    assert until(lambda: bool(quits), 2000)


def test_photo_viewer_does_not_load_player():
    """Модуль просмотра фото не тянет за собой плеер и libmpv."""
    code = (
        "import sys; sys.path.insert(0, sys.argv[1])\n"
        "from PySide6.QtWidgets import QApplication\n"
        "app = QApplication([])\n"
        "from silven.photo import PhotoApp\n"
        "PhotoApp()\n"
        "bad = [m for m in ('mpv', 'silven.window', 'silven.player') if m in sys.modules]\n"
        "sys.exit(1 if bad else 0)\n"
    )
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    r = subprocess.run([sys.executable, "-c", code, str(ROOT)], env=env, timeout=60)
    assert r.returncode == 0


def test_photo_opens_in_its_own_process(qapp, media, monkeypatch, tmp_path):
    """Запуск с фото (без ключа --photo) — это просмотр фото: он слушает свой канал
    и принимает следующие фото, а плеер при этом не запускается."""
    user = f"silven-test-{uuid.uuid4().hex[:8]}"  # свои имена каналов — не задеть настоящий плеер
    monkeypatch.setenv("USERNAME", user)
    monkeypatch.setenv("USER", user)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", SILVEN_SETTINGS="Silven-tests")
    photos = sorted((media / "photos").iterdir())
    proc = subprocess.Popen([sys.executable, "-m", "silven", str(photos[0])], cwd=str(ROOT), env=env)
    try:
        assert until(lambda: wi.send_to_running([str(photos[1])], wi.PHOTO), 20000), \
            "просмотр фото не запустился"
        assert proc.poll() is None
        assert not wi.send_to_running([], wi.VIDEO), "плеер не должен был запуститься"
    finally:
        proc.kill()
        proc.wait(10)


def test_viewer_command_uses_photo_mode():
    cmd = wi.photo_viewer_command(["a.jpg"])
    assert "--photo" in cmd and cmd[-1] == "a.jpg"
    assert wi.launch_command(photo=True)[0].endswith('--photo "%1"')
    assert "--photo" not in wi.launch_command()[0]


def test_photo_mode_has_its_own_instance_name():
    assert wi._server_name(wi.PHOTO) != wi._server_name(wi.VIDEO)
    assert Path(wi._server_name(wi.VIDEO)).name.startswith("Silven-")


def test_photo_pure_mode_in_place_keeps_view_and_zoom(qapp, media):
    """При photo_pure_fullscreen=False холст Pure mode на весь экран, а картинка остаётся на месте без сдвига."""
    from PySide6.QtCore import QPoint, QPointF
    from silven.photo import PhotoApp
    from silven.settings import Settings

    s = Settings()
    prev = s.photo_pure_fullscreen
    viewer = PhotoApp(qapp)
    try:
        s.set("photo_pure_fullscreen", False)
        photos = sorted((media / "photos").iterdir())
        viewer.open([str(photos[0])])
        w = viewer.windows[0]
        w.resize(620, 440)
        w.move(80, 70)
        w.show()
        assert until(lambda: w.view.image is not None and not w.view.image.isNull())

        w.view.fit = False
        w.view.zoom = 1.75
        w.view.center = QPointF(12.0, 14.0)
        qapp.processEvents()
        before_tl = QPointF(w.view.mapToGlobal(QPoint(0, 0))) + w.view.camera.to_screen(QPointF(0, 0))

        w.enter_pure_mode()
        qapp.processEvents()
        assert w.is_pure_mode()
        # Холст на весь экран, чтобы при зуме/перетаскивании картинка не обрезалась
        assert w.display_modes.pure_win.geometry() == w.display_modes.pure_canvas_rect(w.screen().geometry())
        assert w.view.fit is False
        assert w.view.zoom == 1.75
        after_tl = QPointF(w.view.mapToGlobal(QPoint(0, 0))) + w.view.camera.to_screen(QPointF(0, 0))
        assert abs(after_tl.x() - before_tl.x()) <= 1.0
        assert abs(after_tl.y() - before_tl.y()) <= 1.0

        area = w.display_modes.pure_win.screen().availableGeometry()
        scale = min(160 / w.view.image.width(), 120 / w.view.image.height())
        corner = QPointF(area.left() + 16, area.top() + 40)
        midpoint = QPointF(w.view.mapToGlobal(QPoint())) + QPointF(w.view.width() / 2, w.view.height() / 2)
        w.view.center = (midpoint - corner) / scale
        w.view.zoom = scale * w.view.devicePixelRatioF()
        w.exit_pure_mode()
        qapp.processEvents()
        assert not w.is_pure_mode()
        assert w.view.fit is False
        origin, restored_scale = w.view.screen_placement()
        assert abs(restored_scale - scale) < 1e-6
        assert abs(origin.x() - corner.x()) < 1e-6
        assert abs(origin.y() - corner.y()) < 1e-6
        assert w.geometry().contains(corner.toPoint())
    finally:
        s.set("photo_pure_fullscreen", prev)
        for w in list(viewer.windows):
            w.close()


def test_photo_editor_layers_eraser_crop_undo_and_png_save(qapp, tmp_path):
    """Второй слой через Ctrl+V, обрезка слоя/холста, ластик, Undo и сохранение в PNG с альфой."""
    from PySide6.QtCore import QPointF, QRect
    from PySide6.QtGui import QColor, QImage
    from silven.photo import PhotoApp
    from silven.photo.editor import has_transparent_pixels

    base_path = tmp_path / "base.jpg"
    base_src = QImage(120, 80, QImage.Format_RGB32)
    base_src.fill(QColor(20, 60, 200))
    assert base_src.save(str(base_path), "JPG")

    top_img = QImage(40, 40, QImage.Format_ARGB32_Premultiplied)
    top_img.fill(QColor(220, 40, 40, 255))

    viewer = PhotoApp(qapp)
    viewer.open([str(base_path)])
    w = viewer.windows[0]
    w.resize(500, 400)
    w.show()
    try:
        assert until(lambda: not w.view.image.isNull())

        # Вставка второго слоя из буфера обмена (Ctrl+V)
        qapp.clipboard().setImage(top_img)
        assert w.paste_overlay() is True
        qapp.processEvents()
        assert w.view.editor.overlay is not None
        assert w.view.editor.open is True
        assert w.view.editor.active_layer == "overlay"
        assert w.edit_bar.isVisible()

        # Обрезка только Layer 2 (вариант Б)
        ov_before = w.view.editor.overlay.rect.toAlignedRect()
        half_ov = QRect(ov_before.left(), ov_before.top(), ov_before.width() // 2, ov_before.height())
        w.view.start_crop()
        w.view.crop_rect = half_ov
        w.view.finish_crop()
        assert w.view.image.size() == base_src.size()  # холст не обрезался
        assert w.view.editor.overlay is not None
        assert round(w.view.editor.overlay.rect.width()) == half_ov.width()

        # Undo возвращает исходный Layer 2
        assert w.view.undo_edit() is True
        assert round(w.view.editor.overlay.rect.width()) == ov_before.width()

        # Ластик по нижнему слою стирает до прозрачности
        w.view.set_active_layer("base")
        w.view.set_tool("eraser")
        w.view.set_brush_size(12)
        w.view.editor.push_undo(w.view.image)
        w.view.editor.erase_segment(QPointF(10, 10), QPointF(15, 10), w.view.image)
        w.view.image = w.view.editor.current_base(w.view.image)
        assert QColor.fromRgba(w.view.image.pixel(10, 10)).alpha() == 0
        assert has_transparent_pixels(w.view.composite_image()) is True

        # Обрезка всего холста при активном Base
        w.view.start_crop()
        w.view.crop_rect = QRect(0, 0, 100, 70)
        w.view.finish_crop()
        assert (w.view.image.width(), w.view.image.height()) == (100, 70)

        # Сохранение результата с прозрачностью идёт в .png
        w.save_copy(None)
        saved_path = w.view.path
        assert saved_path is not None
        assert saved_path != base_path
        assert saved_path.suffix.lower() == ".png"
        loaded = QImage(str(saved_path))
        assert (loaded.width(), loaded.height()) == (100, 70)
        assert QColor.fromRgba(loaded.pixel(10, 10)).alpha() == 0
    finally:
        for win in list(viewer.windows):
            win.close()



def test_photo_editor_toolbar_fits_after_resizing(photo_app, qapp, media):
    from itertools import combinations

    from PySide6.QtWidgets import QLabel, QSlider, QToolButton


    photo_app.open([str(next((media / "photos").iterdir()))])
    window = photo_app.windows[0]
    assert until(lambda: not window.view.image.isNull())
    window.view.toggle_editor(True)
    bar = window.edit_bar
    controls = [
        widget for widget in bar.children()
        if isinstance(widget, (QLabel, QSlider, QToolButton))
    ]

    for width in (1200, 420, 1200):
        window.resize(width, 420)
        qapp.processEvents()
        assert window.rect().adjusted(12, 0, -12, 0).contains(window.bar.geometry())
        assert all(button.isVisible() and window.bar.rect().contains(button.geometry())
                   for button in window.bar._buttons)
        assert window.rect().contains(bar.geometry())
        assert bar.geometry().bottom() < window.bar.geometry().top()
        visible = [widget for widget in controls if widget.isVisible()]
        assert all(bar.rect().contains(widget.geometry()) for widget in visible)
        assert all(not a.geometry().intersects(b.geometry()) for a, b in combinations(visible, 2))
        same_row = bar.pan_btn.geometry().bottom() >= bar.close_btn.geometry().top()
        assert same_row == (width == 1200)

    for tool in ("view", "brush", "lasso", "magnetic_lasso", "heal", "magic_erase"):
        window.view.set_tool(tool)
        QTest.keyClick(window.view, Qt.Key_Return)
        assert window.view.editor.open and not window.is_pure_mode()


def test_photo_region_algorithms(qapp):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QImage, QPainterPath

    from silven.photo_algorithms.magic_erase import erase_color
    from silven.photo.regions import heal_region, snap_to_edge

    image = QImage(24, 16, QImage.Format_ARGB32)
    image.fill(Qt.red)
    for y in range(image.height()):
        for x in range(10, 14):
            image.setPixelColor(x, y, Qt.blue)
    erased = erase_color(image, QPoint(2, 2), 0)
    assert erased.pixelColor(2, 2).alpha() == 0
    assert erased.pixelColor(11, 2) == QColor(Qt.blue)
    assert erased.pixelColor(20, 2) == QColor(Qt.red)
    assert image.pixelColor(2, 2) == QColor(Qt.red)

    snapped = snap_to_edge(image, QPointF(7, 8), 5)
    assert 9 <= snapped.x() <= 10

    image.fill(Qt.red)
    image.setPixelColor(8, 8, Qt.blue)
    mask = QPainterPath()
    mask.addRect(QRectF(7, 7, 3, 3))
    healed = heal_region(image, mask)
    assert healed.pixelColor(8, 8) == QColor(Qt.red)
    assert image.pixelColor(8, 8) == QColor(Qt.blue)


def test_photo_region_tools_preview_move_delete_and_undo(photo_app, media):
    from PySide6.QtGui import QColor, QImage

    photo_app.open([str(next((media / "photos").iterdir()))])
    window = photo_app.windows[0]
    view = window.view
    assert until(lambda: not view.image.isNull())
    view.image = QImage(40, 30, QImage.Format_ARGB32)
    view.image.fill(Qt.red)
    view.toggle_editor(True)
    window.edit_bar.region_buttons["magic_erase"].click()
    view.regions.press(QPointF(1, 1))
    assert until(lambda: not view.regions.preview.isNull())
    assert view.image.pixelColor(1, 1) == QColor(Qt.red)
    assert window.edit_bar._apply_preview.isVisible()
    slider = window.edit_bar.size_slider
    slider.setSliderDown(True)
    slider.setSliderPosition(44)
    assert view.regions.tolerance == 44
    assert window.edit_bar.size_lbl.text() == "Tol. 44"
    assert view.regions.preview.isNull()
    slider.setSliderPosition(37)
    slider.setSliderDown(False)
    assert until(lambda: not view.regions.preview.isNull())
    assert view.regions.tolerance == 37
    assert view.handle_key("ENTER")
    assert view.image.pixelColor(1, 1).alpha() == 0
    assert view.undo_edit()
    assert view.image.pixelColor(1, 1) == QColor(Qt.red)

    window.edit_bar.region_buttons["lasso"].trigger()
    view.regions.press(QPointF(2, 2))
    view.regions.move(QPointF(10, 2))
    view.regions.move(QPointF(10, 10))
    view.regions.release(QPointF(2, 10))
    assert window.edit_bar._delete_selection.isVisible()
    assert window.edit_bar._erase_outside.isVisible()
    window.edit_bar._erase_outside.click()
    assert view.image.pixelColor(4, 4) == QColor(Qt.red)
    assert view.image.pixelColor(0, 0).alpha() == 0
    assert view.image.size() == QSize(40, 30)
    assert view.undo_edit()
    assert view.image.pixelColor(0, 0) == QColor(Qt.red)
    view.regions.press(QPointF(2, 2))
    view.regions.move(QPointF(10, 2))
    view.regions.move(QPointF(10, 10))
    view.regions.release(QPointF(2, 10))
    view.regions.press(QPointF(4, 4))
    view.regions.release(QPointF(16, 4))
    assert view.image.pixelColor(4, 4).alpha() == 0
    assert view.image.pixelColor(16, 4) == QColor(Qt.red)
    assert view.handle_key("DEL")
    assert view.image.pixelColor(16, 4).alpha() == 0
    assert view.undo_edit()
    assert view.image.pixelColor(16, 4) == QColor(Qt.red)

    overlay = QImage(20, 10, QImage.Format_ARGB32)
    overlay.fill(Qt.blue)
    assert view.add_overlay_image(overlay)
    window.edit_bar.region_buttons["magic_erase"].click()
    view.regions.press(view.editor.overlay.rect.center())
    assert until(lambda: not view.regions.preview.isNull())
    assert view.handle_key("ENTER")
    assert view.editor.overlay.image.pixelColor(10, 5).alpha() == 0
    assert view.image.pixelColor(16, 4) == QColor(Qt.red)


def test_photo_drop_as_layer_setting_and_shift_override(qapp, tmp_path, monkeypatch):
    """По умолчанию Drag & Drop открывает новое фото, Shift+Drop кладёт 2-м слоем,
    а при photo_drop_as_layer=True обычный Drop тоже кладёт 2-м слоем."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage
    from silven.photo import PhotoApp
    from silven.settings import Settings
    from silven.settings_ui import SettingsDialog

    p1 = tmp_path / "one.png"
    p2 = tmp_path / "two.png"
    for p, col in ((p1, QColor(30, 100, 200)), (p2, QColor(200, 50, 50))):
        im = QImage(80, 60, QImage.Format_RGB32)
        im.fill(col)
        assert im.save(str(p), "PNG")

    s = Settings()
    prev = s.photo_drop_as_layer
    viewer = PhotoApp(qapp)
    try:
        s.set("photo_drop_as_layer", False)
        viewer.open([str(p1)])
        w = viewer.windows[0]
        assert until(lambda: not w.view.image.isNull())

        # Shift+Drop кладёт вторым слоем при выключенной настройке
        w.handle_drop_paths([str(p2)], Qt.ShiftModifier)
        assert w.view.path == p1
        assert w.view.editor.overlay is not None

        # Обычный Drop при photo_drop_as_layer=False открывает новое фото
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Discard)
        w.handle_drop_paths([str(p2)], Qt.NoModifier)
        assert until(lambda: w.view.path == p2)
        assert w.view.editor.overlay is None

        # Включаем настройку через SettingsDialog на конфиге окна w.cfg
        dlg = SettingsDialog(w.cfg, w, mode="photo")
        dlg.photo_drop_as_layer.setChecked(True)
        dlg._save()
        assert w.cfg.photo_drop_as_layer is True
        assert Settings().photo_drop_as_layer is True

        # Теперь обычный Drop сразу накладывает p1 вторым слоем на p2
        w.handle_drop_paths([str(p1)], Qt.NoModifier)
        assert w.view.path == p2
        assert w.view.editor.overlay is not None
    finally:
        s.set("photo_drop_as_layer", prev)
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Discard)
        for win in list(viewer.windows):
            win.close()



def test_photo_editor_preserves_overlay_resolution_rotation_and_blank_cursor(qapp, tmp_path, monkeypatch):
    """flatten сохраняет высокое разрешение вставки, ластик использует BlankCursor,
    а компас свободно вращает активный слой."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage
    from silven.photo import PhotoApp

    base_path = tmp_path / "small_base.png"
    base_src = QImage(100, 100, QImage.Format_RGB32)
    base_src.fill(QColor(15, 25, 40))
    assert base_src.save(str(base_path), "PNG")

    big_overlay = QImage(600, 600, QImage.Format_ARGB32_Premultiplied)
    big_overlay.fill(QColor(220, 60, 60, 255))

    viewer = PhotoApp(qapp)
    viewer.open([str(base_path)])
    w = viewer.windows[0]
    try:
        assert until(lambda: not w.view.image.isNull())
        assert w.view.add_overlay_image(big_overlay) is True

        # Склейка должна поднять разрешение холста, чтобы не замылить 600x600 вставку в 65x65
        merged = w.view.composite_image()
        assert merged.width() >= 600 and merged.height() >= 600

        # Свободный поворот верхнего слоя через компас
        w.view.begin_angle_edit()
        w.view.set_active_angle(33.0)
        assert abs(w.view.editor.overlay.angle - 33.0) < 1e-4
        assert not hasattr(w.edit_bar, "dial")

        # Ластик скрывает системный крестик (остаётся только круг кисти)
        w.view.set_tool("eraser")
        assert w.view.cursor().shape() == Qt.BlankCursor
        QTest.keyPress(w.view, Qt.Key_Space)
        assert w.view.cursor().shape() == Qt.OpenHandCursor
        qapp.sendEvent(w.view, QFocusEvent(QEvent.FocusOut))
        assert not w.view.interaction.space_pan
        assert w.view.cursor().shape() == Qt.BlankCursor
    finally:
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Discard)
        for win in list(viewer.windows):
            win.close()



def test_photo_editor_brush_palette_eyedropper_and_fine_rotation(qapp, tmp_path, monkeypatch):
    """Кисть с шириной/прозрачностью, пипетка, плавный поворот на 1-2° и отсутствие кнопки Ctrl+V."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage
    from silven.photo import PhotoApp

    base_path = tmp_path / "canvas.png"
    base_src = QImage(100, 100, QImage.Format_RGB32)
    base_src.fill(QColor(0, 0, 0))
    assert base_src.save(str(base_path), "PNG")

    viewer = PhotoApp(qapp)
    viewer.open([str(base_path)])
    w = viewer.windows[0]
    try:
        assert until(lambda: not w.view.image.isNull())
        assert not hasattr(w.edit_bar, "paste_btn")

        w.view.toggle_editor(True)
        p0 = w.view.camera.to_screen(QPointF(100, 0)).toPoint()
        p1 = p0 + QPoint(1, 1)
        QTest.mousePress(w.view, Qt.LeftButton, pos=p0)
        QTest.mouseRelease(w.view, Qt.LeftButton, pos=p1)
        assert 0.5 <= w.view.editor.base_angle <= 2.2

        # Сброс в 0° и проверка кисти с 50% прозрачностью
        w.view.set_active_angle(0.0)
        w.view.set_tool("brush")
        assert w.view.cursor().shape() == Qt.BlankCursor
        w.view.set_brush_size(10)
        w.view.set_brush_color(QColor(200, 100, 50))
        w.view.set_brush_opacity(0.5)

        w.view.editor.begin_brush_stroke(w.view.image)
        w.view.editor.brush_segment(QPointF(20, 20), QPointF(40, 20), w.view.image)
        w.view.editor.commit_brush_stroke(w.view.image)
        w.view.image = w.view.editor.current_base(w.view.image)

        painted = QColor.fromRgba(w.view.image.pixel(30, 20))
        assert 85 <= painted.red() <= 115  # ~200 * 0.5 поверх чёрного

        # Пипетка забирает цвет из нарисованного пикселя
        picked = w.view.editor.pick_color(QPointF(30, 20), w.view.image)
        assert picked is not None and picked.red() == painted.red()

        # Ластик стирает второй слой, а Restore точно возвращает исходный альфа/цвет
        ov_img = QImage(40, 40, QImage.Format_ARGB32_Premultiplied)
        ov_img.fill(QColor(10, 200, 120, 255))
        assert w.view.add_overlay_image(ov_img) is True
        c_pt = w.view.editor.overlay.rect.center()
        w.view.editor.erase_segment(c_pt, c_pt, w.view.image)
        assert QColor.fromRgba(w.view.editor.overlay.image.pixel(20, 20)).alpha() == 0
        w.view.set_tool("restore")
        w.view.editor.restore_segment(c_pt, c_pt, w.view.image)
        restored = QColor.fromRgba(w.view.editor.overlay.image.pixel(20, 20))
        assert restored.alpha() == 255 and restored.green() == 200
    finally:
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Discard)
        for win in list(viewer.windows):
            win.close()



def test_photo_custom_shortcuts_wheel_esc_and_context_menu(qapp, quits, tmp_path, monkeypatch):
    """Фоторежим: настраиваемые бинды (вкл. колесо мыши и Esc->Close), KeyChip wheel и компактное меню ПКМ."""
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QColor, QImage, QKeyEvent, QWheelEvent
    from silven import shortcuts
    from silven.photo import PhotoApp
    from silven.settings import Settings
    from silven.settings_ui import KeyChip, SettingsDialog

    QSettings().clear()
    p1 = tmp_path / "01.png"
    p2 = tmp_path / "02.png"
    for p, col in ((p1, "#224466"), (p2, "#664422")):
        img = QImage(80, 60, QImage.Format_RGB32)
        img.fill(QColor(col))
        assert img.save(str(p), "PNG")

    dlg = SettingsDialog(Settings(), mode="photo")
    try:
        chip = KeyChip(None, allow_wheel=True)
        captured = []
        chip.captured.connect(captured.append)
        chip.capturing = True
        chip.event(QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
            Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
        ))
        assert captured == ["WHEEL_UP"]

        # Привязываем листание к колесу мыши и закрытие к ESC
        dlg.shortcuts_page.bindings["next_file"] = ["RIGHT", "WHEEL_DOWN"]
        dlg.shortcuts_page.bindings["prev_file"] = ["LEFT", "WHEEL_UP"]
        dlg.shortcuts_page.bindings["exit_mode"] = []
        dlg.shortcuts_page.bindings["close"] = ["ESC", "Ctrl+w", "q"]
        dlg._save()
    finally:
        dlg.close()

    viewer = PhotoApp(qapp)
    viewer.open([str(p1)])
    w = viewer.windows[0]
    seen_menus = []
    try:
        assert until(lambda: not w.view.image.isNull())
        assert w.view.path == p1

        # Колесо мыши теперь листает фото вместо зума
        w.view.wheelEvent(QWheelEvent(
            QPointF(20, 20), QPointF(20, 20), QPoint(0, 0), QPoint(0, -120),
            Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
        ))
        assert until(lambda: w.view.path == p2 and not w.view.image.isNull())
        w.view.wheelEvent(QWheelEvent(
            QPointF(20, 20), QPointF(20, 20), QPoint(0, 0), QPoint(0, 120),
            Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
        ))
        assert until(lambda: w.view.path == p1 and not w.view.image.isNull())

        # Проверка нового ПКМ меню с подменю Edit && Layers и динамическими хоткеями
        from silven.widgets import RoundMenu
        monkeypatch.setattr(RoundMenu, "exec", lambda self, *_a: seen_menus.append(self) or None)
        w.show_menu(QPoint(10, 10))
        assert len(seen_menus) == 1
        top_texts = [a.text() for a in seen_menus[0].actions() if not a.isSeparator()]
        assert any(t.startswith("Edit && Layers") for t in top_texts)
        assert any(t.startswith("Settings…") for t in top_texts)
        assert any("Esc" in t for t in top_texts if t.startswith("Close"))

        # При активном инструменте Esc сначала сбрасывает инструмент, а повторный Esc закрывает окно
        w.view.set_tool("brush")
        assert w.view.editor.tool == "brush"
        w.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        assert w.view.editor.tool == "view" and not w._closing
        w.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier, "", True))
        assert not w._closing
        w.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        assert not viewer.windows or not w.isVisible()
    finally:
        shortcuts.save({a.id: list(a.default) for a in shortcuts.PHOTO_ACTIONS}, mode="photo")
        for win in list(viewer.windows):
            win.close()



def test_photo_close_shuts_down_prefetch(qapp, quits, tmp_path):
    """Закрытие окна просмотра фото завершает пул предзагрузки _Prefetcher."""
    from PySide6.QtGui import QColor, QImage

    from silven.photo import PhotoApp

    p = tmp_path / "shot.png"
    img = QImage(32, 32, QImage.Format_RGB32)
    img.fill(QColor("steelblue"))
    assert img.save(str(p))

    viewer = PhotoApp(qapp)
    viewer.open([str(p)])
    w = viewer.windows[0]
    pool = w.view._prefetch._pool
    w.close()
    assert w._closing is True
    assert pool._shutdown is True


def test_photo_fit_window_setting_resizes_up_to_screen(qapp, quits, tmp_path):
    """Опция photo_fit_window выключена по умолчанию, а при включении подгоняет окно под фото (до 100% экрана)."""
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QColor, QImage

    from silven.photo import PhotoApp
    from silven.settings import Settings

    QSettings().clear()
    cfg = Settings()
    assert cfg.photo_fit_window is False

    small = tmp_path / "01_small.png"
    wide = tmp_path / "02_wide.png"
    med = tmp_path / "03_med.png"
    for p, (w_px, h_px), col in ((small, (700, 500), "teal"), (wide, (5000, 3000), "coral"), (med, (500, 350), "plum")):
        img = QImage(w_px, h_px, QImage.Format_RGB32)
        img.fill(QColor(col))
        assert img.save(str(p))

    cfg.set("photo_fit_window", True)
    viewer = PhotoApp(qapp)
    viewer.open([str(small)])
    pw = viewer.windows[0]
    try:
        assert until(lambda: not pw.view.image.isNull())
        chrome_h = pw._titlebar.compact_bar.height() if pw._titlebar.compact_bar.isVisible() else 0
        assert pw.size().width() == 700
        assert pw.size().height() == 500 + chrome_h
        screen = pw.screen().availableGeometry()
        assert abs(pw.frameGeometry().center().x() - screen.center().x()) <= 2
        assert abs(pw.frameGeometry().center().y() - screen.center().y()) <= 2

        pw.view.step(+1)
        assert until(lambda: pw.view.path == wide and not pw.view.image.isNull())
        screen = pw.screen().availableGeometry()
        assert pw.width() <= screen.width() and pw.height() <= screen.height()
        assert pw.width() >= int(screen.width() * 0.90) or pw.height() >= int(screen.height() * 0.90)
        assert screen.contains(pw.frameGeometry())
        assert abs(pw.frameGeometry().center().x() - screen.center().x()) <= 2
        assert abs(pw.frameGeometry().center().y() - screen.center().y()) <= 2

        # После ручного перемещения окна пользователем оно не прыгает обратно в центр при переключении
        pw.view.step(-1)
        assert until(lambda: pw.view.path == small and not pw.view.image.isNull())
        pw._fit_ready = True
        from PySide6.QtCore import QPoint

        target_pos = screen.topLeft() + QPoint(15, 20)
        pw.move(target_pos)
        qapp.processEvents()
        assert pw._user_moved is True
        pw.view.go_to(2)
        assert until(lambda: pw.view.path == med and not pw.view.image.isNull())
        assert pw.width() == 500
        assert abs(pw.pos().x() - target_pos.x()) <= 2
        assert abs(pw.pos().y() - target_pos.y()) <= 2

        # Новое окно при включённом photo_fit_window тоже открывается по центру, а не лесенкой
        viewer.open([str(small)])
        pw2 = viewer.windows[1]
        assert until(lambda: not pw2.view.image.isNull())
        s2 = pw2.screen().availableGeometry()
        assert abs(pw2.frameGeometry().center().x() - s2.center().x()) <= 2
        assert abs(pw2.frameGeometry().center().y() - s2.center().y()) <= 2
    finally:
        for win in list(viewer.windows):
            win.close()



def test_photo_drop_overlay_remove_clears_dirty_and_bar_geometry(qapp, quits, tmp_path, monkeypatch):
    """Удаление Layer 2, добавленного поверх нетронутого фото, не закрывает редактор и не считает базу изменённой."""
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QMessageBox

    from silven.photo import PhotoApp

    base_p = tmp_path / "base.png"
    layer_p = tmp_path / "layer.png"
    for p, size, col in ((base_p, (900, 650), "slategray"), (layer_p, (220, 220), "crimson")):
        img = QImage(*size, QImage.Format_RGB32)
        img.fill(QColor(col))
        assert img.save(str(p))

    viewer = PhotoApp(qapp)
    viewer.open([str(base_p)])
    pw = viewer.windows[0]
    try:
        assert until(lambda: not pw.view.image.isNull())
        assert pw.edit_bar.isVisible() is False

        # Имитируем drag-and-drop второго изображения с Shift (как слой) при закрытой панели редактора
        pw.handle_drop_paths([str(layer_p)], Qt.ShiftModifier)
        qapp.processEvents()
        assert until(lambda: pw.edit_bar.isVisible())
        qapp.processEvents()

        eb = pw.edit_bar
        assert pw.view.editor.open is True
        assert pw.view.editor.overlay is not None
        assert eb.del_layer_btn.isVisible()
        assert eb.rect().contains(eb.del_layer_btn.geometry())
        assert eb.rect().contains(eb.close_btn.geometry())
        assert not eb.del_layer_btn.geometry().intersects(eb.close_btn.geometry())

        # Реальный клик по кнопке удаления слоя удаляет слой, но НЕ закрывает редактор
        QTest.mouseClick(eb.del_layer_btn, Qt.LeftButton)
        qapp.processEvents()
        assert pw.view.editor.overlay is None
        assert pw.view.editor.open is True
        assert pw.view.editor.dirty is False
        assert pw.view.editor.base_dirty is False

        def fail_prompt(*_args, **_kwargs):
            raise AssertionError("QMessageBox.question must not be called when base photo was never modified")

        monkeypatch.setattr(QMessageBox, "question", fail_prompt)
        assert pw.confirm_leave() is True

        # Ctrl+Z / undo возвращает удалённый слой
        assert pw.view.undo_edit() is True
        assert pw.view.editor.overlay is not None
        assert pw.view.editor.dirty is True

        # Но если базовый слой действительно изменяли кистью, удаление Layer 2 сохраняет dirty=True
        QTest.mouseClick(eb.del_layer_btn, Qt.LeftButton)
        pw.view.editor.brush_segment(QPointF(10, 10), QPointF(30, 30), pw.view.image)
        pw.view.editor.commit_brush_stroke(pw.view.image)
        assert pw.view.editor.base_dirty is True
        pw.handle_drop_paths([str(layer_p)], Qt.ShiftModifier)
        qapp.processEvents()
        QTest.mouseClick(eb.del_layer_btn, Qt.LeftButton)
        assert pw.view.editor.overlay is None
        assert pw.view.editor.dirty is True
    finally:
        pw.view.editor.dirty = False
        pw.view.editor.base_dirty = False
        for win in list(viewer.windows):
            win.close()



def test_photo_autohide_bar_setting_and_hover(qapp, quits, tmp_path, monkeypatch):
    """Опция photo_autohide_bar выключена по умолчанию, а при включении плавно прячет и показывает нижнюю панель."""
    from PySide6.QtCore import QPoint, QSettings
    from PySide6.QtGui import QColor, QCursor, QImage

    from silven.photo import PhotoApp
    from silven.settings import Settings

    QSettings().clear()
    cfg = Settings()
    assert cfg.photo_autohide_bar is False

    p = tmp_path / "shot.png"
    img = QImage(640, 480, QImage.Format_RGB32)
    img.fill(QColor("teal"))
    assert img.save(str(p))

    cursor_pt = QPoint(0, 0)
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: QPoint(cursor_pt)))

    cfg.set("photo_autohide_bar", True)
    viewer = PhotoApp(qapp)
    viewer.open([str(p)])
    pw = viewer.windows[0]
    try:
        assert until(lambda: not pw.view.image.isNull())
        cursor_pt = pw.frameGeometry().center()
        pw.bar_autohide.sync(initial=True)
        assert pw.bar.isVisible() is False

        # Наводим курсор в нижнюю зону окна — панель плавно появляется
        fg = pw.frameGeometry()
        cursor_pt = QPoint(fg.center().x(), fg.bottom() - 20)
        pw.bar_autohide.poll_cursor()
        assert pw.bar.isVisible() is True
        assert pw.bar_autohide.anim is not None
        assert until(lambda: pw.bar_autohide._bar_opacity >= 0.99 and pw.bar.graphicsEffect() is None)

        # Уводим курсор из нижней зоны — после срабатывания _autohide_bar панель плавно скрывается
        cursor_pt = QPoint(fg.center().x(), fg.top() + 30)
        pw.bar_autohide.autohide_bar()
        assert until(lambda: not pw.bar.isVisible())

        # При открытом редакторе нижняя панель остаётся видимой
        pw.view.toggle_editor(True)
        qapp.processEvents()
        assert pw.bar.isVisible() is True
        pw.bar_autohide.autohide_bar()
        assert pw.bar.isVisible() is True
    finally:
        for win in list(viewer.windows):
            win.close()



def test_photo_editor_angle_pristine_rotation_and_fit_guard(qapp, quits, tmp_path):
    """Canvas rotation, cancellation, undo and fit."""
    from PySide6.QtCore import QRect, QSettings
    from PySide6.QtGui import QColor, QImage

    from silven.photo import PhotoApp
    from silven.photo.editor import PhotoEditor
    from silven.settings import Settings

    from silven.photo import PhotoView
    v = PhotoView()
    v.resize(500, 400)
    v.image = QImage(200, 120, QImage.Format_RGB32)
    v.image.fill(Qt.red)
    v.fit_view()
    v.toggle_editor(True)
    start = v.camera.to_screen(QPointF(200, 0)).toPoint()
    finish = v.camera.to_screen(QPointF(160, 160)).toPoint()
    QTest.mouseClick(v, Qt.LeftButton, pos=start)
    assert not v.editor.can_undo()
    QTest.mousePress(v, Qt.LeftButton, pos=start)
    assert v.handle_key("ESC")
    QTest.mouseRelease(v, Qt.LeftButton, pos=finish)
    assert not v.editor.can_undo()
    QTest.mousePress(v, Qt.LeftButton, pos=start)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.ShiftModifier, finish)
    assert v.editor.base_angle == 90
    assert v.image.size() == QSize(120, 200)
    assert v.undo_edit() and not v.editor.can_undo()
    assert v.image.size() == QSize(200, 120)
    assert v.redo_edit() and v.editor.base_angle == 90

    # 2. PhotoEditor: set_active_angle синхронизирует размеры base_pristine с base_image
    ed = PhotoEditor()
    img = QImage(200, 120, QImage.Format_RGB32)
    img.fill(QColor("steelblue"))
    ed.set_active_angle(25.0, img)
    assert ed.base_image is not None and ed.base_pristine is not None
    assert ed.base_pristine.size() == ed.base_image.size()

    # 3. PhotoWindow: при открытом редакторе photo_fit_window не дёргает размер окна на повороте; undo_edit подгоняет вид
    QSettings().clear()
    Settings().set("photo_fit_window", True)
    p = tmp_path / "rot.png"
    big = QImage(500, 350, QImage.Format_RGB32)
    big.fill(QColor("teal"))
    assert big.save(str(p))

    viewer = PhotoApp(qapp)
    viewer.open([str(p)])
    pw = viewer.windows[0]
    try:
        assert until(lambda: not pw.view.image.isNull())
        pw.view.toggle_editor(True)
        qapp.processEvents()
        size_before = pw.size()
        pw.view.set_active_angle(20.0)
        qapp.processEvents()
        assert pw.size() == size_before

        pw.view.editor.crop_active(QRect(10, 10, 150, 100), pw.view.image)
        pw.view.image = pw.view.editor.current_base(pw.view.image)
        assert pw.view.undo_edit() is True
        assert pw.view.image.width() > 150
    finally:
        pw.view.editor.dirty = False
        pw.view.editor.base_dirty = False
        for win in list(viewer.windows):
            win.close()


def test_photo_editor_undo_cow_and_memory_budget(qapp):
    """Стек Undo использует copy-on-write без порчи снимков и соблюдает лимит памяти."""
    from PySide6.QtGui import QColor, QImage

    from silven.photo.editor import PhotoEditor

    ed = PhotoEditor()
    ed.MAX_UNDO_BYTES = 200_000  # ~200 КБ бюджет для теста
    img = QImage(200, 100, QImage.Format_ARGB32_Premultiplied)  # 80 КБ на буфер
    img.fill(QColor(20, 40, 60, 255))
    ed.ensure_base(img)

    # 1. Copy-on-write: рисование кистью не портит сохранённый снимок Undo
    ed.brush_color = QColor(255, 0, 0)
    ed.brush_size = 12
    for i in range(6):
        ed.begin_brush_stroke(img)
        ed.brush_segment(QPointF(10 + i * 15, 50), QPointF(20 + i * 15, 50), img)
        ed.commit_brush_stroke(img)

    # Бюджет 200 КБ ограничивает число снимков (не больше MAX_UNDO, но не меньше MIN_UNDO=3)
    assert ed.MIN_UNDO <= len(ed._undo) < 6

    # Undo восстанавливает пиксели предыдущего шага без артефактов от COW
    last_x = 15 + 5 * 15
    assert QColor(ed.base_image.pixel(last_x, 50)).red() > 200
    assert ed.undo() is True
    assert QColor(ed.base_image.pixel(last_x, 50)).red() < 50



def test_photo_light_viewer_copy_and_screen_fit(photo_app, tmp_path, qapp):
    from PySide6.QtGui import QImage
    photo = QImage(80, 40, QImage.Format_ARGB32)
    photo.fill(Qt.transparent)
    photo.setPixelColor(2, 1, Qt.red)
    path = tmp_path / "small.png"
    assert photo.save(str(path))
    photo_app.open([str(path)])
    w = photo_app.windows[0]
    v = w.view
    assert until(lambda: not v.image.isNull())
    w.grab()
    assert v._editor is None and v._regions is None and w._edit_bar is None
    QTest.keyClick(v, Qt.Key_C, Qt.ControlModifier)
    copied = qapp.clipboard().image()
    assert copied.size() == photo.size() and copied.pixelColor(2, 1) == Qt.red
    assert copied.pixelColor(0, 0).alpha() == 0
    v.zoom_at(2)
    old = v.zoom
    QTest.keyClick(v, Qt.Key_F11)
    assert until(w.isFullScreen)
    assert v.zoom > 1 and v.fit
    fit = v.zoom
    w.set_screen_fit("fill")
    assert v.zoom >= fit
    w.exit_fullscreen()
    assert v.zoom == old and not v.fit
    assert v._editor is None and w._edit_bar is None


def test_photo_shapes_clipboard_transform_redo(qapp):
    from PySide6.QtGui import QImage
    from silven.photo import PhotoView

    v = PhotoView()
    v.image = QImage(160, 120, QImage.Format_ARGB32)
    v.image.fill(Qt.transparent)
    for y in range(25, 55):
        for x in range(25, 75):
            v.image.setPixelColor(x, y, Qt.red)
    v.zoom = 1
    v.set_tool("rectangle")
    r = v.regions
    r.press(QPointF(20, 20))
    r.release(QPointF(80, 60))
    assert v.copy_image() and qapp.clipboard().image().size() == QSize(60, 40)
    r.press(QPointF(90, 10))
    assert r.drag.handle == "rotate"
    r.release(QPointF(80, 80), Qt.ShiftModifier)
    assert abs(r.frame.angle - 90) < .001
    assert v.image.pixelColor(27, 40).alpha() == 0
    assert v.image.pixelColor(50, 20) == Qt.red
    r.press(QPointF(50, 40))
    r.release(QPointF(100, 40))
    assert v.image.pixelColor(100, 40) == Qt.red
    assert v.undo_edit() and v.image.pixelColor(50, 40) == Qt.red
    assert v.redo_edit() and v.image.pixelColor(100, 40) == Qt.red
    assert v.undo_edit()
    v.set_tool("polygon")
    for x, y in ((20, 10), (80, 10), (50, 80), (20, 60)):
        r.press(QPointF(x, y))
        r.release(QPointF(x, y))
    assert r.handle_key("BS")
    assert r.handle_key("ENTER") and r.selection.contains(QPointF(50, 40))
    assert v.copy_image(cut=True)
    assert not v.editor.can_redo() and v.image.pixelColor(50, 40).alpha() == 0
    assert v.undo_edit()
    v.set_tool("ellipse")
    r.press(QPointF(10, 10))
    r.release(QPointF(90, 90))
    assert r.selection.contains(QPointF(50, 50)) and not r.selection.contains(QPointF(12, 12))
    r.press(QPointF(40, 40), Qt.AltModifier)
    r.release(QPointF(60, 60))
    assert not r.selection.contains(QPointF(50, 50))
    v.deleteLater()


def test_photo_edges_and_color_mask(qapp):
    from threading import Event
    from PySide6.QtGui import QImage
    from silven.photo_algorithms.edges import erase_background, trace_edges

    img = QImage(100, 100, QImage.Format_RGBA8888)
    img.fill(Qt.white)
    for y in range(100):
        for x in range(30, 70):
            img.setPixelColor(x, y, Qt.black)
    out = erase_background(img, QPoint(1, 1), 0)
    assert out.pixelColor(1, 5).alpha() == 0 and out.pixelColor(80, 5) == Qt.white
    all_regions = erase_background(img, QPoint(1, 1), 0, contiguous=False)
    assert all_regions.pixelColor(80, 5).alpha() == 0
    assert all_regions.pixelColor(32, 5) == Qt.black and img.pixelColor(1, 1) == Qt.white
    from PySide6.QtGui import QColor
    wood = QColor("#986139")
    original = img.copy()
    img.fill(Qt.white)
    for y in range(img.height()):
        img.setPixelColor(40, y, wood)
    for local in (True, False):
        # Старый допуск 71 (квадратичный) соответствовал реальному порогу round(255 * 0.71**2) = 129.
        out = erase_background(img, QPoint(1, 1), 129, contiguous=local)
        assert out.pixelColor(40, 4) == wood
        assert out.pixelColor(1, 4).alpha() == 0
        assert out.pixelColor(80, 4).alpha() == (255 if local else 0)
    stop = Event()
    path = trace_edges(original, [QPointF(26, y) for y in range(5, 95, 4)], 8, cancel=stop)
    assert 28 <= path.elementAt(10).x <= 31
    stop.set()
    assert erase_background(img, QPoint(1, 1), 30, cancel=stop).isNull()


def test_photo_tight_toolbar_all_modes(photo_app, media, qapp):
    from PySide6.QtGui import QImage
    photo_app.open([str(next((media / "photos").iterdir()))])
    w = photo_app.windows[0]
    assert until(lambda: not w.view.image.isNull())
    v = w.view
    overlay = QImage(100, 100, QImage.Format_ARGB32)
    overlay.fill(Qt.red)
    v.add_overlay_image(overlay)
    w.resize(420, 310)
    for tool in ("move", "brush", "highlighter", "blur", "shape_arrow", "shape_rect", "shape_ellipse", "text", "rectangle", "magnetic_lasso", "magic_erase"):
        v.set_tool(tool)
        if tool == "rectangle":
            v.regions.press(v.editor.overlay.rect.center())
            v.regions.release(v.editor.overlay.rect.bottomRight())
        qapp.processEvents()
        assert w.rect().contains(w.edit_bar.geometry()), tool
    v.remove_overlay()


def test_photo_magnetic_worker_and_overlay_corner(qapp):
    from PySide6.QtGui import QImage, QPainter
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(400, 400)
    v.image = QImage(300, 300, QImage.Format_ARGB32)
    v.image.fill(Qt.white)
    painter = QPainter(v.image)
    painter.fillRect(50, 50, 200, 200, Qt.black)
    painter.end()
    v.fit_view()
    v.set_tool("magnetic_lasso")
    r = v.regions
    r.press(QPointF(47, 47))
    for x, y in ((247, 47), (247, 247), (47, 247)):
        r.move(QPointF(x, y))
    r.release(QPointF(47, 47))
    assert until(lambda: not r.selection.isEmpty())
    assert r.selection.contains(QPointF(150, 150))
    assert not r.selection.contains(QPointF(20, 20))
    assert v.handle_key("Ctrl+d")
    assert v.add_overlay_image(v.image.copy(0, 0, 100, 100))
    before = len(v.editor._undo)
    center = v.camera.to_screen(v.editor.overlay.rect.center()).toPoint()
    start = center + QPoint(60, -60)
    end = center + QPoint(60, 60)
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, start)
    assert v.interaction.layer_drag.handle == "rotate"
    QTest.mouseMove(v, end)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, end)
    assert v.editor.overlay.angle == 90
    assert len(v.editor._undo) == before + 1
    assert v.undo_edit() and v.editor.overlay.angle == 0
    assert v.redo_edit() and v.editor.overlay.angle == 90
    v.deleteLater()


def test_editor_idle_layout_settles(photo_app, media, qapp):
    photo_app.open([str(next((media / "photos").iterdir()))])
    window = photo_app.windows[0]
    assert until(lambda: not window.view.image.isNull())
    window.resize(470, 500)
    window.view.set_tool("magic_erase")
    requests = []
    window.edit_bar.layout_changed.connect(lambda: requests.append(1))
    for width in (470, 1100, 420):
        window.resize(width, 500)
        for _ in range(8):
            qapp.processEvents()
        requests.clear()
        for _ in range(20):
            qapp.processEvents()
        assert len(requests) < 3


def test_photocraft_fringe_spread_and_alpha(qapp):
    from PySide6.QtGui import QColor, QImage
    from silven.photo_algorithms.edges import erase_background

    image = QImage(8, 3, QImage.Format_RGBA8888)
    image.fill(Qt.black)
    for y in range(3):
        image.setPixelColor(0, y, Qt.white)
        image.setPixelColor(1, y, QColor(116, 116, 116))
    # Старый квадратичный допуск 35 соответствовал линейному порогу 31. Distance 139 gives 108 levels over 31.
    out = erase_background(image, QPoint(0, 1), 31)
    assert out.pixelColor(1, 1).alpha() == 127
    assert out.pixelColor(2, 1).alpha() == 255
    assert image.pixelColor(1, 1).alpha() == 255
    image.fill(QColor(128, 128, 128))
    image.setPixelColor(6, 1, QColor(150, 106, 128))
    image.setPixelColor(7, 1, QColor(128, 128, 128, 80))
    out = erase_background(image, QPoint(0, 1), 31)
    assert out.pixelColor(6, 1).alpha() > 0
    assert 0 < out.pixelColor(7, 1).alpha() <= 80


def test_wand_local_all_and_holes(qapp):
    from PySide6.QtGui import QImage, QPainter
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(400, 400)
    v.image = QImage(200, 200, QImage.Format_ARGB32)
    v.image.fill(Qt.white)
    painter = QPainter(v.image)
    painter.fillRect(40, 40, 120, 120, Qt.black)
    painter.fillRect(80, 80, 40, 40, Qt.white)
    painter.end()
    v.fit_view()
    v.set_tool("magic_wand")
    r = v.regions
    key = v.image.cacheKey()
    r.press(QPointF(5, 5))
    assert until(lambda: r.selection.contains(QPointF(20, 20)))
    assert not r.selection.contains(QPointF(100, 100))
    r.set_contiguous(False)
    assert r.selection.contains(QPointF(20, 20))
    assert until(lambda: r.selection.contains(QPointF(100, 100)))
    assert not r.selection.contains(QPointF(50, 50))
    assert v.image.cacheKey() == key
    assert v.handle_key("ESC")
    assert r.selection.isEmpty()


def test_magnetic_click_backspace_close(qapp):
    from PySide6.QtGui import QImage, QPainter
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(400, 400)
    v.image = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    v.image.fill(Qt.transparent)
    painter = QPainter(v.image)
    painter.fillRect(40, 40, 120, 120, Qt.black)
    painter.end()
    v.fit_view()
    v.set_tool("magnetic_lasso")
    r = v.regions
    r.press(QPointF(38, 38))
    r.release(QPointF(39, 39))
    r.hover(QPointF(162, 38))
    assert until(lambda: r.outline_path().elementCount() > 5)
    assert abs(r.outline_path().pointAtPercent(.5).y() - 40) < 1
    r.press(QPointF(162, 38))
    r.release(QPointF(162, 38))
    fixed = r.outline_path()
    r.hover(QPointF(162, 140))
    assert until(lambda: r.outline_path().elementCount() > fixed.elementCount() + 5)
    assert r._segments[0] == fixed
    assert v.handle_key("Ctrl+z")
    assert len(r.stroke) == 1 and not r._segments
    for point in (QPointF(162, 38), QPointF(123, 123)):
        r.press(point)
        r.release(point)
    assert r.magnetic_points and len(r.stroke) == 3
    assert v.handle_key("BS")
    assert len(r.stroke) == 2
    for point in (QPointF(162, 162), QPointF(38, 162)):
        r.press(point)
        r.release(point)
    assert v.handle_key("ENTER")
    assert until(lambda: r.selection.contains(QPointF(100, 100)))
    assert not r.selection.contains(QPointF(10, 10))
    assert not r.magnetic_points


def test_recolor_slider_keeps_position_and_rejects_stale_preview(photo_app, media, qapp):
    from PySide6.QtGui import QColor, QImage

    photo_app.open([str(next((media / "photos").iterdir()))])
    window = photo_app.windows[0]
    v = window.view
    assert until(lambda: not v.image.isNull())
    window.resize(1150, 700)
    v.image = QImage(100, 80, QImage.Format_ARGB32_Premultiplied)
    v.image.fill(Qt.red)
    v.set_tool("magic_recolor")
    v.set_recolor_mode("flat")
    v.set_brush_color(QColor(Qt.blue))
    r = v.regions
    r.press(QPointF(5, 5))
    assert until(lambda: not r.preview.isNull())
    bar = window.edit_bar
    slider = bar.size_slider
    qapp.processEvents()
    start = slider.mapToGlobal(QPoint())
    previous = r.preview.cacheKey()
    slider.setSliderDown(True)
    for value in (8, 100, 42):
        slider.setSliderPosition(value)
        assert r.preview.isNull() and r.display_image.cacheKey() == previous
        assert bar._apply_preview.isVisible() and not bar._apply_preview.isEnabled()
        assert v.handle_key("ENTER") and not v.editor.can_undo()
        qapp.processEvents()
        assert slider.mapToGlobal(QPoint()) == start
    slider.setSliderDown(False)
    assert until(lambda: bar._apply_preview.isEnabled())
    assert slider.mapToGlobal(QPoint()) == start
    v.set_tool("eyedropper")
    v.set_brush_color(QColor(Qt.green))
    v.set_tool("magic_recolor")
    assert r.preview.isNull()
    assert until(lambda: not r.preview.isNull())
    assert r.preview.pixelColor(5, 5) == QColor(Qt.green)
    v.set_tool("eyedropper")
    v.set_tool("brush")
    assert r.display_image.isNull() and r.seed is None and not v.can_undo_edit()


def test_preview_undo_keeps_history_and_cancels_worker(photo_app, media, qapp):
    from PySide6.QtGui import QImage
    from PySide6.QtTest import QTest

    photo_app.open([str(next((media / "photos").iterdir()))])
    w = photo_app.windows[0]
    v = w.view
    assert until(lambda: not v.image.isNull())
    v.image = QImage(100, 80, QImage.Format_ARGB32_Premultiplied)
    v.image.fill(Qt.red)
    v.set_tool("magic_erase")
    r = v.regions
    r.press(QPointF(5, 5))
    assert until(lambda: not r.preview.isNull())
    assert w.edit_bar.undo_btn.isEnabled()
    w.edit_bar.undo_btn.click()
    assert r.preview.isNull() and r.seed is None and not v.editor.can_undo()
    edited = v.image.copy()
    edited.fill(Qt.blue)
    v.apply_region_result(edited)
    r.press(QPointF(5, 5))
    assert until(lambda: not r.preview.isNull())
    QTest.keyClick(w, Qt.Key_Z, Qt.ControlModifier)
    assert r.preview.isNull() and v.image == edited and v.editor.can_undo()
    assert v.undo_edit() and v.can_redo_edit()
    r.press(QPointF(5, 5))
    r.set_tolerance(43)
    assert not v.can_redo_edit() and not v.redo_edit()
    assert v.undo_edit()
    assert not r._color_timer.isActive() and v.can_redo_edit()
    v.set_tool("heal")
    r.press(QPointF(40, 30))
    r.release(QPointF(42, 30))
    task = r.runner.job
    assert v.undo_edit()
    assert until(task.done)
    qapp.processEvents()
    assert not v.editor.can_undo() and v.redo_edit() and v.image == edited
    for tool in ("rectangle", "ellipse", "lasso", "polygon", "magic_wand"):
        v.set_tool(tool)
        r.press(QPointF(5, 5))
        r.move(QPointF(35, 7))
        r.release(QPointF(30, 30))
        assert v.undo_edit(), tool
        assert r.selection.isEmpty() and not r.stroke and v.image == edited
    v.start_crop()
    v.crop_rect = QRectF(5, 5, 30, 20)
    assert v.undo_edit() and not v.cropping and v.image == edited


def test_native_retouch_reconnects_stripes(qapp):
    import pytest
    from PySide6.QtGui import QImage, QPainter, QPainterPath
    from silven.photo.regions import _heal_engine, heal_region

    if sys.platform != "win32":
        pytest.skip("Windows native retouch engine")
    assert _heal_engine() is not None
    image = QImage(151, 151, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.white)
    painter = QPainter(image)
    for x in range(10, 150, 16):
        painter.fillRect(x, 0, 4, 151, Qt.black)
    painter.fillRect(66, 66, 19, 19, Qt.red)
    painter.end()
    mask = QPainterPath()
    mask.addRect(QRectF(65, 65, 21, 21))
    result = heal_region(image, mask)
    assert not result.isNull()
    assert result.pixelColor(75, 75).red() < 60
    assert result.pixelColor(83, 75).red() > 200
    assert result.pixelColor(4, 4) == image.pixelColor(4, 4)


def test_heal_membrane_fills_and_checks_cancel():
    from threading import Event
    import ctypes as ct
    from PySide6.QtGui import QImage, QPainterPath
    from silven.photo.regions import ops as photo_regions

    _, membrane_fn = photo_regions._heal_engines()
    opaque = QImage(40, 40, QImage.Format_RGBA8888)
    opaque.fill(Qt.red)
    mask = bytes([255 if 12 <= x < 24 and 12 <= y < 24 else 0 for y in range(40) for x in range(40)])
    # Делаем дыру зелёной — мембранная интерполяция должна вернуть её к красному фону.
    for y in range(12, 24):
        for x in range(12, 24):
            opaque.setPixelColor(x, y, Qt.green)
    buf = (ct.c_ubyte * (40 * 40 * 4)).from_buffer(opaque.bits())
    m_buf = (ct.c_ubyte * len(mask)).from_buffer_copy(mask)
    assert membrane_fn(40, 40, buf, m_buf, ct.CFUNCTYPE(ct.c_int)(lambda: 0)) == 1
    assert opaque.pixelColor(18, 18).red() > 220 and opaque.pixelColor(18, 18).green() < 35

    ev = Event()
    ev.set()
    hole = QPainterPath()
    hole.addRect(QRectF(10, 10, 10, 10))
    assert photo_regions.heal_region(opaque, hole, cancel=ev).isNull()


def test_magnetic_lasso_straight_key_binding_and_override(qapp):
    """Удержание настраиваемой клавиши (по умолчанию Alt) отключает магнит в лассо, а KeyChip ловит Alt/Ctrl."""
    from PySide6.QtGui import QImage, QKeyEvent, QPainter
    from silven.photo import PhotoView
    from silven.settings_ui import KeyChip

    chip = KeyChip(None, allow_modifier=True)
    captured = []
    chip.captured.connect(captured.append)
    chip.capturing = True
    chip.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Alt, Qt.AltModifier))
    chip.keyReleaseEvent(QKeyEvent(QEvent.KeyRelease, Qt.Key_Alt, Qt.NoModifier))
    assert captured == ["ALT"]

    v = PhotoView()
    v.resize(400, 400)
    v.image = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    v.image.fill(Qt.transparent)
    p = QPainter(v.image)
    p.fillRect(40, 40, 120, 120, Qt.black)
    p.end()
    v.fit_view()
    v.set_tool("magnetic_lasso")
    r = v.regions

    # Ставим первый якорь и зажимаем Alt -> прямой сегмент без магнита (2 элемента: MoveTo + LineTo)
    r.press(QPointF(30, 30))
    r.release(QPointF(30, 30))
    assert r.magnetic_points
    r.set_manual_straight(True)
    r.hover(QPointF(170, 30), Qt.AltModifier)
    assert r.outline_path().elementCount() == 2
    r.press(QPointF(170, 30), Qt.AltModifier)
    r.release(QPointF(170, 30), Qt.AltModifier)
    assert len(r._segments) == 1 and r._segments[0].elementCount() == 2

    # Отпускаем Alt -> следующий сегмент снова магнитится вдоль края фигуры
    r.set_manual_straight(False)
    r.hover(QPointF(162, 162))
    assert until(lambda: len(r._segments) == 1 and r._tip_path.elementCount() > 4)
    v.close()


def test_lasso_move_undo_keeps_selection_and_steps_back_to_anchors(qapp):
    """Ctrl+Z после перемещения фрагмента возвращает движение с сохранением выделения, затем открывает якоря."""
    from PySide6.QtGui import QColor, QImage, QPainter
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(400, 400)
    img = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.fillRect(40, 40, 80, 80, Qt.red)
    p.end()
    v.image = img
    v.fit_view()
    v.set_tool("magnetic_lasso")
    r = v.regions

    # Выделяем объект 4 якорями и замыкаем (при Alt — мгновенные прямые сегменты)
    r.set_manual_straight(True)
    for pt in (QPointF(35, 35), QPointF(125, 35), QPointF(125, 125), QPointF(35, 125)):
        r.press(pt, Qt.AltModifier)
        r.release(pt, Qt.AltModifier)
    assert r.magnetic_points and len(r.stroke) == 4
    assert v.handle_key("ENTER")
    assert not r.selection.isEmpty() and r.selection.contains(QPointF(80, 80))

    # Двигаем выделенный фрагмент вправо на 40 px
    r.press(QPointF(80, 80))
    r.move(QPointF(120, 80))
    r.release(QPointF(120, 80))
    assert v.image.pixelColor(60, 80).alpha() == 0
    assert v.image.pixelColor(140, 80) == QColor(Qt.red)

    # 1-й Undo: возвращает движение на место, но выделение сохраняется
    assert v.undo_edit()
    assert v.image.pixelColor(60, 80) == QColor(Qt.red)
    assert v.image.pixelColor(140, 80).alpha() == 0
    assert not r.selection.isEmpty() and r.selection.contains(QPointF(80, 80))

    # Redo возвращает перемещение обратно, а Undo снова откатывает его
    copied = r.copy_selection()
    assert copied.pixelColor(copied.rect().center()) == QColor(Qt.red)
    assert v.can_redo_edit() and v.redo_edit()
    assert v.image.pixelColor(140, 80) == QColor(Qt.red)
    assert v.undo_edit()
    assert v.image.pixelColor(60, 80) == QColor(Qt.red)

    # Следующий Undo размыкает контур обратно к 4 якорям и отменяет их по порядку
    assert v.undo_edit()
    assert r.magnetic_points and len(r.stroke) == 4 and r.selection.isEmpty()
    for expected in (3, 2, 1):
        assert v.undo_edit()
        assert len(r.stroke) == expected
    assert v.undo_edit()
    assert not r.stroke and r.selection.isEmpty()
    v.close()


def test_lasso_destructive_actions_undo_restores_selection_and_anchors(qapp):
    """Undo после Erase Outside, Delete, Cut и Rotate возвращает пиксели и активное выделение с якорями."""
    from PySide6.QtGui import QColor, QImage, QPainter
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(400, 400)
    img = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.blue)
    p = QPainter(img)
    p.fillRect(40, 40, 80, 80, Qt.red)
    p.end()
    v.image = img
    v.fit_view()
    v.set_tool("magnetic_lasso")
    r = v.regions
    r.set_manual_straight(True)

    def _select_red():
        for pt in (QPointF(40, 40), QPointF(120, 40), QPointF(120, 120), QPointF(40, 120)):
            r.press(pt, Qt.AltModifier)
            r.release(pt, Qt.AltModifier)
        assert v.handle_key("ENTER")
        assert not r.selection.isEmpty() and r.selection.contains(QPointF(80, 80))

    # 1. Erase Outside -> Undo -> Redo -> Undo -> следующее Undo возвращает к 4 якорям
    _select_red()
    assert r.delete_selection(outside=True)
    assert v.image.pixelColor(10, 10).alpha() == 0
    assert v.image.pixelColor(80, 80) == QColor(Qt.red)
    assert r.selection.isEmpty()

    assert v.undo_edit()
    assert v.image.pixelColor(10, 10) == QColor(Qt.blue)
    assert v.image.pixelColor(80, 80) == QColor(Qt.red)
    assert not r.selection.isEmpty() and r.selection.contains(QPointF(80, 80))

    assert v.redo_edit()
    assert v.image.pixelColor(10, 10).alpha() == 0
    assert v.undo_edit()
    assert v.image.pixelColor(10, 10) == QColor(Qt.blue)
    assert not r.selection.isEmpty()

    assert v.undo_edit()
    assert r.magnetic_points and len(r.stroke) == 4 and r.selection.isEmpty()
    r.clear()

    # 2. Cut (Ctrl+X) и Delete (outside=False) сохраняют выделение для Undo
    _select_red()
    assert v.copy_image(cut=True)
    assert v.image.pixelColor(80, 80).alpha() == 0
    assert v.undo_edit()
    assert v.image.pixelColor(80, 80) == QColor(Qt.red)
    assert not r.selection.isEmpty()

    assert r.delete_selection(outside=False)
    assert v.image.pixelColor(80, 80).alpha() == 0
    assert v.undo_edit()
    assert v.image.pixelColor(80, 80) == QColor(Qt.red)
    assert not r.selection.isEmpty()

    # 3. Rotate (90°) сохраняет выделение для Undo
    v.rotate(90)
    assert v.undo_edit()
    assert v.image.size() == QSize(200, 200)
    assert not r.selection.isEmpty() and r.selection.contains(QPointF(80, 80))
    v.close()


def test_crop_cancel_and_undo_preserve_region_selection(qapp):
    """Отмена обрезки (Esc) и Undo после обрезки возвращают активное выделение."""
    from PySide6.QtGui import QImage
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(400, 400)
    img = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.green)
    v.image = img
    v.fit_view()
    v.set_tool("magnetic_lasso")
    r = v.regions
    r.set_manual_straight(True)
    for pt in (QPointF(40, 40), QPointF(120, 40), QPointF(120, 120), QPointF(40, 120)):
        r.press(pt, Qt.AltModifier)
        r.release(pt, Qt.AltModifier)
    assert v.handle_key("ENTER")
    assert not r.selection.isEmpty()

    # Случайно нажали Crop и отменили через Esc — выделение и инструмент лассо возвращаются
    v.start_crop()
    assert v.cropping and r.selection.isEmpty()
    v.cancel_crop()
    assert not v.cropping and v.active_tool == "magnetic_lasso"
    assert not r.selection.isEmpty() and r.selection.contains(QPointF(80, 80))

    # Применили Crop и нажали Undo — размер и выделение восстанавливаются
    v.start_crop()
    v.crop_rect = QRectF(10, 10, 140, 140)
    v.finish_crop()
    assert v.image.size() == QSize(140, 140)
    assert v.undo_edit()
    assert v.image.size() == QSize(200, 200)
    assert not r.selection.isEmpty() and r.selection.contains(QPointF(80, 80))
    v.close()


def test_sparse_stroke_crosses_tiles_and_survives_history(qapp):
    from PySide6.QtGui import QColor, QImage
    from silven.photo.editor import PhotoEditor

    image = QImage(1600, 1000, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    editor = PhotoEditor()
    editor.brush_color = QColor(Qt.red)
    editor.brush_opacity = 0.5
    editor.brush_size = 24
    editor.begin_brush_stroke(image)
    editor.brush_segment(QPointF(220, 100), QPointF(300, 100), image)
    assert len(editor._stroke_buf.tiles) == 2
    editor.commit_brush_stroke(image)
    first = QImage(editor.base_image)
    assert editor._undo[-1].base_patches
    for x in range(250, 262):
        assert 126 <= first.pixelColor(x, 100).alpha() <= 129
    editor.begin_brush_stroke(first, kind="soft_brush")
    editor.preview_straight_stroke(QPointF(256, 100), QPointF(256, 760), first)
    editor.preview_straight_stroke(QPointF(256, 100), QPointF(768, 100), first)
    editor.commit_brush_stroke(first)
    second = QImage(editor.base_image)
    assert second.pixelColor(256, 500).alpha() == 0
    assert second.pixelColor(512, 100).alpha() > 0
    editor.rotate(90, second)
    for expected in (second, first, image):
        assert editor.undo() and editor.base_image == expected
    for expected in (first, second):
        assert editor.redo() and editor.base_image == expected


def test_wand_outline_cache_preserves_holes_and_invalidates(qapp):
    from threading import Event
    from PySide6.QtGui import QImage, QPainter
    from silven.photo import PhotoView
    from silven.photo_algorithms.edges import wand_selection

    v = PhotoView()
    try:
        v.image = QImage(120, 100, QImage.Format_RGB32)
        v.image.fill(Qt.white)
        with QPainter(v.image) as painter:
            painter.fillRect(30, 30, 40, 40, Qt.black)
        v.set_tool("magic_wand")
        path = wand_selection(v.image, QPoint(0, 0), 0, cancel=Event())
        assert path.contains(QPointF(5, 5)) and not path.contains(QPointF(50, 50))
        v.regions.selection = path
        out = QImage(240, 200, QImage.Format_ARGB32_Premultiplied)
        out.fill(Qt.transparent)
        with QPainter(out) as painter:
            target = QRectF(0, 0, 120, 100)
            v.regions.paint(painter, target)
            cache = v.regions._outline_cache
            assert out.pixelColor(30, 50).alpha() and not out.pixelColor(10, 30).alpha()
            v.regions.paint(painter, target)
            assert v.regions._outline_cache is cache
            painter.scale(2, 2)
            v.regions.paint(painter, target)
            assert v.regions._outline_cache is not cache
            assert out.pixelColor(60, 100).alpha()
    finally:
        v._prefetch.shutdown()
        v.close()


def test_photo_draw_variants_and_shift_straight(qapp):
    """Маркер, мягкая кисть, блюр/пикселизация и прямая линия по Shift рисуют и откатываются."""
    from PySide6.QtGui import QColor, QImage, QPainter
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(400, 400)
    img = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.white)
    p = QPainter(img)
    p.fillRect(0, 0, 100, 200, Qt.black)
    p.fillRect(148, 98, 4, 4, Qt.black)
    p.end()
    v.image = img
    v.fit_view()

    # 1. Highlighter сохраняет подложку видимой (полупрозрачное наложение даже при opacity=1.0)
    v.set_tool("highlighter")
    v.set_brush_color(QColor("#ffd60a"))
    v.set_brush_size(24)
    v.editor.begin_brush_stroke(v.image, kind="highlighter")
    v.editor.brush_segment(QPointF(110, 100), QPointF(180, 100), v.image, kind="highlighter")
    v.editor.commit_brush_stroke(v.image)
    v.image = v.editor.current_base(v.image)
    mid = v.image.pixelColor(145, 100)
    assert mid != QColor(Qt.white) and mid.blue() > 80  # не заливает глухо белую бумагу
    assert v.undo_edit()
    assert v.image.pixelColor(145, 100) == QColor(Qt.white)

    # 2. Pixelate / Blur (мягкая маска покрытия) меняют пиксели и откатываются
    v.set_tool("pixelate")
    v.set_brush_size(30)
    v.editor.begin_brush_stroke(v.image, kind="pixelate")
    v.editor.brush_segment(QPointF(150, 100), QPointF(150, 100), v.image, kind="pixelate")
    v.editor.commit_brush_stroke(v.image)
    v.image = v.editor.current_base(v.image)
    px = v.image.pixelColor(150, 100)
    assert 10 < px.red() < 250  # мелкий 4×4 квадрат усреднился в серый блок мозаики
    assert v.undo_edit()
    assert v.image.pixelColor(150, 100) == QColor(Qt.black)

    v.set_tool("blur")
    v.set_brush_size(36)
    v.editor.begin_brush_stroke(v.image, kind="blur")
    v.editor.brush_segment(QPointF(100, 100), QPointF(100, 100), v.image, kind="blur")
    overlay = v.editor.stroke_overlay_image()
    assert overlay is not None and overlay.pixelColor(100, 100).alpha() > overlay.pixelColor(115, 100).alpha()
    v.editor.commit_brush_stroke(v.image)
    v.image = v.editor.current_base(v.image)
    assert v.image.pixelColor(100, 100) != QColor(Qt.white) and v.image.pixelColor(100, 100) != QColor(Qt.black)
    assert v.undo_edit()

    # 3. Shift+прямая обновляет превью отрезка от якоря без кривой грязи
    v.set_tool("brush")
    v.set_brush_color(QColor("#ff0000"))
    v.set_brush_size(8)
    v.editor.begin_brush_stroke(v.image, kind="brush")
    v.editor.preview_straight_stroke(QPointF(20, 20), QPointF(20, 160), v.image)
    v.editor.preview_straight_stroke(QPointF(20, 20), QPointF(160, 20), v.image)
    v.editor.commit_brush_stroke(v.image)
    v.image = v.editor.current_base(v.image)
    assert v.image.pixelColor(90, 20) == QColor("#ff0000")
    assert v.image.pixelColor(20, 140) == QColor(Qt.black)  # старое превью вниз не осталось
    v.close()


def test_photo_shapes_adjust_handles_and_undo(qapp):
    """Фигуры оставляют рамку подгонки после отпускания мыши, принимают Enter и откатываются Ctrl+Z."""
    from PySide6.QtGui import QColor, QImage
    from silven.photo import PhotoView
    from silven.photo.draw import constrain_shape_point

    assert constrain_shape_point("shape_rect", QPointF(10, 10), QPointF(60, 30), True) == QPointF(60, 60)

    v = PhotoView()
    v.resize(400, 400)
    img = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.white)
    v.image = img
    v.fit_view()

    v.set_tool("shape_arrow")
    v.set_brush_color(QColor("#ff0000"))
    v.set_shape_width(6)
    p1 = v.camera.to_screen(QPointF(30, 100)).toPoint()
    p2 = v.camera.to_screen(QPointF(120, 100)).toPoint()
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, p1)
    QTest.mouseMove(v, p2)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, p2)
    assert v.annotations.shape_session is not None
    assert v.annotations.actions_widget is not None
    assert v.annotations.actions_widget.width() <= 58 and v.annotations.actions_widget.height() <= 28
    # До подтверждения стрелка ещё не впечена в растр и доступна для подгонки ручками
    assert v.image.pixelColor(115, 100) == QColor(Qt.white)

    # Перетаскиваем конечную точку p2 вправо до x=170
    v.annotations.shape_session.begin_drag("p2", QPointF(120, 100))
    v.annotations.shape_session.update_drag(QPointF(170, 100))
    v.annotations.shape_session.end_drag()
    v.set_shape_width(8)
    assert v.handle_key("ENTER")
    assert v.annotations.shape_session is None
    assert v.image.pixelColor(158, 100) == QColor("#ff0000")
    assert v.image.pixelColor(168, 100).green() < 150
    assert v.image.pixelColor(100, 100) == QColor("#ff0000")

    assert v.undo_edit()
    assert v.image.pixelColor(158, 100) == QColor(Qt.white)

    # Esc на открытой рамке фигуры отменяет её без мусора в Undo
    before = len(v.editor._undo)
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, p1)
    QTest.mouseMove(v, p2)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, p2)
    assert v.annotations.shape_session is not None
    assert v.handle_key("ESC")
    assert v.annotations.shape_session is None and len(v.editor._undo) == before

    # Без Enter новая стрелка тоже должна возвращаться через Redo.
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, p1)
    QTest.mouseMove(v, p2)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, p2)
    assert v.undo_edit() and v.annotations.shape_session is None
    assert v.redo_edit() and v.image.pixelColor(100, 100) == QColor("#ff0000")
    assert v.undo_edit()

    # Рисование эллипса (shape_ellipse) не путается с выделением (ellipse)
    v.set_tool("shape_ellipse")
    e1 = v.camera.to_screen(QPointF(40, 40)).toPoint()
    e2 = v.camera.to_screen(QPointF(140, 140)).toPoint()
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, e1)
    QTest.mouseMove(v, e2)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, e2)
    assert v.annotations.shape_session is not None and v.annotations.shape_session.shape.kind == "shape_ellipse"
    assert v.regions.selection.isEmpty()
    assert v.handle_key("ENTER")
    assert v.image.pixelColor(90, 40) == QColor("#ff0000")
    v.close()


def test_text_draft_clipboard_close_and_reopen(photo_app, qapp, tmp_path, monkeypatch):
    from PySide6.QtGui import QImage

    path = tmp_path / "draft.png"
    image = QImage(800, 520, QImage.Format_RGB32)
    image.fill(Qt.white)
    assert image.save(str(path))
    photo_app.open([path])
    window = photo_app.windows[0]
    v = window.view
    assert until(lambda: not v.image.isNull())
    v.set_tool("text")
    v.annotations.start_text_box(QPointF(120, 120))
    QTest.keyClicks(v.annotations.text_edit, "Draft")
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Cancel)
    assert not window.confirm_leave() and window.edit_bar.save_btn.isEnabled()
    window.edit_bar.undo_btn.click()
    assert v.annotations.text_box.text == ""
    window.edit_bar.redo_btn.click()
    assert v.annotations.text_box.text == "Draft"
    assert v.copy_image()
    copied = qapp.clipboard().image()
    assert copied != image and v.annotations.text_box is not None
    assert v.commit_text_box() and copied == v.composite_image()
    v.set_tool("brush")
    QTest.mouseClick(v, Qt.LeftButton, Qt.NoModifier, v.camera.to_screen(QPointF(330, 310)).toPoint())
    v.set_tool("view")
    QTest.mouseDClick(v, Qt.LeftButton, Qt.NoModifier, v.camera.to_screen(QPointF(129, 128)).toPoint())
    assert v.annotations.text_box.text == "Draft"
    QTest.keyClicks(v.annotations.text_edit, "Revised")
    v.commit_text_box()
    assert v.undo_edit() and v.editor.annotations[0].text == "Draft"
    assert v.undo_edit(redo=True) and v.editor.annotations[0].text == "Revised"
    v.merge_annotations()
    assert not v.editor.annotations and v.undo_edit()
    assert v.editor.annotations[0].text == "Revised"
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Discard)
    window.close()


def test_text_transform_overlay_and_wrapping(qapp):
    from PySide6.QtGui import QImage
    from silven.photo import PhotoView
    from silven.photo.draw import _wrap_lines_for_width

    v = PhotoView()
    v.image = QImage(640, 480, QImage.Format_RGB32)
    v.image.fill(Qt.white)
    v.resize(640, 480)
    v.fit_view()
    assert v.add_overlay_image(v.image.copy())
    v.set_tool("text")
    v.annotations.start_text_box(QPointF(220, 200))
    v.annotations.text_edit.setPlainText("Label")
    box = v.annotations.text_box
    start = box.rect.center() + QPointF(80, 0)
    v.annotations.text_drag = ("rotate", start, box.copy())
    v.annotations.drag_text(box.rect.center() + QPointF(1, 80), True)
    assert box.angle == 90
    preview = v.composite_image()
    assert v.commit_text_box() and preview == v.composite_image()
    v.editor.overlay.rect.translate(15, 5)
    assert v.annotations.reopen_at(box.rect.center() + QPointF(15, 5))
    assert v.annotations.text_box.text == "Label"
    assert v.handle_key("DEL") and not v.editor.active_annotations()
    assert v.undo_edit() and v.editor.active_annotations()
    lines = _wrap_lines_for_width("abcdefghijklmno hi", box.style.make_font(), 45)
    assert len(lines) > 2 and "".join(lines) == "abcdefghijklmno hi"
    v._prefetch.shutdown()
    v.close()


def test_photo_text_inline_style_bg_outline_and_undo(qapp):
    """Инструмент текста рисует подложку/контур, поддерживает перенос и коммитится с Undo."""
    from PySide6.QtGui import QColor, QImage, QKeyEvent
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(500, 500)
    img = QImage(300, 200, QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor("#e8eef5"))
    v.image = img
    v.fit_view()
    v.show()
    qapp.processEvents()

    v.set_tool("text")
    v.set_brush_color(QColor("#ffffff"))
    st = v.editor.text_style.copy()
    st.font_size = 34
    st.bold = True
    st.bg_mode = "dark"
    st.outline = True
    v.set_text_style(st)

    click_pt = v.camera.to_screen(QPointF(30, 40)).toPoint()
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, click_pt)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, click_pt)
    assert v.annotations.text_box is not None and v.annotations.text_edit is not None
    assert v.annotations.text_box.auto_width is True

    # Протяжка области создаёт рамку с фиксированной шириной (auto_width=False)
    v.discard_pending_draw()
    drag_end = v.camera.to_screen(QPointF(160, 100)).toPoint()
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, click_pt)
    QTest.mouseMove(v, drag_end)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, drag_end)
    assert v.annotations.text_box is not None and v.annotations.text_box.auto_width is False and v.annotations.text_box.rect.width() >= 120.0
    v.discard_pending_draw()

    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, click_pt)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, click_pt)
    assert v.annotations.text_box is not None and v.annotations.text_edit is not None

    # Обычный Enter делает перенос строки, живой набор клавиш не вызывает рекурсию в Qt
    QTest.keyClicks(v.annotations.text_edit, "Hello")
    QTest.keyClick(v.annotations.text_edit, Qt.Key_Return)
    QTest.keyClicks(v.annotations.text_edit, "Silven")
    st2 = v.editor.text_style.copy()
    st2.align = "center"
    v.set_text_style(st2)
    QTest.keyClicks(v.annotations.text_edit, "!")
    assert v.annotations.text_box is not None and v.annotations.text_edit.toPlainText() == "Hello\nSilven!"

    # Ctrl+Enter применяет текст с плашкой на холст и добавляет 1 шаг Undo
    v.annotations.text_edit.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Return, Qt.ControlModifier))
    assert v.annotations.text_box is None and v.annotations.text_edit is None
    assert v.image.pixelColor(34, 44).lightness() < 90  # тёмная подложка + текст отрендерены
    assert v.undo_edit()
    assert v.image.pixelColor(34, 44) == QColor("#e8eef5")

    # Esc отменяет открытый ввод текста без следов в истории
    before = len(v.editor._undo)
    QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, click_pt)
    QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, click_pt)
    assert v.annotations.text_edit is not None
    v.annotations.text_edit.setPlainText("Draft")
    v.annotations.text_edit.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
    assert v.annotations.text_box is None and len(v.editor._undo) == before
    v.close()


def test_magnetic_lasso_prefers_outer_silhouette_and_zoom_bottom_overscroll(qapp):
    """Магнитное лассо держится внешнего края (прозрачность / однотонный фон), а зум даёт поднять низ картинки."""
    from threading import Event
    from PySide6.QtGui import QColor, QImage, QPainter
    from silven.photo import PhotoView
    from silven.photo_algorithms.edges import trace_edges

    # 1. Однотонный фон (x < 30) и пёстрые внутренние полосы (x >= 35) — хорда идёт по x=34, контур держит x=30
    solid = QImage(120, 120, QImage.Format_ARGB32_Premultiplied)
    solid.fill(QColor("#faeadd"))
    p = QPainter(solid)
    p.fillRect(30, 0, 90, 120, QColor("#2a0404"))
    p.fillRect(36, 0, 6, 120, QColor("#ffffff"))
    p.fillRect(48, 0, 6, 120, QColor("#ff3333"))
    p.end()
    path1 = trace_edges(solid, [QPointF(34, y) for y in range(10, 110, 5)], 14, cancel=Event(), closed=False)
    mid1 = path1.elementAt(path1.elementCount() // 2)
    assert 28.5 <= mid1.x <= 32.0

    # 2. Прозрачный фон (x < 30 alpha=0) + яркий блик внутри (x=36) — контур держит альфа-границу x=30
    trans = QImage(120, 120, QImage.Format_ARGB32_Premultiplied)
    trans.fill(Qt.transparent)
    p = QPainter(trans)
    p.fillRect(30, 0, 90, 120, QColor("#220505"))
    p.fillRect(36, 0, 6, 120, QColor("#ff6666"))
    p.end()
    path2 = trace_edges(trans, [QPointF(34, y) for y in range(10, 110, 5)], 14, cancel=Event(), closed=False)
    mid2 = path2.elementAt(path2.elementCount() // 2)
    assert 28.5 <= mid2.x <= 32.0

    # 3. В приближении нижний край картинки можно сдвинуть выше нижних панелей интерфейса
    v = PhotoView()
    v.resize(400, 400)
    v.image = QImage(800, 800, QImage.Format_RGB32)
    v.zoom = 1.0
    v.fit = False
    v.center = QPointF(400, 1000)
    v.clamp_view()
    bottom_y = v.camera.to_screen(QPointF(400, 800)).y()
    assert bottom_y < v.height() - 90
    v.close()


def test_photo_toolbar_ux_redesign_quick_pick_swap_and_space_pan(qapp):
    """Проверка обновлённой панели: нелинейный слайдер, сегменты, TextOptionsPopup, Alt-пипетка, X-обмен и Space-пан."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter
    from silven.photo import PhotoView
    from silven.photo.toolbar import (
        PhotoEditBar,
        TextOptionsPopup,
        brush_slider_to_px,
        px_to_brush_slider,
    )

    # 1. Нелинейный слайдер размера кисти: точный 1..31 px и полный диапазон до 180 px
    assert brush_slider_to_px(0) == 1
    assert brush_slider_to_px(50) == 31
    assert brush_slider_to_px(100) == 180
    for px in (1, 4, 12, 31, 80, 180):
        assert abs(brush_slider_to_px(px_to_brush_slider(px)) - px) <= 2

    # 2. Alt+клик в кисти берёт цвет без смены инструмента; X меняет последние два цвета; Space панорамирует в Text
    v = PhotoView()
    v.resize(400, 400)
    img = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor("#112233"))
    p = QPainter(img)
    p.fillRect(100, 0, 100, 200, QColor("#22aa44"))
    p.end()
    v.image = img
    v.fit_view()

    v.set_tool("brush")
    v.set_brush_color(QColor("#ff453a"))
    pt_green = v.camera.to_screen(QPointF(150, 100))
    ev_down = QMouseEvent(
        QEvent.MouseButtonPress, pt_green, pt_green, Qt.LeftButton, Qt.LeftButton, Qt.AltModifier,
    )
    ev_up = QMouseEvent(
        QEvent.MouseButtonRelease, pt_green, pt_green, Qt.LeftButton, Qt.NoButton, Qt.AltModifier,
    )
    v.mousePressEvent(ev_down)
    v.mouseReleaseEvent(ev_up)
    assert v.active_tool == "brush"
    assert v.editor.brush_color.name().lower() == "#22aa44"
    assert any(c.name().lower() == "#22aa44" for c in v.editor.recent_colors)

    # Обмен последних двух цветов по X
    assert v.handle_key("x")
    assert v.editor.brush_color.name().lower() == "#ff453a"
    assert v.handle_key("x")
    assert v.editor.brush_color.name().lower() == "#22aa44"

    # Space в режиме Text (вне ввода) включает панорамирование, не перелистывая фото
    v.set_tool("text")
    assert v.handle_key("SPACE")
    assert v.interaction.space_pan is True
    v.interaction.end_space_pan()
    assert v.interaction.space_pan is False

    # 3. PhotoEditBar: 3-в-1 Eraser (eraser/magic_erase/heal), сегменты фигур/текста и TextOptionsPopup
    bar = PhotoEditBar()
    assert set(bar.eraser_actions.keys()) == {"eraser", "magic_erase", "heal"}
    bar.sync(v.editor, has_image=True)
    modes = []
    bar.shape_mode_changed.connect(modes.append)
    bar.shape_mode_buttons["fill"].click()
    assert modes == ["fill"]

    styles = []
    bar.text_style_changed.connect(styles.append)
    bar.align_buttons["right"].click()
    assert styles and styles[-1].align == "right"

    assert isinstance(bar.text_options_popup, TextOptionsPopup)
    bar.text_options_popup.sync(v.editor.text_style, show_italic=False, show_underline=False, show_align=False)
    assert not bar.text_options_popup.italic_extra.isVisible()
    bar.close()
    v.close()


def test_photo_drag_window_setting_and_delete_to_trash(qapp, quits, tmp_path, monkeypatch):
    """Перетаскивание окна по фото (при photo_drag_window=True и fit) + удаление в Корзину по Delete."""
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QColor, QImage, QMouseEvent
    from silven import titlebar
    from silven.photo import PhotoApp
    from silven.settings import Settings
    from silven.winintegration import shell

    QSettings().clear()
    p1 = tmp_path / "01.png"
    p2 = tmp_path / "02.png"
    for p, col in ((p1, "#335577"), (p2, "#775533")):
        img = QImage(120, 90, QImage.Format_RGB32)
        img.fill(QColor(col))
        assert img.save(str(p), "PNG")

    drag_calls = []
    monkeypatch.setattr(titlebar, "start_system_drag", lambda win, source=None: drag_calls.append((win, source)) or True)

    viewer = PhotoApp(qapp)
    viewer.open([str(p1)])
    w = viewer.windows[0]
    try:
        assert until(lambda: not w.view.image.isNull())
        v = w.view

        # 1. По умолчанию photo_drag_window=False: ЛКМ-драг работает без ошибок и не тащит окно
        assert not Settings().photo_drag_window
        pt0 = QPointF(40, 40)
        pt1 = QPointF(90, 80)
        v.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, pt0, pt0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        v.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, pt1, pt1, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        v.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, pt1, pt1, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        assert not drag_calls

        # 2. При photo_drag_window=True и вписанной картинке: ЛКМ-драг тащит окно
        Settings().set("photo_drag_window", True)
        v.reset_zoom()
        v.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, pt0, pt0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        v.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, pt1, pt1, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        v.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, pt1, pt1, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        assert len(drag_calls) == 1

        # При сильном зуме (картинка больше окна) ЛКМ-драг снова панорамирует, а не тащит окно
        v.zoom_at(6.0)
        v.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, pt0, pt0, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        v.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, pt1, pt1, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        v.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, pt1, pt1, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
        assert len(drag_calls) == 1

        # 3. Удаление фото в Корзину по Delete (с confirm_delete_to_trash=False) и авто-переход к следующему
        Settings().set("confirm_delete_to_trash", False)
        trashed = []

        def fake_trash(path, hwnd=0):
            trashed.append(path)
            path.unlink()
            return True

        monkeypatch.setattr(shell, "move_to_trash", fake_trash)
        assert v.handle_key("DEL")
        assert trashed == [p1]
        assert until(lambda: v.path == p2)
    finally:
        w.close()


def test_photo_compare_original_hold_button_paint_focus_and_text_guard(photo_app, qapp, tmp_path, monkeypatch):
    """Фаза 4: удержание '\\' или кнопки на тулбаре показывает исходник с бейджем, сбрасывается при focusOut и не мешает тексту."""
    from PySide6.QtGui import QColor, QFocusEvent, QImage, QKeyEvent
    from silven.keys import key_name

    # Проверка маппинга клавиши '\'
    bs_press = QKeyEvent(QEvent.KeyPress, Qt.Key_Backslash, Qt.NoModifier, "\\")
    assert key_name(bs_press) == "\\"

    path = tmp_path / "compare.png"
    img = QImage(320, 200, QImage.Format_RGB32)
    img.fill(QColor("#1e55cc"))  # чисто синий исходник
    assert img.save(str(path), "PNG")

    photo_app.open([path])
    w = photo_app.windows[0]
    try:
        v = w.view
        assert until(lambda: not v.image.isNull())
        w.resize(520, 420)
        v.toggle_editor(True)
        qapp.processEvents()

        # Без правок кнопка выключена и удержание '\' не активирует сравнение
        assert not w.edit_bar.compare_btn.isEnabled()
        v.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Backslash, Qt.NoModifier, "\\"))
        assert not v.comparing_original

        # Рисуем крупный красный мазок в центре картинки
        v.set_tool("brush")
        v.set_brush_color(QColor("#ff2222"))
        v.set_brush_size(80)
        center_scr = v.camera.to_screen(QPointF(160, 100)).toPoint()
        QTest.mousePress(v, Qt.LeftButton, Qt.NoModifier, center_scr)
        QTest.mouseMove(v, center_scr + QPoint(10, 0))
        QTest.mouseRelease(v, Qt.LeftButton, Qt.NoModifier, center_scr + QPoint(10, 0))
        qapp.processEvents()

        assert v.has_edits
        assert w.edit_bar.compare_btn.isEnabled()

        # В обычном состоянии в центре видна красная правка
        snap_after = v.grab().toImage()
        col_after = snap_after.pixelColor(center_scr.x(), center_scr.y())
        assert col_after.red() > 180 and col_after.blue() < 80

        # Удержание '\' показывает синий исходник (автоповтор не ломает состояние)
        v.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Backslash, Qt.NoModifier, "\\"))
        assert v.comparing_original
        v.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Backslash, Qt.NoModifier, "\\", True))
        assert v.comparing_original
        snap_before = v.grab().toImage()
        col_before = snap_before.pixelColor(center_scr.x(), center_scr.y())
        assert col_before.blue() > 150 and col_before.red() < 80

        # Отпускание '\' возвращает правки
        v.keyReleaseEvent(QKeyEvent(QEvent.KeyRelease, Qt.Key_Backslash, Qt.NoModifier, "\\"))
        assert not v.comparing_original

        # Кнопка на тулбаре работает на pressed / released
        w.edit_bar.compare_btn.pressed.emit()
        assert v.comparing_original
        w.edit_bar.compare_btn.released.emit()
        assert not v.comparing_original

        # Потеря фокуса автоматически отпускает сравнение
        v.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Backslash, Qt.NoModifier, "\\"))
        assert v.comparing_original
        v.focusOutEvent(QFocusEvent(QEvent.FocusOut))
        assert not v.comparing_original

        # В активном текстовом редакторе '\' не перехватывается и попадает в текст
        v.set_tool("text")
        v.annotations.start_text_box(QPointF(80, 80))
        te = v.annotations.text_edit
        assert te is not None
        te.setFocus()
        qapp.processEvents()
        QTest.keyClicks(te, "a\\b")
        assert te.toPlainText() == "a\\b"
        assert not v.comparing_original
        v.discard_pending_draw()

        # При смене пропорций (поворот 90°) сравнение корректно рендерит исходник
        v.rotate(90)
        qapp.processEvents()
        assert v.original.size() != v.image.size()
        w.edit_bar.compare_btn.pressed.emit()
        assert v.comparing_original
        assert not v.grab().isNull()
        w.edit_bar.compare_btn.released.emit()
        assert not v.comparing_original
    finally:
        monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Discard)
        w.close()


def _build_synthetic_exif_tiff(endian: str = "<", *, orientation: int = 6) -> bytes:
    """Собрать валидный TIFF-блок EXIF (IFD0 + ExifIFD + GPSIFD) без сторонних библиотек."""
    import struct

    magic_hdr = b"II" if endian == "<" else b"MM"

    def build_ifd(entries: list[tuple[int, int, bytes]], base_offset: int) -> bytes:
        # entries: (tag, dtype, raw_value_bytes)
        header_len = 2 + len(entries) * 12 + 4
        data_pos = base_offset + header_len
        ifd_parts = [struct.pack(f"{endian}H", len(entries))]
        extra_parts: list[bytes] = []
        type_sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8}
        for tag, dtype, raw in sorted(entries, key=lambda item: item[0]):
            count = len(raw) // type_sizes[dtype]
            if len(raw) <= 4:
                val_bytes = raw + b"\x00" * (4 - len(raw))
                ifd_parts.append(struct.pack(f"{endian}HHI", tag, dtype, count) + val_bytes)
            else:
                ifd_parts.append(struct.pack(f"{endian}HHII", tag, dtype, count, data_pos))
                extra_parts.append(raw)
                data_pos += len(raw)
        ifd_parts.append(struct.pack(f"{endian}I", 0))
        return b"".join(ifd_parts) + b"".join(extra_parts)

    def ascii_b(s: str) -> bytes:
        return s.encode("ascii") + b"\x00"

    def rat_b(num: int, den: int) -> bytes:
        return struct.pack(f"{endian}II", num, den)

    # IFD0 с двумя указателями-заглушками, затем пересчитываем смещения
    ifd0_base = 8
    base_ifd0_entries = [
        (0x010F, 2, ascii_b("Canon")),
        (0x0110, 2, ascii_b("Canon EOS R6")),
        (0x0112, 3, struct.pack(f"{endian}H", orientation)),
        (0x0131, 2, ascii_b("Silven Test")),
    ]
    exif_entries = [
        (0x829A, 5, rat_b(1, 250)),
        (0x829D, 5, rat_b(18, 10)),
        (0x8827, 3, struct.pack(f"{endian}H", 400)),
        (0x9003, 2, ascii_b("2026:07:15 18:42:10")),
        (0x920A, 5, rat_b(50, 1)),
        (0xA434, 2, ascii_b("RF 50mm F1.8 STM")),
    ]
    gps_entries = [
        (0x0001, 2, ascii_b("N")),
        (0x0002, 5, rat_b(55, 1) + rat_b(45, 1) + rat_b(2097, 100)),
        (0x0003, 2, ascii_b("E")),
        (0x0004, 5, rat_b(37, 1) + rat_b(37, 1) + rat_b(228, 100)),
        (0x0005, 1, b"\x00"),
        (0x0006, 5, rat_b(156, 1)),
    ]

    # Предварительный расчёт размера IFD0 (с учётом 2 тегов-указателей 0x8769 и 0x8825)
    dummy_ifd0 = build_ifd(
        base_ifd0_entries
        + [(0x8769, 4, struct.pack(f"{endian}I", 0)), (0x8825, 4, struct.pack(f"{endian}I", 0))],
        ifd0_base,
    )
    exif_off = ifd0_base + len(dummy_ifd0)
    exif_blob = build_ifd(exif_entries, exif_off)
    gps_off = exif_off + len(exif_blob)
    gps_blob = build_ifd(gps_entries, gps_off)
    real_ifd0 = build_ifd(
        base_ifd0_entries
        + [(0x8769, 4, struct.pack(f"{endian}I", exif_off)), (0x8825, 4, struct.pack(f"{endian}I", gps_off))],
        ifd0_base,
    )
    return magic_hdr + struct.pack(f"{endian}HI", 42, ifd0_base) + real_ifd0 + exif_blob + gps_blob


def test_photo_meta_exif_gps_parse_normalize_and_inject(qapp, tmp_path):
    """Фаза 5: парсинг EXIF/GPS из JPEG и WebP (LE/BE), нормализация Orientation=1, перенос и очистка."""
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage
    from silven import photo_meta

    img = QImage(160, 100, QImage.Format_RGB32)
    img.fill(QColor("#2c6b9e"))

    for endian in ("<", ">"):
        tiff = _build_synthetic_exif_tiff(endian, orientation=6)

        # JPEG с EXIF
        jbuf = QBuffer()
        jbuf.open(QIODevice.WriteOnly)
        assert img.save(jbuf, "JPEG", 90)
        raw_jpeg = bytes(jbuf.data())
        jbuf.close()

        jpeg_with_exif = photo_meta.inject_exif_jpeg(raw_jpeg, tiff, normalize_orientation=False)
        jpath = tmp_path / f"sample_{'le' if endian == '<' else 'be'}.jpg"
        jpath.write_bytes(jpeg_with_exif)
        assert not QImage(str(jpath)).isNull()

        meta_j = photo_meta.read_photo_meta(jpath, width=160, height=100, has_alpha=False)
        assert meta_j.format_name == "JPEG"
        assert meta_j.has_exif is True
        assert meta_j.camera_display == "Canon EOS R6"
        assert meta_j.lens_model == "RF 50mm F1.8 STM"
        assert meta_j.date_taken == "2026-07-15 18:42:10"
        assert meta_j.exposure_time == "1/250 s"
        assert meta_j.f_number == "f/1.8"
        assert meta_j.iso == "ISO 400"
        assert meta_j.focal_length == "50 mm"
        assert meta_j.orientation == 6
        assert meta_j.software == "Silven Test"
        assert meta_j.has_gps is True
        assert meta_j.gps_lat is not None and abs(meta_j.gps_lat - 55.755825) < 1e-4
        assert meta_j.gps_lon is not None and abs(meta_j.gps_lon - 37.617300) < 1e-4
        assert meta_j.gps_altitude == 156.0
        assert meta_j.aspect_ratio_text == "8:5"

        # Перенос с нормализацией Orientation = 1
        jpeg_norm = photo_meta.inject_exif_jpeg(raw_jpeg, tiff, normalize_orientation=True)
        jpath_norm = tmp_path / f"norm_{'le' if endian == '<' else 'be'}.jpg"
        jpath_norm.write_bytes(jpeg_norm)
        meta_norm = photo_meta.read_photo_meta(jpath_norm)
        assert meta_norm.orientation == 1
        assert meta_norm.camera_display == "Canon EOS R6"
        assert meta_norm.has_gps is True

        # Удаление EXIF из JPEG
        stripped = photo_meta.strip_exif_jpeg(jpeg_with_exif)
        jpath_clean = tmp_path / f"clean_{'le' if endian == '<' else 'be'}.jpg"
        jpath_clean.write_bytes(stripped)
        assert not QImage(str(jpath_clean)).isNull()
        assert photo_meta.extract_exif_bytes(jpath_clean) is None

        # WebP с EXIF и нормализацией Orientation = 1
        wbuf = QBuffer()
        wbuf.open(QIODevice.WriteOnly)
        assert img.save(wbuf, "WEBP", 90)
        raw_webp = bytes(wbuf.data())
        wbuf.close()

        webp_with_exif = photo_meta.inject_exif_webp(raw_webp, tiff, normalize_orientation=True)
        wpath = tmp_path / f"sample_{'le' if endian == '<' else 'be'}.webp"
        wpath.write_bytes(webp_with_exif)
        assert not QImage(str(wpath)).isNull()
        meta_w = photo_meta.read_photo_meta(wpath, width=160, height=100, has_alpha=False)
        assert meta_w.format_name == "WebP"
        assert meta_w.has_exif is True
        assert meta_w.orientation == 1
        assert meta_w.camera_display == "Canon EOS R6"
        assert meta_w.has_gps is True


def test_photo_info_dialog_and_f3_shortcut(photo_app, qapp, tmp_path, monkeypatch):
    """Фаза 5: открытие PhotoInfoDialog по F3, отображение EXIF/GPS и копирование сводки."""
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage, QKeyEvent
    from PySide6.QtWidgets import QDialog
    from silven import photo_meta
    from silven.photo.info_dialog import PhotoInfoDialog

    img = QImage(240, 180, QImage.Format_RGB32)
    img.fill(QColor("#335577"))
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    assert img.save(buf, "JPEG", 90)
    raw = bytes(buf.data())
    buf.close()

    path = tmp_path / "camera_shot.jpg"
    path.write_bytes(photo_meta.inject_exif_jpeg(raw, _build_synthetic_exif_tiff("<", orientation=1)))

    photo_app.open([path])
    w = photo_app.windows[0]
    try:
        v = w.view
        assert until(lambda: not v.image.isNull())
        assert w.bar.info.isEnabled()

        opened: list[PhotoInfoDialog] = []

        def fake_exec(self: PhotoInfoDialog):
            opened.append(self)
            self.copy_btn.click()
            # Повторное нажатие F3 закрывает диалог
            self.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_F3, Qt.NoModifier))
            return QDialog.Accepted

        monkeypatch.setattr(PhotoInfoDialog, "exec", fake_exec)
        assert v.handle_key("F3")
        assert len(opened) == 1
        dlg = opened[0]
        assert dlg.meta.camera_display == "Canon EOS R6"
        assert dlg.meta.has_gps is True
        clip = qapp.clipboard().text()
        assert "Canon EOS R6" in clip and "1/250 s" in clip and "GPS:" in clip
    finally:
        w.close()


def _make_noisy_image(w: int = 640, h: int = 480):
    import random
    from PySide6.QtGui import QImage

    rng = random.Random(42)
    raw = bytearray(w * h * 4)
    # Псевдослучайные блоки + градиент: хорошо сжимается с ростом quality и имеет реальный вес
    for y in range(h):
        row_off = y * w * 4
        for x in range(w):
            i = row_off + x * 4
            noise = rng.randint(0, 90)
            raw[i] = (x * 255 // w + noise) & 0xFF
            raw[i + 1] = (y * 255 // h + (noise >> 1)) & 0xFF
            raw[i + 2] = ((x ^ y) + noise) & 0xFF
            raw[i + 3] = 255
    img = QImage(bytes(raw), w, h, w * 4, QImage.Format_RGBA8888).copy()
    return img


def test_photo_export_engine_resize_target_size_and_exif(qapp, tmp_path):
    """Фаза 6: ресайз, форматы JPEG/WebP/PNG, бинарный поиск под target_size с downscale, очистка/перенос EXIF."""
    from PySide6.QtGui import QImage
    from silven import photo_meta
    from silven.photo.export_engine import (
        PhotoExportOptions,
        encode_photo,
        suggest_export_path,
        write_export_bytes,
    )

    img = _make_noisy_image(640, 480)
    tiff = _build_synthetic_exif_tiff("<", orientation=6)

    # 1. Ресайз + очистка EXIF по умолчанию
    res_strip = encode_photo(
        img,
        PhotoExportOptions(fmt="jpeg", width=320, height=240, mode="quality", quality=85, strip_metadata=True),
        source_exif=tiff,
    )
    assert (res_strip.width, res_strip.height) == (320, 240)
    assert res_strip.exif_preserved is False
    p_strip = tmp_path / "stripped.jpg"
    write_export_bytes(p_strip, res_strip.data)
    assert photo_meta.extract_exif_bytes(p_strip) is None
    loaded_strip = QImage(str(p_strip))
    assert (loaded_strip.width(), loaded_strip.height()) == (320, 240)

    # 2. Сохранение EXIF (JPEG и WebP) с принудительной нормализацией Orientation = 1
    for fmt, ext in (("jpeg", ".jpg"), ("webp", ".webp")):
        res_keep = encode_photo(
            img,
            PhotoExportOptions(fmt=fmt, width=320, height=240, mode="quality", quality=85, strip_metadata=False),
            source_exif=tiff,
        )
        assert res_keep.exif_preserved is True
        dst = tmp_path / f"kept{ext}"
        write_export_bytes(dst, res_keep.data)
        assert not QImage(str(dst)).isNull()
        meta = photo_meta.read_photo_meta(dst)
        assert meta.has_exif is True
        assert meta.orientation == 1
        assert meta.camera_display == "Canon EOS R6"
        assert meta.has_gps is True

    # 3. Подбор качества под целевой размер без downscale (JPEG и WebP)
    full_q95 = encode_photo(img, PhotoExportOptions(fmt="jpeg", mode="quality", quality=95))
    mid_target = max(25 * 1024, full_q95.size_bytes // 3)
    res_fit = encode_photo(
        img,
        PhotoExportOptions(fmt="jpeg", mode="target_size", target_bytes=mid_target),
    )
    assert res_fit.fits_target is True
    assert res_fit.size_bytes <= mid_target
    assert res_fit.quality is not None and res_fit.quality < 95

    # 4. Очень жёсткий лимит вызывает авто-downscale
    tiny_target = 12 * 1024
    res_down = encode_photo(
        img,
        PhotoExportOptions(fmt="jpeg", mode="target_size", target_bytes=tiny_target),
    )
    assert res_down.fits_target is True
    assert res_down.downscaled is True
    assert res_down.size_bytes <= tiny_target
    assert res_down.width < 640 and res_down.height < 480

    # 5. Автонумерация имени экспорта
    src = tmp_path / "photo.png"
    src.write_bytes(b"x")
    first = suggest_export_path(src, "webp")
    assert first.name == "photo_export.webp"
    first.write_bytes(b"y")
    second = suggest_export_path(src, "webp")
    assert second.name == "photo_export 2.webp"


def test_photo_export_dialog_ui_and_bug2_readonly_save_fallback(photo_app, qapp, tmp_path, monkeypatch):
    """Фаза 6: диалог Export Copy по Ctrl+Shift+S, замок пропорций, асинхронная оценка + Баг #2 fallback для read-only."""
    import tempfile as _tempfile
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage, QKeyEvent
    from PySide6.QtWidgets import QFileDialog
    from silven import photo_meta
    from silven.photo import file_ops as fo_mod
    from silven.photo.export_dialog import PhotoExportDialog

    img = _make_noisy_image(400, 200)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    assert img.save(buf, "JPEG", 92)
    raw = bytes(buf.data())
    buf.close()

    src_dir = tmp_path / "src_ro"
    src_dir.mkdir()
    src_path = src_dir / "shot.jpg"
    src_path.write_bytes(photo_meta.inject_exif_jpeg(raw, _build_synthetic_exif_tiff("<", orientation=1)))

    photo_app.open([src_path])
    w = photo_app.windows[0]
    try:
        v = w.view
        assert until(lambda: not v.image.isNull())

        # 1. Export Copy через диалог (Ctrl+Shift+S): проверка замка пропорций, WebP, EXIF strip и сохранения
        out_webp = tmp_path / "exported.webp"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(out_webp), ""))

        ran_dialog = []

        def fake_exec(self: PhotoExportDialog):
            ran_dialog.append(self)
            assert self.windowModality() == Qt.WindowModal
            # По умолчанию Remove metadata включён и видим (JPEG с EXIF), обе строки Compression видны сразу
            assert self.strip_meta_switch.isChecked() is True
            assert not self.strip_meta_switch.isHidden()
            self.show()
            qapp.processEvents()
            assert not self._quality_slider_row.isHidden()
            assert not self.target_slider.isHidden()
            assert until(lambda: self._cached_result is not None, timeout_ms=4000)

            # Подписи границ под File size строго в пределах ширины самого слайдера (не вылезают ни слева, ни справа)
            qapp.processEvents()
            assert self._target_min_lbl.text() and self._target_max_lbl.text()
            assert self._target_min_lbl.geometry().left() >= self.target_slider.geometry().left()
            assert self._target_max_lbl.geometry().right() <= self.target_slider.geometry().right()

            # Созависимость Quality -> File size: снижаем Quality 95 -> 30, File size синхронно падает
            self.quality_slider.setValue(95)
            self._schedule_estimate(immediate=True)
            assert until(lambda: self._cached_result is not None and self._cached_result.quality == 95, timeout_ms=4000)
            size_q95 = self.current_target_bytes()
            self.quality_slider.setValue(30)
            self._schedule_estimate(immediate=True)
            assert until(lambda: self._cached_result is not None and self._cached_result.quality == 30, timeout_ms=4000)
            size_q30 = self.current_target_bytes()
            assert size_q30 < size_q95

            # Созависимость File size -> Quality: задаём малый File size, Quality автоматически переезжает
            self.quality_slider.setValue(95)
            self._schedule_estimate(immediate=True)
            assert until(lambda: self._cached_result is not None and self._cached_result.quality == 95, timeout_ms=4000)
            self.target_slider.setValue(250)
            v_low = self.current_target_bytes()
            self._schedule_estimate(immediate=True)
            assert until(
                lambda: self._cached_result is not None
                and self._cached_opts is not None
                and self._cached_opts.mode == "target_size",
                timeout_ms=4000,
            )
            assert self._cached_result.quality is not None
            assert self.quality_slider.value() == self._cached_result.quality
            assert self.quality_val_lbl.text() == f"{self._cached_result.quality}%"
            assert self.quality_slider.value() < 95
            self.target_slider.setValue(900)
            v_high = self.current_target_bytes()
            assert v_low < v_high

            # Проверка, что MB-диапазон не обрезает значения < 10 MB до 10.0 MB
            self.target_unit.setCurrentText("MB")
            self.target_spin.setValue(1.5)
            assert abs(self.target_spin.value() - 1.5) < 1e-6

            # Hover по обоим слайдерам показывает плавающую пилюлю и прячет при уходе курсора
            self.quality_slider.value_hovered.emit(80.0, 72)
            assert self._slider_tip.isVisible() and self._slider_tip.text() == "72%"
            self.quality_slider.value_hovered.emit(-1.0, 72)
            assert self._slider_tip.isHidden()
            self.target_slider.value_hovered.emit(90.0, 500)
            assert self._slider_tip.isVisible() and ("KB" in self._slider_tip.text() or "MB" in self._slider_tip.text())
            self.target_slider.value_hovered.emit(-1.0, 500)
            assert self._slider_tip.isHidden()

            # В PNG скрыты слайдер качества и тумблер EXIF, а File size остаётся видимым
            self.fmt_buttons["png"].click()
            assert self._quality_slider_row.isHidden()
            assert not self.png_lossless_hint.isHidden()
            assert not self.target_slider.isHidden()
            assert self.strip_meta_switch.isHidden()

            # Esc в поле ввода снимает фокус, не закрывая диалог
            self.width_spin.setFocus()
            qapp.processEvents()
            self.width_spin.keyPressEvent(QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
            assert not self.width_spin.hasFocus()
            assert self.result() == 0
            # Замок пропорций: меняем ширину 400 -> 200, высота становится 100
            self.width_spin.setValue(200)
            assert self.height_spin.value() == 100
            self.fmt_buttons["webp"].click()
            assert not self._quality_slider_row.isHidden()
            assert until(lambda: self._cached_result is not None and self._cached_result.fmt == "webp", timeout_ms=4000)
            assert "200 × 100" in self.summary_lbl.text()
            self._do_export()
            return self.result()

        monkeypatch.setattr(PhotoExportDialog, "exec", fake_exec)
        assert v.handle_key("Ctrl+Shift+s")
        assert len(ran_dialog) == 1
        assert out_webp.is_file()
        saved_img = QImage(str(out_webp))
        assert (saved_img.width(), saved_img.height()) == (200, 100)
        assert photo_meta.extract_exif_bytes(out_webp) is None

        # 2. Баг #2: Save Copy при PermissionError в src.parent открывает fallback-диалог и сохраняет в другую папку
        fallback_dir = tmp_path / "writable_fallback"
        fallback_dir.mkdir()
        fallback_file = fallback_dir / "shot_rotated.jpg"
        real_mkstemp = _tempfile.mkstemp

        def guarded_mkstemp(*args, **kwargs):
            d = kwargs.get("dir")
            if d is not None and Path(d).resolve() == src_dir.resolve():
                raise PermissionError("Read-only directory")
            return real_mkstemp(*args, **kwargs)

        monkeypatch.setattr(fo_mod.tempfile, "mkstemp", guarded_mkstemp)
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_kw: (str(fallback_file), ""))
        v.rotate(90)
        assert w.save_copy(None, open_saved=True) is True
        assert fallback_file.is_file()
        assert until(lambda: v.path == fallback_file)

        # 3. AppleSlider: disabled не реагирует, show_value_hover эмитит и сбрасывается
        from PySide6.QtGui import QMouseEvent
        from silven.widgets.sliders import AppleSlider

        sl = AppleSlider()
        sl.setRange(0, 100)
        sl.setValue(50)
        sl.resize(200, 22)
        sl.show_value_hover = True
        hovered_events: list[tuple[float, int]] = []
        sl.value_hovered.connect(lambda x, val: hovered_events.append((x, val)))
        sl.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(100, 11), QPointF(100, 11), Qt.NoButton, Qt.NoButton, Qt.NoModifier))
        assert hovered_events and hovered_events[-1][0] >= 0 and 45 <= hovered_events[-1][1] <= 55
        sl.leaveEvent(QEvent(QEvent.Leave))
        assert hovered_events[-1][0] < 0
        sl.setEnabled(False)
        sl.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, QPointF(180, 11), QPointF(180, 11), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
        assert sl.value() == 50 and not sl._hover
        sl.deleteLater()

        # 4. Дочерние диалоги Silven используют Qt.WindowModal (не блокируют независимые окна)
        from silven.audio.saved_playlists_widgets import _ConfirmDialog, _NameDialog
        from silven.audio.tag_dialog import AudioTagDialog
        from silven.audiotags import AudioTags
        from silven.backup_dialog import BackupExportDialog
        from silven.photo.info_dialog import PhotoInfoDialog
        from silven.settings import Settings
        from silven.settings_ui import SettingsDialog
        from silven.window.insert_dialog import InsertLookDialog

        cfg = Settings()
        meta = photo_meta.read_photo_meta(src_path, width=400, height=200)
        dialogs = [
            PhotoInfoDialog(meta, cfg, parent=w),
            SettingsDialog(cfg, parent=w, mode="photo"),
            SettingsDialog(cfg, parent=None, mode="general"),
            BackupExportDialog(cfg, parent=w),
            AudioTagDialog(tmp_path / "t.mp3", AudioTags(), parent=w),
            _NameDialog("Rename", parent=w),
            _ConfirmDialog("Delete", "Sure?", parent=w),
            InsertLookDialog(w, "Insert", "Note", "fade", 0.5, "black"),
        ]
        try:
            for d in dialogs:
                assert d.windowModality() == Qt.WindowModal, type(d).__name__
        finally:
            for d in dialogs:
                d.deleteLater()
    finally:
        w.close()
