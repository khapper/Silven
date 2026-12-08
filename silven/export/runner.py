"""Фоновый запуск ffmpeg и простое копирование файлов (QtCore QObject)."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, Signal

from .contracts import ExportResult, ExportStatus, PreparedExport, STOPPED_MESSAGE
from .model import ENCODERS, HARDWARE_ENCODERS

log = logging.getLogger("silven.export")


class Exporter(QObject):
    completed = Signal(object)
    progress = Signal(float)       # 0…1
    encoder_started = Signal(str, int)
    finished = Signal(bool, str)   # успех, сообщение об ошибке

    def __init__(self, parent=None):
        super().__init__(parent)
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self.cancel_event = threading.Event()
        self.running = False

    def wait(self, timeout: float = 5.0):
        """Дождаться, пока фоновый поток остановит ffmpeg и удалит недописанный файл
        (нужно при выходе из программы: иначе поток обрывается на полпути)."""
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout)

    def _emit(self, signal, *args):
        # при выходе из программы объект Qt может быть уже удалён — сигнал не нужен
        try:
            signal.emit(*args)
        except RuntimeError:
            pass

    def _complete(self, status: ExportStatus, message: str = "") -> None:
        result = ExportResult(status, message)
        self._emit(self.completed, result)
        self._emit(self.finished, result.ok, result.message)

    def start(self, commands: list[list[str]], total_seconds: float, dst: str):
        """Выполняет команды по очереди (два прохода — две команды)."""
        if commands and isinstance(commands[0], str):
            commands = [commands]
        self.cancel_event.clear()
        self.running = True
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        args=(commands, max(total_seconds, 0.001), dst))
        self._thread.start()

    def start_copy(self, src: str, dst: str):
        """Простое копирование файла (когда ничего не изменено)."""
        self.cancel_event.clear()
        self.running = True
        self._thread = threading.Thread(target=self._copy, args=(src, dst), daemon=True)
        self._thread.start()

    def start_prepared(self, prepare: Callable[[], PreparedExport]) -> None:
        """Подготовить команды и запустить ffmpeg в одном фоновом потоке."""
        self.cancel_event.clear()
        self.running = True
        self._thread = threading.Thread(target=self._prepare_and_run, args=(prepare,), daemon=True)
        self._thread.start()

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise InterruptedError

    def _prepare_and_run(self, prepare) -> None:
        try:
            self.check_cancelled()
            commands, duration, dst = prepare()
            self.check_cancelled()
        except Exception as exc:
            self.running = False
            if self.cancel_event.is_set():
                self._complete(ExportStatus.CANCELLED, STOPPED_MESSAGE)
            else:
                log.exception("export preparation failed")
                self._complete(ExportStatus.FAILED, str(exc))
            return
        self._run(commands, max(duration, 0.001), dst)

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def cancel(self):
        self.cancel_event.set()
        proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()

    @staticmethod
    def _materialize_filter_script(cmd: list[str], workdir: str, index: int) -> list[str]:
        """Длинный -filter_complex выносим в файл (-filter_complex_script), чтобы не упираться в WinError 206."""
        if "-filter_complex" not in cmd:
            return cmd
        pos = cmd.index("-filter_complex")
        if pos + 1 >= len(cmd):
            return cmd
        graph = cmd[pos + 1]
        approx_len = sum(len(a) + 3 for a in cmd)
        if len(graph) <= 4000 and approx_len <= 16000:
            return cmd
        script = os.path.join(workdir, f"fc_{index}.txt")
        with open(script, "w", encoding="utf-8", newline="\n") as f:
            f.write(graph)
        out = list(cmd)
        out[pos] = "-filter_complex_script"
        out[pos + 1] = script
        return out

    def _run(self, commands, total, dst):
        self._guarded(self._run_inner, dst, commands, total, dst)

    def _guarded(self, fn, dst, *args):
        """Непредвиденная ошибка в фоновом потоке не должна оставить running=True
        навсегда (тогда любое следующее сохранение молча игнорировалось бы)."""
        try:
            fn(*args)
        except Exception as exc:
            log.exception("export thread failed")
            self.running = False
            try:
                os.remove(dst)
            except OSError:
                pass
            self._complete(ExportStatus.FAILED, f"Export failed: {exc}")

    def _run_inner(self, commands, total, dst):
        flags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
        rc, message = 0, ""
        n = len(commands)
        encoder = next((value for arg, value in zip(commands[-1], commands[-1][1:])
                        if arg == "-c:v"), "") if commands else ""
        if encoder in HARDWARE_ENCODERS:
            self._emit(self.encoder_started, f"{HARDWARE_ENCODERS[encoder]} ({encoder})", n)
        elif any(encoder in encoders for encoders in ENCODERS.values()):
            self._emit(self.encoder_started, f"CPU ({encoder})", n)
        workdir = tempfile.mkdtemp(prefix="silven-")  # сюда пишутся журналы двух проходов
        try:
            for i, cmd in enumerate(commands):
                if self.cancel_event.is_set():  # отмена между проходами — второй не запускаем
                    break
                err = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")
                try:
                    run_cmd = self._materialize_filter_script(cmd, workdir, i)
                    self._proc = subprocess.Popen(
                        run_cmd, stdout=subprocess.PIPE, stderr=err, stdin=subprocess.DEVNULL,
                        text=True, encoding="utf-8", errors="replace", creationflags=flags,
                        cwd=workdir,
                    )
                    if self.cancel_event.is_set():
                        self._proc.terminate()
                    for line in self._proc.stdout:
                        if line.startswith("out_time_us="):
                            value = line.split("=", 1)[1].strip()
                            if value.isdigit():
                                f = min(int(value) / 1e6 / total, 1.0)
                                self._emit(self.progress, (i + f) / n)
                    rc = self._proc.wait()
                    err.seek(0)
                    message = err.read().strip()
                except OSError as exc:
                    rc, message = -1, str(exc)
                finally:
                    self._proc = None
                    err.close()
                if rc != 0 or self.cancel_event.is_set():
                    break
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        self.running = False

        if self.cancel_event.is_set() or rc != 0:
            try:
                os.remove(dst)
            except OSError:
                pass
        if self.cancel_event.is_set():
            self._complete(ExportStatus.CANCELLED, STOPPED_MESSAGE)
        elif rc != 0:
            tail = "\n".join(message.splitlines()[-6:]) or f"ffmpeg exited with code {rc}"
            self._complete(ExportStatus.FAILED, tail)
        else:
            self._emit(self.progress, 1.0)
            self._complete(ExportStatus.SUCCEEDED)

    def _copy(self, src, dst):
        self._guarded(self._copy_inner, dst, src, dst)

    def _copy_inner(self, src, dst):
        status, message = ExportStatus.SUCCEEDED, ""
        try:
            total = max(os.path.getsize(src), 1)
            done = 0
            with open(src, "rb") as fi, open(dst, "wb") as fo:
                while chunk := fi.read(8 * 1024 * 1024):
                    if self.cancel_event.is_set():
                        raise InterruptedError
                    fo.write(chunk)
                    done += len(chunk)
                    self._emit(self.progress, done / total)
            if self.cancel_event.is_set():
                raise InterruptedError
            shutil.copystat(src, dst)
            if self.cancel_event.is_set():
                raise InterruptedError
        except InterruptedError:
            status, message = ExportStatus.CANCELLED, STOPPED_MESSAGE
        except OSError as exc:
            status, message = ExportStatus.FAILED, str(exc)
        self.running = False
        if status is not ExportStatus.SUCCEEDED:
            try:
                os.remove(dst)
            except OSError:
                pass
        self._complete(status, message)
