"""Контрактные тесты композитной архитектуры и портов PhotoWindow и PhotoView (silven/photo/)."""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from PySide6.QtCore import QPointF, QRect, QRectF
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QWidget

from silven.photo.annotations import PhotoAnnotationController
from silven.photo.app import PhotoApp
from silven.photo.bar_autohide import BarAutohideController
from silven.photo.camera import PhotoCamera
from silven.photo.canvas_painter import PhotoCanvasPainter
from silven.photo.display_modes import DisplayModeController
from silven.photo.file_ops import PhotoFileOpsController
from silven.photo.interaction import PhotoInteractionController
from silven.photo.menu_shortcuts import PhotoMenuController
from silven.photo.ports import (
    BarAutohideHost,
    DisplayModeHost,
    PhotoAnnotationHost,
    PhotoCameraHost,
    PhotoCanvasPaintHost,
    PhotoFileOpsHost,
    PhotoInteractionHost,
    PhotoMenuHost,
    RegionViewHost,
)
from silven.photo.view import PhotoView
from silven.photo.window import PhotoWindow

PHOTO_WINDOW_PORTS = (
    BarAutohideHost,
    DisplayModeHost,
    PhotoFileOpsHost,
    PhotoMenuHost,
)

PHOTO_VIEW_PORTS = (
    PhotoCameraHost,
    PhotoAnnotationHost,
    PhotoCanvasPaintHost,
    PhotoInteractionHost,
    RegionViewHost,
)


def _assert_satisfies_ports(obj, ports) -> None:
    for port in ports:
        assert inspect.isclass(port)
        for name in port.__annotations__:
            assert hasattr(obj, name), f"Missing {port.__name__} field: {name}"
        for name, val in vars(port).items():
            if name.startswith("__") or name == "_is_protocol":
                continue
            if callable(val) or isinstance(val, (staticmethod, classmethod, property)):
                assert hasattr(obj, name), f"Missing {port.__name__} member: {name}"


def test_photowindow_and_photoview_composition_and_ports(qapp):
    """PhotoWindow и PhotoView собираются композицией и удовлетворяют всем портам silven/photo/ports.py."""
    assert PhotoWindow.__bases__ == (QWidget,)
    assert PhotoView.__bases__ == (QWidget,)

    app = PhotoApp()
    w = PhotoWindow(app)
    try:
        assert isinstance(w.bar_autohide, BarAutohideController)
        assert isinstance(w.display_modes, DisplayModeController)
        assert isinstance(w.file_ops, PhotoFileOpsController)
        assert isinstance(w.menu_shortcuts, PhotoMenuController)
        _assert_satisfies_ports(w, PHOTO_WINDOW_PORTS)

        v = w.view
        assert isinstance(v.camera, PhotoCamera)
        assert isinstance(v.annotations, PhotoAnnotationController)
        assert isinstance(v.canvas_painter, PhotoCanvasPainter)
        assert isinstance(v.interaction, PhotoInteractionController)
        _assert_satisfies_ports(v, PHOTO_VIEW_PORTS)
    finally:
        w._closing = True
        w.view.release_memory()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_photo_menu_controller_routes_shortcuts_through_port_only():
    """PhotoMenuController маршрутизирует горячие клавиши через узкий порт PhotoMenuHost."""
    calls: list[str] = []
    host = SimpleNamespace(
        cfg=SimpleNamespace(photo_panel_alpha=0.88),
        view=SimpleNamespace(
            step=lambda d: calls.append(f"step:{d}"),
            go_to=lambda i: calls.append(f"go_to:{i}"),
            files=["a", "b"],
            zoom=1.0,
            zoom_at=lambda f: calls.append(f"zoom:{f}"),
            reset_zoom=lambda: calls.append("reset_zoom"),
            toggle_editor=lambda: calls.append("toggle_editor"),
            rotate=lambda deg: calls.append(f"rotate:{deg}"),
            start_crop=lambda: calls.append("crop"),
            active_tool="view",
            editor=SimpleNamespace(last_draw_tool="brush", last_shape_tool="shape_arrow"),
            set_tool=lambda t: calls.append(f"tool:{t}"),
            swap_brush_colors=lambda: calls.append("swap"),
            step_tool_size=lambda d: calls.append(f"size:{d}"),
            undo_edit=lambda: calls.append("undo"),
            redo_edit=lambda: calls.append("redo"),
            copy_image=lambda **_kw: calls.append("copy"),
        ),
        viewer=SimpleNamespace(open_dialog=lambda _w: calls.append("open")),
        on_top=False,
        display_modes=SimpleNamespace(
            exit_pure_mode=lambda: calls.append("exit_pure"),
            toggle_pure_mode=lambda: calls.append("pure"),
            toggle_fullscreen=lambda: calls.append("fs"),
            is_pure_mode=lambda: False,
            exit_fullscreen=lambda: calls.append("exit_fs"),
        ),
        file_ops=SimpleNamespace(
            choose_overlay_file=lambda: calls.append("overlay_file"),
            paste_overlay=lambda: calls.append("paste_layer"),
            save_copy=lambda _r: calls.append("save"),
            export_copy=lambda: calls.append("export"),
            delete_current_photo=lambda: calls.append("delete"),
        ),
        as_widget=lambda: None,
        display_window=lambda: None,
        isFullScreen=lambda: False,
        toggle_on_top=lambda: calls.append("on_top"),
        open_settings=lambda **_kw: calls.append("settings"),
        open_info=lambda: calls.append("info"),
        show_keys=lambda: calls.append("help"),
        close=lambda: calls.append("close") or True,
    )
    ctrl = PhotoMenuController(host)
    ctrl.reload_bindings({"next_file": ["RIGHT"], "on_top": ["t"], "zoom_in": ["="]})
    assert ctrl.has_shortcut("RIGHT")
    assert ctrl.run_shortcut("RIGHT") is True
    assert ctrl.run_shortcut("t", is_repeat=True) is True  # repeat игнорируется для non-repeat action
    assert ctrl.run_shortcut("t", is_repeat=False) is True
    assert ctrl.run_shortcut("Shift+=") is True  # alias -> '='
    assert calls == ["step:1", "on_top", "zoom:1.25"]


def test_photo_camera_coordinate_roundtrip_and_zoom_through_port():
    """PhotoCamera работает изолированно через PhotoCameraHost без создания PhotoView."""
    events: list[str] = []
    img = QImage(400, 200, QImage.Format_RGB32)
    host = SimpleNamespace(
        image=img,
        annotations=SimpleNamespace(sync_overlay_widgets=lambda: events.append("sync")),
        interaction=SimpleNamespace(sync_pan_after_zoom=lambda _a, _c: events.append("pan_sync")),
        as_widget=lambda: None,
        content_rect=lambda: QRectF(0, 0, 400, 200),
        is_pure_window=lambda: False,
        bottom_ui_height=lambda: 0.0,
        last_drawn_rect=lambda: QRect(),
        show_hint=lambda text="": events.append(f"hint:{text}"),
        emit_changed=lambda: events.append("changed"),
        width=lambda: 800,
        height=lambda: 600,
        rect=lambda: QRect(0, 0, 800, 600),
        devicePixelRatioF=lambda: 1.0,
        mapToGlobal=lambda p: p,
        update=lambda *_a: events.append("update"),
    )
    cam = PhotoCamera(host)
    cam.fit_view()
    assert cam.zoom == 1.0
    assert cam.center == QPointF(200.0, 100.0)
    pt = QPointF(123.5, 77.25)
    assert cam.to_image(cam.to_screen(pt)) == pt

    anchor = QPointF(450.0, 320.0)
    before = cam.to_image(anchor)
    cam.zoom_at(2.0, anchor)
    assert cam.zoom == 2.0 and cam.fit is False
    after = cam.to_image(anchor)
    assert abs(before.x() - after.x()) < 1e-6 and abs(before.y() - after.y()) < 1e-6
    assert "pan_sync" in events and "changed" in events


def test_photo_edit_bar_dropdown_menus_open_through_window_create_menu(qapp, monkeypatch):
    """Выпадающие меню PhotoEditBar (кисти, фигуры, ластик, выделение, шрифт, фон текста) открываются без ошибок."""
    from silven.widgets import RoundMenu

    opened: list[int] = []
    monkeypatch.setattr(RoundMenu, "exec", lambda self, *_a: opened.append(len(self.actions())) or None)

    app = PhotoApp()
    w = PhotoWindow(app)
    try:
        eb = w.edit_bar
        eb._draw_menu()
        eb._shape_menu()
        eb._eraser_menu()
        eb._selection_menu()
        eb._font_menu()
        eb._text_bg_menu()
        assert len(opened) == 6
        assert all(count > 0 for count in opened)
    finally:
        w._closing = True
        w.view.release_memory()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_photo_edit_bar_palette_color_updates_swatch_without_private_prev_bug(qapp):
    """Выбор цвета из палитры корректно обновляет свотч без AttributeError на _prev."""
    from PySide6.QtGui import QColor

    app = PhotoApp()
    w = PhotoWindow(app)
    try:
        eb = w.edit_bar
        received: list[QColor] = []
        eb.brush_color_changed.connect(lambda c: received.append(QColor(c)))
        new_color = QColor("#33cc66")
        eb._on_palette_color(new_color)
        assert received and received[-1] == new_color
        assert eb.swatch_btn._color == new_color
    finally:
        w._closing = True
        w.view.release_memory()
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_photo_editor_flatten_with_annotation_does_not_mutate_history_or_layers(qapp):
    """flatten_with_annotation композитит временную аннотацию без copy(editor) и мутации _undo/_redo."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor

    from silven.photo.draw import LiveShape
    from silven.photo.editor import PhotoEditor

    base = QImage(40, 40, QImage.Format_ARGB32_Premultiplied)
    base.fill(QColor(20, 30, 40, 255))
    ed = PhotoEditor()
    ed.ensure_base(base)
    shape = LiveShape("shape_rect", QPointF(4, 4), QPointF(30, 30), mode="fill", stroke_width=4.0, color=QColor(255, 0, 0, 255))

    out = ed.flatten_with_annotation(base, shape)
    assert not out.isNull()
    assert out.pixelColor(15, 15) == QColor(255, 0, 0, 255)
    assert not ed.annotations
    assert ed._undo == []
    assert ed._redo == []
    assert ed.dirty is False
    assert ed.base_image is not None and ed.base_image.pixelColor(15, 15) == QColor(20, 30, 40, 255)

    # Проверка также для активного overlay-слоя
    ov = QImage(20, 20, QImage.Format_ARGB32_Premultiplied)
    ov.fill(Qt.transparent)
    assert ed.add_overlay(ov, base)
    undo_len = len(ed._undo)
    out_ov = ed.flatten_with_annotation(base, shape)
    assert not out_ov.isNull()
    assert len(ed._undo) == undo_len
    assert ed.overlay is not None and not ed.overlay.annotations


def test_transform_hover_cursor_does_not_monkey_patch_widget(qapp):
    """hover_cursor('rotate') кэширует курсор на уровне модуля, не вешая _rotate_cursor на виджет."""
    from silven.photo.transform import hover_cursor

    w = QWidget()
    try:
        hover_cursor(w, "rotate")
        assert not hasattr(w, "_rotate_cursor")
    finally:
        w.deleteLater()
        qapp.processEvents()


def test_region_tools_works_through_port_and_workers_can_restart_after_shutdown(qapp):
    """RegionTools работает через узкий порт RegionViewHost, а пул потоков переживает shutdown_workers."""
    from silven.photo.editor import PhotoEditor
    from silven.photo.regions import ColorAreaTool, LassoSelectionTool, RegionTools, SelectionState, shutdown_workers
    from silven.photo.regions.worker import _get_workers

    events: list[str] = []
    img = QImage(32, 32, QImage.Format_ARGB32_Premultiplied)
    img.fill(0xFF102030)
    ed = PhotoEditor()
    ed.ensure_base(img)
    widget = QWidget()
    host = SimpleNamespace(
        image=img,
        editor=ed,
        camera=SimpleNamespace(scale=lambda: 1.0),
        as_widget=lambda: widget,
        magnetic_lasso_hint=lambda: "custom-hint",
        apply_region_result=lambda res, *, region_state=None: events.append("apply"),
        show_hint=lambda text="": events.append(f"hint:{text}"),
        emit_changed=lambda: events.append("changed"),
        update=lambda *_a: events.append("update"),
    )
    try:
        tools = RegionTools(host)
        assert isinstance(tools.state, SelectionState)
        assert isinstance(tools.color_tool, ColorAreaTool)
        assert isinstance(tools.lasso_tool, LassoSelectionTool)
        tools.select_all()
        assert not tools.selection.isEmpty()
        assert "changed" in events and "update" in events
        assert tools.has_active_job() is False

        pool1 = _get_workers()
        shutdown_workers(wait=True)
        pool2 = _get_workers()
        assert pool2 is not pool1
        assert pool2.submit(lambda: 42).result(timeout=2.0) == 42
    finally:
        widget.deleteLater()
        qapp.processEvents()


def test_interaction_package_composition_and_tool_specs_completeness(qapp):
    """PhotoInteractionController собирается из Crop/Stroke/LayerTransform и TOOL_SPECS покрывает все инструменты."""
    from PySide6.QtCore import Qt

    from silven.photo.draw import DRAW_TOOLS, SHAPE_TOOLS
    from silven.photo.interaction import (
        TOOL_SPECS,
        CropController,
        LayerTransformController,
        StrokeController,
    )
    from silven.photo.interaction.tool_specs import apply_tool_cursor
    from silven.photo_algorithms import REGION_TOOLS

    expected_tools = {
        "view", "move", "crop", "eraser", "restore", "text", "eyedropper",
        *DRAW_TOOLS, *SHAPE_TOOLS, *REGION_TOOLS,
    }
    assert expected_tools.issubset(TOOL_SPECS.keys())

    cursors: list[object] = []
    fake_host = SimpleNamespace(
        setCursor=lambda c: cursors.append(c),
        unsetCursor=lambda: cursors.append(None),
    )
    apply_tool_cursor(fake_host, "brush")
    apply_tool_cursor(fake_host, "brush", space_pan=True)
    apply_tool_cursor(fake_host, "brush", quick_pick=True)
    apply_tool_cursor(fake_host, "view", cropping=True)
    apply_tool_cursor(fake_host, "view")
    assert cursors == [Qt.BlankCursor, Qt.OpenHandCursor, Qt.CrossCursor, Qt.CrossCursor, None]

    v = PhotoView()
    try:
        assert isinstance(v.interaction.crop, CropController)
        assert isinstance(v.interaction.strokes, StrokeController)
        assert isinstance(v.interaction.transform, LayerTransformController)
    finally:
        v.release_memory()
        v.close()
        v.deleteLater()
        qapp.processEvents()


def test_flood_fill_and_recolor_region_algorithms(qapp):
    """flood_fill (включая прозрачный seed и clip_path) и recolor_region (color vs flat)."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QColor, QPainterPath

    from silven.photo_algorithms.edges import flood_fill, recolor_region

    # 1. Прозрачный seed + clip_path
    img = QImage(40, 40, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    clip = QPainterPath()
    clip.addRect(QRectF(5, 5, 20, 20))
    filled = flood_fill(img, QPoint(10, 10), QColor(20, 180, 90), 20, opacity=1.0, contiguous=True, clip_path=clip)
    assert not filled.isNull()
    assert filled.pixelColor(10, 10) == QColor(20, 180, 90, 255)
    assert filled.pixelColor(2, 2).alpha() == 0  # вне clip_path не тронуто

    # 2. Magic Recolor: Keep Light сохраняет разницу яркости, Flat заменяет ровно
    grad = QImage(40, 20, QImage.Format_ARGB32_Premultiplied)
    for y in range(20):
        for x in range(40):
            # Два оттенка красного (светлее и темнее), оба в пределах tolerance
            grad.setPixelColor(x, y, QColor(220, 60, 60, 255) if x < 20 else QColor(170, 40, 40, 255))
    recolored_color = recolor_region(grad, QPoint(10, 10), QColor(40, 100, 230), 60, mode="color")
    assert not recolored_color.isNull()
    c_light = recolored_color.pixelColor(10, 10)
    c_dark = recolored_color.pixelColor(30, 10)
    assert c_light.blue() > c_light.red()
    assert c_light.lightness() > c_dark.lightness()  # тени/блики сохранены

    recolored_flat = recolor_region(grad, QPoint(10, 10), QColor(40, 100, 230), 60, mode="flat")
    assert recolored_flat.pixelColor(10, 10) == QColor(40, 100, 230, 255)
    assert recolored_flat.pixelColor(30, 10) == QColor(40, 100, 230, 255)


def test_selection_lifecycle_vertex_editing_and_fill_selection(qapp):
    """Выделение и черновик точек переживают смену инструмента, вершины двигаются после замыкания, Fill заливает."""
    from PySide6.QtGui import QColor

    v = PhotoView()
    try:
        v.image = QImage(80, 80, QImage.Format_ARGB32_Premultiplied)
        v.image.fill(QColor(30, 30, 40, 255))
        v.set_tool("polygon")

        # 2 точки + случайное переключение на кисть -> возврат на polygon восстанавливает черновик
        v.regions.press(QPointF(10, 10))
        v.regions.press(QPointF(50, 10))
        assert v.regions.stroke is not None and len(v.regions.stroke) == 2
        v.set_tool("brush")
        assert v.regions.stroke is None
        v.set_tool("polygon")
        assert v.regions.stroke is not None and len(v.regions.stroke) == 2

        # Добавляем 3-ю точку и замыкаем; переключение на brush сохраняет выделение
        v.regions.press(QPointF(50, 50))
        v.regions.finish_polygon()
        assert not v.regions.selection.isEmpty()
        assert v.regions.can_edit_vertices() is True
        v.set_tool("brush")
        assert not v.regions.selection.isEmpty()  # не сброшено!

        # Возвращаемся в polygon и двигаем вершину 0 с (10, 10) на (20, 20)
        v.set_tool("polygon")
        assert v.regions.can_edit_vertices() is True
        v.regions.press(QPointF(10, 10))
        v.regions.move(QPointF(20, 20))
        v.regions.release(QPointF(20, 20))
        assert v.regions.editable_anchors()[0] == QPointF(20, 20)
        assert not v.regions.selection.contains(QPointF(12, 12))

        # Заливка выделенной области сохраняет само выделение и меняет пиксели внутри
        v.set_brush_color(QColor(250, 200, 10))
        assert v.regions.fill_selection() is True
        assert not v.regions.selection.isEmpty()
        assert v.image.pixelColor(45, 35) == QColor(250, 200, 10, 255)
        assert v.image.pixelColor(5, 5) == QColor(30, 30, 40, 255)

        # Undo после заливки откатывает заливку, сохраняя выделение (не размыкает контур в другом инструменте)
        v.set_tool("fill")
        assert v.undo_edit() is True
        assert v.image.pixelColor(45, 35) == QColor(30, 30, 40, 255)
        assert not v.regions.selection.isEmpty()
        assert v.regions.stroke is None
        v.regions.hover(QPointF(30, 30))  # без IndexError
    finally:
        v.release_memory()
        v.close()
        v.deleteLater()
        qapp.processEvents()


def test_smart_rasterize_overlapping_annotations_and_undo(qapp):
    """Рисование поверх одной аннотации впекает только её, вторая остаётся векторной, а Ctrl+Z возвращает вектор."""
    from PySide6.QtGui import QColor

    from silven.photo.draw import LiveShape
    from silven.photo.editor import PhotoEditor

    base = QImage(100, 100, QImage.Format_ARGB32_Premultiplied)
    base.fill(QColor(20, 20, 20, 255))
    ed = PhotoEditor()
    ed.ensure_base(base)
    s1 = LiveShape("shape_rect", QPointF(10, 10), QPointF(30, 30), mode="fill", stroke_width=2.0, color=QColor(255, 0, 0))
    s2 = LiveShape("shape_rect", QPointF(70, 70), QPointF(90, 90), mode="fill", stroke_width=2.0, color=QColor(0, 255, 0))
    ed.change_annotation(s1, base)
    ed.change_annotation(s2, base)
    assert len(ed.annotations) == 2

    # Мазок задевает только s1 (10..30), не касаясь s2 (70..90)
    ed.brush_color = QColor(0, 0, 255)
    ed.brush_size = 8
    ed.begin_brush_stroke(base, kind="brush")
    assert ed.rasterize_overlapping_annotations(QRectF(15, 15, 10, 10), base) is True
    ed.brush_segment(QPointF(20, 20), QPointF(22, 22), base, kind="brush")
    ed.commit_brush_stroke(base)

    assert len(ed.annotations) == 1  # s1 впечена, s2 осталась векторной
    assert ed.annotations[0].color == QColor(0, 255, 0)
    assert ed.base_image.pixelColor(20, 20) == QColor(0, 0, 255, 255)  # кисть легла ПОВЕРХ s1
    assert ed.base_image.pixelColor(12, 12) == QColor(255, 0, 0, 255)  # сама s1 впечена в пиксели

    # Одно нажатие Undo откатывает мазок и возвращает s1 обратно в вектор
    assert ed.undo() is True
    assert len(ed.annotations) == 2
    assert ed.base_image.pixelColor(12, 12) == QColor(20, 20, 20, 255)


def test_trace_edges_2d_live_wire_follows_convex_arc(qapp):
    """2D live-wire (closed=False) обтекает выпуклую дугу объекта, а не режет по прямой хорде."""
    from threading import Event
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter, QPen

    from silven.photo_algorithms.edges import trace_edges

    # Рисуем тёмный диск радиуса 60 на белом фоне с внутренней тёмной канавкой
    img = QImage(180, 180, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.white)
    with QPainter(img) as p:
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setBrush(QColor(90, 55, 30))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(90, 90), 60, 60)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(45, 25, 10), 2))
        p.drawEllipse(QPointF(90, 90), 42, 42)

    # Две точки на внешней окружности (угол 0° и 90°): хорда проходит в ~17px от дуги
    start = QPointF(150, 90)
    end = QPointF(90, 150)
    path = trace_edges(img, (start, end), 28, cancel=Event(), closed=False)
    assert not path.isEmpty()
    # Середина пути (t=0.5) должна лежать на внешней окружности R≈60 (около (132.4, 132.4)), а не на хорде (120, 120)
    mid = path.pointAtPercent(0.5)
    dist_from_center = ((mid.x() - 90.0) ** 2 + (mid.y() - 90.0) ** 2) ** 0.5
    assert 55.0 <= dist_from_center <= 64.0, f"Expected mid near R=60, got R={dist_from_center:.1f} at {mid}"


def test_photo_settings_reach_each_window_once(qapp, monkeypatch):
    from silven import shortcuts

    app = PhotoApp()
    calls = []
    bindings = {"open": ["Ctrl+O"]}
    monkeypatch.setattr(shortcuts, "load", lambda *, mode: bindings if mode == "photo" else None)

    def window(name):
        return SimpleNamespace(
            cfg=SimpleNamespace(photo_sort="name"),
            sync_folder_and_shortcuts=lambda keys, order: calls.append((name, keys, order)),
        )

    source, other = window("source"), window("other")
    app.windows = [other]
    for registered in (False, True):
        if registered:
            app.windows.append(source)
        app.sync_photo_settings(source)
        assert calls == [("source", bindings, "name"), ("other", bindings, "name")]
        calls.clear()
