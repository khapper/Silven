from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QImage

from silven.photo.draw.shapes import LiveShape
from silven.photo.editor import PhotoEditor


def _image(size=100, color=Qt.white):
    image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    image.fill(color)
    return image


def test_paint_cursor_tracks_size_and_pan(qapp):
    from PySide6.QtGui import QPainter
    from silven.photo import PhotoView
    from silven.photo.interaction.tool_specs import PAINT_CURSOR_TOOLS

    v = PhotoView()
    v.resize(400, 400)
    v.image = _image()
    v.fit_view()
    v.interaction.hover_pos = QPointF(100, 100)

    def cursor_width():
        target = _image(200, Qt.transparent)
        with QPainter(target) as painter:
            v.canvas_painter._paint_tool_cursor(painter, v.camera.scale(), False)
        xs = [x for x in range(200) if target.pixelColor(x, 100).alpha()]
        return xs[-1] - xs[0] if xs else 0

    for tool in PAINT_CURSOR_TOOLS:
        v.set_tool(tool)
        if tool == "heal":
            v.regions.hover(QPointF(50, 50))
        assert v.cursor().shape() == Qt.BlankCursor
        for size in (12, 32):
            v.set_brush_size(size)
            assert abs(cursor_width() - size * v.camera.scale()) <= 3
    v.set_tool("heal")
    v.regions.press(QPointF(50, 50))
    assert abs(cursor_width() - v.regions.heal_path().boundingRect().width() * v.camera.scale()) <= 3
    v.undo_edit()
    assert v.handle_key("SPACE")
    assert v.cursor().shape() == Qt.OpenHandCursor and not cursor_width()
    v.interaction.end_space_pan()
    assert cursor_width()
    v.set_tool("fill")
    assert not cursor_width() and v.cursor().shape() == Qt.CrossCursor
    v.deleteLater()


def test_quick_picker_takes_priority_over_fill(qapp):
    from PySide6.QtTest import QTest
    from silven.photo import PhotoView

    v = PhotoView()
    v.image = _image(color=Qt.green)
    v.fit_view()
    for tool in ("fill", "magic_recolor"):
        v.set_tool(tool)
        QTest.mouseClick(v, Qt.LeftButton, Qt.AltModifier, v.rect().center())
        assert v.editor.brush_color == Qt.green
        assert not v.regions.has_pending_edit() and not v.editor.can_undo()
    v.deleteLater()


def test_wand_undo_and_switch_to_paint(qapp):
    from conftest import until
    from silven.photo import PhotoView

    v = PhotoView()
    v.image = _image()
    v.fit_view()
    v.set_tool("magic_wand")
    r = v.regions
    for _ in range(2):
        r.press(QPointF(5, 5))
        assert until(lambda: not r.selection.isEmpty())
        assert v.undo_edit()
        assert r.selection.isEmpty() and r.seed is None and not v.can_undo_edit()
    r.press(QPointF(5, 5))
    assert until(lambda: not r.selection.isEmpty())
    v.set_tool("fill")
    r.set_tolerance(75)
    assert r.seed is None and not r._color_timer.isActive()
    selection = r.selection
    center = v.camera.to_screen(QPointF(50, 50))
    for tool in ("eraser", "brush"):
        v.set_tool(tool)
        if tool == "eraser":
            v.interaction.strokes.begin_erase(center, Qt.NoModifier)
        else:
            v.interaction.strokes.begin_draw(center)
        v.interaction.finish_stroke()
        assert v.image != _image()
        assert v.undo_edit() and v.image == _image() and r.selection == selection
        assert v.redo_edit() and v.image != _image() and r.selection == selection
        assert v.undo_edit()
    v.deleteLater()


def test_copy_moved_selection_after_eraser(qapp):
    from silven.photo import PhotoView

    v = PhotoView()
    v.resize(400, 400)
    v.image = _image()
    v.fit_view()
    v.set_tool("rectangle")
    r = v.regions
    r.press(QPointF(10, 10))
    r.release(QPointF(50, 50))
    r.press(QPointF(30, 30))
    r.move(QPointF(60, 60))
    r.release(QPointF(60, 60))
    assert r.copy_selection().pixelColor(20, 20).alpha() == 255
    v.set_tool("eraser")
    v.set_brush_size(12)
    v.interaction.strokes.begin_erase(v.camera.to_screen(QPointF(60, 60)), Qt.NoModifier)
    v.interaction.finish_stroke()
    assert r.copy_selection().pixelColor(20, 20).alpha() == 0
    assert v.undo_edit() and r.copy_selection().pixelColor(20, 20).alpha() == 255
    v.deleteLater()


def test_crop_layer_and_repeated_tool_selection(qapp):
    from silven.photo import PhotoView

    v = PhotoView()
    v.image = _image()
    assert v.add_overlay_image(_image(30))
    v.set_active_layer("base")
    v.set_tool("rectangle")
    v.regions.select_all()
    v.set_active_layer("base")
    assert not v.regions.selection.isEmpty()
    v.start_crop()
    v.crop_rect = QRectF(5, 5, 50, 50)
    v.start_crop()
    assert v.crop_rect == QRectF(5, 5, 50, 50)
    assert v.undo_edit() and not v.regions.selection.isEmpty()
    v.set_tool("move")
    assert v.regions.selection.isEmpty() and v.editor.active_layer == "overlay"
    v.start_crop()
    v.set_active_layer("base")
    assert not v.cropping and v.active_tool != "crop"
    v.deleteLater()


def test_angle_reset_keeps_new_annotation_dirty(qapp):
    base = _image()
    editor = PhotoEditor()
    editor.set_active_angle(20, base)
    editor.change_annotation(LiveShape("rect", QPointF(40, 40), QPointF(70, 70)), base)
    editor.set_active_angle(0, base)
    assert editor.flatten(base) != base
    assert editor.base_dirty and editor.dirty
    assert editor.undo()
    editor.set_active_angle(0, base)
    assert not editor.dirty


def test_scaled_overlay_crop_preserves_gradient(qapp):
    base = _image()
    layer = _image(2, Qt.red)
    for y in range(2):
        layer.setPixelColor(1, y, Qt.blue)
    editor = PhotoEditor()
    editor.add_overlay(layer, base)
    editor.overlay.rect = QRectF(base.rect())
    before = editor.flatten(base)
    crop = QRect(40, 0, 60, 100)
    assert editor.crop_active(crop, base)[0]
    after = editor.flatten(base)
    assert after.pixelColor(39, 50) == Qt.white
    # Qt округляет интерполяцию при смещении начала отрисовки.
    for y in range(crop.height()):
        for x in range(crop.left(), crop.right() + 1):
            old = before.pixelColor(x, y).getRgb()
            new = after.pixelColor(x, y).getRgb()
            assert max(abs(a - b) for a, b in zip(old, new)) <= 1, (x, y)


def test_canvas_crop_keeps_one_pixel_of_overlay(qapp):
    base = _image()
    editor = PhotoEditor()
    editor.add_overlay(_image(50, Qt.red), base)
    editor.overlay.rect = QRectF(0, 0, 50, 50)
    editor.active_layer = "base"
    assert editor.crop_active(QRect(49, 0, 51, 100), base)[0]
    assert editor.overlay is not None
    result = editor.flatten(base)
    assert result.pixelColor(0, 20) == Qt.red
    assert result.pixelColor(1, 20) == Qt.white


def test_rejected_crop_preserves_redo(qapp):
    base = _image()
    editor = PhotoEditor()
    assert editor.crop_active(QRect(0, 0, 30, 40), base)[0]
    assert editor.undo()
    assert not editor.crop_active(QRect(99, 0, 20, 20), base)[0]
    assert editor.redo()
    assert editor.current_base(base).rect() == QRect(0, 0, 30, 40)
