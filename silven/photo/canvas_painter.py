"""Слоёный рендерер холста PhotoView (декомпозиция 278-строчного paintEvent)."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen

from .. import theme
from .interaction.tool_specs import is_paint_cursor_tool
from .draw import SHAPE_TOOLS, TextBox, paint_live_shape, paint_text_box
from .common import TRANSLUCENT, has_transparent_pixels, pkg_attr
from .ports import PhotoCanvasPaintHost


class PhotoCanvasPainter:
    """Отрисовывает фон, слои, аннотации, маркеры, курсоры инструментов, кроп и подсказку."""

    def __init__(self, host: PhotoCanvasPaintHost) -> None:
        self.host = host
        self.checker_brush = None
        self._checker_alpha_key: int | None = None
        self._checker_has_alpha = False

    def reset_alpha_cache(self) -> None:
        self._checker_alpha_key = None

    def _needs_checkerboard(self, image: QImage) -> bool:
        # Painting a clipped backdrop costs less than checking every source
        # pixel after a stroke. Opaque pixels cover it completely.
        if self.host.interaction.is_stroking() or image.width() * image.height() >= 512 * 512:
            return image.hasAlphaChannel()
        key = image.cacheKey()
        if self._checker_alpha_key != key:
            self._checker_has_alpha = pkg_attr("has_transparent_pixels", has_transparent_pixels)(image)
            self._checker_alpha_key = key
        return self._checker_has_alpha

    def paint(self, event_rect: QRect) -> None:
        h = self.host
        p = QPainter(h.as_widget())
        pure = h.is_pure_window()
        self._paint_background(p, event_rect, pure)
        if h.image.isNull():
            if pure:
                h.set_last_drawn_rect(QRect())
            err = h.error_text()
            if err:
                p.setPen(QColor(theme.SECONDARY))
                p.drawText(h.rect(), Qt.AlignCenter, err)
            p.end()
            return

        s = h.camera.scale()
        p.setRenderHint(QPainter.SmoothPixmapTransform, h.camera.zoom < 2.0)  # крупно — пиксели чёткие
        tl = h.camera.to_screen(QPointF(0, 0))
        img_rect = QRectF(tl.x(), tl.y(), h.image.width() * s, h.image.height() * s)
        if h.interaction.is_comparing_original() and not h.original.isNull():
            orig_rect = self._paint_compare_original(p, img_rect, pure)
            if pure:
                h.set_last_drawn_rect(orig_rect.toAlignedRect().adjusted(-2, -2, 2, 2))
            self._paint_hint(p, pure)
            p.end()
            return
        regions = h.regions_if_created()
        region_image = regions.display_image if regions is not None else QImage()
        editor = h.editor_if_created()
        stroke = editor is not None and editor.has_active_stroke()

        self._paint_base_layer(p, tl, img_rect, s, pure, editor, regions, region_image, stroke)
        self._paint_overlay_layer(p, img_rect, pure, editor, regions, region_image, stroke)
        self._paint_base_rotation_handles(p, img_rect, s, pure)
        self._paint_live_shape(p, tl, s, pure)
        self._paint_text_box(p, tl, img_rect, s, pure)

        if pure:
            h.set_last_drawn_rect(img_rect.toAlignedRect().adjusted(-2, -2, 2, 2))

        self._paint_tool_cursor(p, s, pure)
        self._paint_crop_overlay(p, img_rect)
        self._paint_hint(p, pure)
        p.end()

    def _paint_background(self, p: QPainter, event_rect: QRect, pure: bool) -> None:
        h = self.host
        win_glass, backdrop, win_tint_alpha = h.window_paint_options()
        p.setCompositionMode(QPainter.CompositionMode_Source)
        if pure:
            # Неподвижный прозрачный холст экрана: вокруг картинки alpha=0 (клики уходят на рабочий стол),
            # очищаем только изменённую область e.rect(), чтобы не нагружать DWM перерисовкой всего экрана.
            p.fillRect(event_rect, Qt.transparent)
        elif TRANSLUCENT and win_glass and backdrop:
            p.fillRect(h.rect(), theme.tint_color(0.7, tint_alpha=win_tint_alpha))  # тон «стекла» из настроек
        else:
            p.fillRect(h.rect(), QColor(14, 14, 18, 190) if (TRANSLUCENT and win_glass) else QColor(theme.BG))
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)

    def _paint_base_layer(self, p, tl, img_rect, s, pure, editor, regions, region_image, stroke) -> None:
        h = self.host
        base_preview = not region_image.isNull() and h.editor.active_layer == "base"
        base_img = region_image if base_preview else h.source_image_for(s)
        if h.annotations.annotation_preview is not None:
            base_img = h.annotations.annotation_preview
        if (
            h.editing
            and not pure
            and (base_preview or h.editor.base_image is not None)
            and self._needs_checkerboard(base_img)
        ):
            if self.checker_brush is None:
                from .editor import checkerboard_brush

                self.checker_brush = checkerboard_brush()
            p.fillRect(img_rect, self.checker_brush)

        # Transform only the display during a drag. Resample the original once on release.
        base_turn = h.interaction.base_turn
        p.save()
        if base_turn is not None:
            p.translate(img_rect.center())
            p.rotate(base_turn.angle - h.editor.base_angle)
            p.translate(-img_rect.center())
        p.drawImage(img_rect, base_img)
        p.restore()

        if stroke and editor is not None and editor.stroke_target() == "base":
            editor.paint_stroke(p, img_rect)
        if (h.interaction.is_stroking() or base_preview) and editor is not None and editor.annotations:
            p.save()
            p.translate(tl)
            p.scale(s, s)
            p.setClipRect(QRectF(h.image.rect()))
            for obj in editor.annotations:
                draw = paint_text_box if isinstance(obj, TextBox) else paint_live_shape
                draw(p, obj)
            p.restore()
        if regions is not None and not pure and h.editor.active_layer == "base":
            regions.paint(p, img_rect)

    def _paint_overlay_layer(self, p, img_rect, pure, editor, regions, region_image, stroke) -> None:
        h = self.host
        ov = editor.overlay if editor is not None else None
        if ov is None or ov.image.isNull():
            return
        ov_tl = h.camera.to_screen(ov.rect.topLeft())
        ov_br = h.camera.to_screen(ov.rect.bottomRight())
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
        overlay_preview = h.editor.active_layer == "overlay" and not region_image.isNull()
        p.drawImage(local_rect, region_image if overlay_preview else ov.image)
        if stroke and editor is not None and editor.stroke_target() == "overlay":
            editor.paint_stroke(p, local_rect)
        skip_idx = h.annotations.annotation_index if h.editor.active_layer == "overlay" else None
        ov.paint_annotations(p, local_rect, skip_idx)
        p.restore()

        # Рамку и маркеры рисуем только когда активен слой 2 или инструмент Move,
        # чтобы на слое 1 рамка не мешала работать.
        show_frame = h.editor.open and (
            h.editor.active_layer == "overlay" or h.active_tool == "move"
        )
        if not pure and (show_frame or h.editor.active_layer == "overlay"):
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
            if regions is not None and h.editor.active_layer == "overlay":
                regions.paint(p, local_rect)
            p.restore()

    def _paint_base_rotation_handles(self, p, img_rect, s, pure) -> None:
        h = self.host
        if pure or not h.editing or h.active_tool != "view" or h.editor.active_layer != "base":
            return
        frame = h.interaction.base_turn or h.interaction.base_frame()
        p.save()
        p.translate(img_rect.center())
        p.rotate(frame.angle)
        p.setPen(QPen(Qt.white, 1))
        p.setBrush(QColor(theme.ACCENT))
        for x in (-1, 1):
            for y in (-1, 1):
                p.drawEllipse(QPointF(x * frame.rect.width() * s / 2, y * frame.rect.height() * s / 2), 4, 4)
        p.restore()

    def _paint_live_shape(self, p, tl, s, pure) -> None:
        h = self.host
        live_shape = h.annotations.live_shape()
        if pure or live_shape is None:
            return
        p.save()
        p.translate(tl)
        p.scale(s, s)
        paint_live_shape(p, live_shape)
        p.restore()
        if h.annotations.shape_session is not None and h.annotations.shape_drawing is None:
            h.annotations.shape_session.paint_overlay(p, h.camera.to_screen)

    def _paint_text_box(self, p, tl, img_rect, s, pure) -> None:
        h = self.host
        ann = h.annotations
        if not pure and ann.text_box_draft is not None:
            dr = QRectF(
                h.camera.to_screen(ann.text_box_draft.topLeft()),
                h.camera.to_screen(ann.text_box_draft.bottomRight()),
            )
            p.save()
            p.setPen(QPen(QColor(theme.ACCENT), 1.3, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(dr)
            p.restore()

        if pure or ann.text_box is None:
            return
        if ann.text_edit is not None:
            ann.text_box.text = ann.text_edit.toPlainText()
        p.save()
        p.translate(tl)
        p.scale(s, s)
        p.setClipRect(QRectF(h.image.rect()))
        cursor = ann.text_edit.textCursor() if (ann.text_edit is not None and ann.text_edit.hasFocus()) else None
        paint_text_box(p, ann.text_box, cursor=cursor)
        p.restore()
        scr = QRectF(
            h.camera.to_screen(ann.text_box.rect.topLeft()),
            h.camera.to_screen(ann.text_box.rect.bottomRight()),
        )
        pad_scr = 3.0 if ann.text_box.style.bg_mode == "none" else 0.0
        frame_scr = scr.adjusted(-pad_scr, -pad_scr, pad_scr, pad_scr)
        p.save()
        if ann.text_drag and ann.text_drag[0] == "move":
            p.setPen(QPen(QColor(theme.ACCENT), 1, Qt.DashLine))
            if abs(scr.center().x() - img_rect.center().x()) < 0.1:
                p.drawLine(QPointF(scr.center().x(), img_rect.top()), QPointF(scr.center().x(), img_rect.bottom()))
            if abs(scr.center().y() - img_rect.center().y()) < 0.1:
                p.drawLine(QPointF(img_rect.left(), scr.center().y()), QPointF(img_rect.right(), scr.center().y()))
        p.translate(scr.center())
        p.rotate(ann.text_box.angle)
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

    def _paint_tool_cursor(self, p, s, pure) -> None:
        h = self.host
        hover_pos = h.interaction.hover_pos
        if pure or hover_pos is None or h.image.isNull() or h.interaction.space_pan or h.interaction.drag is not None:
            return
        show_pick_loupe = h.active_tool == "eyedropper" or h.interaction.is_quick_pick_held()
        if show_pick_loupe:
            picked = h.editor.pick_color(h.camera.to_image(hover_pos), h.image)
            if picked is not None:
                p.save()
                p.setRenderHint(QPainter.Antialiasing, True)
                cx, cy = hover_pos.x(), hover_pos.y()
                r = 17.0
                ring_rect = QRectF(cx - r, cy - r, r * 2, r * 2)
                # Верхняя дуга — новый цвет под курсором, нижняя — текущий цвет
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(0, 0, 0, 175), 6.2, Qt.SolidLine, Qt.FlatCap))
                p.drawEllipse(ring_rect)
                p.setPen(QPen(picked, 4.2, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(ring_rect, 0, 180 * 16)
                p.setPen(QPen(h.editor.brush_color, 4.2, Qt.SolidLine, Qt.FlatCap))
                p.drawArc(ring_rect, 180 * 16, 180 * 16)
                p.setPen(QPen(QColor(255, 255, 255, 210), 1.0))
                p.drawEllipse(QRectF(cx - r - 2.3, cy - r - 2.3, (r + 2.3) * 2, (r + 2.3) * 2))
                # Компактный #HEX бейдж под кольцом
                hex_txt = picked.name().upper()
                p.setFont(QFont("Segoe UI", 8, QFont.DemiBold))
                fm = p.fontMetrics()
                bw = fm.horizontalAdvance(hex_txt) + 12
                bh = fm.height() + 4
                bx = max(4.0, min(h.width() - bw - 4.0, cx - bw * 0.5))
                by = cy + r + 7.0
                if by + bh > h.height() - 4:
                    by = cy - r - bh - 7.0
                p.setPen(QPen(QColor(255, 255, 255, 45), 1.0))
                p.setBrush(QColor(18, 18, 22, 220))
                p.drawRoundedRect(QRectF(bx, by, bw, bh), 5, 5)
                p.setPen(QColor("#ffffff"))
                p.drawText(QRectF(bx, by, bw, bh), Qt.AlignCenter, hex_txt)
                p.restore()
            return

        if (
            is_paint_cursor_tool(h.active_tool)
            or (h.interaction.is_size_preview_active() and h.active_tool in SHAPE_TOOLS)
        ):
            size_val = h.editor.shape_width if h.active_tool in SHAPE_TOOLS else h.editor.brush_size
            diam = size_val * s
            if h.active_tool == "heal":
                regions = h.regions_if_created()
                if regions is not None:
                    diam = regions.heal_screen_diameter()
            diam = max(4.0, diam)
            p.setRenderHint(QPainter.Antialiasing)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(0, 0, 0, 170), 2.5))
            p.drawEllipse(hover_pos, diam * 0.5, diam * 0.5)
            if h.active_tool in ("brush", "highlighter", "soft_brush", *SHAPE_TOOLS):
                ring_col = QColor(
                    h.editor.brush_color.red(),
                    h.editor.brush_color.green(),
                    h.editor.brush_color.blue(),
                    230,
                )
            elif h.active_tool == "heal":
                ring_col = QColor(95, 225, 255, 245)
            elif h.active_tool == "restore":
                ring_col = QColor(48, 209, 88, 230)
            else:
                ring_col = QColor(255, 255, 255, 220)
            if ring_col.lightness() < 90:
                p.setPen(QPen(QColor(255, 255, 255, 215), 2.5))
                p.drawEllipse(hover_pos, diam * 0.5, diam * 0.5)
            p.setPen(QPen(ring_col, 1.3))
            p.drawEllipse(hover_pos, diam * 0.5, diam * 0.5)

    def _paint_crop_overlay(self, p, img_rect) -> None:
        h = self.host
        if not h.cropping or h.crop_rect is None:
            return
        a = h.camera.to_screen(h.crop_rect.topLeft())
        b = h.camera.to_screen(h.crop_rect.bottomRight())
        sel = QRectF(a, b)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 140))
        for r in (
            QRectF(img_rect.left(), img_rect.top(), img_rect.width(), sel.top() - img_rect.top()),
            QRectF(img_rect.left(), sel.bottom(), img_rect.width(), img_rect.bottom() - sel.bottom()),
            QRectF(img_rect.left(), sel.top(), sel.left() - img_rect.left(), sel.height()),
            QRectF(sel.right(), sel.top(), img_rect.right() - sel.right(), sel.height()),
        ):
            if r.width() > 0 and r.height() > 0:
                p.drawRect(r)
        p.setPen(QPen(QColor(theme.TRIM), 2))
        p.setBrush(Qt.NoBrush)
        p.drawRect(sel)

    def _paint_hint(self, p, pure) -> None:
        text = self.host.active_hint_text()
        if pure or not text:
            return
        p.setRenderHint(QPainter.Antialiasing)
        fm = p.fontMetrics()
        w = min(fm.horizontalAdvance(text) + 34, self.host.width() - 40)
        box = QRectF((self.host.width() - w) / 2, 20, w, 30)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(28, 28, 32, 210))
        p.drawRoundedRect(box, 15, 15)
        p.setPen(QColor(theme.TEXT))
        p.drawText(box, Qt.AlignCenter, fm.elidedText(text, Qt.ElideMiddle, int(w - 24)))

    def _paint_compare_original(self, p: QPainter, img_rect: QRectF, pure: bool) -> QRectF:
        """Отрисовать чистое исходное фото и бейдж 'Original' в режиме сравнения До/После."""
        h = self.host
        orig = h.original
        if orig.size() == h.image.size():
            target = img_rect
        else:
            pad = 0.0 if pure else 16.0
            avail_w = max(1.0, h.width() - pad * 2.0)
            avail_h = max(1.0, h.height() - h.bottom_ui_height() - pad * 2.0)
            scale = min(avail_w / max(1, orig.width()), avail_h / max(1, orig.height()))
            w = orig.width() * scale
            h_px = orig.height() * scale
            target = QRectF(
                (h.width() - w) * 0.5,
                pad + (avail_h - h_px) * 0.5,
                w,
                h_px,
            )

        if not pure and self._needs_checkerboard(orig):
            if self.checker_brush is None:
                from .editor import checkerboard_brush

                self.checker_brush = checkerboard_brush()
            p.fillRect(target, self.checker_brush)

        p.drawImage(target, orig)
        if not pure:
            p.save()
            p.setRenderHint(QPainter.Antialiasing, True)
            font = QFont(theme.UI_FAMILY or "Segoe UI", 9)
            font.setWeight(theme.SEMIBOLD)
            p.setFont(font)
            fm = p.fontMetrics()
            label = "Original"
            bw = fm.horizontalAdvance(label) + 22
            bh = max(24, fm.height() + 8)
            badge = QRectF(16.0, 16.0, float(bw), float(bh))
            p.setPen(QPen(QColor(255, 255, 255, 42), 1.0))
            p.setBrush(QColor(20, 20, 24, 215))
            p.drawRoundedRect(badge, bh * 0.5, bh * 0.5)
            p.setPen(QColor(theme.TEXT))
            p.drawText(badge, Qt.AlignCenter, label)
            p.restore()
        return target
