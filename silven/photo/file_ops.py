"""Файловые операции PhotoWindow: сохранение копий, удаление в Корзину, Layer 2 и drag&drop."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PySide6.QtCore import QRect, QStandardPaths, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from .. import APP_NAME
from ..images import read_image
from ..media import PHOTO_EXTS, is_photo
from .common import has_transparent_pixels, pkg_attr
from .ports import PhotoFileOpsHost


class PhotoFileOpsController:
    """Выполняет сохранение, удаление в Корзину, загрузку Layer 2 и подтверждение ухода."""

    def __init__(self, host: PhotoFileOpsHost) -> None:
        self.host = host
        self._leave_prompt_open = False

    def reveal_in_explorer(self) -> None:
        from ..winintegration import reveal_in_explorer

        if self.host.view.path is not None:
            reveal_in_explorer(self.host.view.path)

    def delete_current_photo(self) -> bool:
        """Перенести текущее фото в Корзину (с подтверждением при первом разе) и перейти к следующему."""
        h = self.host
        v = h.view
        path = v.path
        if path is None or not path.is_file():
            return False
        if not self.confirm_leave():
            return False
        from ..widgets.common import confirm_move_to_trash
        from ..winintegration.shell import TrashCancelled, move_to_trash

        owner = h.display_window()
        if not confirm_move_to_trash(owner, path, h.cfg):
            return False

        v.release_prefetch(cancel_running=True)
        try:
            move_to_trash(path, hwnd=int(owner.winId()))
        except TrashCancelled:
            return False
        except OSError as exc:
            v.show_hint(f"Could not delete: {exc}")
            return False

        norm_target = os.path.normcase(str(path.resolve()))
        remaining = [p for p in v.files if os.path.normcase(str(p.resolve())) != norm_target]
        if remaining:
            next_idx = min(v.index, len(remaining) - 1)
            v.files = remaining
            v.go_to(next_idx)
            v.show_hint("Moved to Recycle Bin")
        else:
            v.release_memory()
            v.path = None
            v.files = []
            h.show_empty_home()
        return True

    def paste_overlay(self) -> bool:
        v = self.host.view
        if v.image.isNull():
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
            v.show_hint("No image in clipboard")
            return False
        return v.add_overlay_image(img)

    def choose_overlay_file(self) -> bool:
        h = self.host
        v = h.view
        if v.image.isNull():
            return False
        exts = " ".join(f"*{e}" for e in sorted(PHOTO_EXTS))
        start = str(v.path.parent) if v.path is not None else ""
        path, _ = QFileDialog.getOpenFileName(
            h.display_window(),
            "Overlay image (Layer 2)",
            start,
            f"Images ({exts});;All files (*)",
        )
        if not path:
            return False
        img, err = read_image(Path(path))
        if img.isNull():
            v.show_hint(f"Can’t open layer: {err}")
            return False
        return v.add_overlay_image(img)

    def handle_drop_paths(self, paths: list[str], modifiers=Qt.NoModifier) -> None:
        h = self.host
        as_layer = bool(h.cfg.photo_drop_as_layer) or bool(modifiers & Qt.ShiftModifier)
        if as_layer and not h.view.image.isNull():
            for raw in paths:
                p = Path(raw)
                if p.is_file() and is_photo(p):
                    img, err = read_image(p)
                    if not img.isNull():
                        h.display_modes.exit_pure_mode()
                        h.view.add_overlay_image(img)
                        return
                    h.view.show_hint(f"Can’t open layer: {err}")
                    return
        h.viewer.open(paths, h.as_widget())  # фото — в этом же окне

    def confirm_leave(self) -> bool:
        if self._leave_prompt_open:
            return False
        v = self.host.view
        if not (v.rotation or v.has_edits):
            return True
        self._leave_prompt_open = True
        try:
            choice = QMessageBox.question(
                self.host.display_window(),
                APP_NAME,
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
        h = self.host
        v = h.view
        if v.image.isNull() or v.path is None:
            return False
        v.commit_pending_draw()
        edited = bool(v.has_edits)
        if rect is None and not v.rotation and not edited:
            v.show_hint("Nothing to save — rotate, edit or crop first")
            return False
        if v.finish_stroke():
            v.update()
        img = v.image.copy(rect) if rect is not None else v.composite_image()
        src = v.path
        ext = src.suffix.lower()
        has_alpha = pkg_attr("has_transparent_pixels", has_transparent_pixels)(img)
        if ext.lstrip(".") not in {"jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"} or has_alpha:
            ext = ".png"  # HEIC/AVIF или прозрачность после ластика/слоёв сохраняем в PNG
        suffix = "_crop" if rect is not None else ("_edit" if edited else "_rotated")
        stem = src.stem + suffix
        tmp_dst = None
        dst = src
        saved_ok = False
        parent_write_failed = False
        image_format = {".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF"}.get(ext, ext[1:].upper())
        # Для PNG в Qt quality=95 отключает zlib-сжатие и раздувает файл в ~15x; -1 даёт стандартное сжатие без потерь.
        quality = -1 if image_format == "PNG" else int(h.cfg.photo_jpeg_quality)
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=".silven-save-", dir=src.parent)
            tmp_dst = Path(tmp_name)
            os.close(fd)
            if img.save(str(tmp_dst), image_format, quality=quality):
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
            parent_write_failed = True
            saved_ok = False
        finally:
            if tmp_dst is not None:
                try:
                    tmp_dst.unlink(missing_ok=True)
                except OSError:
                    pass

        # Fallback для папок только для чтения: предложить пользователю выбрать доступную папку.
        if not saved_ok and parent_write_failed:
            pics = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation) or str(Path.home())
            fallback_start = str(Path(pics) / f"{stem}{ext}")
            chosen, _ = QFileDialog.getSaveFileName(
                h.display_window(),
                "Save a copy",
                fallback_start,
                f"Image (*{ext});;All files (*)",
            )
            if not chosen:
                return False
            dst = Path(chosen)
            if not dst.suffix:
                dst = dst.with_suffix(ext)
            fb_tmp = None
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                fd, fb_name = tempfile.mkstemp(prefix=".silven-save-", dir=dst.parent)
                fb_tmp = Path(fb_name)
                os.close(fd)
                fb_ext = dst.suffix.lower()
                fb_fmt = {".jpg": "JPEG", ".jpeg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF"}.get(
                    fb_ext, fb_ext[1:].upper() or image_format
                )
                fb_quality = -1 if fb_fmt == "PNG" else int(h.cfg.photo_jpeg_quality)
                if img.save(str(fb_tmp), fb_fmt, quality=fb_quality):
                    os.replace(fb_tmp, dst)
                    saved_ok = True
            except OSError:
                saved_ok = False
            finally:
                if fb_tmp is not None:
                    try:
                        fb_tmp.unlink(missing_ok=True)
                    except OSError:
                        pass

        if not saved_ok:
            v.show_hint("Couldn’t save the copy")
            if not open_saved:
                QMessageBox.warning(h.display_window(), APP_NAME, "Couldn't save the copy.")
            return False
        if not open_saved:
            return True
        v.load_saved_copy(dst, dst if dst.parent != src.parent else src, h.cfg.photo_sort)
        return True

    def export_copy(self) -> bool:
        """Открыть диалог Export Copy… (ресайз, формат, целевой вес, очистка/перенос EXIF)."""
        h = self.host
        v = h.view
        if v.image.isNull() or v.path is None:
            return False
        v.commit_pending_draw()
        if v.finish_stroke():
            v.update()
        img = v.composite_image()
        if img.isNull():
            return False

        from ..photo_meta import extract_exif_bytes, read_photo_meta
        from .export_dialog import PhotoExportDialog

        src = v.path
        has_alpha = bool(
            img.hasAlphaChannel()
            and (
                img.width() * img.height() >= 2048 * 2048
                or pkg_attr("has_transparent_pixels", has_transparent_pixels)(img)
            )
        )
        source_exif = extract_exif_bytes(src)
        meta = read_photo_meta(src, width=img.width(), height=img.height(), has_alpha=has_alpha)
        dlg = PhotoExportDialog(
            img,
            src,
            h.cfg,
            meta=meta,
            source_exif=source_exif,
            has_alpha=has_alpha,
            parent=h.display_window(),
        )
        accepted = dlg.exec() == QDialog.Accepted
        exported = dlg.exported_path
        dlg.deleteLater()
        if accepted and exported is not None:
            v.show_hint(f"Exported {exported.name}")
            return True
        return False
