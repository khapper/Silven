"""Проверка вариантов кодирования для диалогов настроек и экспорта."""
from threading import Thread

from PySide6.QtCore import QObject, Signal, Slot

from ..export import ffmpeg_graph
from ..export.model import CODEC_NAMES, ENCODERS, H264_HARDWARE


class EncoderChoices(QObject):
    changed = Signal()
    available_ready = Signal(object)
    _result = Signal(str, bool, object, object)

    def __init__(self, ffmpeg, codec, encoder, ten_bit, hint, *, initial_available=None):
        super().__init__(encoder)
        self.ffmpeg = ffmpeg
        self.codec = codec
        self.encoder = encoder
        self.ten_bit = ten_bit
        self.hint = hint
        self._available = initial_available
        self._checks = {}
        self._running = False
        self.valid = False
        self._result.connect(self._receive)
        codec.currentIndexChanged.connect(self.refresh)
        encoder.currentIndexChanged.connect(self.refresh)
        ten_bit.toggled.connect(self.refresh)

    @property
    def scan_failed(self) -> bool:
        return not self.ffmpeg or self._available == frozenset()

    def refresh(self):
        codec = self.codec.currentData()
        depth = self.ten_bit.isChecked() and codec != "h264"
        self.ten_bit.setEnabled(codec != "h264")
        key = (codec, depth)
        if key not in self._checks and not self._running:
            self._running = True
            Thread(target=self._probe, args=key, daemon=True).start()
        result = self._checks.get(key)
        available, supported = result or (frozenset(), frozenset())
        effective_available = available if result is not None else self._available
        if effective_available is None:
            cpu = True
        else:
            cpu = bool(effective_available and any(name in effective_available for name in ENCODERS[codec]))
        enabled = {"cpu": cpu, "auto": bool(supported)}
        enabled.update((name, name in supported) for name in H264_HARDWARE)
        for i in range(self.encoder.count()):
            preference = self.encoder.itemData(i)
            item = self.encoder.model().item(i)
            item.setEnabled(enabled[preference])
            if not enabled[preference]:
                item.setToolTip("Checking availability…" if result is None else "Unavailable for this codec and bit depth")
            else:
                item.setToolTip("")
        selected = self.encoder.currentData()
        self.valid = enabled.get(selected, False)
        format_name = CODEC_NAMES[codec] + (" 10-bit" if depth else "")
        if effective_available == frozenset():
            message = "Could not read the FFmpeg encoder list."
        elif not self.valid:
            message = (f"Checking encoders for {format_name}…" if result is None else
                       f"Selected encoder is unavailable for {format_name}. Choose another encoder or codec.")
        elif selected == "cpu":
            message = "CPU encoding" if result is not None else f"Checking GPU support for {format_name}…"
        elif selected == "auto":
            message = "Selects an available GPU encoder for this format."
        else:
            message = f"{H264_HARDWARE[selected]} · {format_name}"
        self.hint.setText(message)
        self.changed.emit()

    def _probe(self, codec, depth):
        available = frozenset()
        supported = frozenset()
        try:
            ffmpeg = self.ffmpeg
            available = ffmpeg_graph.available_encoders(ffmpeg) if ffmpeg else frozenset()
            supported = frozenset(
                name for name in H264_HARDWARE
                if (encoder := f"{codec}_{name.split('_', 1)[1]}") in available
                and ffmpeg_graph.probe_hardware_encoder(ffmpeg, encoder, 18, "veryfast", "fast", depth)
            )
        except Exception:
            available = frozenset()
            supported = frozenset()
        finally:
            try:
                self._result.emit(codec, depth, available, supported)
            except RuntimeError:
                pass  # Диалог закрыли до окончания пробы.

    @Slot(str, bool, object, object)
    def _receive(self, codec, depth, available, supported):
        self._running = False
        self._available = available
        self._checks[codec, depth] = available, supported
        if available:
            self.available_ready.emit(available)
        self.refresh()
