"""Параметры экспорта, общие для панели монтажа и диалога Custom."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..export import DENOISE, SHARPEN, SPEED_PRESET

if TYPE_CHECKING:
    from .ports import ExportOptionsHost


class ExportOptionsController:
    """Изменяет параметры экспорта и обновляет предпросмотр без правок таймлайна."""

    def __init__(self, host: ExportOptionsHost) -> None:
        self.host = host

    def set_format(self, fmt: str) -> None:
        h = self.host
        h.cfg.set("export_format", fmt)
        if h.existing_edit is not None:
            h.existing_edit.set_export(fmt=fmt)
            h.existing_edit.set_audio(fmt=fmt)
        h._update_summary()
        h.update_join_summary()

    def set_target(self, mb: Any) -> None:
        h = self.host
        had_custom = h.export_state.custom is not None
        h.export_state.custom = None
        h.cfg.set("target_mb", float(mb or 0))
        if h.existing_edit is not None:
            h.existing_edit.set_export(target=mb)
        if had_custom:
            self._apply_previews()
        h._update_summary()
        h.update_join_summary()

    def set_mute(self, on: bool) -> None:
        h = self.host
        st = h.edit_state
        st.mute_export = on
        if h.existing_edit is not None:
            h.existing_edit.set_audio(mute=on)
        h._update_summary()

    # --- окно Custom ---------------------------------------------------------------
    def open_custom_export(self, allow_idle: bool = False) -> None:
        from ..exportdialog import ExportDialog

        h = self.host
        if h.idle and not allow_idle:
            return
        dialog = ExportDialog(h)
        dialog.exec()
        dialog.deleteLater()

    def apply_custom(self, values: dict, fmt: str, audio_mode: str, mute: bool) -> None:
        """Параметры из окна Custom действуют поверх настроек до «Reset to settings»."""
        self.host.export_state.custom = dict(values)
        self._apply_shared(fmt, audio_mode, mute)
        self._custom_changed()

    def reset_custom(self) -> None:
        if self.clear_custom():
            self.host.player.osd("Export: back to Settings")

    def clear_custom(self) -> bool:
        if self.host.export_state.custom is None:
            return False
        self.host.export_state.custom = None
        self._custom_changed()
        return True

    def save_custom_defaults(self, values: dict, fmt: str, audio_mode: str, mute: bool) -> None:
        """«Save as Defaults»: то, что есть в настройках, записать туда; остальное в Custom."""
        h = self.host
        cfg, v = h.cfg, values
        if fmt == "mp4":
            cfg.set("codec", v["codec"])
            if "h264_encoder" in v:
                cfg.set("h264_encoder", v["h264_encoder"])
            if "ten_bit" in v:
                cfg.set("export_ten_bit", v["ten_bit"])
        cfg.set("crf", v["crf"])
        cfg.set("target_mb", float(v["target_mb"] or 0))
        cfg.set("fit_speed", v["speed"])
        cfg.set("preset", SPEED_PRESET[v["speed"]])
        cfg.set("fit_priority", v["priority"])
        if v["target_mb"]:
            cfg.set("fit_audio_kbps", v["audio_kbps"])
        extras = (any(v.get(k) for k in ("height", "fps", "sharpen", "stabilize", "loudnorm",
                                         "clean_voice", "mp3_kbps"))
                  or v.get("denoise", "off") != "off" or not v.get("ten_bit", True)
                  or v.get("gif_width", 480) != 480 or v.get("gif_fps", 15) != 15
                  or (not v.get("target_mb") and v.get("audio_kbps", 192) != 192))
        h.export_state.custom = dict(v) if extras else None
        self._apply_shared(fmt, audio_mode, mute)
        if h.existing_edit is not None:
            h.existing_edit.set_export(target=cfg.target_mb or None)
        self._custom_changed()

    def _apply_shared(self, fmt: str, audio_mode: str, mute: bool) -> None:
        """Формат, дорожки и «без звука» — общие с кнопками панели монтажа."""
        h = self.host
        st = h.edit_state
        if fmt != h.cfg.export_format:
            self.set_format(fmt)
        if audio_mode != h.cfg.export_audio:
            h.audio_mixer.set_audio_mode(audio_mode)
        if mute != st.mute_export:
            self.set_mute(mute)
            if h.existing_edit is not None:
                h.existing_edit.set_export(mute=mute)

    def _custom_changed(self) -> None:
        h = self.host
        self._apply_previews()
        h._update_summary()
        h.update_join_summary()

    def _apply_previews(self) -> None:
        self.apply_custom_preview()
        self.host.audio_mixer.apply_audio_preview()  # очистка голоса у файла с одной дорожкой

    def apply_custom_preview(self) -> None:
        """Шумодав и резкость видны в плеере сразу."""
        h = self.host
        c = (h.export_state.custom or {}) if h._preview_on() else {}
        chain = []
        if c.get("denoise") == "light":
            chain.append(DENOISE["light"])
        if c.get("sharpen"):
            chain.append(SHARPEN)
        h.player.set_enhance_preview(",".join(chain))
