"""Просмотр фотографий — отдельная программа в том же exe (Silven.exe --photo).

Работает в своём процессе и о плеере ничего не знает: ни плеера, ни libmpv здесь нет.
Каждое фото открывается в своём окне с полупрозрачным фоном; когда закрыто последнее
окно, процесс завершается (PhotoApp).

Колесо — масштаб к курсору, перетаскивание — сдвиг, двойной клик — «по окну» ↔ 100 %,
← → — соседние фото в папке. Снизу маленькая панель: первое / назад / номер / вперёд /
последнее, поворот, обрезка и подсказка по клавишам.
Правый клик — меню (поверх всех окон, поворот, обрезка, сохранение…).
Картинки показывает Qt (не mpv): масштаб и сдвиг мгновенные и точные.
"""
from __future__ import annotations

import gc
import math
import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QMimeData, QUrl,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSettings,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QCursor, QFont, QIcon, QImage, QPainter, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from . import APP_NAME, shortcuts, theme
from .images import read_image
from .keys import key_name, modifier_name, wheel_name
from .media import PHOTO_EXTS, is_photo, natural_key
from .paths import ASSETS_DIR
from .photo_algorithms import REGION_TOOLS
from .photo_draw import (
    DRAW_TOOLS,
    SHAPE_TOOLS,
    CanvasTextEdit,
    LiveShape,
    ShapeTransformSession,
    TextBox,
    constrain_shape_point,
    measure_text_box_size,
    paint_live_shape,
    paint_text_box,
    text_position,
)
from .settings import Settings
from .titlebar import (
    WindowTitleController,
    window_frame_options,
    apply_backdrop,
    apply_custom_frame_margins,
    apply_media_aspect_sizing_msg,
    apply_on_top,
    fit_window_aspect_preserving_size,
    fit_window_to_content,
    install_body_drag,
    setup_window_chrome,
    sync_titlebar_on_show,
)
from .widgets.common import restore_minimized

TRANSLUCENT = theme.TRANSLUCENT  # полупрозрачный фон окна (видно размытый рабочий стол)

PHOTO_KEYS = [
    ("← / →, PgUp / PgDn, Space", "Previous / next photo in the folder"),
    ("Home / End", "First / last photo"),
    ("Wheel, + / −, ↑ / ↓", "Zoom in / out (to the cursor)"),
    ("Drag", "Move the photo"),
    ("Double-click, 0 / 1", "Fit to window / 100%"),
    ("R / Shift+R", "Rotate right / left"),
    ("C", "Crop active layer or canvas (Enter — apply/save, Esc — cancel)"),
    ("D / B / U / I", "Brush / Eraser / Restore erased / Eyedropper"),
    ("Drawing & Shapes", "Brush menu (Marker, Soft, Blur, Pixelate) · Shapes (Shift locks angle / 1:1)"),
    ("Text", "Click canvas to type · Ctrl+Enter or click outside — apply · Esc — cancel"),
    ("Magic eraser", "Click a color, adjust tolerance, then click the checkmark or press Enter"),
    ("Healing brush", "Paint over the area to remove and release to fill"),
    ("Magnetic Lasso", "Click anchors. Backspace removes the last one. Enter closes the outline."),
    ("Lasso / Magnetic lasso", "Drag inside to move. Delete erases inside; Shift+Delete erases outside."),
    ("[ / ]", "Decrease / increase brush or eraser width (px)"),
    ("Ctrl+V", "Paste image from clipboard as Layer 2"),
    ("Ctrl+Z", "Cancel preview, remove last anchor or undo last edit"),
    ("Shift+Drop", "Overlay dropped image as Layer 2"),
    ("Ctrl+S", "Save a copy (PNG when transparent / edited)"),
    ("Enter", "While viewing: toggle picture-only mode. While editing: apply a crop or magic erase preview."),
    ("F", "Full screen (Esc — exit)"),
    ("T", "Always on top"),
    ("Ctrl+W, Q", "Close this photo"),
    ("Ctrl+O", "Open a file"),
    ("Right-click", "Menu"),
]


def has_transparent_pixels(image):
    from .photo_editor import has_transparent_pixels as check
    return check(image)


class _Prefetcher:
    """Заранее читает соседние фото в фоне — листание стрелками без ожидания.
    Держит не больше пары картинок: следующую и предыдущую."""

    def __init__(self):
        import threading

        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="photo")
        self._current_cancel: threading.Event | None = None
        self._jobs: dict[tuple, object] = {}  # key -> Future
        self._cancels: dict[tuple, threading.Event] = {}  # key -> cancel Event

    @staticmethod
    def _key(path: Path):
        try:
            st = path.stat()
            return (str(path), st.st_mtime_ns, st.st_size)
        except OSError:
            return (str(path), 0, 0)

    def _submit(self, path: Path):
        import threading

        cancel = threading.Event()
        fut = self._pool.submit(read_image, path, cancel)
        return fut, cancel

    def _cancel_current(self):
        if self._current_cancel is not None:
            self._current_cancel.set()
            self._current_cancel = None

    def take(self, path: Path, on_ready) -> tuple[QImage, str]:
        """Transfer ownership from the speculative cache to the active request."""
        self._cancel_current()
        key = self._key(path)
        job = self._jobs.pop(key, None)
        cancel = self._cancels.pop(key, None)
        if job is None or job.cancelled() or cancel is None or cancel.is_set():
            job, cancel = self._submit(path)
        self._current_cancel = cancel

        def result(future):
            try:
                return future.result()
            except Exception as exc:
                return QImage(), str(exc)

        if job.done():
            return result(job)

        def completed(future):
            if not future.cancelled() and not cancel.is_set():
                on_ready(path, *result(future), key)

        job.add_done_callback(completed)
        return QImage(), "__loading__"

    def want(self, paths: list[Path]):
        keys = {self._key(p): p for p in paths}
        for key in list(self._jobs):
            if key not in keys:  # ушли далеко — старый запас больше не нужен
                job = self._jobs.pop(key)
                cancel = self._cancels.pop(key, None)
                if cancel is not None:
                    cancel.set()
                job.cancel()
        for key, p in keys.items():
            if key not in self._jobs:
                fut, cancel = self._submit(p)
                self._jobs[key] = fut
                self._cancels[key] = cancel

    def shutdown(self):
        """Окно фото закрыто насовсем — останавливаем фоновый поток и активный ffmpeg."""
        self._cancel_current()
        self.release(cancel_running=True)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def release(self, *, cancel_running: bool = False):
        """Забыть запас (окно фото скрыто — память под соседние снимки не держим)."""
        for key, job in list(self._jobs.items()):
            cancel = self._cancels.pop(key, None)
            if cancel_running and cancel is not None:
                cancel.set()
            job.cancel()
        self._jobs.clear()
        self._cancels.clear()


# ==========================================================================
# Картинка: масштаб, сдвиг, поворот, рамка обрезки
# ==========================================================================
def _content_bounds(img: QImage) -> QRectF:
    """Найти непрозрачный прямоугольник картинки (для PNG без упирания в пустые поля)."""
    if img.isNull():
        return QRectF()
    full = QRectF(0, 0, img.width(), img.height())
    if not img.hasAlphaChannel():
        return full
    w, h = img.width(), img.height()
    sw, sh = min(w, 256), min(h, 256)
    alpha = (img if (sw == w and sh == h) else img.scaled(
        sw, sh, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
    )).convertToFormat(QImage.Format_Alpha8)
    raw = bytes(alpha.constBits())
    bpl = alpha.bytesPerLine()
    empty = b"\x00" * sw
    rows = [y for y in range(sh) if raw[y * bpl: y * bpl + sw] != empty]
    if not rows:
        return full
    y0, y1 = rows[0], rows[-1] + 1
    x0, x1 = sw, 0
    for y in rows:
        row = raw[y * bpl: y * bpl + sw]
        left = len(row) - len(row.lstrip(b"\x00"))
        right = len(row.rstrip(b"\x00"))
        if left < x0:
            x0 = left
        if right > x1:
            x1 = right
    if x0 >= x1:
        return full
    sx, sy = w / sw, h / sh
    pad_x, pad_y = (sx if sw < w else 0.0), (sy if sh < h else 0.0)
    l = max(0.0, x0 * sx - pad_x)
    t = max(0.0, y0 * sy - pad_y)
    r = min(float(w), x1 * sx + pad_x)
    b = min(float(h), y1 * sy + pad_y)
    return QRectF(l, t, r - l, b - t)


class PhotoView(QWidget):
    changed = Signal()               # сменилось фото / масштаб / поворот — обновить панель
    crop_finished = Signal(QRect)    # рамка обрезки в пикселях (уже повёрнутой) картинки
    _prefetch_ready = Signal(int, object, str, object)

    MIN_ZOOM, MAX_ZOOM = 0.02, 32.0

    def __init__(self, parent=None, *, confirm_leave: Callable[[], bool] | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self._confirm_leave = confirm_leave
        self.setFocusPolicy(Qt.StrongFocus)
        self.path: Path | None = None
        self.original = QImage()     # как в файле (с учётом EXIF)
        self.image = QImage()        # с учётом поворота
        self._content_rect = QRectF()
        self.rotation = 0
        self.files: list[Path] = []
        self.index = 0
        self.zoom = 1.0
        self._transfer_placement: tuple[QPointF, float] | None = None
        self.fit = True
        self.center = QPointF(0, 0)  # точка картинки в центре окна
        self.cropping = False
        self.crop_rect: QRectF | None = None   # в пикселях картинки
        self._drag = None
        self._win_drag_origin: QPoint | None = None
        self._last_drawn_rect = QRect()
        self._crop_start: QPointF | None = None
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
        self.screen_fit = None
        self._checker_brush = None
        self._checker_alpha_key: int | None = None
        self._checker_has_alpha = False
        self._erase_last: QPointF | None = None
        self._layer_drag = None
        self._base_turn = None
        self._hover_pos: QPointF | None = None
        self._space_pan = False
        self._held_straight_keys: set[str] = set()
        self._held_pick_keys: set[str] = set()
        self._quick_pick_dragging = False
        self._quick_pick_picked = False
        self._quick_pick_prev_color: QColor | None = None
        self._size_preview_timer = QTimer(self, singleShot=True, interval=450)
        self._size_preview_timer.timeout.connect(self.update)
        self._pre_crop_state: tuple[str, object] | None = None
        self._stroke_anchor: QPointF | None = None
        self._stroke_smooth: tuple[QPointF, QPointF] | None = None
        self._eyedropper_return_tool: str = "brush"
        self._shape_session: ShapeTransformSession | None = None
        self._shape_drawing: LiveShape | None = None
        self._shape_start: QPointF | None = None
        self._text_box: TextBox | None = None
        self._text_edit: CanvasTextEdit | None = None
        self._syncing_text = False
        self._text_drag: tuple[str, QPointF, TextBox] | None = None
        self._annotation_index: int | None = None
        self._annotation_preview: QImage | None = None
        self._text_press: tuple[QPointF, QPointF] | None = None
        self._text_box_draft: QRectF | None = None
        self._annotation_actions = None

    # --- файлы ------------------------------------------------------------------
    def open(self, path: str | Path, folder_files: list[Path] | None = None) -> bool:
        path = Path(path)
        if (self.path is not None and path.absolute() == self.path.absolute()
                and self._source_key == self._prefetch._key(path)
                and (not self.image.isNull() or self._error == "Loading…")):
            if folder_files is not None and folder_files != self.files:
                self._set_files(path, folder_files)
                self.changed.emit()
            return True
        if self._confirm_leave is not None and not self._confirm_leave():
            return False
        self._load(path, folder_files)
        return True

    def _set_files(self, path: Path, files: list[Path]):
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

    def _load(self, path: Path, folder_files: list[Path] | None = None):
        self._load_id += 1
        load_id = self._load_id
        self.path = path
        self._source_key = self._prefetch._key(path)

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
        self.fit = True
        self._fit()
        self._show_hint()
        self.changed.emit()

    def _on_prefetch_ready(self, load_id: int, img: QImage, err: str, expected_key=None):
        if self._load_id != load_id:
            return
        if expected_key is not None and self.path is not None:
            if not self.path.is_file():
                img, err = QImage(), "File no longer exists"
            elif _Prefetcher._key(self.path) != expected_key:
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
        self.fit = True
        self._fit()
        self.changed.emit()

    @staticmethod
    def _folder_photos(path: Path, sort_mode: str = "name") -> list[Path]:
        try:
            files = [f for f in path.parent.iterdir() if is_photo(f) and f.is_file()]
        except OSError:
            files = [path]
        if sort_mode == "mtime":
            key_fn = lambda f: (f.stat().st_mtime, natural_key(f.name))
        elif sort_mode == "size":
            key_fn = lambda f: (f.stat().st_size, natural_key(f.name))
        else:
            key_fn = lambda f: natural_key(f.name)
        try:
            return sorted(files, key=key_fn) or [path]
        except OSError:
            return sorted(files, key=lambda f: natural_key(f.name)) or [path]

    def _photo_config(self):
        win = self.window()
        return getattr(getattr(win, "owner", win), "cfg", None)

    def _sort_mode(self) -> str:
        return getattr(self._photo_config(), "photo_sort", "name")

    def step(self, delta: int):
        if not self.files:
            return
        i = self.index + delta
        loop = bool(getattr(self._photo_config(), "photo_loop", False))
        for _ in range(len(self.files)):
            if loop:
                i %= len(self.files)
            if not 0 <= i < len(self.files) or i == self.index:
                break
            if self.files[i].is_file():
                self.open(self.files[i], self.files)
                return
            i += 1 if delta > 0 else -1
        self._show_hint("This is the last photo" if delta > 0 else "This is the first photo")

    def go_to(self, index: int):
        if not self.files:
            return
        index = max(0, min(index, len(self.files) - 1))
        end, step = (-1, -1) if index == len(self.files) - 1 else (len(self.files), 1)
        for i in range(index, end, step):
            if self.files[i].is_file():
                self.open(self.files[i], self.files)
                return

    # --- поворот ------------------------------------------------------------------
    def rotate(self, degrees: int):
        if self.original.isNull() and self.image.isNull():
            return
        self._finish_stroke()
        self._commit_pending_draw()
        region_state = self._snapshot_region()
        self._clear_regions()
        self._pre_crop_state = None
        self.cancel_crop()
        if self.editing or self.has_edits or (self._editor is not None and self.editor.base_image is not None):
            self.editor.rotate(degrees, self.image, region_state=region_state)
            self.image = self.editor.current_base(self.image)
            self._content_rect = _content_bounds(self.image)
            self._mip_key = None
            self.fit = True
            self._fit()
            self._show_hint(f"Rotated {degrees:+}°")
            self.changed.emit()
            return
        self.rotation = (self.rotation + degrees) % 360
        self._apply_rotation()
        self.fit = True
        self._fit()
        self._show_hint(f"Rotated {self.rotation}°" if self.rotation else "Original orientation")
        self.changed.emit()

    def _apply_rotation(self):
        if self.rotation and not self.original.isNull():
            self.image = self.original.transformed(QTransform().rotate(self.rotation),
                                                   Qt.SmoothTransformation)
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
        if self._erase_last is not None and self.active_tool not in DRAW_TOOLS:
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
            self._mips.append(prev.scaled(max(prev.width() // 2, 1), max(prev.height() // 2, 1),
                                          Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
        return self._mips[min(level, len(self._mips) - 1)]

    def _needs_checkerboard(self, image: QImage) -> bool:
        # Painting a clipped backdrop costs less than checking every source
        # pixel after a stroke. Opaque pixels cover it completely.
        if self._erase_last is not None or image.width() * image.height() >= 512 * 512:
            return image.hasAlphaChannel()
        key = image.cacheKey()
        if self._checker_alpha_key != key:
            self._checker_has_alpha = has_transparent_pixels(image)
            self._checker_alpha_key = key
        return self._checker_has_alpha

    def release_memory(self) -> None:
        """Освободить тяжёлые буферы (QImage, mip-пирамиду, редактор, prefetch) при закрытии окна."""
        self._load_id += 1
        self._prefetch.shutdown()
        self._clear_regions()
        self.image = QImage()
        self._mips = []
        self._mip_key = None
        self._checker_alpha_key = None
        if self._editor is not None:
            self._editor.reset()
            self._editor = None

    # --- масштаб ------------------------------------------------------------------
    def _fit_zoom(self) -> float:
        if self.image.isNull() or self.width() <= 0:
            return 1.0
        ratio = self.devicePixelRatioF()
        w, h = self.image.width() / ratio, self.image.height() / ratio
        if self.screen_fit:
            scale = max if self.screen_fit == "fill" else min
            return scale(self.width() / w, self.height() / h)
        return min(self.width() / w, self.height() / h, 1.0)  # мелкие фото не растягиваем

    def _fit(self):
        self._transfer_placement = None
        self.zoom = self._fit_zoom()
        self.center = QPointF(self.image.width() / 2, self.image.height() / 2)
        self._repaint_image()

    def _img_screen_rect(self) -> QRect:
        """Экранный прямоугольник картинки с небольшим запасом на сглаживание."""
        if self.image.isNull():
            return QRect()
        s = self._scale()
        tl = self._to_screen(QPointF(0, 0))
        return QRectF(tl.x(), tl.y(), self.image.width() * s, self.image.height() * s).toAlignedRect().adjusted(-2, -2, 2, 2)

    def _repaint_image(self):
        """В чистом режиме перерисовывать только старую+новую область картинки, а не весь экран."""
        if self._text_edit is not None and self._text_box is not None:
            self._sync_text_edit()
        if self._shape_session is not None:
            self._place_annotation_actions()
        if not getattr(self.window(), "pure_mode", False):
            self.update()
            return
        curr = self._img_screen_rect()
        prev = self._last_drawn_rect
        if prev.isEmpty() and curr.isEmpty():
            self.update(self.rect())
            return
        dirty = curr if prev.isEmpty() else (prev if curr.isEmpty() else prev.united(curr))
        dirty = dirty.intersected(self.rect())
        self.update(dirty if not dirty.isEmpty() else self.rect())

    def _scale(self) -> float:
        """Логических экранных пикселей на пиксель картинки."""
        return self.zoom / self.devicePixelRatioF()

    def zoom_at(self, factor: float, anchor: QPointF | None = None):
        if self.image.isNull():
            return
        self._transfer_placement = None
        raw_anchor = anchor
        anchor = anchor if anchor is not None else QPointF(self.width() / 2, self.height() / 2)
        before = self._to_image(anchor)
        self.zoom = max(self.MIN_ZOOM, min(self.MAX_ZOOM, self.zoom * factor))
        self.fit = False
        after = self._to_image(anchor)  # точка под курсором остаётся под курсором
        self.center += before - after
        self._clamp()
        if self._drag is not None:
            self._drag = (raw_anchor if raw_anchor is not None else self._drag[0], QPointF(self.center))
        self._show_hint()
        self.changed.emit()

    def toggle_fit(self, anchor: QPointF | None = None):
        if self.fit:
            target = 2.0 if abs(self._fit_zoom() - 1.0) < 1e-3 else 1.0
            self.zoom_at(target / self.zoom, anchor)
        else:
            self.fit = True
            self._fit()
            self._show_hint()
            self.changed.emit()

    def _to_image(self, p: QPointF) -> QPointF:
        s = self._scale()
        return QPointF(self.center.x() + (p.x() - self.width() / 2) / s,
                       self.center.y() + (p.y() - self.height() / 2) / s)

    def _to_screen(self, p: QPointF) -> QPointF:
        s = self._scale()
        return QPointF(self.width() / 2 + (p.x() - self.center.x()) * s,
                       self.height() / 2 + (p.y() - self.center.y()) * s)

    def _clamp(self):
        """Ограничить перемещение без скачка при пересечении границы области просмотра."""
        scale = self._scale()
        bounds = QRectF(0, 0, self.image.width(), self.image.height())
        if getattr(self.window(), "pure_mode", False) and not self._content_rect.isEmpty():
            bounds = self._content_rect

        # Середину малого изображения можно довести до края окна, а у большого
        # изображения можно увидеть каждый край (плюс отступ от панелей снизу и краёв при редактировании).
        bottom_pad = top_pad = side_pad = 0.0
        win = self.window()
        if not getattr(win, "pure_mode", False):
            bottom_ui = 0.0
            for w_name in ("bar", "_edit_bar"):
                widget = getattr(win, w_name, None)
                if widget is not None and widget.isVisible():
                    bottom_ui += widget.height() + 10.0
            bottom_px = max(bottom_ui + 28.0, self.height() * 0.28)
            top_px = max(36.0, self.height() * 0.14)
            side_px = self.width() * 0.18
            bottom_pad = bottom_px / scale
            top_pad = top_px / scale
            side_pad = side_px / scale
        mid = bounds.center()
        half_w = self.width() / (2 * scale)
        half_h = self.height() / (2 * scale)
        lo_x = min(mid.x() - half_w, bounds.left() - side_pad + half_w)
        hi_x = max(mid.x() + half_w, bounds.right() + side_pad - half_w)
        lo_y = min(mid.y() - half_h, bounds.top() - top_pad + half_h)
        hi_y = max(mid.y() + half_h, bounds.bottom() + bottom_pad - half_h)
        self.center = QPointF(min(max(self.center.x(), lo_x), hi_x),
                              min(max(self.center.y(), lo_y), hi_y))
        self._repaint_image()

    def _screen_placement(self) -> tuple[QPointF, float]:
        origin = QPointF(self.mapToGlobal(QPoint())) + self._to_screen(QPointF())
        return origin, self._scale()

    def _apply_screen_placement(self, placement: tuple[QPointF, float]) -> None:
        origin, scale = placement
        viewport = QPointF(self.mapToGlobal(QPoint()))
        midpoint = viewport + QPointF(self.width() / 2, self.height() / 2)
        self.fit = False
        self.zoom = scale * self.devicePixelRatioF()
        self.center = (midpoint - origin) / scale
        self._repaint_image()

    def _finish_placement_transfer(self, placement: tuple[QPointF, float]) -> None:
        self._apply_screen_placement(placement)

        def finish():
            if self._transfer_placement is placement:
                self._apply_screen_placement(placement)
                self._transfer_placement = None

        # Qt может окончательно разместить дочерний виджет после показа окна.
        QTimer.singleShot(0, self, finish)

    def resizeEvent(self, e):
        if self._transfer_placement is not None:
            self._apply_screen_placement(self._transfer_placement)
        elif self.fit:
            self._fit()
        else:
            self._clamp()
        super().resizeEvent(e)

    # --- обрезка и редактор слоёв -----------------------------------------------
    @property
    def editor(self):
        if self._editor is None:
            from .photo_editor import PhotoEditor
            self._editor = PhotoEditor()
            self._editor.set_default_brush_for(self.image)
        return self._editor

    @property
    def editing(self):
        return self._editor is not None and self._editor.open

    @property
    def has_edits(self):
        return (self._shape_session is not None
                or bool(self._text_box and self._text_box.text.strip())
                or (self._editor is not None and (self._editor.dirty or self._editor.overlay is not None)))

    @property
    def active_tool(self):
        return self._editor.tool if self._editor is not None else "view"

    @property
    def regions(self):
        if self._regions is None:
            from .photo_regions import RegionTools
            self._regions = RegionTools(self)
        return self._regions

    @regions.setter
    def regions(self, controller):
        self._clear_regions()
        self._regions = controller

    def _clear_regions(self):
        if self._regions is not None:
            self._regions.clear()

    def _snapshot_region(self) -> object | None:
        if self._regions is not None and not self._regions.selection.isEmpty():
            return self._regions.snapshot_state()
        return None

    def toggle_editor(self, show: bool | None = None):
        if self.image.isNull():
            return
        want = (not self.editor.open) if show is None else bool(show)
        self.editor.open = want
        if not want:
            self._finish_stroke()
            self._commit_pending_draw()
            self.editor.tool = "view"
            self.cropping = False
            self.crop_rect = None
            self.reset_interaction()
        self.changed.emit()
        self.update()

    def _has_pending_draw(self) -> bool:
        return self._shape_session is not None or self._text_box is not None

    def merge_annotations(self):
        self._commit_pending_draw()
        self.editor.merge_annotations(self.image)
        self.image = self.editor.current_base(self.image)
        self.changed.emit()
        self.update()

    def _finish_annotation(self, obj):
        self.editor.change_annotation(obj, self.image, self._annotation_index)
        self._annotation_index = self._annotation_preview = None
        self.image = self.editor.current_base(self.image)
        self._content_rect = _content_bounds(self.image)
        self._mip_key = None

    def _reopen_annotation(self, point: QPointF) -> bool:
        if not self.editing or self.cropping:
            return False
        objects = self.editor.active_annotations()
        for index in reversed(range(len(objects))):
            obj = objects[index].copy()
            if isinstance(obj, TextBox):
                if not obj.rect.contains(obj.transform().inverted()[0].map(point)):
                    continue
            elif not ShapeTransformSession(obj).hit_test(point, self._scale()):
                continue
            self.discard_pending_draw()
            self._annotation_index = index
            if self.editor.active_layer == "base":
                self._annotation_preview = self.editor.render_annotations(skip=index)
            self.editor.brush_color = QColor(obj.color)
            self.editor.brush_opacity = obj.opacity
            if isinstance(obj, TextBox):
                self.set_tool("text")
                self.editor.text_style = obj.style.copy()
                self._start_text_box(obj.rect.topLeft(), existing=obj)
            else:
                self.set_tool(obj.kind)
                self.editor.shape_width = round(obj.stroke_width)
                self.editor.shape_mode = obj.mode
                self._shape_session = ShapeTransformSession(obj)
                self._place_annotation_actions()
            self.changed.emit()
            self.update()
            return True
        return False

    def commit_live_shape(self) -> bool:
        if self._shape_session is None:
            return False
        shape = self._shape_session.shape
        if self._annotation_actions is not None:
            self._annotation_actions.hide()
        self._shape_session = None
        self._shape_drawing = None
        self._shape_start = None
        dist = math.hypot(shape.p2.x() - shape.p1.x(), shape.p2.y() - shape.p1.y())
        if dist >= 2.0:
            self._finish_annotation(shape)
        self.changed.emit()
        self.update()
        return True

    def _fit_text_box(self, box):
        rect = box.rect
        rect.setWidth(min(rect.width(), float(self.image.width())))
        rect.moveLeft(max(0.0, min(rect.left(), self.image.width() - rect.width())))
        rect.moveTop(max(0.0, min(rect.top(), self.image.height() - rect.height())))

    def _accept_annotation(self):
        if self._text_box is not None:
            self.commit_text_box()
        else:
            self.commit_live_shape()

    def _place_annotation_actions(self):
        from .photo_editor import _make_tool_icon
        if self._annotation_actions is None:
            actions = self._annotation_actions = QFrame(self)
            actions.setObjectName("TextActions")
            layout = QHBoxLayout(actions)
            layout.setContentsMargins(3, 2, 3, 2)
            layout.setSpacing(2)
            for name, icon, tip, callback in (
                ("apply", "confirm", "Apply", self._accept_annotation),
                ("cancel", "close", "Cancel (Esc)", self.discard_pending_draw),
            ):
                button = QToolButton(actions)
                button.setObjectName(name)
                button.setFocusPolicy(Qt.NoFocus)
                button.setToolTip(tip)
                button.setAccessibleName(tip)
                button.setIcon(_make_tool_icon(icon))
                button.setIconSize(QSize(12, 12))
                button.setFixedSize(21, 20)
                button.clicked.connect(callback)
                layout.addWidget(button)
            actions.adjustSize()
        actions = self._annotation_actions
        box = self._text_box
        if box is None:
            shape = self._shape_session.shape
            bounds = shape.rect()
            center = bounds.center()
            transform = QTransform().translate(center.x(), center.y()).rotate(shape.angle)
            bounds = transform.mapRect(bounds.translated(-center))
        else:
            bounds = box.transform().mapRect(box.rect)
        actions.layout().itemAt(0).widget().setToolTip("Apply (Ctrl+Enter)" if box else "Apply (Enter)")
        top = self._to_screen(bounds.topRight())
        bottom = self._to_screen(bounds.bottomRight())
        x = min(self.width() - actions.width() - 6, max(6, round(top.x()) - actions.width()))
        y = round(top.y()) - actions.height() - 10
        if y < 4:
            y = round(bottom.y()) + 10
        actions.move(x, max(4, min(y, self.height() - actions.height() - 4)))
        actions.show()
        actions.raise_()

    def _sync_text_edit(self, *, apply_style: bool = True) -> None:
        if self._text_box is None or self._text_edit is None:
            return
        self._place_annotation_actions()
        s = self._scale()
        box = self._text_box
        pad_x, pad_y = box.padding()
        tl = self._to_screen(QPointF(box.rect.left() + pad_x, box.rect.top() + pad_y))
        br = self._to_screen(QPointF(box.rect.right() - pad_x, box.rect.bottom() - pad_y))
        geom = QRectF(tl, br).toAlignedRect()
        geom.setWidth(max(24, geom.width()))
        geom.setHeight(max(18, geom.height()))
        self._text_edit.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        if self._text_edit.geometry() != geom:
            self._text_edit.setGeometry(geom)
        if apply_style:
            self._text_edit.apply_visuals(box, s)

    def _on_text_content_changed(self) -> None:
        if self._syncing_text or self._text_box is None or self._text_edit is None:
            return
        self._syncing_text = True
        try:
            text = self._text_edit.toPlainText()
            box = self._text_box
            was_empty = not box.text.strip()
            box.text = text
            max_w = max(140.0, float(self.image.width()) - box.rect.left() - 8.0) if box.auto_width else 0.0
            min_w = 120.0 if box.auto_width else max(80.0, box.rect.width())
            sz = measure_text_box_size(text, box.style, min_width=min_w, auto_width=box.auto_width, max_width=max_w)
            if box.auto_width:
                box.rect.setWidth(float(sz.width()))
            box.rect.setHeight(float(sz.height()))
            self._fit_text_box(box)
            self._sync_text_edit(apply_style=False)
            if was_empty != (not text.strip()):
                self.changed.emit()
            self.update()
        finally:
            self._syncing_text = False

    def _start_text_box(self, img_pt: QPointF, *, box_rect: QRectF | None = None, existing=None) -> None:
        self.commit_text_box()
        style = self.editor.text_style.copy()
        if box_rect is not None:
            auto_w = False
            sz = measure_text_box_size("", style, min_width=max(80.0, box_rect.width()))
            rect = QRectF(box_rect.left(), box_rect.top(), max(80.0, box_rect.width()), max(float(sz.height()), box_rect.height()))
        else:
            auto_w = True
            min_w = max(110.0, min(float(max(110, self.image.width() - int(img_pt.x()) - 8)), style.font_size * 4.0))
            sz = measure_text_box_size("", style, min_width=min_w, auto_width=True)
            rect = QRectF(img_pt.x(), img_pt.y(), float(sz.width()), float(sz.height()))
        box = TextBox(
            rect=rect,
            style=style,
            color=QColor(self.editor.brush_color),
            opacity=float(self.editor.brush_opacity),
            text="",
            auto_width=auto_w,
        )
        if existing is not None:
            box = existing
        self._fit_text_box(box)
        self._show_hint("")
        edit = CanvasTextEdit(self)
        edit.setPlainText(box.text)
        edit.document().undoAvailable.connect(lambda *_: self.changed.emit())
        edit.document().redoAvailable.connect(lambda *_: self.changed.emit())
        edit.committed.connect(self.commit_text_box)
        edit.cancelled.connect(self.discard_pending_draw)
        edit.content_changed.connect(self._on_text_content_changed)
        self._text_box = box
        self._text_edit = edit
        self._sync_text_edit()
        edit.show()
        edit.setFocus()
        if existing is not None:
            edit.selectAll()
        self.changed.emit()
        self.update()

    def commit_text_box(self) -> bool:
        if self._text_box is None:
            return False
        box = self._text_box
        edit = self._text_edit
        if edit is not None:
            box.text = edit.toPlainText()
            edit.hide()
            edit.deleteLater()
        if self._annotation_actions is not None:
            self._annotation_actions.hide()
        self._text_box = None
        self._text_edit = None
        self._text_drag = None
        if box.text.strip():
            self._finish_annotation(box)
            box.style.remember()
        elif self._annotation_index is not None:
            self._finish_annotation(None)
        self.setFocus()
        self.changed.emit()
        self.update()
        return True

    def _commit_pending_draw(self) -> bool:
        a = self.commit_live_shape()
        b = self.commit_text_box()
        return a or b

    def discard_pending_draw(self) -> bool:
        self._annotation_index = self._annotation_preview = None
        had = self._has_pending_draw() or self._shape_drawing is not None
        self._shape_session = None
        self._shape_drawing = None
        self._shape_start = None
        if self._text_edit is not None:
            self._text_edit.hide()
            self._text_edit.deleteLater()
        if self._annotation_actions is not None:
            self._annotation_actions.hide()
        self._text_edit = None
        self._text_box = None
        self._text_drag = None
        self._text_press = None
        self._text_box_draft = None
        if had:
            self.setFocus()
            self.changed.emit()
            self.update()
        return had

    def set_tool(self, tool: str):
        if self._layer_drag:
            self._finish_transform(cancel=True)
        if self.image.isNull():
            return
        self._finish_stroke()
        picking = tool == "eyedropper" or (self.active_tool == "eyedropper" and tool == self._eyedropper_return_tool)
        if tool != self.active_tool and not picking:
            self._commit_pending_draw()
        self._end_space_pan()
        if tool == "crop":
            self.start_crop()
            return
        prev_tool = self.active_tool
        self._pre_crop_state = None
        self._clear_regions()
        if self.cropping:
            self.cancel_crop()
        if tool == "move":
            if self.editor.overlay is None:
                tool = "view"
            else:
                self.editor.active_layer = "overlay"
        if tool in DRAW_TOOLS:
            self.editor.last_draw_tool = tool
        elif tool in SHAPE_TOOLS:
            self.editor.last_shape_tool = tool
        elif tool in ("eraser", "magic_erase", "heal"):
            self.editor.last_eraser_tool = tool
        elif tool in ("rectangle", "ellipse", "lasso", "polygon", "magnetic_lasso", "magic_wand"):
            self.editor.last_select_tool = tool
        if tool == "eyedropper":
            self._eyedropper_return_tool = (
                prev_tool if prev_tool in (*DRAW_TOOLS, *SHAPE_TOOLS, "text")
                else self.editor.last_draw_tool
            )
        self.editor.tool = tool
        if tool in ("eraser", "move", "restore", "eyedropper", "text", *DRAW_TOOLS, *SHAPE_TOOLS, *REGION_TOOLS):
            self.editor.open = True
        if tool in ("eraser", "restore", *DRAW_TOOLS):
            self.setCursor(Qt.BlankCursor)
            if tool in ("blur", "pixelate"):
                self._show_hint(f"{tool.capitalize()}: drag to paint · Shift — straight line · [ ] — px")
            elif tool == "highlighter":
                self._show_hint("Marker: drag to highlight · Shift — straight line · [ ] — px")
            elif tool == "soft_brush":
                self._show_hint("Soft brush: drag to paint · Shift — straight line · [ ] — px")
            else:
                labels = {"brush": "Brush", "eraser": "Eraser (Alt — restore)", "restore": "Restore erased"}
                self._show_hint(f"{labels[tool]}: drag to apply · Shift — straight · [ ] — px")
        elif tool in SHAPE_TOOLS:
            self.setCursor(Qt.CrossCursor)
            self._show_hint("Drag to draw · Shift locks angle / 1:1 · adjust handles · Enter — apply")
        elif tool == "text":
            self.setCursor(Qt.IBeamCursor)
            self._show_hint("Click image to add text · Ctrl+Enter — apply · Esc — cancel")
        elif tool == "eyedropper":
            self.setCursor(Qt.CrossCursor)
            self._show_hint("Eyedropper: click to pick color")
        elif tool in REGION_TOOLS:
            self.setCursor(Qt.CrossCursor)
            self._show_hint({
                "magic_wand": "Click a color to select · Shift adds · Alt subtracts",
                "magic_erase": "Click a color · adjust tolerance · Enter to apply",
                "heal": "Paint over the area to remove · release to fill",
                "rectangle": "Drag a rectangle • Shift to add • Alt to subtract",
                "ellipse": "Drag an ellipse • Shift to add • Alt to subtract",
                "polygon": "Click corners • Backspace to undo • Enter or double-click to close",
                "lasso": "Draw a loop · drag inside to move · Delete to erase",
                "magnetic_lasso": self._magnetic_lasso_hint(),
            }[tool])
        else:
            self.unsetCursor()
        self.changed.emit()
        self.update()

    def set_brush_color(self, color: QColor, *, remember: bool = True):
        if remember:
            self.editor.remember_color(color)
        self.editor.brush_color = QColor(color)
        if self._shape_session is not None:
            self._shape_session.shape.color = QColor(color)
        if self._text_box is not None:
            self._text_box.color = QColor(color)
            self._sync_text_edit()
        self.changed.emit()
        self.update()

    def swap_brush_colors(self):
        col = self.editor.swap_colors()
        if self._shape_session is not None:
            self._shape_session.shape.color = QColor(col)
        if self._text_box is not None:
            self._text_box.color = QColor(col)
            self._sync_text_edit()
        self._show_hint(f"Color {col.name().upper()}")
        self.changed.emit()
        self.update()

    def set_brush_opacity(self, opacity: float):
        op = max(0.05, min(1.0, float(opacity)))
        self.editor.brush_opacity = op
        if self._shape_session is not None:
            self._shape_session.shape.opacity = op
        if self._text_box is not None:
            self._text_box.opacity = op
            self._sync_text_edit()
        self.changed.emit()
        self.update()

    def set_shape_width(self, size: int):
        w = max(1, min(60, int(size)))
        self.editor.shape_width = w
        if self._shape_session is not None:
            self._shape_session.shape.stroke_width = float(w)
        self.changed.emit()
        self.update()

    def set_shape_mode(self, mode: str):
        self.editor.shape_mode = mode
        if self._shape_session is not None:
            self._shape_session.shape.mode = mode
        self.changed.emit()
        self.update()

    def set_text_style(self, style):
        self.editor.text_style = style.copy()
        if self._text_box is not None:
            box = self._text_box
            box.style = style.copy()
            max_w = max(140.0, float(self.image.width()) - box.rect.left() - 8.0) if box.auto_width else 0.0
            min_w = 110.0 if box.auto_width else max(80.0, box.rect.width())
            sz = measure_text_box_size(
                box.text,
                box.style,
                min_width=min_w,
                auto_width=box.auto_width,
                max_width=max_w,
            )
            box.rect.setWidth(float(sz.width()) if box.auto_width else max(box.rect.width(), float(sz.width())))
            box.rect.setHeight(float(sz.height()))
            self._fit_text_box(box)
            self._sync_text_edit()
        self.changed.emit()
        self.update()

    def begin_angle_edit(self):
        if not self.image.isNull():
            self._finish_stroke()
            self.editor.push_undo(self.image)

    def set_active_angle(self, angle: float):
        if self.image.isNull():
            return
        self._clear_regions()
        old_center = QRectF(self.image.rect()).center()
        self.editor.set_active_angle(angle, self.image)
        self.image = self.editor.current_base(self.image)
        self._content_rect = _content_bounds(self.image)
        self._mip_key = None
        if self.editor.active_layer == "base":
            offset = QRectF(self.image.rect()).center() - old_center
            if self.editor.overlay is not None:
                self.editor.overlay.rect.translate(offset)
            if self.fit:
                self._fit()
            else:
                self.center += offset
                self._clamp()
        self.changed.emit()
        self.update()

    def set_active_layer(self, layer: str):
        if self._layer_drag:
            self._finish_transform(cancel=True)
        self._finish_stroke()
        self._commit_pending_draw()
        if layer == "overlay" and self.editor.overlay is None:
            layer = "base"
        self._clear_regions()
        self.editor.active_layer = layer
        if layer == "overlay" and self.active_tool == "view":
            self.editor.tool = "move"
        if layer == "base" and self.active_tool == "move":
            self.editor.tool = "view"
        self.changed.emit()
        self.update()

    def _step_tool_size(self, delta: int):
        if self.active_tool in SHAPE_TOOLS:
            self.set_shape_width(self.editor.shape_width + delta)
            self._size_preview_timer.start()
        elif self.active_tool == "text":
            st = self.editor.text_style.copy()
            st.font_size = max(6, min(999, st.font_size + delta * 2))
            self.set_text_style(st)
        else:
            self.set_brush_size(self.editor.brush_size + delta)
            self._size_preview_timer.start()

    def set_brush_size(self, size: int):
        self.editor.brush_size = max(1, min(180, int(size)))
        self.changed.emit()
        self.update()

    def add_overlay_image(self, img: QImage) -> bool:
        if self.image.isNull() or img.isNull():
            return False
        self._finish_stroke()
        self._commit_pending_draw()
        region_state = self._snapshot_region()
        self._clear_regions()
        self._pre_crop_state = None
        self.cancel_crop()
        if self.editor.add_overlay(img, self.image, region_state=region_state):
            self.image = self.editor.current_base(self.image)
            self.unsetCursor()
            self._show_hint("Layer 2 added — drag to move, corners to resize")
            self.changed.emit()
            self.update()
            return True
        return False

    def remove_overlay(self):
        self._finish_stroke()
        self._commit_pending_draw()
        region_state = self._snapshot_region()
        self._clear_regions()
        if self.editor.remove_overlay(self.image, region_state=region_state):
            self._show_hint("Layer 2 removed")
            self.changed.emit()
            self.update()

    def copy_image(self, *, merged=False, cut=False):
        if self.image.isNull():
            return False
        selected = self._regions is not None and not self.regions.selection.isEmpty()
        if cut and not selected:
            self._show_hint("Select an area to cut")
            return False
        if selected and not merged:
            image = self.regions.copy_selection()
        else:
            image = self.composite_image()
        if image.isNull():
            return False
        QApplication.clipboard().setImage(image)
        if cut:
            self.regions.delete_selection()
        self._show_hint("Selection cut" if cut else "Copied to clipboard")
        return True

    def redo_edit(self):
        return self.undo_edit(redo=True)

    def _pending_edit(self) -> bool:
        return (
            self._layer_drag is not None
            or self.crop_rect is not None
            or self._has_pending_draw()
            or (self._regions is not None and self._regions.has_pending_edit())
        )

    def _blocking_redo(self) -> bool:
        return (
            self._layer_drag is not None
            or self.crop_rect is not None
            or self._has_pending_draw()
            or (
                self._regions is not None
                and (
                    self._regions.drag is not None
                    or self._regions.stroke is not None
                    or self._regions.seed is not None
                    or self._regions._request is not None
                    or not self._regions.preview.isNull()
                )
            )
        )

    def can_undo_edit(self) -> bool:
        if self._text_edit is not None:
            return self._text_edit.document().isUndoAvailable()
        return self._pending_edit() or (self._editor is not None and self._editor.can_undo())

    def can_redo_edit(self) -> bool:
        if self._text_edit is not None:
            return self._text_edit.document().isRedoAvailable()
        return self._editor is not None and not self._blocking_redo() and self._editor.can_redo()

    def undo_edit(self, *, redo=False) -> bool:
        if self._text_edit is not None:
            if redo:
                self._text_edit.redo()
            else:
                self._text_edit.undo()
            self._text_edit.setFocus()
            return True
        # Cancel the visible gesture before touching either pixel history stack.
        if redo:
            if self._blocking_redo():
                return False
        elif self._pending_edit():
            if self._layer_drag is not None:
                self._finish_transform(cancel=True)
            elif self.crop_rect is not None:
                self.cancel_crop()
            elif self._has_pending_draw():
                self.discard_pending_draw()
            else:
                return self.regions.undo_pending()
            return True
        if self._editor is None:
            return False
        if self._erase_last is not None:
            if redo:
                return False
            self._finish_stroke()
        old_size = self.image.size()
        old_angle = self.editor.base_angle
        cur_region = self._snapshot_region()
        ok = (
            self.editor.redo(current_region_state=cur_region)
            if redo
            else self.editor.undo(current_region_state=cur_region)
        )
        if not ok:
            return False
        self._erase_last = None
        region_state = getattr(self.editor, "last_region_state", None)
        if region_state is not None:
            self.regions.restore_state(region_state)
        else:
            self._clear_regions()
        self.image = self.editor.current_base(self.image)
        if not self.image.isNull():
            self._content_rect = _content_bounds(self.image)
            if self.image.size() != old_size:
                if self.fit:
                    self._fit()
                else:
                    if self.editor.base_angle != old_angle:
                        self.center += QPointF(self.image.width() - old_size.width(),
                                               self.image.height() - old_size.height()) / 2
                    self._clamp()
        self._mip_key = None
        self._show_hint("Redone" if redo else "Undone")
        self.changed.emit()
        self.update()
        return True

    def composite_image(self) -> QImage:
        if self._editor is None:
            return QImage(self.image)
        if not self._has_pending_draw():
            return self.editor.flatten(self.image)
        # Compose without committing, touching the undo stack or ending text input.
        from copy import copy
        preview = copy(self.editor)
        preview._undo = []
        preview._redo = []
        if preview.overlay is not None:
            preview.overlay = preview.overlay.copy()
        obj = self._text_box or self._shape_session.shape
        if isinstance(obj, TextBox) and not obj.text.strip():
            if self._annotation_index is None:
                return preview.flatten(self.image)
            obj = None
        preview.change_annotation(obj, self.image, self._annotation_index)
        return preview.flatten(self.image)

    def apply_region_result(self, result: QImage, *, region_state: object | None = None):
        if result.isNull():
            return
        self.editor.replace_active_pixels(result, self.image, region_state=region_state)
        self.image = self.editor.current_base(self.image)
        self._content_rect = _content_bounds(self.image)
        self._mip_key = None
        self.changed.emit()
        self.update()

    def start_crop(self):
        self._finish_stroke()
        self._commit_pending_draw()
        self._end_space_pan()
        prev_tool = self.active_tool
        region_state = self._snapshot_region()
        self._clear_regions()
        if self.image.isNull():
            self._pre_crop_state = None
            return
        self._pre_crop_state = (prev_tool, region_state) if region_state is not None else None
        self.cropping = True
        self.editor.tool = "crop"
        self.crop_rect = None
        self.setCursor(Qt.CrossCursor)
        target = "Layer 2" if self._cropping_overlay() else "canvas"
        action = "apply" if self._crop_in_editor() else "save a copy"
        self._show_hint(f"Drag a frame ({target}) · Enter — {action} · Esc — cancel")
        self.changed.emit()

    def cancel_crop(self):
        pre_crop = self._pre_crop_state
        self._pre_crop_state = None
        self.cropping = False
        self.crop_rect = None
        self._crop_start = None
        if pre_crop is not None:
            prev_tool, region_state = pre_crop
            self.regions.restore_state(region_state)
            if prev_tool in REGION_TOOLS:
                self.editor.tool = prev_tool
                self.setCursor(Qt.CrossCursor)
            else:
                if self.active_tool == "crop":
                    self.editor.tool = "view"
                self.unsetCursor()
        else:
            if self.active_tool == "crop":
                self.editor.tool = "view"
            self.unsetCursor()
        self.changed.emit()
        self.update()

    def finish_crop(self):
        if (self.cropping and self.crop_rect is not None
                and self.crop_rect.width() >= 2 and self.crop_rect.height() >= 2):
            r = QRectF(self.crop_rect).toAlignedRect()
            if not self._cropping_overlay():
                r = r.intersected(self.image.rect())
            if r.width() < 2 or r.height() < 2:
                self.cancel_crop()
                return
            pre_crop = self._pre_crop_state
            self._pre_crop_state = None
            self.cancel_crop()
            if self._crop_in_editor():
                region_state = pre_crop[1] if pre_crop is not None else None
                ok, msg = self.editor.crop_active(r, self.image, region_state=region_state)
                if ok:
                    self.image = self.editor.current_base(self.image)
                    self._content_rect = _content_bounds(self.image)
                    self._mip_key = None
                    if self.editor.active_layer == "base":
                        self.fit = True
                        self._fit()
                    self._show_hint(msg)
                    self.changed.emit()
                    self.update()
            else:
                self.crop_finished.emit(r)
        else:
            self.cancel_crop()

    def _crop_in_editor(self) -> bool:
        return self.editor.open or self.editor.dirty or self.editor.overlay is not None

    def _cropping_overlay(self) -> bool:
        return self.editor.active_layer == "overlay" and self.editor.overlay is not None

    def _paint_stroke_step(self, p1: QPointF, p2: QPointF, modifiers) -> None:
        if self.active_tool in DRAW_TOOLS:
            self.editor.brush_segment(p1, p2, self.image, kind=self.active_tool)
        elif self.active_tool == "restore" or bool(modifiers & Qt.AltModifier):
            self.editor.restore_segment(p1, p2, self.image)
        else:
            self.editor.erase_segment(p1, p2, self.image)

    def _paint_smooth_to(self, pt: QPointF, modifiers) -> None:
        """Сгладить быстрый свободный мазок квадратичной кривой Безье через середины отрезков."""
        if self._stroke_smooth is None:
            if self._erase_last is not None and self._erase_last != pt:
                self._paint_stroke_step(self._erase_last, pt, modifiers)
                self._erase_last = pt
            return
        prev_raw, prev_mid = self._stroke_smooth
        if math.hypot(pt.x() - prev_raw.x(), pt.y() - prev_raw.y()) < 1.25:
            return
        new_mid = QPointF((prev_raw.x() + pt.x()) * 0.5, (prev_raw.y() + pt.y()) * 0.5)
        steps = 4
        cur_p = prev_mid
        for i in range(1, steps + 1):
            t = i / steps
            mt = 1.0 - t
            q = QPointF(
                mt * mt * prev_mid.x() + 2.0 * mt * t * prev_raw.x() + t * t * new_mid.x(),
                mt * mt * prev_mid.y() + 2.0 * mt * t * prev_raw.y() + t * t * new_mid.y(),
            )
            self._paint_stroke_step(cur_p, q, modifiers)
            cur_p = q
        self._stroke_smooth = (pt, new_mid)
        self._erase_last = new_mid

    def _finish_stroke(self) -> bool:
        if self._editor is None or (self._erase_last is None and self.editor._stroke_buf is None):
            return False
        if self._stroke_smooth is not None and self._erase_last is not None:
            last_raw, last_mid = self._stroke_smooth
            if math.hypot(last_raw.x() - last_mid.x(), last_raw.y() - last_mid.y()) > 0.4:
                self._paint_stroke_step(last_mid, last_raw, QApplication.keyboardModifiers())
        self._stroke_smooth = None
        if self.editor._stroke_buf is not None and self.editor._stroke_target == "base":
            self._mips.clear()
            self._mip_key = None
        self.editor.commit_brush_stroke(self.image)
        self.image = self.editor.current_base(self.image)
        self._erase_last = None
        return True

    def reset_interaction(self):
        """Сбросить зажатое перетаскивание или рамку (напр., при переключении режима)."""
        self._drag = None
        self._win_drag_origin = None
        self._crop_start = None
        self._erase_last = None
        self._stroke_anchor = None
        self._stroke_smooth = None
        self._layer_drag = None
        self._base_turn = None
        self._space_pan = False
        self._pre_crop_state = None
        self.discard_pending_draw()
        self._clear_regions()
        if not self.cropping and self.active_tool not in ("eraser", "restore", *DRAW_TOOLS):
            self.unsetCursor()

    # --- мышь ----------------------------------------------------------------------
    def _base_frame(self):
        from .photo_editor import OverlayLayer

        original = self.editor._base_unrotated
        size = (original if original is not None else self.image).size()
        rect = QRectF(QPointF(), size.toSizeF())
        rect.moveCenter(QRectF(self.image.rect()).center())
        return OverlayLayer(QImage(), rect, self.editor.base_angle)

    def _corner_target(self, pos):
        if (not self.editing or self.active_tool not in ("view", "move") or self._space_pan
                or self.image.isNull() or getattr(self.window(), "pure_mode", False)):
            return None, None
        from .photo_transform import hit_test

        point = self._to_image(pos)
        if self.editor.active_layer == "overlay" and self.editor.overlay is not None:
            layer = self.editor.overlay
            hit = hit_test(layer, point, self._scale())
            return layer, hit if self.active_tool == "move" or hit == "rotate" else None
        frame = self._base_frame()
        local = frame._to_local(point)
        rect = frame.rect
        radius = min(22 / self._scale(), min(rect.width(), rect.height()) * .35)
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
            if (local - corner).manhattanLength() <= radius * 1.25:
                return frame, "rotate"
        return None, None

    def wheelEvent(self, e):
        if self._layer_drag:
            e.accept()
            return
        dy = e.angleDelta().y()
        if not dy:
            return
        wname = wheel_name(e)
        win = self.window()
        owner = getattr(win, "owner", win)
        if (self.active_tool in ("eraser", "restore", "text", *DRAW_TOOLS, *SHAPE_TOOLS)
                and (e.modifiers() & Qt.ShiftModifier)
                and not (wname and hasattr(owner, "has_photo_shortcut") and owner.has_photo_shortcut(wname))):
            step = 4 if dy > 0 else -4
            self._step_tool_size(step)
            return
        if wname and hasattr(owner, "_run_photo_shortcut") and owner._run_photo_shortcut(wname):
            e.accept()
            return
        factor = 1.15 ** (dy / 120)
        self.zoom_at(factor, e.position())

    def _can_drag_window(self) -> bool:
        win = self.window()
        if (win is None or win.isFullScreen() or win.isMaximized()
                or getattr(win, "pure_mode", False)):
            return False
        active_win = QApplication.activeWindow()
        if active_win is not None and active_win is not win:
            return False
        if QApplication.activePopupWidget() is not None or QApplication.activeModalWidget() is not None:
            return False
        if self.cropping or self.editing or self._space_pan or self.image.isNull():
            return False
        if not Settings().photo_drag_window:
            return False
        s = self._scale()
        return (self.image.width() * s <= self.width() + 1.0
                and self.image.height() * s <= self.height() + 1.0)

    def mousePressEvent(self, e):
        if e.button() == Qt.MiddleButton:
            self._drag = (e.position(), QPointF(self.center))
            self.setCursor(Qt.ClosedHandCursor)
            e.accept()
            return
        if e.button() == Qt.LeftButton:
            if self.cropping:
                pt = self._to_image(e.position())
                self._crop_start = pt
                self.crop_rect = QRectF(pt, pt)
                self.changed.emit()
            elif self.active_tool in REGION_TOOLS and not self._space_pan:
                self.regions.set_manual_straight(self._is_straight_held(e.modifiers()))
                self.regions.press(self._to_image(e.position()), e.modifiers())
                self.changed.emit()
                self.update()
            elif self.active_tool == "eyedropper" and not self.image.isNull():
                pt = self._to_image(e.position())
                picked = self.editor.pick_color(pt, self.image)
                if picked is not None:
                    self.set_brush_color(picked)
                    self._show_hint(f"Picked {picked.name().upper()}")
                self.set_tool(self._eyedropper_return_tool or "brush")
            elif self._is_quick_pick_held(e.modifiers(), allow_picked=True):
                pt = self._to_image(e.position())
                picked = self.editor.pick_color(pt, self.image)
                self._quick_pick_dragging = True
                self._quick_pick_picked = False
                self._quick_pick_prev_color = QColor(self.editor.brush_color)
                if picked is not None:
                    self.set_brush_color(picked, remember=False)
                e.accept()
                return
            elif self.active_tool in DRAW_TOOLS and not self._space_pan and not self.image.isNull():
                pt = self._to_image(e.position())
                self._erase_last = pt
                self._stroke_anchor = pt
                self._stroke_smooth = (pt, pt)
                self.editor.begin_brush_stroke(self.image, kind=self.active_tool)
                self.editor.brush_segment(pt, pt, self.image, kind=self.active_tool)
                self.image = self.editor.base_image if self.editor.base_image is not None else self.image
                self.update()
            elif self.active_tool in SHAPE_TOOLS and not self._space_pan and not self.image.isNull():
                pt = self._to_image(e.position())
                if self._shape_session is not None:
                    hit = self._shape_session.hit_test(pt, self._scale())
                    if hit:
                        self._shape_session.begin_drag(hit, pt)
                        self._update_shape_cursor(hit)
                        e.accept()
                        return
                    self.commit_live_shape()
                self._shape_start = pt
                self._shape_drawing = LiveShape(
                    kind=self.active_tool,
                    p1=pt,
                    p2=pt,
                    mode=self.editor.shape_mode,
                    stroke_width=float(self.editor.shape_width),
                    color=QColor(self.editor.brush_color),
                    opacity=float(self.editor.brush_opacity),
                )
                self.update()
            elif self.active_tool == "text" and not self._space_pan and not self.image.isNull():
                pt = self._to_image(e.position())
                if self._text_box is not None:
                    hit = self._hit_text_box(pt)
                    if hit == "input":
                        self._position_text_cursor(pt, bool(e.modifiers() & Qt.ShiftModifier))
                        self._text_drag = (hit, pt, self._text_box.copy())
                        e.accept()
                        return
                    if hit:
                        self._text_drag = (hit, pt, self._text_box.copy())
                        self.setCursor(Qt.SizeFDiagCursor if hit == "resize" else Qt.SizeAllCursor)
                        e.accept()
                        return
                    self.commit_text_box()
                    e.accept()
                    return
                self._text_press = (e.position(), pt)
                self._text_box_draft = None
            elif self.active_tool in ("eraser", "restore") and not self._space_pan and not self.image.isNull():
                pt = self._to_image(e.position())
                self.editor.push_undo(self.image)
                self._erase_last = pt
                self._stroke_smooth = (pt, pt)
                restore = (self.active_tool == "restore") or bool(e.modifiers() & Qt.AltModifier)
                if restore:
                    self.editor.restore_segment(pt, pt, self.image)
                else:
                    self.editor.erase_segment(pt, pt, self.image)
                self.image = self.editor.base_image if self.editor.base_image is not None else self.image
                self.update()
            elif self.editing and self.active_tool in ("move", "view") and not self._space_pan:
                from .photo_transform import TransformDrag, hover_cursor
                layer, hit = self._corner_target(e.position())
                if hit:
                    if layer is not self.editor.overlay:
                        self._base_turn = layer
                    self._layer_drag = TransformDrag.begin(layer, self._to_image(e.position()), hit)
                    hover_cursor(self, hit)
                    self.changed.emit()
                else:
                    self._drag = (e.position(), QPointF(self.center))
                    self.setCursor(Qt.ClosedHandCursor)
            elif self._can_drag_window():
                self._win_drag_origin = e.globalPosition().toPoint()
            else:
                self._drag = (e.position(), QPointF(self.center))
                self.setCursor(Qt.ClosedHandCursor)
            e.accept()
            return
        if e.button() == Qt.BackButton:
            self.step(-1)
        elif e.button() == Qt.ForwardButton:
            self.step(+1)
        super().mousePressEvent(e)

    def _update_brush_area(self, previous, current, anchor=None):
        radius = math.ceil(self.editor.brush_size * self._scale()) + 6
        area = QRectF(previous, current).normalized()
        if anchor is not None:
            area = area.united(QRectF(self._to_screen(anchor), self._to_screen(anchor) + QPointF(1, 1)))
        self.update(area.toAlignedRect().adjusted(-radius, -radius, radius, radius))

    def mouseMoveEvent(self, e):
        previous = self._hover_pos or e.position()
        self._hover_pos = e.position()
        if self._quick_pick_dragging and (e.buttons() & Qt.LeftButton) and not self.image.isNull():
            picked = self.editor.pick_color(self._to_image(e.position()), self.image)
            if picked is not None:
                self.set_brush_color(picked, remember=False)
            self.update()
            e.accept()
            return
        if (self.active_tool == "eyedropper" or self._is_quick_pick_held(e.modifiers())) and not self.image.isNull():
            self.update()
        if self.active_tool in REGION_TOOLS and self._drag is None:
            self.regions.set_manual_straight(self._is_straight_held(e.modifiers()))
            pt = self._to_image(e.position())
            if e.buttons() & Qt.LeftButton:
                self.regions.move(pt, e.modifiers())
            else:
                self.regions.hover(pt, e.modifiers())
            e.accept()
            return
        if self.editing and self.active_tool in ("move", "view") and not e.buttons():
            from .photo_transform import hover_cursor
            _, hit = self._corner_target(e.position())
            if hit:
                hover_cursor(self, hit)
            else:
                self.unsetCursor()
        if self._crop_start is not None:
            pt = self._to_image(e.position())
            r = QRectF(self._crop_start, pt).normalized()
            bounds = QRectF(self.image.rect())
            if self._cropping_overlay():
                ov = self.editor.overlay
                if abs(ov.angle) > 1e-4:
                    c = ov.rect.center()
                    ov_bounds = QTransform().translate(c.x(), c.y()).rotate(ov.angle).translate(-c.x(), -c.y()).mapRect(ov.rect)
                else:
                    ov_bounds = ov.rect
                bounds = bounds.united(ov_bounds)
            self.crop_rect = r.intersected(bounds)
            self.update()
        elif self._shape_session is not None and self._shape_session.active_handle is not None:
            if e.buttons() & Qt.LeftButton:
                self._shape_session.update_drag(
                    self._to_image(e.position()),
                    shift=bool(e.modifiers() & Qt.ShiftModifier),
                )
                self._place_annotation_actions()
                self.update()
            else:
                self._shape_session.end_drag()
                self.changed.emit()
                self.update()
        elif self._shape_drawing is not None:
            if e.buttons() & Qt.LeftButton and self._shape_start is not None:
                pt = self._to_image(e.position())
                self._shape_drawing.p2 = constrain_shape_point(
                    self._shape_drawing.kind,
                    self._shape_start,
                    pt,
                    bool(e.modifiers() & Qt.ShiftModifier),
                )
                self.update()
            else:
                self._finish_shape_drawing()
        elif self._text_press is not None:
            start_scr, start_img = self._text_press
            if e.buttons() & Qt.LeftButton:
                if (e.position() - start_scr).manhattanLength() >= 6.0:
                    self._text_box_draft = QRectF(start_img, self._to_image(e.position())).normalized()
                    self.update()
            else:
                self._finish_text_press(e.position())
        elif self._text_drag is not None and self._text_box is not None:
            if e.buttons() & Qt.LeftButton:
                self._drag_text(self._to_image(e.position()), bool(e.modifiers() & Qt.ShiftModifier))
            else:
                self._text_drag = None
        elif self._erase_last is not None:
            if not (e.buttons() & Qt.LeftButton):
                self._finish_stroke()
                self._stroke_anchor = None
                self.changed.emit()
                self.update()
            else:
                pt = self._to_image(e.position())
                dirty_start = self._erase_last
                if self.active_tool in DRAW_TOOLS and (e.modifiers() & Qt.ShiftModifier) and self._stroke_anchor is not None:
                    dirty_start = self._stroke_anchor
                    self._stroke_smooth = None
                    self._erase_last = pt
                    self.editor.preview_straight_stroke(self._stroke_anchor, pt, self.image)
                else:
                    if self.active_tool in DRAW_TOOLS:
                        self.editor.end_straight_stroke()
                    self._paint_smooth_to(pt, e.modifiers())
                self.image = self.editor.base_image if self.editor.base_image is not None else self.image
                self._update_brush_area(previous, e.position(), dirty_start)
        elif self._layer_drag is not None:
            layer = self._base_turn or self.editor.overlay
            if e.buttons() & Qt.LeftButton:
                self._layer_drag.apply(layer, self._to_image(e.position()),
                                       bool(e.modifiers() & Qt.ShiftModifier))
                if self._layer_drag.handle == "rotate":
                    self._show_hint(f"{layer.angle:.1f}°")
                self.update()
            else:
                self._finish_transform()
        elif self._win_drag_origin is not None:
            if not (e.buttons() & Qt.LeftButton) or not self._can_drag_window():
                self._win_drag_origin = None
            elif (e.globalPosition().toPoint() - self._win_drag_origin).manhattanLength() >= QApplication.startDragDistance():
                self._win_drag_origin = None
                from .titlebar import start_system_drag

                start_system_drag(self.window(), source=self)
                return
        elif self._drag is not None:
            if not (e.buttons() & (Qt.LeftButton | Qt.MiddleButton)):
                self._drag = None
                if not self.cropping:
                    self._restore_tool_cursor()
            else:
                self._transfer_placement = None
                start, center = self._drag
                s = self._scale()
                d = e.position() - start
                self.center = QPointF(center.x() - d.x() / s, center.y() - d.y() / s)
                self.fit = False
                self._clamp()
        elif not e.buttons() and self._shape_session is not None and self.active_tool in SHAPE_TOOLS:
            self._update_shape_cursor(self._shape_session.hit_test(self._to_image(e.position()), self._scale()))
        elif not e.buttons() and self._text_box is not None and self.active_tool == "text":
            hit = self._hit_text_box(self._to_image(e.position()))
            cursors = {"scale": Qt.SizeFDiagCursor, "rotate": Qt.CrossCursor,
                       "left": Qt.SizeHorCursor, "right": Qt.SizeHorCursor, "move": Qt.SizeAllCursor}
            self.setCursor(cursors.get(hit, Qt.IBeamCursor))
        elif self.active_tool in ("eraser", "restore", *DRAW_TOOLS):
            self._update_brush_area(previous, e.position())

    def _hit_text_box(self, img_pt: QPointF) -> str | None:
        box = self._text_box
        if box is None:
            return None
        pt = box.transform().inverted()[0].map(img_pt)
        rect = box.rect
        scale = max(self._scale(), 0.01)
        dx = abs(pt.x() - rect.center().x()) - rect.width() / 2
        dy = abs(pt.y() - rect.center().y()) - rect.height() / 2
        distance = math.hypot(dx, dy) * scale
        if distance <= 8:
            return "scale"
        if distance <= 23 and max(dx, dy) > 0:
            return "rotate"
        if abs(dx) * scale <= 9 and abs(pt.y() - rect.center().y()) * scale <= 8:
            return "left" if pt.x() < rect.center().x() else "right"
        if max(dx, dy) * scale < -3:
            return "input"
        return "move" if max(dx, dy) * scale <= 10 else None

    def _position_text_cursor(self, point, selecting):
        from PySide6.QtGui import QTextCursor
        edit = self._text_edit
        target = edit.textCursor()
        mode = QTextCursor.KeepAnchor if selecting else QTextCursor.MoveAnchor
        target.setPosition(text_position(self._text_box, point), mode)
        edit.setTextCursor(target)
        edit.setFocus()

    def _drag_text(self, point, snap):
        kind, start, original = self._text_drag
        box = self._text_box
        center = original.rect.center()
        a, b = start - center, point - center
        if kind == "input":
            self._position_text_cursor(point, True)
            return
        if kind == "rotate":
            angle = original.angle + math.degrees(math.atan2(b.y(), b.x()) - math.atan2(a.y(), a.x()))
            box.angle = round(angle / 15) * 15 if snap else angle
        elif kind == "move":
            box.rect = original.rect.translated(point - start)
            for axis, length in (("x", self.image.width()), ("y", self.image.height())):
                delta = length / 2 - getattr(box.rect.center(), axis)()
                if abs(delta * self._scale()) < 6:
                    box.rect.translate(delta if axis == "x" else 0, delta if axis == "y" else 0)
        else:
            box.auto_width = False
            if kind == "scale":
                factor = math.hypot(b.x(), b.y()) / max(1, math.hypot(a.x(), a.y()))
                size = max(6, min(999, round(original.style.font_size * factor)))
                width = original.rect.width() * size / original.style.font_size
                box.style.font_size = size
                self.editor.text_style = box.style.copy()
            else:
                inv = original.transform().inverted()[0]
                delta = (inv.map(point) - inv.map(start)).x()
                width = original.rect.width() + (delta if kind == "right" else -delta)
            width = max(32, min(self.image.width(), width))
            height = measure_text_box_size(box.text, box.style, min_width=width).height()
            box.rect = QRectF(0, 0, width, height)
            if kind != "scale":
                shift = (width - original.rect.width()) * (0.5 if kind == "right" else -0.5)
                center = original.transform().map(center + QPointF(shift, 0))
            box.rect.moveCenter(center)
        self._fit_text_box(box)
        self._sync_text_edit()
        self.update()

    def _update_shape_cursor(self, hit: str | None) -> None:
        if hit == "body":
            self.setCursor(Qt.SizeAllCursor)
        elif hit in ("tl", "br"):
            self.setCursor(Qt.SizeFDiagCursor)
        elif hit in ("tr", "bl"):
            self.setCursor(Qt.SizeBDiagCursor)
        elif hit in ("t", "b"):
            self.setCursor(Qt.SizeVerCursor)
        elif hit in ("l", "r"):
            self.setCursor(Qt.SizeHorCursor)
        else:
            self.setCursor(Qt.CrossCursor)

    def _finish_shape_drawing(self) -> None:
        shape = self._shape_drawing
        self._shape_drawing = None
        self._shape_start = None
        if shape is not None and math.hypot(shape.p2.x() - shape.p1.x(), shape.p2.y() - shape.p1.y()) >= 2.0:
            self._shape_session = ShapeTransformSession(shape)
            self._place_annotation_actions()
            self._show_hint("Drag handles to adjust · Enter — apply · Esc — cancel")
        self.changed.emit()
        self.update()

    def _finish_text_press(self, pos: QPointF) -> None:
        press = self._text_press
        draft = self._text_box_draft
        self._text_press = None
        self._text_box_draft = None
        if press is None:
            return
        start_scr, start_img = press
        if draft is not None and (pos - start_scr).manhattanLength() >= 6.0 and draft.width() >= 12.0:
            self._start_text_box(draft.topLeft(), box_rect=draft)
        else:
            self._start_text_box(start_img)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._quick_pick_dragging:
            self._quick_pick_dragging = False
            self._quick_pick_picked = True
            prev = self._quick_pick_prev_color
            self._quick_pick_prev_color = None
            cur = self.editor.brush_color
            if prev is not None and prev.isValid() and prev.name().lower() != cur.name().lower():
                self.editor.prev_brush_color = QColor(prev)
            self.editor.remember_color(cur)
            self._show_hint(f"Picked {cur.name().upper()}")
            self._restore_tool_cursor()
            self.changed.emit()
            self.update()
            e.accept()
            return
        if (e.button() == Qt.LeftButton and self.active_tool in REGION_TOOLS
                and self._drag is None):
            self.regions.set_manual_straight(self._is_straight_held(e.modifiers()))
            self.regions.release(self._to_image(e.position()), e.modifiers())
            e.accept()
            return
        if self._crop_start is not None:
            self._crop_start = None
            if (self.crop_rect is not None
                    and self.crop_rect.width() >= 2 and self.crop_rect.height() >= 2):
                r = self.crop_rect.toAlignedRect()
                action = "apply" if self._crop_in_editor() else "save a copy"
                self._show_hint(f"{r.width()} × {r.height()} · Enter — {action} · Esc — cancel")
        if e.button() == Qt.LeftButton and self._finish_stroke():
            self._stroke_anchor = None
            self.changed.emit()
            self.update()
        self._stroke_anchor = None
        if e.button() == Qt.LeftButton and self._shape_drawing is not None:
            self._finish_shape_drawing()
        if e.button() == Qt.LeftButton and self._shape_session is not None and self._shape_session.active_handle is not None:
            self._shape_session.end_drag()
            self.changed.emit()
            self.update()
        if e.button() == Qt.LeftButton and self._text_press is not None:
            self._finish_text_press(e.position())
        if e.button() == Qt.LeftButton and self._text_drag is not None:
            selecting = self._text_drag[0] == "input"
            self._text_drag = None
            self.changed.emit()
            if selecting:
                self._text_edit.setFocus()
            else:
                self.setFocus()
            self.update()
        if self._layer_drag is not None and e.button() == Qt.LeftButton:
            layer = self._base_turn or self.editor.overlay
            if layer:
                self._layer_drag.apply(layer, self._to_image(e.position()),
                                       bool(e.modifiers() & Qt.ShiftModifier))
            self._finish_transform()
        self._win_drag_origin = None
        if self._drag is not None:
            self._drag = None
            if self.cropping or self.active_tool in ("eyedropper", *SHAPE_TOOLS, *REGION_TOOLS):
                self.setCursor(Qt.CrossCursor)
            elif self.active_tool == "text":
                self.setCursor(Qt.IBeamCursor)
            elif self.active_tool in ("eraser", "restore", *DRAW_TOOLS):
                self.setCursor(Qt.BlankCursor)
            else:
                self.unsetCursor()
        e.accept()

    def _finish_transform(self, *, cancel=False):
        drag, self._layer_drag = self._layer_drag, None
        if self._base_turn is not None:
            frame, self._base_turn = self._base_turn, None
            if not cancel and abs(frame.angle - drag.angle) > 1e-4:
                self.begin_angle_edit()
                self.set_active_angle(frame.angle)
            self._show_hint()
        layer = self.editor.overlay
        if drag and layer and self.editor.active_layer == "overlay":
            rect, angle = layer.rect, layer.angle
            drag.restore(layer)
            if not cancel and (rect != layer.rect or angle != layer.angle):
                self.editor.push_undo(self.image)
                layer.rect, layer.angle = rect, angle
                self.editor.dirty = True
        self.unsetCursor()
        self.changed.emit()
        self.update()

    def leaveEvent(self, e):
        self._hover_pos = None
        if self.active_tool in ("eraser", "restore", *DRAW_TOOLS):
            self.update()
        super().leaveEvent(e)

    def mouseDoubleClickEvent(self, e):
        if (e.button() == Qt.LeftButton and self.active_tool in ("text", "view", "move", *SHAPE_TOOLS)
                and not (self._text_box and self._text_box.text) and self._shape_session is None
                and self._reopen_annotation(self._to_image(e.position()))):
            e.accept()
            return
        if e.button() == Qt.LeftButton and self._shape_session is not None:
            self.commit_live_shape()
            e.accept()
            return
        if e.button() == Qt.LeftButton and (self.active_tool == "polygon" or (
                self.active_tool == "magnetic_lasso" and self.regions.magnetic_points)):
            self.regions.finish_polygon()
            e.accept()
            return
        if (e.button() == Qt.LeftButton and not self.cropping
                and self.active_tool not in ("eraser", "restore", "eyedropper", "move", "text", *DRAW_TOOLS, *SHAPE_TOOLS, *REGION_TOOLS)):
            self.reset_interaction()
            self.toggle_fit(e.position())

    def reset_zoom(self):
        """Сбросить масштаб по клавише 0."""
        if self.screen_fit:
            self.screen_fit = "fit"
            self.fit = True
            self._fit()
            self.changed.emit()
        elif not self.fit:
            self.toggle_fit()

    def handle_key(self, name: str, *, is_repeat: bool = False) -> bool:
        """Клавиши просмотра (имена — как в keys.key_name). True — обработано."""
        if self.editing and name == "Ctrl+a":
            if self.active_tool not in REGION_TOOLS or self.active_tool in ("magic_erase", "heal"):
                self.set_tool("rectangle")
            self.regions.select_all()
            return True
        if self._layer_drag and name in ("ESC", "ENTER"):
            self._finish_transform(cancel=name == "ESC")
            return True
        if self.active_tool == "move" and self.editor.overlay and name == "DEL":
            self.remove_overlay()
            return True
        if is_repeat and name in ("ENTER", "ESC"):
            return True
        if self.cropping:
            if name == "ENTER":
                self.finish_crop()
                return True
            if name == "ESC":
                self.cancel_crop()
                self._show_hint("Crop cancelled")
                return True
        if name in ("DEL", "DELETE") and self._has_pending_draw():
            if self._annotation_index is not None:
                self._finish_annotation(None)
            self.discard_pending_draw()
            return True
        if self._text_box is not None:
            if name == "ENTER" and not self._text_edit.hasFocus():
                self.commit_text_box()
                return True
            if name == "ESC":
                self.discard_pending_draw()
                self._show_hint("Text cancelled")
                return True
            if name in ("Ctrl+ENTER", "Ctrl+RETURN"):
                self.commit_text_box()
                return True
        if self._shape_session is not None:
            if name == "ENTER":
                self.commit_live_shape()
                return True
            if name == "ESC":
                self.discard_pending_draw()
                self._show_hint("Shape cancelled")
                return True
        if self.active_tool in REGION_TOOLS and self.regions.handle_key(name):
            return True
        if name == "ENTER" and self.editing:
            return True
        if name == "ESC" and self.active_tool in ("eraser", "restore", "eyedropper", "move", "text", *DRAW_TOOLS, *SHAPE_TOOLS, *REGION_TOOLS):
            self.set_tool("view")
            self._show_hint("Pan mode")
            return True
        if name == "SPACE" and (
            self.editing
            or self.active_tool in ("eraser", "restore", "eyedropper", "move", "text", *DRAW_TOOLS, *SHAPE_TOOLS, *REGION_TOOLS)
        ):
            self._space_pan = True
            self.setCursor(Qt.OpenHandCursor)
            return True
        win = self.window()
        owner = getattr(win, "owner", win)
        if hasattr(owner, "_run_photo_shortcut"):
            return owner._run_photo_shortcut(name, is_repeat=is_repeat)
        fallback = {
            "LEFT": lambda: self.step(-1), "RIGHT": lambda: self.step(+1),
            "PGUP": lambda: self.step(-1), "PGDWN": lambda: self.step(+1),
            "p": lambda: self.step(-1), "n": lambda: self.step(+1), "SPACE": lambda: self.step(+1),
            "HOME": lambda: self.go_to(0), "END": lambda: self.go_to(len(self.files) - 1),
            "UP": lambda: self.zoom_at(1.25), "DOWN": lambda: self.zoom_at(0.8),
            "+": lambda: self.zoom_at(1.25), "=": lambda: self.zoom_at(1.25),
            "Shift+=": lambda: self.zoom_at(1.25), "-": lambda: self.zoom_at(0.8),
            "0": self.reset_zoom, "1": lambda: self.zoom_at(1.0 / self.zoom),
            "r": lambda: self.rotate(90), "Shift+r": lambda: self.rotate(-90),
            "c": self.start_crop,
            "d": lambda: self.set_tool("view" if self.active_tool == "brush" else "brush"),
            "b": lambda: self.set_tool("view" if self.active_tool == "eraser" else "eraser"),
            "u": lambda: self.set_tool("view" if self.active_tool == "restore" else "restore"),
            "i": lambda: self.set_tool("eyedropper"),
            "x": self.swap_brush_colors,
            "[": lambda: self._step_tool_size(-2),
            "]": lambda: self._step_tool_size(2),
            "Ctrl+z": self.undo_edit,
            "Ctrl+y": self.redo_edit, "Ctrl+Shift+z": self.redo_edit,
            "Ctrl+c": self.copy_image, "Ctrl+x": lambda: self.copy_image(cut=True),
        }
        fn = fallback.get(name)
        if fn is None:
            return False
        fn()
        return True

    def _straight_bindings(self) -> list[str]:
        win = self.window()
        owner = getattr(win, "owner", win)
        bindings = getattr(owner, "_photo_bindings", None)
        if isinstance(bindings, dict) and "magnetic_lasso_straight" in bindings:
            return list(bindings["magnetic_lasso_straight"])
        return ["ALT"]

    def _magnetic_lasso_hint(self) -> str:
        binds = self._straight_bindings()
        key_txt = shortcuts.display(binds[0]) if binds else ""
        if key_txt:
            return f"Click anchors · {key_txt} — straight line · Backspace to undo · Enter to close"
        return "Click anchors · Backspace to undo · Enter to close"

    def _is_straight_held(self, modifiers=None) -> bool:
        mods = QApplication.keyboardModifiers() if modifiers is None else modifiers
        binds = self._straight_bindings()
        for b in binds:
            if b == "ALT" and (mods & Qt.AltModifier):
                return True
            if b == "CTRL" and (mods & Qt.ControlModifier):
                return True
            if b == "SHIFT" and (mods & Qt.ShiftModifier):
                return True
            if b in self._held_straight_keys:
                return True
        return False

    def _quick_pick_bindings(self) -> list[str]:
        win = self.window()
        owner = getattr(win, "owner", win)
        bindings = getattr(owner, "_photo_bindings", None)
        if isinstance(bindings, dict) and "quick_eyedropper" in bindings:
            return list(bindings["quick_eyedropper"])
        return ["ALT"]

    def _can_quick_pick(self) -> bool:
        if self.image.isNull() or self._space_pan or self.cropping:
            return False
        if self._text_edit is not None and self._text_edit.isVisible() and self._text_edit.hasFocus():
            return False
        return self.active_tool in ("brush", "highlighter", "soft_brush", *SHAPE_TOOLS, "text")

    def _is_quick_pick_held(self, modifiers=None, *, allow_picked: bool = False) -> bool:
        if not self._can_quick_pick():
            return False
        if self._quick_pick_picked and not allow_picked:
            return False
        mods = QApplication.keyboardModifiers() if modifiers is None else modifiers
        for b in self._quick_pick_bindings():
            if b == "ALT" and (mods & Qt.AltModifier):
                return True
            if b == "CTRL" and (mods & Qt.ControlModifier):
                return True
            if b == "SHIFT" and (mods & Qt.ShiftModifier):
                return True
            if b in self._held_pick_keys:
                return True
        return False

    def _restore_tool_cursor(self) -> None:
        if self._space_pan:
            self.setCursor(Qt.OpenHandCursor)
        elif self._is_quick_pick_held() or self.active_tool == "eyedropper":
            self.setCursor(Qt.CrossCursor)
        elif self.active_tool in ("eraser", "restore", *DRAW_TOOLS):
            self.setCursor(Qt.BlankCursor)
        elif self.active_tool == "text":
            self.setCursor(Qt.IBeamCursor)
        elif self.active_tool in (*SHAPE_TOOLS, *REGION_TOOLS):
            self.setCursor(Qt.CrossCursor)
        else:
            self.unsetCursor()

    def keyPressEvent(self, e):
        if self.active_tool == "magnetic_lasso" and not e.isAutoRepeat():
            binds = self._straight_bindings()
            mod = modifier_name(e)
            kn = key_name(e)
            hit = (mod in binds) or (kn in binds)
            if kn and kn in binds:
                self._held_straight_keys.add(kn)
            if hit:
                self.regions.set_manual_straight(self._is_straight_held(e.modifiers()))
                if mod in binds:
                    e.accept()
                    return
        if self._can_quick_pick() and not e.isAutoRepeat():
            pbinds = self._quick_pick_bindings()
            mod = modifier_name(e)
            kn = key_name(e)
            if kn and kn in pbinds:
                self._held_pick_keys.add(kn)
            if (mod in pbinds) or (kn in pbinds):
                self._quick_pick_picked = False
                self._restore_tool_cursor()
                self.update()
                if mod in pbinds:
                    e.accept()
                    return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        if e.key() == Qt.Key_Space and not e.isAutoRepeat():
            self._end_space_pan()
        if not e.isAutoRepeat():
            binds = self._straight_bindings()
            pbinds = self._quick_pick_bindings()
            mod = modifier_name(e)
            kn = key_name(e)
            if kn:
                self._held_straight_keys.discard(kn)
                self._held_pick_keys.discard(kn)
            if (mod in pbinds) or (kn in pbinds):
                self._quick_pick_picked = False
                self._restore_tool_cursor()
                self.update()
                if self._can_quick_pick() and mod in pbinds:
                    e.accept()
                    return
            if self._regions is not None and (mod in binds or kn in binds or not self._held_straight_keys):
                self._regions.set_manual_straight(self._is_straight_held(e.modifiers()))
                if self.active_tool == "magnetic_lasso" and mod in binds:
                    e.accept()
                    return
        super().keyReleaseEvent(e)

    def focusOutEvent(self, e):
        if self._layer_drag:
            self._finish_transform(cancel=True)
        self._held_straight_keys.clear()
        self._held_pick_keys.clear()
        self._quick_pick_dragging = False
        if self._regions is not None:
            self._regions.set_manual_straight(False)
        self._end_space_pan()
        super().focusOutEvent(e)

    def _end_space_pan(self):
        if not self._space_pan:
            return
        self._space_pan = False
        self._drag = None
        self._restore_tool_cursor()

    def _on_hint_timeout(self):
        if not getattr(self.window(), "pure_mode", False):
            self.update()

    def _show_hint(self, text: str = ""):
        if getattr(self.window(), "pure_mode", False):
            return
        self._hint_text = text
        self._hint_timer.start()
        self.update()

    # --- отрисовка -----------------------------------------------------------------
    def paintEvent(self, e):
        p = QPainter(self)
        # Фон: на Windows окно «стеклянное» (winintegration.enable_backdrop) — лёгкое
        # затемнение поверх размытого рабочего стола; иначе — просто полупрозрачный.
        win = self.window()
        pure = bool(getattr(win, "pure_mode", False))
        win_cfg = getattr(win, "cfg", None)
        win_glass = bool(getattr(win_cfg, "photo_glass", True)) and not getattr(win, "_system_frame", False)
        win_tint_alpha = getattr(win_cfg, "photo_tint_alpha", None)
        if pure:
            # Неподвижный прозрачный холст экрана: вокруг картинки alpha=0 (клики уходят на рабочий стол),
            # очищаем только изменённую область e.rect(), чтобы не нагружать DWM перерисовкой всего экрана.
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(e.rect(), Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        elif TRANSLUCENT and win_glass and getattr(win, "backdrop", False):
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(self.rect(), theme.tint_color(0.7, tint_alpha=win_tint_alpha))  # тон «стекла» из настроек
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        else:
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(self.rect(), QColor(14, 14, 18, 190) if (TRANSLUCENT and win_glass) else QColor(theme.BG))
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        if self.image.isNull():
            if pure:
                self._last_drawn_rect = QRect()
            if self._error:
                p.setPen(QColor(theme.SECONDARY))
                p.drawText(self.rect(), Qt.AlignCenter, self._error)
            p.end()
            return
        s = self._scale()
        p.setRenderHint(QPainter.SmoothPixmapTransform, self.zoom < 2.0)  # крупно — пиксели чёткие
        tl = self._to_screen(QPointF(0, 0))
        img_rect = QRectF(tl.x(), tl.y(), self.image.width() * s, self.image.height() * s)
        region_image = self._regions.display_image if self._regions is not None else QImage()
        base_preview = not region_image.isNull() and self.editor.active_layer == "base"
        base_img = region_image if base_preview else self._source_for(s)
        if self._annotation_preview is not None:
            base_img = self._annotation_preview
        if (self.editing and not pure and (base_preview or self.editor.base_image is not None)
                and self._needs_checkerboard(base_img)):
            if self._checker_brush is None:
                from .photo_editor import checkerboard_brush
                self._checker_brush = checkerboard_brush()
            p.fillRect(img_rect, self._checker_brush)
        # Transform only the display during a drag. Resample the original once on release.
        p.save()
        if self._base_turn is not None:
            p.translate(img_rect.center())
            p.rotate(self._base_turn.angle - self.editor.base_angle)
            p.translate(-img_rect.center())
        p.drawImage(img_rect, base_img)
        p.restore()
        stroke = self._editor is not None and self.editor._stroke_buf is not None
        if stroke and self.editor._stroke_target == "base":
            self.editor.paint_stroke(p, img_rect)
        if (self._erase_last is not None or base_preview) and self._editor is not None and self.editor.annotations:
            p.save()
            p.translate(tl)
            p.scale(s, s)
            p.setClipRect(QRectF(self.image.rect()))
            for obj in self.editor.annotations:
                draw = paint_text_box if isinstance(obj, TextBox) else paint_live_shape
                draw(p, obj)
            p.restore()
        if self._regions is not None and not pure and self.editor.active_layer == "base":
            self.regions.paint(p, img_rect)

        ov = self._editor.overlay if self._editor is not None else None
        if ov is not None and not ov.image.isNull():
            ov_tl = self._to_screen(ov.rect.topLeft())
            ov_br = self._to_screen(ov.rect.bottomRight())
            ov_rect = QRectF(ov_tl, ov_br)
            half_w, half_h = ov_rect.width() * 0.5, ov_rect.height() * 0.5
            local_rect = QRectF(-half_w, -half_h, ov_rect.width(), ov_rect.height())
            # Сами пиксели Layer 2 клипим по базовому холсту — ровно так, как сохранит flatten().
            p.save()
            p.setClipRect(img_rect)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.translate(ov_rect.center())
            if abs(ov.angle) > 1e-4:
                p.rotate(ov.angle)
            overlay_preview = self.editor.active_layer == "overlay" and not region_image.isNull()
            p.drawImage(local_rect, region_image if overlay_preview else ov.image)
            if stroke and self.editor._stroke_target == "overlay":
                self.editor.paint_stroke(p, local_rect)
            ov.paint_annotations(p, local_rect, self._annotation_index if self.editor.active_layer == "overlay" else None)
            p.restore()
            # Рамку и маркеры рисуем только когда активен слой 2 или инструмент Move,
            # чтобы на слое 1 рамка не мешала работать.
            show_frame = self.editor.open and (
                self.editor.active_layer == "overlay" or self.active_tool == "move"
            )
            if not pure and (show_frame or self.editor.active_layer == "overlay"):
                p.save()
                p.translate(ov_rect.center())
                if abs(ov.angle) > 1e-4:
                    p.rotate(ov.angle)
                if show_frame:
                    p.setPen(QPen(QColor(theme.ACCENT), 1.5, Qt.DashLine))
                    p.setBrush(Qt.NoBrush)
                    p.drawRect(local_rect)
                    p.setPen(QPen(QColor("#ffffff"), 1))
                    p.setBrush(QColor(theme.ACCENT))
                    for c in (local_rect.topLeft(), local_rect.topRight(), local_rect.bottomLeft(), local_rect.bottomRight()):
                        p.drawRect(QRectF(c.x() - 4, c.y() - 4, 8, 8))
                if self.editor.active_layer == "overlay":
                    self.regions.paint(p, local_rect)
                p.restore()

        if not pure and self.editing and self.active_tool == "view" and self.editor.active_layer == "base":
            frame = self._base_turn or self._base_frame()
            p.save()
            p.translate(img_rect.center())
            p.rotate(frame.angle)
            p.setPen(QPen(Qt.white, 1))
            p.setBrush(QColor(theme.ACCENT))
            for x in (-1, 1):
                for y in (-1, 1):
                    p.drawEllipse(QPointF(x * frame.rect.width() * s / 2,
                                          y * frame.rect.height() * s / 2), 4, 4)
            p.restore()

        live_shape = self._shape_drawing or (self._shape_session.shape if self._shape_session is not None else None)
        if not pure and live_shape is not None:
            p.save()
            p.translate(tl)
            p.scale(s, s)
            paint_live_shape(p, live_shape)
            p.restore()
            if self._shape_session is not None and self._shape_drawing is None:
                self._shape_session.paint_overlay(p, self._to_screen)

        if not pure and self._text_box_draft is not None:
            dr = QRectF(
                self._to_screen(self._text_box_draft.topLeft()),
                self._to_screen(self._text_box_draft.bottomRight()),
            )
            p.save()
            p.setPen(QPen(QColor(theme.ACCENT), 1.3, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(dr)
            p.restore()

        if not pure and self._text_box is not None:
            if self._text_edit is not None:
                self._text_box.text = self._text_edit.toPlainText()
            p.save()
            p.translate(tl)
            p.scale(s, s)
            p.setClipRect(QRectF(self.image.rect()))
            cursor = self._text_edit.textCursor() if self._text_edit.hasFocus() else None
            paint_text_box(p, self._text_box, cursor=cursor)
            p.restore()
            scr = QRectF(
                self._to_screen(self._text_box.rect.topLeft()),
                self._to_screen(self._text_box.rect.bottomRight()),
            )
            pad_scr = 3.0 if self._text_box.style.bg_mode == "none" else 0.0
            frame_scr = scr.adjusted(-pad_scr, -pad_scr, pad_scr, pad_scr)
            p.save()
            if self._text_drag and self._text_drag[0] == "move":
                p.setPen(QPen(QColor(theme.ACCENT), 1, Qt.DashLine))
                if abs(scr.center().x() - img_rect.center().x()) < 0.1:
                    p.drawLine(QPointF(scr.center().x(), img_rect.top()), QPointF(scr.center().x(), img_rect.bottom()))
                if abs(scr.center().y() - img_rect.center().y()) < 0.1:
                    p.drawLine(QPointF(img_rect.left(), scr.center().y()), QPointF(img_rect.right(), scr.center().y()))
            p.translate(scr.center())
            p.rotate(self._text_box.angle)
            p.translate(-scr.center())
            p.setPen(QPen(QColor(theme.ACCENT), 1.3, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(frame_scr)
            p.setPen(QPen(QColor("#ffffff"), 1.0))
            p.setBrush(QColor(theme.ACCENT))
            for x in (frame_scr.left(), frame_scr.right()):
                for y in (frame_scr.top(), frame_scr.bottom()):
                    p.drawRect(QRectF(x - 3.5, y - 3.5, 7, 7))
                p.drawEllipse(QPointF(x, frame_scr.center().y()), 3, 3)
            p.restore()

        if pure:
            self._last_drawn_rect = img_rect.toAlignedRect().adjusted(-2, -2, 2, 2)

        show_pick_loupe = (
            not pure
            and self._hover_pos is not None
            and not self.image.isNull()
            and (self.active_tool == "eyedropper" or self._is_quick_pick_held())
        )
        if show_pick_loupe:
            picked = self.editor.pick_color(self._to_image(self._hover_pos), self.image)
            if picked is not None:
                p.save()
                p.setRenderHint(QPainter.Antialiasing, True)
                cx, cy = self._hover_pos.x(), self._hover_pos.y()
                r = 17.0
                ring_rect = QRectF(cx - r, cy - r, r * 2, r * 2)
                # Верхняя дуга — новый цвет под курсором, нижняя — текущий цвет
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(0, 0, 0, 175), 6.2, Qt.SolidLine, Qt.FlatCap))
                p.drawEllipse(ring_rect)
                p.setPen(QPen(picked, 4.2, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(ring_rect, 0, 180 * 16)
                p.setPen(QPen(self.editor.brush_color, 4.2, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(ring_rect, 180 * 16, 180 * 16)
                p.setPen(QPen(QColor(255, 255, 255, 210), 1.0))
                p.drawEllipse(QRectF(cx - r - 2.3, cy - r - 2.3, (r + 2.3) * 2, (r + 2.3) * 2))
                # Компактный #HEX бейдж под кольцом
                hex_txt = picked.name().upper()
                bf = QFont("Segoe UI", 8, QFont.DemiBold)
                p.setFont(bf)
                fm = p.fontMetrics()
                bw = fm.horizontalAdvance(hex_txt) + 12
                bh = fm.height() + 4
                bx = max(4.0, min(self.width() - bw - 4.0, cx - bw * 0.5))
                by = cy + r + 7.0
                if by + bh > self.height() - 4:
                    by = cy - r - bh - 7.0
                p.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
                p.setBrush(QColor(18, 18, 22, 220))
                p.drawRoundedRect(QRectF(bx, by, bw, bh), 5, 5)
                p.setPen(QColor("#ffffff"))
                p.drawText(QRectF(bx, by, bw, bh), Qt.AlignCenter, hex_txt)
                p.restore()
        elif not pure and self._hover_pos is not None and (
            self.active_tool in ("eraser", "restore", *DRAW_TOOLS)
            or (self._size_preview_timer.isActive() and self.active_tool in SHAPE_TOOLS)
        ):
            size_val = self.editor.shape_width if self.active_tool in SHAPE_TOOLS else self.editor.brush_size
            diam = max(4.0, size_val * s)
            p.setRenderHint(QPainter.Antialiasing)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 170), 2.5))
            p.drawEllipse(self._hover_pos, diam * 0.5, diam * 0.5)
            if self.active_tool in ("brush", "highlighter", "soft_brush", *SHAPE_TOOLS):
                ring_col = QColor(
                    self.editor.brush_color.red(),
                    self.editor.brush_color.green(),
                    self.editor.brush_color.blue(),
                    230,
                )
            elif self.active_tool == "restore":
                ring_col = QColor(48, 209, 88, 230)
            else:
                ring_col = QColor(255, 255, 255, 220)
            p.setPen(QPen(ring_col, 1.3))
            p.drawEllipse(self._hover_pos, diam * 0.5, diam * 0.5)

        if self.cropping and self.crop_rect is not None:
            a = self._to_screen(self.crop_rect.topLeft())
            b = self._to_screen(self.crop_rect.bottomRight())
            sel = QRectF(a, b)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 140))
            for r in (QRectF(img_rect.left(), img_rect.top(), img_rect.width(), sel.top() - img_rect.top()),
                      QRectF(img_rect.left(), sel.bottom(), img_rect.width(), img_rect.bottom() - sel.bottom()),
                      QRectF(img_rect.left(), sel.top(), sel.left() - img_rect.left(), sel.height()),
                      QRectF(sel.right(), sel.top(), img_rect.right() - sel.right(), sel.height())):
                if r.width() > 0 and r.height() > 0:
                    p.drawRect(r)
            p.setPen(QPen(QColor(theme.TRIM), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRect(sel)

        if not pure and self._hint_timer.isActive() and self._hint_text:
            p.setRenderHint(QPainter.Antialiasing)
            fm = p.fontMetrics()
            text = self._hint_text
            w = min(fm.horizontalAdvance(text) + 34, self.width() - 40)
            box = QRectF((self.width() - w) / 2, 20, w, 30)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(28, 28, 32, 210))
            p.drawRoundedRect(box, 15, 15)
            p.setPen(QColor(theme.TEXT))
            p.drawText(box, Qt.AlignCenter, fm.elidedText(text, Qt.ElideMiddle, int(w - 24)))
        p.end()


# ==========================================================================
# Панель снизу: ⏮ ‹ 3 / 15 › ⏭ | ↻ ⌗ | ⌨ ⌂
# ==========================================================================
def _viewer_icon(name):
    """Панель просмотра не зависит от шрифта системных значков и редактора."""
    pix = QPixmap(36, 36)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor(theme.TEXT), 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if name in ("prev_file", "next_file", "chev_left", "chev_right"):
        if name in ("next_file", "chev_right"):
            p.translate(18, 0)
            p.scale(-1, 1)
        p.drawLine(12, 4, 7, 9)
        p.drawLine(7, 9, 12, 14)
        if name.endswith("_file"):
            p.drawLine(4, 4, 4, 14)
    elif name == "fullscreen":
        p.translate(9, 9)
        for _ in range(4):
            p.drawLine(-7, -7, -2, -7)
            p.drawLine(-7, -7, -7, -2)
            p.rotate(90)
    elif name == "rotate":
        p.drawArc(3, 3, 12, 12, 50 * 16, 290 * 16)
        p.drawLine(13, 1, 13, 5)
        p.drawLine(13, 5, 9, 5)
    elif name == "edit":
        p.translate(9, 9)
        p.rotate(45)
        p.drawRect(QRectF(-2, -8, 4, 13))
        p.drawLine(-2, 5, 0, 8)
        p.drawLine(2, 5, 0, 8)
        p.drawLine(-2, -5, 2, -5)
    elif name == "crop":
        p.drawLine(5, 2, 5, 13)
        p.drawLine(5, 13, 16, 13)
        p.drawLine(2, 5, 13, 5)
        p.drawLine(13, 5, 13, 16)
    p.end()
    return QIcon(pix)


class PhotoToolbar(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("PhotoToolbar")
        self.setAttribute(Qt.WA_StyledBackground)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(2)
        self._buttons = []

        def tool(icon_name, tip):
            b = QToolButton()
            b.setIcon(_viewer_icon(icon_name))
            b.setAccessibleName(tip)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.setCursor(Qt.PointingHandCursor)
            lay.addWidget(b)
            self._buttons.append(b)
            return b

        def sep():
            line = QFrame(objectName="PhotoSep")
            line.setFixedSize(1, 18)
            lay.addSpacing(3)
            lay.addWidget(line)
            lay.addSpacing(3)

        self.first = tool("prev_file", "First photo (Home)")
        self.prev = tool("chev_left", "Previous photo (←)")
        self.counter = QLabel("", objectName="PhotoCounter")
        self.counter.setAlignment(Qt.AlignCenter)
        self.counter.setMinimumWidth(44)
        lay.addWidget(self.counter)
        self.next = tool("chev_right", "Next photo (→)")
        self.last = tool("next_file", "Last photo (End)")
        sep()
        self.rotate = tool("rotate", "Rotate right (R), Shift+R — left")
        self.crop = tool("crop", "Crop: drag a frame, Enter — save a copy (C)")
        self.edit = tool("edit", "Open or close the photo editor")
        self.edit.setCheckable(True)
        sep()
        self.fullscreen = tool("fullscreen", "Full screen (F / F11)")

    def measure_for_width(self, available_width):
        layout = self.layout()
        # Measure the actual styled frame, gaps and counter separately from the buttons.
        used = sum(layout.itemAt(layout.indexOf(b)).sizeHint().width() for b in self._buttons)
        overhead = self.sizeHint().width() - used
        cap = max(1, (available_width - overhead) // len(self._buttons))
        for button in self._buttons:
            width = min(button.sizeHint().width(), cap)
            if button.maximumWidth() != width:
                button.setFixedWidth(width)
        layout.activate()
        return self.sizeHint()


class _PurePhotoWindow(QWidget):
    """Полноэкранный прозрачный холст режима «только картинка»: без фона, шапки и кнопок."""

    def __init__(self, owner: PhotoWindow):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.owner = owner
        self.pure_mode = True
        self.backdrop = False
        self._exiting = False
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAcceptDrops(True)
        self.setWindowTitle(owner.windowTitle())
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)

    def keyPressEvent(self, e):
        name = key_name(e)
        if name and self.owner.view.handle_key(name, is_repeat=e.isAutoRepeat()):
            e.accept()
            return
        super().keyPressEvent(e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() or u.toString() for u in e.mimeData().urls()]
        if paths:
            self.owner._handle_drop_paths(paths, e.modifiers())

    def closeEvent(self, e):
        if not self._exiting and not self.owner._closing and not self.owner.close():
            e.ignore()
            return
        super().closeEvent(e)


class _PhotoHome(QWidget):
    """Пустой стартовый экран для --photo без файла (аналог видео-заставки)."""

    open_clicked = Signal()
    recent_clicked = Signal(str)

    def __init__(self, parent=None, *, animations: Callable[[], bool] | None = None):
        super().__init__(parent)
        self.setObjectName("Placeholder")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Ignored)
        from .widgets.magic import MagicBackdrop

        self._magic = MagicBackdrop(self, animations=animations)
        self._icon = QIcon(str(ASSETS_DIR / "photo.ico"))
        if self._icon.isNull():
            self._icon = QIcon(str(ASSETS_DIR / "logo.png"))

        self.logo = QLabel(alignment=Qt.AlignCenter)
        self.logo.setFixedSize(84, 84)
        self._sync_logo(84)

        self.title_lbl = QLabel(f"{APP_NAME} Photo", objectName="Title", alignment=Qt.AlignCenter)
        self.hint_lbl = QLabel("Drop a photo here or open a file", objectName="Hint", alignment=Qt.AlignCenter)
        btn = QPushButton("Open Photo…", cursor=Qt.PointingHandCursor)
        btn.setProperty("primary", True)
        btn.setFocusPolicy(Qt.NoFocus)
        btn.clicked.connect(self.open_clicked)

        self.recent_header = QLabel("RECENT", objectName="RecentHeader", alignment=Qt.AlignCenter)
        self.recent_box = QFrame(objectName="RecentList")
        self.recent_box.setFixedWidth(420)
        self.recent_lay = QVBoxLayout(self.recent_box)
        self.recent_lay.setContentsMargins(6, 6, 6, 6)
        self.recent_lay.setSpacing(2)
        self._rows: list[QPushButton] = []

        lay = QVBoxLayout(self)
        lay.addStretch(3)
        lay.addWidget(self.logo, 0, Qt.AlignHCenter)
        lay.addSpacing(12)
        lay.addWidget(self.title_lbl)
        lay.addSpacing(2)
        lay.addWidget(self.hint_lbl)
        lay.addSpacing(16)
        lay.addWidget(btn, 0, Qt.AlignHCenter)
        lay.addSpacing(20)
        lay.addWidget(self.recent_header, 0, Qt.AlignHCenter)
        lay.addSpacing(4)
        lay.addWidget(self.recent_box, 0, Qt.AlignHCenter)
        lay.addStretch(4)
        self.set_recent(Settings().recent_photos()[:4])
        install_body_drag(self)

    def _sync_logo(self, size: int):
        pm = self._icon.pixmap(size, size)
        self.logo.setFixedSize(size, size)
        self.logo.setPixmap(pm)

    def set_recent(self, paths: list[str]):
        while self.recent_lay.count():
            item = self.recent_lay.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._rows = []
        for raw in paths[:4]:
            p = Path(raw)
            b = QPushButton(p.name, objectName="PhotoRecentItem")
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(raw)
            b.clicked.connect(lambda _=False, path=raw: self.recent_clicked.emit(path))
            self.recent_lay.addWidget(b)
            self._rows.append(b)
        self._fit_height()

    def _fit_height(self):
        h = self.height()
        w = self.width()
        logo_sz = 84 if h >= 380 else (68 if h >= 260 else 52)
        self._sync_logo(logo_sz)
        self.hint_lbl.setVisible(h >= 340)
        self.title_lbl.setVisible(h >= 270)
        base = logo_sz + 140 + (36 if h >= 270 else 0) + (22 if h >= 340 else 0)
        fit = max(0, min(len(self._rows), (h - base) // 36))
        for i, row in enumerate(self._rows):
            row.setVisible(i < fit)
        if w > 0:
            self.recent_box.setFixedWidth(max(220, min(420, w - 40)))
        self.recent_header.setVisible(fit > 0)
        self.recent_box.setVisible(fit > 0)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._fit_height()

    def showEvent(self, e):
        super().showEvent(e)
        self._magic.start()

    def hideEvent(self, e):
        self._magic.stop()
        super().hideEvent(e)

    def paintEvent(self, e):
        p = QPainter(self)
        win = self.window()
        win_cfg = getattr(win, "cfg", None)
        win_glass = bool(getattr(win_cfg, "photo_glass", True)) and not getattr(win, "_system_frame", False)
        win_tint_alpha = getattr(win_cfg, "photo_tint_alpha", None)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        if TRANSLUCENT and win_glass and getattr(win, "backdrop", False):
            # Единая плотность «стекла» со стартовым хабом и видео-заставкой (1.0×).
            p.fillRect(self.rect(), theme.tint_color(1.0, tint_alpha=win_tint_alpha))
        else:
            bg = QColor(14, 14, 18, 190) if (TRANSLUCENT and win_glass) else QColor(theme.PANEL).darker(135)
            p.fillRect(self.rect(), bg)
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        self._magic.paint(p, self.width(), self.height(), self.devicePixelRatioF(), QColor(theme.ACCENT).lighter(125))
        p.end()


class PhotoWindow(QWidget):
    """Окно одного фото. viewer (PhotoApp) открывает файлы и завершает процесс,
    когда закрыто последнее окно."""

    def __init__(self, viewer: PhotoApp):
        super().__init__(None, Qt.Window)
        self.viewer = viewer
        self._was_maximized = False
        self._pure_win: _PurePhotoWindow | None = None
        self._pure_restore_state = "normal"
        self._closing = False
        self._leave_prompt_open = False
        self._last_fit_key = None
        self._was_editing = False
        self._fit_ready = False
        self._user_moved = False
        self._programmatic_move = False
        self._placing_bar = False
        self._bar_offset = 0
        self._bar_anim: QVariantAnimation | None = None
        self._bar_opacity: QGraphicsOpacityEffect | None = None
        self._cursor_timer = QTimer(self, singleShot=True, interval=1700)
        self._cursor_timer.timeout.connect(self._hide_photo_cursor)
        self._cursor_pos = None
        self._cursor_hidden = False
        self._bar_poll = QTimer(self, interval=80)
        self._bar_poll.timeout.connect(self._poll_bar_cursor)
        self._bar_hide_timer = QTimer(self, singleShot=True, interval=1200)
        self._bar_hide_timer.timeout.connect(self._autohide_bar)
        self.cfg = Settings()
        from .widgets.common import apply_tooltip_policy
        apply_tooltip_policy(self.cfg.show_tooltips)
        setup_window_chrome(
            self,
            title=APP_NAME,
            translucent=TRANSLUCENT and self.cfg.window_frame_mode != "system",
            accept_drops=True,
            min_size=(420, 300),
            init_attrs=True,
        )
        glass_frame, highlight = window_frame_options(TRANSLUCENT, self.cfg.window_frame_mode)
        if glass_frame:
            apply_custom_frame_margins(self)

        self.view = PhotoView(self, confirm_leave=self._confirm_leave)
        self.view.changed.connect(self._refresh)
        self.view.crop_finished.connect(self.save_copy)
        self.bar = PhotoToolbar(self)
        b = self.bar
        b.first.clicked.connect(lambda: self.view.go_to(0))
        b.prev.clicked.connect(lambda: self.view.step(-1))
        b.next.clicked.connect(lambda: self.view.step(+1))
        b.last.clicked.connect(lambda: self.view.go_to(len(self.view.files) - 1))
        b.rotate.clicked.connect(lambda: self.view.rotate(90))
        b.crop.clicked.connect(self.view.start_crop)
        b.edit.clicked.connect(lambda: self.view.toggle_editor())
        self._edit_bar = None
        self._screen_restore = None
        b.fullscreen.clicked.connect(self.toggle_fullscreen)
        self._titlebar = WindowTitleController(
            self,
            mode="compact",
            glass_frame=glass_frame,
            system_frame=self.cfg.window_frame_mode == "system",
            highlight_active=highlight,
            animations=lambda: self.cfg.animations,
            on_pin=self.toggle_on_top,
            on_settings=self.open_settings,
            is_busy=lambda: QApplication.activePopupWidget() is not None,
        )
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        if not self._system_frame:
            self._layout.addWidget(self._titlebar.compact_bar)
        else:
            self._dock_actions()
        self._layout.addWidget(self.view, 1)
        self._empty_home: _PhotoHome | None = None
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.show_menu)
        self._photo_bindings = shortcuts.load(mode="photo")
        self._photo_shortcuts = self._build_photo_shortcuts()

    @property
    def edit_bar(self):
        if self._edit_bar is None:
            self._create_edit_bar()
        return self._edit_bar

    def _create_edit_bar(self):
        from .photo_editor import PhotoEditBar
        self._edit_bar = PhotoEditBar(self)
        self._edit_bar.hide()
        eb = self._edit_bar
        eb.tool_selected.connect(self.view.set_tool)
        eb.layer_selected.connect(self.view.set_active_layer)
        eb.brush_changed.connect(self.view.set_brush_size)
        eb.shape_width_changed.connect(self.view.set_shape_width)
        eb.shape_mode_changed.connect(self.view.set_shape_mode)
        eb.text_style_changed.connect(self.view.set_text_style)
        eb.tolerance_changed.connect(self.view.regions.set_tolerance)
        eb.apply_preview_clicked.connect(self._apply_pending_edit)
        eb.delete_selection_clicked.connect(self.view.regions.delete_selection)
        eb.erase_outside_clicked.connect(lambda: self.view.regions.delete_selection(outside=True))
        eb.deselect_clicked.connect(self._cancel_pending_edit)
        eb.brush_color_changed.connect(self.view.set_brush_color)
        eb.brush_opacity_changed.connect(self.view.set_brush_opacity)
        eb.swap_colors_clicked.connect(self.view.swap_brush_colors)
        eb.add_layer_clicked.connect(self.choose_overlay_file)
        eb.remove_layer_clicked.connect(self.view.remove_overlay)
        eb.undo_clicked.connect(self.view.undo_edit)
        eb.redo_clicked.connect(self.view.redo_edit)
        eb.copy_clicked.connect(self.view.copy_image)
        eb.cut_clicked.connect(lambda: self.view.copy_image(cut=True))
        eb.contiguous_changed.connect(self.view.regions.set_contiguous)
        eb.save_clicked.connect(lambda: self.save_copy(None))
        eb.close_clicked.connect(lambda: self.view.toggle_editor(False))
        eb.layout_changed.connect(self._place_bar)

    def is_pure_mode(self) -> bool:
        return self._pure_win is not None

    def open_settings(self, *, keys: bool = False) -> None:
        from .settings_ui import SettingsDialog

        fit_was_enabled = self.cfg.photo_fit_window
        lock_was_enabled = self.cfg.photo_lock_aspect
        dlg = SettingsDialog(self.cfg, self.display_window(), mode="photo")
        if keys and hasattr(dlg, "tab_group"):
            dlg.tab_group.button(1).click()
        accepted = dlg.exec()
        dlg.deleteLater()
        if accepted:
            self.apply_settings_change(
                fit_was_enabled=fit_was_enabled,
                lock_was_enabled=lock_was_enabled,
            )

    def _on_backdrop_applied(self) -> None:
        self.view.update()
        if self._empty_home is not None:
            self._empty_home.update()

    def apply_settings_change(
        self,
        *,
        fit_was_enabled: bool | None = None,
        lock_was_enabled: bool | None = None,
    ) -> None:
        if fit_was_enabled is None:
            fit_was_enabled = bool(self.cfg.photo_fit_window)
        if lock_was_enabled is None:
            lock_was_enabled = bool(self.cfg.photo_lock_aspect)
        bindings = shortcuts.load(mode="photo")
        windows = self.viewer.windows if self in self.viewer.windows else [self, *self.viewer.windows]
        for window in windows:
            window._photo_bindings = bindings
            window._photo_shortcuts = window._build_photo_shortcuts()
        if self.cfg.photo_glass:
            apply_backdrop(self, enabled=TRANSLUCENT, on_applied=self._on_backdrop_applied)
        else:
            self.backdrop = False
            apply_backdrop(self, enabled=False, on_applied=self._on_backdrop_applied)
        for window in windows:
            if window.view.path is not None:
                window.view.files = window.view._folder_photos(window.view.path, self.cfg.photo_sort)
                if window.view.path not in window.view.files:
                    window.view.files.insert(min(window.view.index, len(window.view.files)), window.view.path)
                window.view.index = window.view.files.index(window.view.path)
                near = [window.view.files[i] for i in (window.view.index + 1, window.view.index - 1)
                        if 0 <= i < len(window.view.files)]
                window.view._prefetch.want(near)
                if window is not self:
                    window._refresh_navigation()
        if getattr(self, "_titlebar", None) is not None:
            self._titlebar.restyle()
        if (
            (self.cfg.photo_fit_window and not fit_was_enabled)
            or (self.cfg.photo_lock_aspect and not lock_was_enabled)
        ):
            self._last_fit_key = None
            self._refresh()
        elif not self.cfg.photo_fit_window and not self.cfg.photo_lock_aspect:
            self._last_fit_key = None
        self._refresh_navigation()
        self._sync_bar_autohide(initial=True)
        if self._empty_home is not None:
            self._empty_home._magic.sync()
            self._empty_home.update()
        self.view.update()

    def display_window(self) -> QWidget:
        return self._pure_win if self._pure_win is not None else self

    def saved_geometry(self) -> tuple[QRect, bool]:
        """Вернуть (обычный QRect, maximized) с учётом full screen и чистого режима."""
        if self._pure_win is not None:
            maximized = self._pure_restore_state == "maximized"
            geo = self.normalGeometry() if self._pure_restore_state in ("maximized", "fullscreen") else self.geometry()
            return geo, maximized
        if self.isFullScreen():
            return self.normalGeometry(), self._was_maximized
        maximized = self.isMaximized()
        return (self.normalGeometry() if maximized else self.geometry()), maximized

    # --- открыть -------------------------------------------------------------------
    def _dock_actions(self):
        actions = self._titlebar.compact_bar
        actions.use_actions(inline=True)
        self.bar.layout().addWidget(actions)
        self._titlebar.sync_layout()

    def _is_empty_home(self) -> bool:
        return self._empty_home is not None and self._empty_home.isVisible()

    def show_empty_home(self) -> None:
        """Показать домашний экран фотопросмотрщика (--photo без файла)."""
        if self._empty_home is None:
            self._empty_home = _PhotoHome(self, animations=lambda: self.cfg.animations)
            self._empty_home.open_clicked.connect(lambda: self.viewer.open_dialog(self))
            self._empty_home.recent_clicked.connect(lambda p: self.viewer.open([p], self))
            self._layout.addWidget(self._empty_home, 1)
        else:
            self._empty_home.set_recent(Settings().recent_photos()[:4])
        self.view.hide()
        self._empty_home.show()
        if self._system_frame:
            actions = self._titlebar.compact_bar
            actions.setParent(self)
            actions.use_actions()
            self._titlebar.sync_layout()
        self._sync_bar_autohide(initial=True)
        self.setWindowTitle(f"{APP_NAME} — Photo")

    def open(self, path: Path, folder_files: list[Path] | None = None) -> bool:
        if not self.view.open(path, folder_files=folder_files):
            return False
        if self._empty_home is not None:
            self._empty_home.hide()
            if self._system_frame and self._titlebar.compact_bar.parentWidget() is self:
                self._dock_actions()
        self.view.show()
        self._sync_bar_autohide(initial=True)
        self.view.setFocus()
        return True

    def hideEvent(self, e):
        if self._pure_win is None:
            self.view._prefetch.release(cancel_running=True)
            self.view._mips = []
            self.view._mip_key = None
        super().hideEvent(e)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange and self.on_top and not self.isMinimized():
            apply_on_top(self, True, sync_titlebar=True)

    def closeEvent(self, e):
        if self._closing:
            e.accept()
            return
        if not self._confirm_leave():
            e.ignore()
            return
        self._closing = True
        self._bar_poll.stop()
        self._bar_hide_timer.stop()
        if self._bar_anim is not None:
            self._bar_anim.stop()
        geo_snapshot = self.saved_geometry()
        self.view.release_memory()
        pure = self._pure_win
        if pure is not None:
            pure._exiting = True
            self._detach_pure_view(pure)
            pure.close()
            pure.deleteLater()
            self._pure_win = None
        super().closeEvent(e)
        # запомнить место окна; если это было последнее окно — завершить просмотр фото
        self.viewer.window_closed(self, geo_snapshot)

    # --- панель ---------------------------------------------------------------------
    def _update_title(self):
        v = self.view
        if v.path is None:
            return
        zoom = "" if v.fit else f"  ·  {round(v.zoom * 100)}%"
        title = f"{v.path.name}{zoom}"
        self.setWindowTitle(title)
        if self._pure_win is not None:
            self._pure_win.setWindowTitle(title)

    def _photo_aspect(self) -> float | None:
        img = self.view.image
        if img.isNull() or img.height() <= 0:
            return None
        return img.width() / img.height()

    def _sync_locked_aspect(self) -> None:
        if (
            not getattr(self.cfg, "photo_lock_aspect", False)
            or self.view.editing
            or self.isFullScreen()
            or self.isMaximized()
            or self.is_pure_mode()
            or self._is_empty_home()
        ):
            return
        aspect = self._photo_aspect()
        if aspect is None:
            return
        chrome_h = 0 if self._system_frame else self._titlebar.compact_height()
        fit_window_aspect_preserving_size(self, aspect, chrome_h=chrome_h)

    def _fit_to_image(self) -> None:
        v = self.view
        if (
            not self.cfg.photo_fit_window
            or v.image.isNull()
            or self.isFullScreen()
            or self.isMaximized()
            or self.is_pure_mode()
        ):
            return
        ratio = max(1.0, float(self.devicePixelRatioF()))
        chrome_h = self._titlebar.compact_height()
        self._programmatic_move = True
        try:
            fit_window_to_content(
                self,
                v.image.width() / ratio,
                v.image.height() / ratio,
                chrome_h=chrome_h,
                cap=1.0,
                center=not self._user_moved,
            )
        finally:
            self._programmatic_move = False
        v.fit = True
        v._fit()

    def _apply_pending_edit(self):
        if self.view._shape_session is not None:
            self.view.commit_live_shape()
        elif self.view._text_box is not None:
            self.view.commit_text_box()
        else:
            self.view.regions.accept_preview()

    def _cancel_pending_edit(self):
        if self.view._has_pending_draw():
            self.view.discard_pending_draw()
        else:
            self.view.regions.handle_key("ESC")

    def _refresh(self):
        v = self.view
        self._refresh_navigation()
        self.bar.edit.setChecked(v.editing)
        if self._edit_bar is not None or v.editing:
            self.edit_bar.setVisible(v.editing and not self.is_pure_mode())
        if v.editing:
            self.edit_bar.sync(
                v.editor, has_image=not v.image.isNull(), tolerance=v.regions.tolerance,
                has_preview=not v.regions.preview.isNull(), has_selection=not v.regions.selection.isEmpty(),
                has_pending_commit=v._has_pending_draw(),
            )
            self.edit_bar.save_btn.setEnabled(bool(v.has_edits or v.rotation))
            self.edit_bar.undo_btn.setEnabled(v.can_undo_edit())
            self.edit_bar.redo_btn.setEnabled(v.can_redo_edit())
        was_editing = self._was_editing
        self._was_editing = v.editing
        if was_editing and not v.editing and self.cfg.photo_lock_aspect and not self.cfg.photo_fit_window:
            self._last_fit_key = None
        fit_key = (v.path, v.image.width(), v.image.height())
        if (
            not v.editing
            and v.path is not None
            and not v.image.isNull()
            and v._error != "Loading…"
            and fit_key != self._last_fit_key
        ):
            if self.cfg.photo_fit_window:
                self._last_fit_key = fit_key
                self._fit_to_image()
            elif self.cfg.photo_lock_aspect:
                self._last_fit_key = fit_key
                self._sync_locked_aspect()
        self._update_title()
        self._place_bar()
        if self._auto_bar() and self._bar_keep_open():
            self._wake_photo_cursor()
            self._show_bar_animated()

    def _refresh_navigation(self):
        v = self.view
        n = len(v.files)
        wrap = self.cfg.photo_loop and n > 1
        self.bar.counter.setText(f"{v.index + 1} / {n}" if n else "")
        for btn, ok in ((self.bar.first, v.index > 0), (self.bar.prev, wrap or v.index > 0),
                        (self.bar.next, wrap or v.index < n - 1), (self.bar.last, v.index < n - 1)):
            btn.setEnabled(ok)

    def _place_bar(self):
        if self._placing_bar:
            return
        self._placing_bar = True
        try:
            available = self.width() - 24
            size = self.bar.measure_for_width(available)
            w, h = size.width(), size.height()
            base_y = self.height() - h - 16
            self.bar.setGeometry((self.width() - w) // 2, base_y + self._bar_offset, w, h)
            if self._edit_bar is not None and self.edit_bar.isVisible():
                size = self.edit_bar.measure_for_width(available)
                ew, eh = size.width(), size.height()
                self.edit_bar.setGeometry((self.width() - ew) // 2, base_y - eh - 8, ew, eh)
        finally:
            self._placing_bar = False

    def _auto_bar(self):
        return self.cfg.photo_autohide_bar or self.isFullScreen()

    def _hide_photo_cursor(self):
        if self.isFullScreen() and self.view.underMouse() and not self._bar_keep_open() and not self.view._drag:
            self.view.setCursor(Qt.BlankCursor)
            self._cursor_hidden = True

    def _wake_photo_cursor(self):
        self._cursor_timer.stop()
        if self._cursor_hidden:
            self._cursor_hidden = False
            if self.view.active_tool == "view":
                self.view.unsetCursor()

    def _bar_keep_open(self) -> bool:
        return (
            self.view.editing
            or self.view.cropping
            or QApplication.activePopupWidget() is not None
        )

    def _bar_wanted(self) -> bool:
        if not self.isVisible() or self.isMinimized() or self.is_pure_mode() or self._is_empty_home():
            return False
        if QApplication.activeModalWidget() is not None:
            return False
        pos = QCursor.pos()
        fg = self.frameGeometry()
        over_bar = self.bar.isVisible() and self.bar.geometry().adjusted(-18, -18, 18, 18).contains(self.mapFromGlobal(pos))
        in_zone = fg.contains(pos) and pos.y() >= fg.bottom() - 80
        return over_bar or in_zone

    def _sync_bar_autohide(self, *, initial: bool = False) -> None:
        if self._is_empty_home():
            self._bar_poll.stop()
            self._bar_hide_timer.stop()
            if self._bar_anim is not None:
                self._bar_anim.stop()
            self.bar.hide()
            if self._edit_bar is not None:
                self._edit_bar.hide()
            return
        want = self._auto_bar() and not self.is_pure_mode() and not self._closing
        if not want:
            self._bar_poll.stop()
            self._bar_hide_timer.stop()
            if self._bar_anim is not None:
                self._bar_anim.stop()
            self._bar_offset = 0
            if self._bar_opacity is not None:
                self._bar_opacity.setOpacity(1.0)
            self.bar.setVisible(not self.is_pure_mode())
            self._place_bar()
            return
        if self._bar_opacity is None:
            self._bar_opacity = QGraphicsOpacityEffect(self.bar)
            self._bar_opacity.setOpacity(1.0)
            self.bar.setGraphicsEffect(self._bar_opacity)
        if self.isVisible() and not self.isMinimized() and not self._bar_poll.isActive():
            self._bar_poll.start()
        if self._bar_keep_open() or self._bar_wanted():
            self._show_bar_animated()
        elif initial:
            if self._bar_anim is not None:
                self._bar_anim.stop()
            self._bar_offset = 0
            self.bar.hide()

    def _show_bar_animated(self) -> None:
        if not self._auto_bar() or self.is_pure_mode() or self._closing:
            return
        if self._bar_opacity is None:
            self._bar_opacity = QGraphicsOpacityEffect(self.bar)
            self._bar_opacity.setOpacity(1.0)
            self.bar.setGraphicsEffect(self._bar_opacity)
        hiding = (
            self._bar_anim is not None
            and self._bar_anim.state() == QVariantAnimation.Running
            and self._bar_anim.endValue() == 0.0
        )
        if hiding:
            self._bar_anim.stop()
            self._animate_bar(True)
        if not self.bar.isVisible():
            if self.cfg.animations:
                self._bar_offset = 16
                self._place_bar()
                self._bar_opacity.setOpacity(0.0)
                self.bar.show()
                self._animate_bar(True)
            else:
                self._bar_offset = 0
                self._place_bar()
                self._bar_opacity.setOpacity(1.0)
                self.bar.show()
        self._bar_hide_timer.start()

    def _animate_bar(self, show: bool) -> None:
        if self._bar_opacity is None:
            return
        if self._bar_anim is None:
            self._bar_anim = QVariantAnimation(self)
            self._bar_anim.valueChanged.connect(self._bar_step)
            self._bar_anim.finished.connect(self._bar_done)
        a = self._bar_anim
        a.stop()
        a.setStartValue(float(self._bar_opacity.opacity()))
        a.setEndValue(1.0 if show else 0.0)
        a.setDuration(200 if show else 160)
        a.setEasingCurve(QEasingCurve.OutCubic)
        a.start()

    def _bar_step(self, v) -> None:
        val = float(v)
        if self._bar_opacity is not None:
            self._bar_opacity.setOpacity(val)
        if self._bar_anim is not None and self._bar_anim.endValue() == 1.0:
            off = round(16 * (1.0 - val))
            if off != self._bar_offset:
                self._bar_offset = off
                self._place_bar()

    def _bar_done(self) -> None:
        if self._bar_anim is not None and self._bar_anim.endValue() == 0.0:
            self.bar.hide()
            if self._bar_opacity is not None:
                self._bar_opacity.setOpacity(1.0)
        self._bar_offset = 0
        self._place_bar()

    def _poll_bar_cursor(self) -> None:
        if self.isFullScreen() and not self.is_pure_mode():
            point = QCursor.pos()
            if point != self._cursor_pos or self._bar_keep_open():
                self._cursor_pos = point
                self._wake_photo_cursor()
                if not self._bar_keep_open():
                    self._cursor_timer.start()
        if not self._auto_bar() or self.is_pure_mode() or self._closing:
            self._bar_poll.stop()
            return
        if not self.isVisible() or self.isMinimized() or QApplication.activeModalWidget() is not None:
            if self.bar.isVisible():
                self.bar.hide()
            return
        if self._bar_keep_open() or self._bar_wanted():
            self._show_bar_animated()

    def _autohide_bar(self) -> None:
        if not self._auto_bar() or self.is_pure_mode() or self._closing:
            return
        if self._bar_keep_open() or self._bar_wanted():
            self._bar_hide_timer.start()
            return
        if self.cfg.animations and self.bar.isVisible():
            self._animate_bar(False)
        else:
            self.bar.hide()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_bar()

    def moveEvent(self, e):
        super().moveEvent(e)
        if (
            self.isVisible()
            and self._fit_ready
            and not self._programmatic_move
            and not self.isMinimized()
            and not self.isFullScreen()
            and not self.isMaximized()
            and not self.is_pure_mode()
        ):
            self._user_moved = True

    def nativeEvent(self, event_type, message):
        aspect_snapped = False
        if (
            sys.platform == "win32"
            and QApplication.platformName() == "windows"
            and bytes(event_type) == b"windows_generic_MSG"
            and not self.view.editing
            and not self.is_pure_mode()
            and not self._is_empty_home()
            and getattr(self.cfg, "photo_lock_aspect", False)
        ):
            aspect = self._photo_aspect()
            if aspect is not None:
                chrome_h = 0 if self._system_frame else self._titlebar.compact_height()
                aspect_snapped = apply_media_aspect_sizing_msg(
                    self, int(message), aspect, chrome_h=chrome_h,
                )
        tb = getattr(self, "_titlebar", None)
        if tb is not None:
            handled, res = tb.handle_native_event(
                event_type, message, restoring_maximized=getattr(self, "_restoring_photo_maximized", False),
            )
            if handled:
                return True, res
        if aspect_snapped:
            return True, 1
        return super().nativeEvent(event_type, message)

    def showEvent(self, e):
        super().showEvent(e)
        apply_backdrop(self, enabled=TRANSLUCENT and self.cfg.photo_glass, on_applied=self._on_backdrop_applied)
        sync_titlebar_on_show(self)
        self._sync_bar_autohide(initial=True)
        from .updater import schedule_update_check

        schedule_update_check(self, self.cfg)
        if not self._fit_ready:
            QTimer.singleShot(0, lambda: setattr(self, "_fit_ready", True))

    # --- клавиши ----------------------------------------------------------------------
    def _build_photo_shortcuts(self):
        v = self.view
        repeat_ids = {a.id for a in shortcuts.PHOTO_ACTIONS if a.repeat}
        actions = {
            "next_file": lambda: v.step(+1),
            "prev_file": lambda: v.step(-1),
            "first_file": lambda: v.go_to(0),
            "last_file": lambda: v.go_to(len(v.files) - 1),
            "zoom_in": lambda: v.zoom_at(1.25),
            "zoom_out": lambda: v.zoom_at(0.8),
            "zoom_fit": v.reset_zoom,
            "zoom_100": lambda: v.zoom_at(1.0 / v.zoom),
            "toggle_editor": lambda: (self.exit_pure_mode(), v.toggle_editor()),
            "rotate_cw": lambda: v.rotate(90),
            "rotate_ccw": lambda: v.rotate(-90),
            "crop": lambda: (self.exit_pure_mode(), v.start_crop()),
            "brush": lambda: (self.exit_pure_mode(), v.set_tool("view" if v.active_tool in DRAW_TOOLS else v.editor.last_draw_tool)),
            "shapes": lambda: (self.exit_pure_mode(), v.set_tool("view" if v.active_tool in SHAPE_TOOLS else v.editor.last_shape_tool)),
            "text_tool": lambda: (self.exit_pure_mode(), v.set_tool("view" if v.active_tool == "text" else "text")),
            "eraser": lambda: (self.exit_pure_mode(), v.set_tool("view" if v.active_tool == "eraser" else "eraser")),
            "restore": lambda: (self.exit_pure_mode(), v.set_tool("view" if v.active_tool == "restore" else "restore")),
            "eyedropper": lambda: (self.exit_pure_mode(), v.set_tool("eyedropper")),
            "swap_colors": lambda: (self.exit_pure_mode(), v.swap_brush_colors()),
            "brush_smaller": lambda: v._step_tool_size(-2),
            "brush_larger": lambda: v._step_tool_size(2),
            "overlay_file": lambda: (self.exit_pure_mode(), self.choose_overlay_file()),
            "paste_layer": lambda: (self.exit_pure_mode(), self.paste_overlay()),
            "undo": v.undo_edit,
            "redo": v.redo_edit,
            "copy_image": v.copy_image,
            "copy_merged": lambda: v.copy_image(merged=True),
            "cut_selection": lambda: v.copy_image(cut=True),
            "save_copy": lambda: self.save_copy(None),
            "pure_mode": self.toggle_pure_mode,
            "fullscreen": self.toggle_fullscreen,
            "exit_mode": lambda: self.exit_pure_mode() if self.is_pure_mode() else self.exit_fullscreen(),
            "on_top": self.toggle_on_top,
            "open": lambda: self.viewer.open_dialog(self),
            "delete_file": self.delete_current_photo,
            "settings": lambda: self.open_settings(),
            "help": self.show_keys,
            "close": self.close,
        }
        return {
            key: (actions[aid], aid in repeat_ids)
            for aid, keys in self._photo_bindings.items()
            if aid in actions
            for key in keys
        }

    def delete_current_photo(self) -> bool:
        """Перенести текущее фото в Корзину (с подтверждением при первом разе) и перейти к следующему."""
        v = self.view
        path = v.path
        if path is None or not path.is_file():
            return False
        if not self._confirm_leave():
            return False
        from .widgets.common import confirm_move_to_trash
        from .winintegration.shell import TrashCancelled, move_to_trash

        owner = self.display_window()
        if not confirm_move_to_trash(owner, path, Settings()):
            return False

        v._prefetch.release(cancel_running=True)
        try:
            move_to_trash(path, hwnd=int(owner.winId()))
        except TrashCancelled:
            return False
        except OSError as exc:
            v._show_hint(f"Could not delete: {exc}")
            return False

        norm_target = os.path.normcase(str(path.resolve()))
        remaining = [p for p in v.files if os.path.normcase(str(p.resolve())) != norm_target]
        if remaining:
            next_idx = min(v.index, len(remaining) - 1)
            v.files = remaining
            v.go_to(next_idx)
            v._show_hint("Moved to Recycle Bin")
        else:
            v.release_memory()
            v.path = None
            v.files = []
            self.show_empty_home()
        return True

    def has_photo_shortcut(self, token: str) -> bool:
        return token in self._photo_shortcuts

    def _run_photo_shortcut(self, token: str, *, is_repeat: bool = False) -> bool:
        entry = self._photo_shortcuts.get(token)
        if entry is None and token == "Shift+=":
            entry = self._photo_shortcuts.get("=")
        if entry is None:
            return False
        fn, allow_repeat = entry
        if allow_repeat or not is_repeat:
            fn()
        return True

    def keyPressEvent(self, e):
        name = key_name(e)
        if name and self.view.handle_key(name, is_repeat=e.isAutoRepeat()):
            e.accept()
            return
        self.view.keyPressEvent(e)
        if e.isAccepted():
            return
        super().keyPressEvent(e)

    def keyReleaseEvent(self, e):
        self.view.keyReleaseEvent(e)
        if e.isAccepted():
            return
        super().keyReleaseEvent(e)

    # --- окно ------------------------------------------------------------------------
    def toggle_fullscreen(self):
        if self.is_pure_mode() or not self.isFullScreen():
            self.enter_fullscreen()
        else:
            self.exit_fullscreen()

    def enter_fullscreen(self):
        if self.is_pure_mode():
            self.exit_pure_mode()
        if self.isFullScreen():
            return
        self._was_maximized = self.isMaximized()
        v = self.view
        self._screen_restore = ((v.path, v.image.size()), v.fit, v.zoom, QPointF(v.center))
        v.screen_fit = "fit"
        v.fit = True
        self.showFullScreen()
        self._cursor_pos = None
        self._sync_bar_autohide(initial=True)
        v._fit()
        self._refresh()

    def set_screen_fit(self, mode):
        self.enter_fullscreen()
        self.view.screen_fit = mode
        self.view.fit = True
        self.view._fit()
        self._refresh()

    def exit_fullscreen(self):
        if not self.isFullScreen():
            return
        v = self.view
        v.screen_fit = None
        self._wake_photo_cursor()
        self._restoring_photo_maximized = self._was_maximized
        try:
            self.showMaximized() if self._was_maximized else self.showNormal()
        finally:
            self._restoring_photo_maximized = False
        if self._screen_restore and self._screen_restore[0] == (v.path, v.image.size()):
            _, v.fit, v.zoom, v.center = self._screen_restore
        else:
            v.fit = True
        self._screen_restore = None
        self._sync_bar_autohide(initial=True)
        if v.fit:
            v._fit()
        else:
            v._clamp()
            v.update()
        self._refresh()

    def toggle_pure_mode(self):
        """Переключить режим «только картинка» без фона, панели и кнопок окна."""
        self.exit_pure_mode() if self.is_pure_mode() else self.enter_pure_mode()

    @staticmethod
    def _pure_canvas_rect(screen_geo: QRect) -> QRect:
        """На 1 px ниже края экрана, чтобы DWM не включал полноэкранную оптимизацию поверх окон."""
        return screen_geo.adjusted(0, 0, 0, -1) if screen_geo.height() > 2 else QRect(screen_geo)

    def enter_pure_mode(self):
        if self._pure_win is not None or self.view.editing:
            return
        if self.isFullScreen():
            self._pure_restore_state = "fullscreen"
        elif self.isMaximized():
            self._pure_restore_state = "maximized"
        else:
            self._pure_restore_state = "normal"

        self._wake_photo_cursor()
        self._pure_scaled = bool(self.cfg.photo_pure_fullscreen)
        placement = None if self._pure_scaled else self.view._screen_placement()
        self.view._transfer_placement = placement
        screen_geo = self.screen().geometry()

        pure = _PurePhotoWindow(self)
        self._pure_win = pure
        self.view.reset_interaction()
        self.view._last_drawn_rect = QRect()
        self._layout.removeWidget(self.view)
        pure._layout.addWidget(self.view)
        self.hide()

        pure.setGeometry(self._pure_canvas_rect(screen_geo))
        if self._pure_scaled:
            self.view.fit = True
        pure.show()
        if self.on_top:
            apply_on_top(pure, True)
        pure._layout.activate()
        if placement is None:
            self.view._fit()
        else:
            self.view._finish_placement_transfer(placement)
        pure.raise_()
        pure.activateWindow()
        self.view.setFocus()

    def _detach_pure_view(self, pure: _PurePhotoWindow):
        pure._layout.removeWidget(self.view)
        self._layout.addWidget(self.view, 1)
        # Reparenting puts the canvas above the floating controls, blocking clicks.
        self.view.lower()

    def exit_pure_mode(self):
        pure = self._pure_win
        if pure is None:
            return
        pure._exiting = True
        self._pure_win = None
        placement = None if self._pure_scaled else self.view._screen_placement()
        target = self._window_around_photo(pure, placement) if placement is not None else QRect()
        self.view._transfer_placement = placement
        self.view.reset_interaction()
        self.view._last_drawn_rect = QRect()
        self._detach_pure_view(pure)

        state = self._pure_restore_state
        if placement is not None:
            self.view.screen_fit = None
            self._screen_restore = None
            self.setWindowState(Qt.WindowNoState)
            if target.isValid():
                self.setGeometry(target)
            self.showNormal()
        elif state == "fullscreen":
            self.showFullScreen()
        elif state == "maximized":
            self.showMaximized()
        else:
            self.showNormal()
        if self.on_top:
            apply_on_top(self, True, sync_titlebar=True)
        self._layout.activate()
        if placement is None:
            self.view.fit = True
            self.view._fit()
        else:
            self.view._finish_placement_transfer(placement)
        self._refresh()
        self.raise_()
        self.activateWindow()
        self.view.setFocus()
        pure.close()
        pure.deleteLater()

    def _window_around_photo(self, pure: _PurePhotoWindow, placement: tuple[QPointF, float]) -> QRect:
        origin, scale = placement
        content = self.view._content_rect
        if content.isEmpty():
            content = QRectF(self.view.image.rect())
        photo = QRectF(origin.x() + content.x() * scale, origin.y() + content.y() * scale,
                       content.width() * scale, content.height() * scale)
        visible = photo.intersected(QRectF(pure.geometry()))
        if visible.isEmpty():
            return QRect()

        area = pure.screen().availableGeometry()
        chrome = 0 if self._system_frame else self._titlebar.compact_bar.height()
        width = min(area.width(), max(self.minimumWidth(), math.ceil(visible.width())))
        height = min(area.height(), max(self.minimumHeight(), math.ceil(visible.height()) + chrome))
        x = round(visible.center().x() - width / 2)
        y = round(visible.center().y() - (height + chrome) / 2)
        return QRect(max(area.left(), min(x, area.right() + 1 - width)),
                     max(area.top(), min(y, area.bottom() + 1 - height)), width, height)

    def toggle_on_top(self):
        self.on_top = not self.on_top
        apply_on_top(self, self.on_top, sync_titlebar=True)
        if self._pure_win is not None:
            apply_on_top(self._pure_win, self.on_top)
        self.view._show_hint("Always on top: on" if self.on_top else "Always on top: off")

    # --- меню по правому клику ------------------------------------------------------
    def _photo_menu(self, *, parent=None):
        from .widgets import RoundMenu
        from .widgets.common import style_menu

        menu = RoundMenu(parent or self.display_window())
        return style_menu(
            menu,
            accent=theme.ACCENT,
            panel_alpha=max(0.84, float(getattr(self.cfg, "photo_panel_alpha", theme.PANEL_ALPHA))),
        )

    def _action_label(self, label: str, action_id: str) -> str:
        keys = self._photo_bindings.get(action_id, [])
        return f"{label}\t{shortcuts.display(keys[0])}" if keys else label

    def show_menu(self, pos):
        v = self.view
        m = self._photo_menu()
        top = m.addAction(self._action_label("Always on Top", "on_top"), self.toggle_on_top)
        top.setCheckable(True)
        top.setChecked(self.on_top)
        pure_act = m.addAction(self._action_label("Picture-only Mode", "pure_mode"), self.toggle_pure_mode)
        pure_act.setCheckable(True)
        pure_act.setChecked(self.is_pure_mode())
        pure_act.setEnabled(self.is_pure_mode() or not v.editing)
        fs_lbl = "Exit Full Screen" if self.isFullScreen() else "Full Screen"
        m.addAction(self._action_label(fs_lbl, "fullscreen"), self.toggle_fullscreen)
        m.addAction("Fit to Screen", lambda: self.set_screen_fit("fit"))
        m.addAction("Fill Screen", lambda: self.set_screen_fit("fill"))
        m.addAction(self._action_label("Actual Size", "zoom_100"), lambda: v.zoom_at(1 / v.zoom))
        m.addAction("Fit to Window / 100%\tDouble-click", v.toggle_fit)
        m.addSeparator()

        edit_act = m.addAction(
            self._action_label("Photo Editor", "toggle_editor"),
            lambda: (self.exit_pure_mode(), v.toggle_editor()),
        )
        edit_act.setCheckable(True)
        edit_act.setChecked(v.editing)

        sub = self._photo_menu(parent=m)
        sub.setTitle("Edit && Layers")
        for tool_id, title, action_id in (
            ("brush", "Brush", "brush"),
            ("eraser", "Eraser", "eraser"),
            ("restore", "Restore Erased", "restore"),
            ("eyedropper", "Eyedropper", "eyedropper"),
        ):
            t_act = sub.addAction(
                self._action_label(title, action_id),
                lambda tid=tool_id: (self.exit_pure_mode(), v.set_tool("view" if v.active_tool == tid else tid)),
            )
            t_act.setCheckable(True)
            t_act.setChecked(v.active_tool == tool_id)
        sub.addSeparator()
        sub.addAction(self._action_label("Crop…", "crop"), lambda: (self.exit_pure_mode(), v.start_crop()))
        sub.addAction(self._action_label("Rotate Right 90°", "rotate_cw"), lambda: v.rotate(90))
        sub.addAction(self._action_label("Rotate Left 90°", "rotate_ccw"), lambda: v.rotate(-90))
        sub.addSeparator()
        sub.addAction(
            self._action_label("Overlay Image (Layer 2)…", "overlay_file"),
            lambda: (self.exit_pure_mode(), self.choose_overlay_file()),
        )
        sub.addAction(
            self._action_label("Paste as Layer 2", "paste_layer"),
            lambda: (self.exit_pure_mode(), self.paste_overlay()),
        )
        rem_layer = sub.addAction("Remove Layer 2", lambda: (self.exit_pure_mode(), v.remove_overlay()))
        rem_layer.setEnabled(v._editor is not None and v.editor.overlay is not None)
        sub.addSeparator()
        merge = sub.addAction("Merge text and shapes into layer", v.merge_annotations)
        merge.setEnabled(bool(v._editor and (v.editor.active_annotations() or v._has_pending_draw())))
        undo_act = sub.addAction(self._action_label("Undo", "undo"), v.undo_edit)
        undo_act.setEnabled(v.can_undo_edit())
        sub.addAction(self._action_label("Redo", "redo"), v.redo_edit).setEnabled(v.can_redo_edit())
        m.addMenu(sub)

        m.addAction(self._action_label("Copy Image or Selection", "copy_image"), v.copy_image)
        if v.path:
            path = str(v.path)
            def copy_file():
                data = QMimeData()
                data.setUrls([QUrl.fromLocalFile(path)])
                QApplication.clipboard().setMimeData(data)
            m.addAction("Copy File", copy_file)
            m.addAction("Copy File Path", lambda: QApplication.clipboard().setText(path))
        save = m.addAction(self._action_label("Save a Copy", "save_copy"), lambda: self.save_copy(None))
        save.setEnabled(bool(v.rotation or v.has_edits))
        m.addSeparator()

        m.addAction(self._action_label("Open…", "open"), lambda: self.viewer.open_dialog(self))
        rev = m.addAction("Show in Explorer", self._reveal)
        rev.setEnabled(v.path is not None)
        m.addSeparator()

        m.addAction(self._action_label("Settings…", "settings"), lambda: self.open_settings())
        m.addAction(self._action_label("Keyboard Shortcuts", "help"), self.show_keys)
        m.addAction(self._action_label("Close", "close"), self.close)
        m.exec(v.mapToGlobal(pos))
        if isValid(m):
            m.deleteLater()

    def _reveal(self):
        from .winintegration import reveal_in_explorer

        if self.view.path is not None:
            reveal_in_explorer(self.view.path)

    # --- добавление второго слоя и сохранение ---------------------------------------
    def paste_overlay(self) -> bool:
        if self.view.image.isNull():
            return False
        cb = QApplication.clipboard()
        md = cb.mimeData()
        img = QImage()
        if md is not None and md.hasImage():
            img = cb.image()
        elif md is not None and md.hasUrls():
            for u in md.urls():
                local = u.toLocalFile()
                if local and is_photo(local):
                    img, _ = read_image(Path(local))
                    if not img.isNull():
                        break
        if img.isNull():
            self.view._show_hint("No image in clipboard")
            return False
        return self.view.add_overlay_image(img)

    def choose_overlay_file(self) -> bool:
        if self.view.image.isNull():
            return False
        exts = " ".join(f"*{e}" for e in sorted(PHOTO_EXTS))
        start = str(self.view.path.parent) if self.view.path is not None else ""
        path, _ = QFileDialog.getOpenFileName(
            self.display_window(), "Overlay image (Layer 2)", start, f"Images ({exts});;All files (*)"
        )
        if not path:
            return False
        img, err = read_image(Path(path))
        if img.isNull():
            self.view._show_hint(f"Can’t open layer: {err}")
            return False
        return self.view.add_overlay_image(img)

    def _handle_drop_paths(self, paths: list[str], modifiers=Qt.NoModifier) -> None:
        as_layer = bool(self.cfg.photo_drop_as_layer) or bool(modifiers & Qt.ShiftModifier)
        if as_layer and not self.view.image.isNull():
            for raw in paths:
                p = Path(raw)
                if p.is_file() and is_photo(p):
                    img, err = read_image(p)
                    if not img.isNull():
                        self.exit_pure_mode()
                        self.view.add_overlay_image(img)
                        return
                    self.view._show_hint(f"Can’t open layer: {err}")
                    return
        self.viewer.open(paths, self)  # фото — в этом же окне

    def _confirm_leave(self) -> bool:
        if self._leave_prompt_open:
            return False
        v = self.view
        if not (v.rotation or v.has_edits):
            return True
        self._leave_prompt_open = True
        try:
            choice = QMessageBox.question(
                self.display_window(), APP_NAME,
                "This photo has unsaved changes. Save a copy before leaving?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            if choice == QMessageBox.Save:
                return self.save_copy(None, open_saved=False)
            return choice == QMessageBox.Discard
        finally:
            self._leave_prompt_open = False

    def save_copy(self, rect: QRect | None, *, open_saved: bool = True) -> bool:
        v = self.view
        if v.image.isNull() or v.path is None:
            return False
        v._commit_pending_draw()
        edited = bool(v.has_edits)
        if rect is None and not v.rotation and not edited:
            v._show_hint("Nothing to save — rotate, edit or crop first")
            return False
        if v._finish_stroke():
            v.update()
        img = v.image.copy(rect) if rect is not None else v.composite_image()
        src = v.path
        ext = src.suffix.lower()
        if ext.lstrip(".") not in {"jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"} or has_transparent_pixels(img):
            ext = ".png"  # HEIC/AVIF или прозрачность после ластика/слоёв сохраняем в PNG
        suffix = "_crop" if rect is not None else ("_edit" if edited else "_rotated")
        stem = src.stem + suffix
        tmp_dst = None
        saved_ok = False
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=".silven-save-", dir=src.parent)
            tmp_dst = Path(tmp_name)
            os.close(fd)
            image_format = {".jpg": "JPEG", ".tif": "TIFF"}.get(ext, ext[1:].upper())
            if img.save(str(tmp_dst), image_format, quality=int(self.cfg.photo_jpeg_quality)):
                n = 1
                while True:
                    name = stem if n == 1 else f"{stem} {n}"
                    dst = src.with_name(f"{name}{ext}")
                    try:
                        if os.name == "nt":
                            os.rename(tmp_dst, dst)
                        else:
                            os.link(tmp_dst, dst)
                    except FileExistsError:
                        n += 1
                        continue
                    saved_ok = True
                    break
        except OSError:
            saved_ok = False
        finally:
            if tmp_dst is not None:
                try:
                    tmp_dst.unlink(missing_ok=True)
                except OSError:
                    pass
        if not saved_ok:
            v._show_hint("Couldn’t save the copy")
            if not open_saved:
                QMessageBox.warning(self.display_window(), APP_NAME, "Couldn't save the copy.")
            return False
        if not open_saved:
            return True
        files = v._folder_photos(src, self.cfg.photo_sort)
        v._load(dst, files)
        v._show_hint(f"Saved {dst.name}")
        return True

    # --- подсказка по клавишам ------------------------------------------------------
    def show_keys(self):
        self.open_settings(keys=True)

    # --- перетаскивание файлов -----------------------------------------------------
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() or u.toString() for u in e.mimeData().urls()]
        if paths:
            self._handle_drop_paths(paths, e.modifiers())


def show_like(win, geometry: QRect, maximized: bool = False):
    """Показать окно с нужным размером и состоянием.

    Скрытое прозрачное окно, которое сразу показывают развёрнутым (showMaximized),
    Windows иногда разворачивает, а Qt об этом не узнаёт: интерфейс остаётся старого
    размера, а остальное окно — белое. Поэтому сначала показываем окно обычным,
    а разворачиваем уже видимое — как если бы это сделал пользователь."""
    win.setGeometry(geometry)
    win.show()
    if maximized:
        QTimer.singleShot(0, win.showMaximized)


class PhotoApp(QObject):
    """Просмотр фото как отдельная программа: открывает каждое фото в своём окне и
    завершает процесс, когда закрыто последнее окно."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.windows: list[PhotoWindow] = []
        self.settings = QSettings()

    def open(self, paths: list, target: PhotoWindow | None = None):
        """Открыть фото: в окне target (Ctrl+O / перетаскивание в нём) или в новом.
        Из нескольких файлов открывается первое фото — остальные рядом, листаются ← →."""
        paths = [str(p) for p in paths if p]
        photos = [Path(p) for p in paths if is_photo(p) and Path(p).is_file()]
        if not photos:
            if target is not None and paths:
                target.view._show_hint("Only photos open here")
            elif not paths and self.windows:  # запустили ещё раз без файла — показаться
                self._bring_to_front(self.windows[-1].display_window())
            elif not paths and target is None:
                pw = PhotoWindow(self)
                geo, maximized = self._geometry()
                self.windows.append(pw)
                pw.show_empty_home()
                show_like(pw, geo, maximized=maximized)
                self._bring_to_front(pw)
            return
        path = photos[0]
        empty_target = next(
            (w for w in self.windows if w.view.path is None and w._empty_home is not None and w._empty_home.isVisible()),
            None,
        )
        if target is not None and target in self.windows and (target.isVisible() or target.is_pure_mode()):
            pw = target
        elif empty_target is not None:
            pw = empty_target
        else:
            pw = PhotoWindow(self)
            geo, maximized = self._geometry()
            self.windows.append(pw)
            show_like(pw, geo, maximized=maximized)
        if not pw.open(path, folder_files=photos if len(photos) > 1 else None):
            return
        self._bring_to_front(pw.display_window())
        self.settings.setValue("photo_last_dir", str(path.parent))
        Settings().add_recent_photo(str(path))

    def open_dialog(self, target: PhotoWindow | None = None):
        start = self.settings.value("photo_last_dir") or str(Path.home() / "Pictures")
        patterns = " ".join(f"*.{e}" for e in sorted(PHOTO_EXTS))
        dlg_parent = target.display_window() if target is not None else None
        path, _ = QFileDialog.getOpenFileName(dlg_parent, "Open Photo", str(start),
                                              f"Photos ({patterns});;All files (*)")
        if path:
            self.open([path], target)

    def window_closed(self, pw: PhotoWindow, saved: tuple[QRect, bool] | None = None):
        """Окно закрыли: запоминаем его место, освобождаем память; последнее — выходим."""
        geo, maximized = saved if saved is not None else pw.saved_geometry()
        if geo.isValid():
            self.settings.setValue("photo_geometry", geo)
        self.settings.setValue("photo_maximized", maximized)
        if pw in self.windows:
            self.windows.remove(pw)
        pw.view.release_memory()
        pw.deleteLater()
        QTimer.singleShot(0, gc.collect)
        if not self.windows:
            app = QApplication.instance()
            if app is not None and not app.property("_silven_resident"):
                app.quit()

    @staticmethod
    def _bring_to_front(w: QWidget):
        restore_minimized(w)
        w.raise_()
        w.activateWindow()

    def _geometry(self) -> tuple[QRect, bool]:
        """Где показать новое окно: в режиме fit-window по центру экрана;
        иначе — чуть ниже и правее последнего (лесенкой) или там, где окно закрыли."""
        visible = [w for w in self.windows if w.isVisible() or w.is_pure_mode()]
        if Settings().photo_fit_window:
            screen = visible[-1].display_window().screen() if visible else QApplication.primaryScreen()
            avail = screen.availableGeometry()
            w = min(1280, int(avail.width() * 0.7))
            h = min(840, int(avail.height() * 0.75))
            return QRect(avail.center().x() - w // 2, avail.center().y() - h // 2, w, h), False
        if visible:
            last = visible[-1]
            base, maximized = last.saved_geometry()
            avail = last.display_window().screen().availableGeometry()
            geo = base.translated(32, 32)
            if not avail.contains(geo):  # упёрлись в край экрана — начинаем лесенку сначала
                geo.moveTopLeft(avail.topLeft() + QPoint(40, 40))
            return geo, maximized
        saved = self.settings.value("photo_geometry")
        maximized = str(self.settings.value("photo_maximized", "false")).lower() in ("true", "1")
        if isinstance(saved, QRect) and saved.width() >= 420 and saved.height() >= 300:
            for screen in QApplication.screens():
                if screen.availableGeometry().intersects(saved):
                    return saved, maximized
        avail = QApplication.primaryScreen().availableGeometry()
        w = min(1280, int(avail.width() * 0.7))
        h = min(840, int(avail.height() * 0.75))
        return QRect(avail.center().x() - w // 2, avail.center().y() - h // 2, w, h), False
