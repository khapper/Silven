"""Холст просмотра и интерактивного редактирования фото (PhotoView) с композицией подсистем."""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Protocol

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QTransform
from PySide6.QtWidgets import QApplication, QWidget

from .draw import DRAW_TOOLS
from ..settings import Settings
from .annotations import PhotoAnnotationController
from .camera import PhotoCamera
from .canvas_painter import PhotoCanvasPainter
from .interaction import PhotoInteractionController
from .loader import _content_bounds, _Prefetcher, folder_photos

if TYPE_CHECKING:
    class PhotoViewContainer(Protocol):
        def is_pure_window(self) -> bool: ...
        def bottom_overlay_height(self) -> float: ...
        def view_paint_options(self) -> tuple[bool, bool, float | None]: ...

    class PhotoViewOwner(PhotoViewContainer, Protocol):
        cfg: Settings

        def photo_bindings(self) -> dict[str, list[str]]: ...
        def has_photo_shortcut(self, token: str) -> bool: ...
        def run_photo_shortcut(self, token: str, *, is_repeat: bool = False) -> bool: ...


class PhotoView(QWidget):
    changed = Signal()               # сменилось фото / масштаб / поворот — обновить панель
    crop_finished = Signal(QRect)    # рамка обрезки в пикселях (уже повёрнутой) картинки
    _prefetch_ready = Signal(int, object, str, object)

    MIN_ZOOM = PhotoCamera.MIN_ZOOM
    MAX_ZOOM = PhotoCamera.MAX_ZOOM

    def __init__(
        self,
        parent=None,
        *,
        owner: PhotoViewOwner | None = None,
        confirm_leave: Callable[[], bool] | None = None,
    ):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._owner = owner
        self._fallback_cfg: Settings | None = None
        self._confirm_leave = confirm_leave
        self.setFocusPolicy(Qt.StrongFocus)
        self.path: Path | None = None
        self.original = QImage()     # как в файле (с учётом EXIF)
        self.image = QImage()        # с учётом поворота
        self._content_rect = QRectF()
        self.rotation = 0
        self.files: list[Path] = []
        self.index = 0
        self._last_drawn_rect = QRect()
        self._error = ""
        self._hint_text = ""
        self._hint_timer = QTimer(self, singleShot=True, interval=1600)
        self._hint_timer.timeout.connect(self._on_hint_timeout)
        self._prefetch = _Prefetcher()
        self._load_id = 0
        self._source_key: tuple | None = None
        self._prefetch_ready.connect(self._on_prefetch_ready, Qt.QueuedConnection)
        # Уменьшенные копии (½, ¼, ⅛ …) для показа «по окну»: рисовать огромный снимок
        # со сглаживанием на каждом кадре дорого, а с копии близкого размера — быстро.
        self._mips: list[QImage] = []
        self._mip_key = None
        self._editor = None
        self._regions = None

        # Композиция подсистем (порты объявлены в silven/photo/ports.py)
        self.camera = PhotoCamera(self)
        self.annotations = PhotoAnnotationController(self)
        self.interaction = PhotoInteractionController(self)
        self.canvas_painter = PhotoCanvasPainter(self)

    # --- публичные свойства камеры и кропа (делегаты) -----------------------------
    @property
    def zoom(self) -> float:
        return self.camera.zoom

    @zoom.setter
    def zoom(self, value: float) -> None:
        self.camera.zoom = value

    @property
    def fit(self) -> bool:
        return self.camera.fit

    @fit.setter
    def fit(self, value: bool) -> None:
        self.camera.fit = value

    @property
    def center(self) -> QPointF:
        return self.camera.center

    @center.setter
    def center(self, value: QPointF) -> None:
        self.camera.center = value

    @property
    def screen_fit(self) -> str | None:
        return self.camera.screen_fit

    @screen_fit.setter
    def screen_fit(self, value: str | None) -> None:
        self.camera.screen_fit = value

    @property
    def cropping(self) -> bool:
        return self.interaction.cropping

    @cropping.setter
    def cropping(self, value: bool) -> None:
        self.interaction.cropping = value

    @property
    def crop_rect(self) -> QRectF | None:
        return self.interaction.crop_rect

    @crop_rect.setter
    def crop_rect(self, value: QRectF | None) -> None:
        self.interaction.crop_rect = value

    # --- реализация портов контроллеров PhotoView ---------------------------------
    def as_widget(self) -> QWidget:
        return self

    def editor_if_created(self):
        return self._editor

    def regions_if_created(self):
        return self._regions

    def clear_regions(self) -> None:
        self._clear_regions()

    def snapshot_region(self) -> object | None:
        return self._snapshot_region()

    def content_rect(self) -> QRectF:
        return self._content_rect

    def last_drawn_rect(self) -> QRect:
        return self._last_drawn_rect

    def set_last_drawn_rect(self, rect: QRect) -> None:
        self._last_drawn_rect = rect

    def _container_window(self) -> PhotoViewContainer | None:
        win = self.window()
        if win is None or win is self:
            return None
        if win is self._owner:
            return self._owner
        if hasattr(win, "is_pure_window") and hasattr(win, "view_paint_options"):
            return win
        return None

    def is_pure_window(self) -> bool:
        container = self._container_window()
        return container.is_pure_window() if container is not None else False

    def bottom_ui_height(self) -> float:
        container = self._container_window()
        return container.bottom_overlay_height() if container is not None else 0.0

    def window_paint_options(self) -> tuple[bool, bool, float | None]:
        container = self._container_window()
        if container is not None:
            return container.view_paint_options()
        return True, False, None

    def magnetic_lasso_hint(self) -> str:
        return self.interaction.magnetic_lasso_hint()

    def error_text(self) -> str:
        return self._error

    def active_hint_text(self) -> str:
        return self._hint_text if self._hint_timer.isActive() else ""

    def source_image_for(self, scale: float) -> QImage:
        return self._source_for(scale)

    def sync_base_image(self, *, clear_mips: bool = True) -> None:
        if self._editor is not None:
            self.image = self._editor.current_base(self.image)
        if not self.image.isNull():
            self._content_rect = _content_bounds(self.image)
        if clear_mips:
            self._mip_key = None

    def emit_changed(self) -> None:
        self.changed.emit()

    def emit_crop_finished(self, rect: QRect) -> None:
        self.crop_finished.emit(rect)

    def photo_shortcut_bindings(self) -> dict[str, list[str]] | None:
        if self._owner is None:
            return None
        bindings = self._owner.photo_bindings()
        return bindings if isinstance(bindings, dict) else None

    def has_owner_shortcut_table(self) -> bool:
        return self._owner is not None

    def has_owner_shortcut(self, token: str) -> bool:
        return self._owner is not None and bool(self._owner.has_photo_shortcut(token))

    def run_owner_shortcut(self, token: str, *, is_repeat: bool = False) -> bool:
        if self._owner is None:
            return False
        return bool(self._owner.run_photo_shortcut(token, is_repeat=is_repeat))

    def can_drag_window(self) -> bool:
        win = self.window()
        if (
            win is None
            or win.isFullScreen()
            or win.isMaximized()
            or self.is_pure_window()
        ):
            return False
        active_win = QApplication.activeWindow()
        if active_win is not None and active_win is not win:
            return False
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return False
        if self.cropping or self.editing or self.interaction.space_pan or self.image.isNull():
            return False
        if not self._photo_config().photo_drag_window:
            return False
        s = self.camera.scale()
        return (
            self.image.width() * s <= self.width() + 1.0
            and self.image.height() * s <= self.height() + 1.0
        )

    def start_window_drag(self) -> None:
        from ..titlebar import start_system_drag

        start_system_drag(self.window(), source=self)

    # --- файлы, загрузка и навигация по папке -------------------------------------
    def open(self, path: str | Path, folder_files: list[Path] | None = None) -> bool:
        path = Path(path)
        if (
            self.path is not None
            and path.absolute() == self.path.absolute()
            and self._source_key == _Prefetcher.file_key(path)
            and (not self.image.isNull() or self._error == "Loading…")
        ):
            if folder_files is not None and folder_files != self.files:
                self._set_files(path, folder_files)
                self.changed.emit()
            return True
        if self._confirm_leave is not None and not self._confirm_leave():
            return False
        self._load(path, folder_files)
        return True

    def _set_files(self, path: Path, files: list[Path]) -> None:
        self.files = files
        full_keys = [os.path.normcase(str(f.absolute())) for f in self.files]
        full_key = os.path.normcase(str(path.absolute()))
        if full_key in full_keys:
            self.index = full_keys.index(full_key)
        else:
            names = [f.name.casefold() for f in self.files]
            key = path.name.casefold()
            self.index = names.index(key) if key in names else 0

        near = [self.files[i] for i in (self.index + 1, self.index - 1) if 0 <= i < len(self.files)]
        self._prefetch.want(near)

    def _load(self, path: Path, folder_files: list[Path] | None = None) -> None:
        self._load_id += 1
        load_id = self._load_id
        self.path = path
        self._source_key = _Prefetcher.file_key(path)

        def loaded(_path, image, error, expected_key=None):
            try:
                self._prefetch_ready.emit(load_id, image, error, expected_key)
            except RuntimeError:
                # Окно могло закрыться, пока декодировалось фото.
                pass

        img, err = self._prefetch.take(self.path, on_ready=loaded)
        if err == "__loading__":
            self._error = "Loading…"
        else:
            self._error = "" if not img.isNull() else f"Can’t open this picture: {err}"
        self.original = img
        self._set_files(path, folder_files if folder_files is not None else self._folder_photos(path, self._sort_mode()))
        self.rotation = 0
        if self._editor is not None:
            self.editor.reset()
        self.reset_interaction()
        self.cancel_crop()
        self._apply_rotation()
        if self._editor is not None:
            self.editor.set_default_brush_for(self.image)
        self.camera.fit = True
        self.camera.fit_view()
        self.show_hint()
        self.changed.emit()

    def _on_prefetch_ready(self, load_id: int, img: QImage, err: str, expected_key=None) -> None:
        if self._load_id != load_id:
            return
        if expected_key is not None and self.path is not None:
            if not self.path.is_file():
                img, err = QImage(), "File no longer exists"
            elif _Prefetcher.file_key(self.path) != expected_key:
                self._load(self.path, self.files)
                return
        self._error = "" if not img.isNull() else f"Can’t open this picture: {err}"
        self.original = img
        if self._editor is not None:
            prev_open, prev_tool = self.editor.open, self.editor.tool
            self.editor.reset()
            self.editor.open = prev_open
            self.editor.tool = prev_tool
        self._apply_rotation()
        if self._editor is not None:
            self.editor.set_default_brush_for(self.image)
        self.camera.fit = True
        self.camera.fit_view()
        self.changed.emit()

    @staticmethod
    def _folder_photos(path: Path, sort_mode: str = "name") -> list[Path]:
        return folder_photos(path, sort_mode)

    def _photo_config(self) -> Settings:
        if self._owner is not None:
            return self._owner.cfg
        if self._fallback_cfg is None:
            self._fallback_cfg = Settings()
        return self._fallback_cfg

    def _sort_mode(self) -> str:
        return self._photo_config().photo_sort if self._owner is not None else "name"

    def step(self, delta: int) -> None:
        if not self.files:
            return
        i = self.index + delta
        loop = bool(self._photo_config().photo_loop) if self._owner is not None else False
        for _ in range(len(self.files)):
            if loop:
                i %= len(self.files)
            if not 0 <= i < len(self.files) or i == self.index:
                break
            if self.files[i].is_file():
                self.open(self.files[i], self.files)
                return
            i += 1 if delta > 0 else -1
        self.show_hint("This is the last photo" if delta > 0 else "This is the first photo")

    def go_to(self, index: int) -> None:
        if not self.files:
            return
        index = max(0, min(index, len(self.files) - 1))
        end, step_dir = (-1, -1) if index == len(self.files) - 1 else (len(self.files), 1)
        for i in range(index, end, step_dir):
            if self.files[i].is_file():
                self.open(self.files[i], self.files)
                return

    # --- поворот, mip-пирамида и память -------------------------------------------
    def rotate(self, degrees: int) -> None:
        if self.original.isNull() and self.image.isNull():
            return
        self.interaction.finish_stroke()
        self.annotations.commit_pending_draw()
        region_state = self._snapshot_region()
        self._clear_regions()
        self.interaction.clear_pre_crop_state()
        self.cancel_crop()
        if self.editing or self.has_edits or (self._editor is not None and self.editor.base_image is not None):
            self.editor.rotate(degrees, self.image, region_state=region_state)
            self.sync_base_image()
            self.camera.fit = True
            self.camera.fit_view()
            self.show_hint(f"Rotated {degrees:+}°")
            self.changed.emit()
            return
        self.rotation = (self.rotation + degrees) % 360
        self._apply_rotation()
        self.camera.fit = True
        self.camera.fit_view()
        self.show_hint(f"Rotated {self.rotation}°" if self.rotation else "Original orientation")
        self.changed.emit()

    def _apply_rotation(self) -> None:
        if self.rotation and not self.original.isNull():
            self.image = self.original.transformed(QTransform().rotate(self.rotation), Qt.SmoothTransformation)
        else:
            self.image = self.original
        self._content_rect = _content_bounds(self.image)

    def _source_for(self, scale: float) -> QImage:
        """Картинка для рисования в масштабе scale: самая маленькая из копий,
        которая ещё не меньше нужного размера (дальше Qt уменьшает её меньше чем вдвое)."""
        img = self.image
        if self._editor is not None and not self.editor.annotations:
            img = self.editor.current_base(img)
        if img.isNull():
            return img
        if self.interaction.is_stroking() and self.active_tool not in DRAW_TOOLS:
            return img
        if self._mip_key != img.cacheKey():
            fmt = QImage.Format_ARGB32_Premultiplied if img.hasAlphaChannel() else QImage.Format_RGB32
            self._mips = [img.convertToFormat(fmt)]  # быстрый для рисования формат
            self._mip_key = img.cacheKey()
        if scale >= 0.5:
            return self._mips[0]
        level = min(int(math.floor(math.log2(1 / scale))), 8)
        while len(self._mips) <= level:
            prev = self._mips[-1]
            if prev.width() < 64 or prev.height() < 64:
                break
            self._mips.append(
                prev.scaled(
                    max(prev.width() // 2, 1),
                    max(prev.height() // 2, 1),
                    Qt.IgnoreAspectRatio,
                    Qt.SmoothTransformation,
                )
            )
        return self._mips[min(level, len(self._mips) - 1)]

    def release_memory(self) -> None:
        """Освободить тяжёлые буферы (QImage, mip-пирамиду, редактор, prefetch) при закрытии окна."""
        self._load_id += 1
        self._prefetch.shutdown()
        self._clear_regions()
        self.image = QImage()
        self._mips = []
        self._mip_key = None
        self.canvas_painter.reset_alpha_cache()
        if self._editor is not None:
            self._editor.reset()
            self._editor = None

    # --- редактор, слои и публичный API ------------------------------------------
    @property
    def editor(self):
        if self._editor is None:
            from .editor import PhotoEditor

            self._editor = PhotoEditor()
            self._editor.set_default_brush_for(self.image)
        return self._editor

    @property
    def editing(self) -> bool:
        return self._editor is not None and self._editor.open

    @property
    def has_edits(self) -> bool:
        return (
            self.annotations.shape_session is not None
            or self.annotations.has_nonempty_text()
            or (self._editor is not None and (self._editor.dirty or self._editor.overlay is not None))
        )

    @property
    def comparing_original(self) -> bool:
        return self.interaction.is_comparing_original()

    def set_compare_original(self, active: bool) -> None:
        self.interaction.set_compare_original(active)

    @property
    def active_tool(self) -> str:
        return self._editor.tool if self._editor is not None else "view"

    @property
    def regions(self):
        if self._regions is None:
            from .regions import RegionTools

            self._regions = RegionTools(self)
        return self._regions

    @regions.setter
    def regions(self, controller) -> None:
        self._clear_regions()
        self._regions = controller

    def _clear_regions(self) -> None:
        if self._regions is not None:
            self._regions.clear()

    def _snapshot_region(self) -> object | None:
        if self._regions is not None and not self._regions.selection.isEmpty():
            return self._regions.snapshot_state()
        return None

    def toggle_editor(self, show: bool | None = None) -> None:
        if self.image.isNull():
            return
        want = (not self.editor.open) if show is None else bool(show)
        self.editor.open = want
        if not want:
            self.interaction.finish_stroke()
            self.annotations.commit_pending_draw()
            self.editor.tool = "view"
            self.interaction.cropping = False
            self.interaction.crop_rect = None
            self.reset_interaction()
        self.changed.emit()
        self.update()

    def set_brush_color(self, color: QColor, *, remember: bool = True) -> None:
        if remember:
            self.editor.remember_color(color)
        self.editor.brush_color = QColor(color)
        self.annotations.apply_color(color)
        if self._regions is not None:
            self._regions.refresh_color_preview()
        self.changed.emit()
        self.update()

    def swap_brush_colors(self) -> None:
        col = self.editor.swap_colors()
        self.annotations.apply_color(col)
        if self._regions is not None:
            self._regions.refresh_color_preview()
        self.show_hint(f"Color {col.name().upper()}")
        self.changed.emit()
        self.update()

    def set_brush_opacity(self, opacity: float) -> None:
        op = max(0.05, min(1.0, float(opacity)))
        self.editor.brush_opacity = op
        self.annotations.apply_opacity(op)
        if self._regions is not None:
            self._regions.refresh_color_preview()
        self.changed.emit()
        self.update()

    def set_recolor_mode(self, mode: str) -> None:
        if mode not in ("color", "flat"):
            return
        self.editor.recolor_mode = mode
        if self._regions is not None:
            self._regions.refresh_color_preview()
        self.changed.emit()
        self.update()

    def set_shape_width(self, size: int) -> None:
        w = max(1, min(60, int(size)))
        self.editor.shape_width = w
        self.annotations.apply_shape_width(w)
        self.changed.emit()
        self.update()

    def set_shape_mode(self, mode: str) -> None:
        self.editor.shape_mode = mode
        self.annotations.apply_shape_mode(mode)
        self.changed.emit()
        self.update()

    def set_text_style(self, style) -> None:
        self.editor.text_style = style.copy()
        self.annotations.apply_text_style(style)
        self.changed.emit()
        self.update()

    def begin_angle_edit(self) -> None:
        if not self.image.isNull():
            self.interaction.finish_stroke()
            self.editor.push_undo(self.image)

    def set_active_angle(self, angle: float) -> None:
        if self.image.isNull():
            return
        self._clear_regions()
        old_center = QRectF(self.image.rect()).center()
        self.editor.set_active_angle(angle, self.image)
        self.sync_base_image()
        if self.editor.active_layer == "base":
            offset = QRectF(self.image.rect()).center() - old_center
            if self.editor.overlay is not None:
                self.editor.overlay.rect.translate(offset)
            if self.camera.fit:
                self.camera.fit_view()
            else:
                self.camera.center += offset
                self.camera.clamp()
        self.changed.emit()
        self.update()

    def set_brush_size(self, size: int) -> None:
        self.editor.brush_size = max(1, min(180, int(size)))
        self.changed.emit()
        self.update()

    def add_overlay_image(self, img: QImage) -> bool:
        if self.image.isNull() or img.isNull():
            return False
        self.interaction.finish_stroke()
        self.annotations.commit_pending_draw()
        region_state = self._snapshot_region()
        self._clear_regions()
        self.interaction.clear_pre_crop_state()
        self.cancel_crop()
        if self.editor.add_overlay(img, self.image, region_state=region_state):
            self.image = self.editor.current_base(self.image)
            self.unsetCursor()
            self.show_hint("Layer 2 added — drag to move, corners to resize")
            self.changed.emit()
            self.update()
            return True
        return False

    def remove_overlay(self) -> None:
        self.interaction.finish_stroke()
        self.annotations.commit_pending_draw()
        region_state = self._snapshot_region()
        self._clear_regions()
        if self.editor.remove_overlay(self.image, region_state=region_state):
            self.show_hint("Layer 2 removed")
            self.changed.emit()
            self.update()

    def copy_image(self, *, merged: bool = False, cut: bool = False) -> bool:
        if self.image.isNull():
            return False
        selected = self._regions is not None and not self.regions.selection.isEmpty()
        if cut and not selected:
            self.show_hint("Select an area to cut")
            return False
        image = self.regions.copy_selection() if (selected and not merged) else self.composite_image()
        if image.isNull():
            return False
        QApplication.clipboard().setImage(image)
        if cut:
            self.regions.delete_selection()
        self.show_hint("Selection cut" if cut else "Copied to clipboard")
        return True

    def composite_image(self) -> QImage:
        return self.annotations.composite_with_pending()

    def apply_region_result(self, result: QImage, *, region_state: object | None = None) -> None:
        if result.isNull():
            return
        self.editor.replace_active_pixels(result, self.image, region_state=region_state)
        self.sync_base_image()
        self.changed.emit()
        self.update()

    # --- делегация в подсистемы (публичный API для PhotoWindow и тестов) ---------
    def zoom_at(self, factor: float, anchor: QPointF | None = None) -> None:
        self.camera.zoom_at(factor, anchor)

    def toggle_fit(self, anchor: QPointF | None = None) -> None:
        self.camera.toggle_fit(anchor)

    def reset_zoom(self) -> None:
        self.camera.reset_zoom()

    def fit_view(self) -> None:
        self.camera.fit_view()

    def clamp_view(self) -> None:
        self.camera.clamp()

    def screen_placement(self) -> tuple[QPointF, float]:
        return self.camera.screen_placement()

    def finish_placement_transfer(self, placement: tuple[QPointF, float]) -> None:
        self.camera.finish_placement_transfer(placement)

    def set_transfer_placement(self, placement: tuple[QPointF, float] | None) -> None:
        self.camera.transfer_placement = placement

    def merge_annotations(self) -> None:
        self.annotations.merge_annotations()

    def commit_live_shape(self) -> bool:
        return self.annotations.commit_live_shape()

    def commit_text_box(self) -> bool:
        return self.annotations.commit_text_box()

    def discard_pending_draw(self) -> bool:
        return self.annotations.discard_pending_draw()

    def has_pending_draw(self) -> bool:
        return self.annotations.has_pending_draw()

    def commit_pending_draw(self) -> bool:
        return self.annotations.commit_pending_draw()

    def set_tool(self, tool: str) -> None:
        self.interaction.set_tool(tool)

    def set_active_layer(self, layer: str) -> None:
        self.interaction.set_active_layer(layer)

    def step_tool_size(self, delta: int) -> None:
        self.interaction.step_tool_size(delta)

    def start_crop(self) -> None:
        self.interaction.start_crop()

    def cancel_crop(self) -> None:
        self.interaction.cancel_crop()

    def finish_crop(self) -> None:
        self.interaction.finish_crop()

    def finish_stroke(self) -> bool:
        return self.interaction.finish_stroke()

    def reset_interaction(self) -> None:
        self.interaction.reset_interaction()

    def can_undo_edit(self) -> bool:
        return self.interaction.can_undo_edit()

    def can_redo_edit(self) -> bool:
        return self.interaction.can_redo_edit()

    def undo_edit(self, *, redo: bool = False) -> bool:
        return self.interaction.undo_edit(redo=redo)

    def redo_edit(self) -> bool:
        return self.interaction.undo_edit(redo=True)

    def handle_key(self, name: str, *, is_repeat: bool = False) -> bool:
        return self.interaction.handle_key(name, is_repeat=is_repeat)

    def is_loading(self) -> bool:
        return self._error == "Loading…"

    def is_dragging_pan(self) -> bool:
        return self.interaction.drag is not None

    def clear_mips(self) -> None:
        self._mips = []
        self._mip_key = None

    def release_prefetch(self, *, cancel_running: bool = False) -> None:
        self._prefetch.release(cancel_running=cancel_running)

    def clear_last_drawn_rect(self) -> None:
        self._last_drawn_rect = QRect()

    def has_overlay(self) -> bool:
        return self._editor is not None and self.editor.overlay is not None

    def has_annotations_or_pending(self) -> bool:
        return bool(self._editor and (self.editor.active_annotations() or self.annotations.has_pending_draw()))

    def apply_pending_edit(self) -> None:
        if self.annotations.shape_session is not None:
            self.annotations.commit_live_shape()
        elif self.annotations.text_box is not None:
            self.annotations.commit_text_box()
        else:
            self.regions.accept_preview()

    def cancel_pending_edit(self) -> None:
        if self.annotations.has_pending_draw():
            self.annotations.discard_pending_draw()
        else:
            self.regions.handle_key("ESC")

    def reload_folder_files(self, sort_mode: str) -> None:
        if self.path is None:
            return
        self.files = self._folder_photos(self.path, sort_mode)
        if self.path not in self.files:
            self.files.insert(min(self.index, len(self.files)), self.path)
        self.index = self.files.index(self.path)
        near = [self.files[i] for i in (self.index + 1, self.index - 1) if 0 <= i < len(self.files)]
        self._prefetch.want(near)

    def load_saved_copy(self, dst: Path, src: Path, sort_mode: str) -> None:
        files = self._folder_photos(src, sort_mode)
        self._load(dst, files)
        self.show_hint(f"Saved {dst.name}")

    # --- тост-подсказка -----------------------------------------------------------
    def _on_hint_timeout(self) -> None:
        if not self.is_pure_window():
            self.update()

    def show_hint(self, text: str = "") -> None:
        if self.is_pure_window():
            return
        self._hint_text = text
        self._hint_timer.start()
        self.update()

    # --- Qt-события ---------------------------------------------------------------
    def resizeEvent(self, e):
        self.camera.handle_resize()
        super().resizeEvent(e)

    def wheelEvent(self, e):
        self.interaction.wheel_event(e)

    def mousePressEvent(self, e):
        if not self.interaction.mouse_press(e):
            super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        self.interaction.mouse_move(e)

    def mouseReleaseEvent(self, e):
        self.interaction.mouse_release(e)

    def leaveEvent(self, e):
        self.interaction.leave_event()
        super().leaveEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.interaction.mouse_double_click(e)

    def keyPressEvent(self, e):
        if not self.interaction.key_press(e):
            super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if not self.interaction.key_release(e):
            super().keyReleaseEvent(e)

    def focusOutEvent(self, e):
        self.interaction.focus_out()
        super().focusOutEvent(e)

    def paintEvent(self, e):
        self.canvas_painter.paint(e.rect())
