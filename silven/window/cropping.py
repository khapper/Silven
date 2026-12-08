"""Контроллер кадрирования: рамка поверх видео, поворот/отражение и предпросмотр через mpv."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (
    QPoint,
    QRect,
    QRectF,
)

from ..crop import CropOverlay

if TYPE_CHECKING:
    from .ports import CropHost


def _unorient_crop(crop: tuple[int, int, int, int] | list[int] | None,
                   raw_w: int, raw_h: int, meta_rotate: int) -> tuple[int, int, int, int] | None:
    """Переводит прямоугольник (x, y, w, h) из ориентированных координат обратно
    в координаты сырого (неповёрнутого) кадра для video-crop в mpv."""
    if not crop or raw_w <= 0 or raw_h <= 0:
        return None
    x, y, w, h = crop
    rot = (meta_rotate or 0) % 360
    if rot == 90:
        rx, ry, rw, rh = y, raw_h - x - w, h, w
    elif rot == 180:
        rx, ry, rw, rh = raw_w - x - w, raw_h - y - h, w, h
    elif rot == 270:
        rx, ry, rw, rh = raw_w - y - h, x, h, w
    else:
        rx, ry, rw, rh = x, y, w, h

    rx = max(0, min(rx, raw_w - 2))
    ry = max(0, min(ry, raw_h - 2))
    rw = max(2, min(rw, raw_w - rx))
    rh = max(2, min(rh, raw_h - ry))
    return int(rx), int(ry), int(rw), int(rh)


class CropController:
    """Кадрирование: рамка поверх видео и предпросмотр через mpv."""

    def __init__(self, host: CropHost) -> None:
        self.host = host
        self.cropping: bool = False
        self.crop_overlay: CropOverlay | None = None
        self._crop_ratio: float | None = None

    # ======================================================================
    # Кадрирование
    # ======================================================================
    def _meta_rotate(self) -> int:
        """Поворот из метаданных контейнера (без пользовательского video-rotate)."""
        h = self.host
        vdp = getattr(h, "video_dec_params", None) or {}
        if vdp:
            return int(vdp.get("rotate") or 0) % 360
        vp = h.video_params or {}
        return int(vp.get("rotate") or 0) % 360

    def _oriented_size(self) -> tuple[int, int, int, int]:
        """(ширина, высота) исходника и (ширина, высота) на экране — с учётом поворота."""
        h = self.host
        vp = h.video_params or {}
        w, h_px = int(vp.get("w") or 0), int(vp.get("h") or 0)
        dw, dh = int(vp.get("dw") or w), int(vp.get("dh") or h_px)
        meta_rot = h._meta_rotate()
        if meta_rot % 180 == 90:
            w, h_px, dw, dh = h_px, w, dh, dw
        return w, h_px, dw, dh

    def toggle_crop(self) -> None:
        h = self.host
        if h.idle:
            return
        if self.cropping:
            self.apply_crop()
        else:
            self.start_crop()

    def _overlay_ratio(self, ratio: float | None) -> float | None:
        if ratio is None or ratio <= 0:
            return None
        if self.host.edit_state.rotate % 180 == 90:
            return 1.0 / ratio
        return ratio

    def start_crop(self) -> None:
        h = self.host
        st = h.edit_state
        w, h_px, _, _ = h._oriented_size()
        if not w or not h_px:
            h.player.osd("Wait for the video to load")
            return
        if self.crop_overlay is None:
            self.crop_overlay = CropOverlay(h)
            self.crop_overlay.changed.connect(
                lambda: h._update_crop_card(self.crop_overlay.norm, self.crop_overlay.pixels()[2:]))
            self.crop_overlay.apply_requested.connect(self.apply_crop)
        self.cropping = True
        h.player.set_crop_preview(None)  # на время правки показываем весь кадр
        h.player.set_transform(0, False)  # …без поворота и отражения
        h._show_edit()
        self._position_crop_overlay()
        self.crop_overlay.set_pixels(st.crop)
        if self._crop_ratio is not None:
            self.crop_overlay.set_ratio(self._overlay_ratio(self._crop_ratio))
        else:
            self.crop_overlay.ratio = None
        h.click_overlay.hide()  # рамке кадрирования нужна мышь
        self.crop_overlay.show()
        self.crop_overlay.raise_()
        h._update_edit()
        h._update_crop_card(self.crop_overlay.norm, self.crop_overlay.pixels()[2:])
        h._refresh_crop_thumb()

    def _position_crop_overlay(self) -> None:
        h = self.host
        ov = self.crop_overlay
        if ov is None:
            return
        w, h_px, dw, dh = h._oriented_size()
        size = h.video.size()
        if not dw or not dh or size.width() <= 0:
            return
        scale = min(size.width() / dw, size.height() / dh)
        vw, vh = dw * scale, dh * scale
        video_rect = QRectF((size.width() - vw) / 2, (size.height() - vh) / 2, vw, vh)
        top_left = h.video.mapToGlobal(QPoint(0, 0))
        ov.place(QRect(top_left, size), video_rect, (w, h_px))

    def set_crop_ratio(self, ratio: float | None) -> None:
        h = self.host
        self._crop_ratio = ratio
        if h.idle:
            return
        if not self.cropping:
            self.start_crop()
        else:
            self.crop_overlay.set_ratio(self._overlay_ratio(ratio))
            if ratio is None:
                self.crop_overlay.update()

    def apply_crop(self) -> None:
        h = self.host
        if not self.cropping:
            return
        st = h.edit_state
        ov = self.crop_overlay
        new = None if ov.is_full() else ov.pixels()
        self._hide_crop_overlay()
        changed = new != st.crop
        if changed:
            st.apply_crop(new)
            h.player.osd(f"Crop  {new[2]} × {new[3]}" if new else "Crop removed")
        h._commit_frame_change(refresh_thumb=changed)

    def cancel_crop(self) -> None:
        h = self.host
        if not self.cropping:
            return
        self._hide_crop_overlay()
        h._commit_frame_change(refresh_thumb=False)

    def reset_crop(self) -> None:
        h = self.host
        if self.cropping:
            self.cancel_crop()
            return
        st = h.edit_state
        if st.crop is None and not st.rotate and not st.hflip:
            return
        had_transform = bool(st.rotate or st.hflip)
        st.reset_crop()
        h._commit_frame_change()
        h.player.osd("Frame reset" if had_transform else "Crop removed")

    def _hide_crop_overlay(self) -> None:
        h = self.host
        self.cropping = False
        if self.crop_overlay is not None:
            self.crop_overlay.hide()
        h._overlay_timer.start()

    def _preview_crop(self) -> None:
        h: Any = self.host
        if self.cropping:
            return
        st = h.edit_state
        vp = h.video_params or {}
        raw_w = int(vp.get("w") or 0)
        raw_h = int(vp.get("h") or 0)
        meta_rot = h._meta_rotate()
        preview_crop = _unorient_crop(st.crop, raw_w, raw_h, meta_rot) if st.crop else None
        if preview_crop and st.hflip:
            rx, ry, rw, rh = preview_crop
            if (meta_rot + int(st.rotate)) % 180 == 90:
                ry = max(0, min(raw_h - rh, raw_h - ry - rh))
            else:
                rx = max(0, min(raw_w - rw, raw_w - rx - rw))
            preview_crop = (rx, ry, rw, rh)
        h.player.set_crop_preview(preview_crop)
        h.player.set_transform(st.rotate, st.hflip, meta_rot)
