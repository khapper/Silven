"""Один экземпляр программы, передача файлов между режимами и запуск консольного ffmpeg."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from .. import APP_NAME
from ..media import is_photo
from .dwm import IS_WIN

VIDEO, PHOTO, AUDIO, HUB = "video", "photo", "audio", "hub"  # режимы программы: у каждого свой «один экземпляр»


def _pkg_attr(name: str, default):
    """Берём символ через пакет silven.winintegration, чтобы работал monkeypatch на wi.*."""
    pkg = sys.modules.get(__package__)
    return getattr(pkg, name, default) if pkg is not None else default


def _server_name(mode: str = VIDEO) -> str:
    user = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    # у плеера имя прежнее — новая версия найдёт плеер, запущенный старой
    return f"{APP_NAME}-{user}" if mode == VIDEO else f"{APP_NAME}-{mode}-{user}"


_primary_mutex = None  # держим открытым до выхода: пока он есть, «главная» копия — эта
_primary_mutexes: dict[str, int] = {}


def acquire_primary(mode: str = VIDEO) -> bool:
    """True, если эта копия программы запустилась первой.

    Проводник при выделении нескольких файлов запускает по процессу на файл — почти
    одновременно. Сервер первой копии начинает слушать не сразу, и без этой метки
    остальные не нашли бы его и открыли бы свои окна. Именованный мьютекс Windows
    создаётся мгновенно и исчезает вместе с процессом (даже если тот упал)."""
    global _primary_mutex
    if not IS_WIN:
        return True
    if mode in _primary_mutexes:
        return True
    import ctypes

    ERROR_ALREADY_EXISTS = 183
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    server_name = _pkg_attr("_server_name", _server_name)(mode)
    handle = kernel32.CreateMutexW(None, False, f"Local\\{server_name}")
    if not handle:
        return True  # не получилось — ведём себя как раньше
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False
    _primary_mutex = handle
    _primary_mutexes[mode] = handle
    return True


def release_primary(mode: str = VIDEO) -> None:
    """Освободить именованный мьютекс режима (например, после закрытия сервера HUB)."""
    global _primary_mutex
    handle = _primary_mutexes.pop(mode, None)
    if handle is None:
        return
    if _primary_mutex == handle:
        _primary_mutex = next(iter(_primary_mutexes.values()), None)
    if not IS_WIN:
        return
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle(handle)


def acquire_or_hand_off(paths: list[str], mode: str = VIDEO, wait_s: float = 10.0) -> str:
    """Попытаться передать файлы запущенной копии или захватить мьютекс первичного экземпляра.

    Возвращает:
      "handed_off" — файлы переданы уже запущенной копии;
      "primary"    — мьютекс захвачен, этот процесс стал первичным;
      "busy"       — мьютекс всё ещё занят живым процессом, но IPC не ответил до тайм-аута.
    """
    send = _pkg_attr("send_to_running", send_to_running)
    acquire = _pkg_attr("acquire_primary", acquire_primary)
    if send(paths, mode):
        return "handed_off"
    if acquire(mode):
        return "primary"
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        time.sleep(0.1)
        if send(paths, mode):
            return "handed_off"
        if acquire(mode):
            return "primary"
    return "busy"


def hand_off(paths: list[str], mode: str = VIDEO, wait_s: float = 10.0) -> bool:
    """Передать файлы уже запущенной копии. True — передали, этой копии пора выйти."""
    return acquire_or_hand_off(paths, mode, wait_s=wait_s) == "handed_off"


def send_to_running(paths: list[str], mode: str = VIDEO) -> bool:
    """True, если уже открытая копия (плеер или просмотр фото) приняла файлы."""
    sock = QLocalSocket()
    sock.connectToServer(_pkg_attr("_server_name", _server_name)(mode))
    if not sock.waitForConnected(400):
        return False
    if IS_WIN:
        import ctypes

        try:  # разрешаем первому окну выйти на передний план
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:
            pass
    payload = "\n".join(str(Path(p).resolve()) for p in paths) or "\n"
    data = payload.encode("utf-8")
    written = sock.write(data)
    if written != len(data):
        sock.abort()
        return False
    sock.flush()
    if sock.bytesToWrite() > 0 and not sock.waitForBytesWritten(1000):
        sock.abort()
        return False
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.UnconnectedState:
        sock.waitForDisconnected(200)
    return True


class InstanceServer(QObject):
    files_received = Signal(list)

    def __init__(self, parent=None, mode: str = VIDEO):
        super().__init__(parent)
        self.server = QLocalServer(self)
        name = _pkg_attr("_server_name", _server_name)(mode)
        QLocalServer.removeServer(name)  # хвост от упавшего процесса
        self.server.listen(name)
        self.server.newConnection.connect(self._on_connection)
        # Проводник при выделении нескольких файлов запускает по процессу на файл —
        # первый файл открываем сразу (0 мс), а соседние в течение 350 мс пачки
        # собираем коротким окном 50 мс.
        self._pending: list[str] = []
        self._burst_timer = QTimer(self, singleShot=True, interval=350)
        self._timer = QTimer(self, singleShot=True, interval=50)
        self._timer.timeout.connect(self._flush)

    def _on_connection(self):
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            buf = bytearray()
            state = {"done": False}

            def finish(s=sock, b=buf, st=state):
                if not st["done"]:  # разрыв, проверка ниже и запасной таймер — что раньше
                    st["done"] = True
                    self._done(s, b)

            sock.readyRead.connect(lambda s=sock, b=buf: b.extend(bytes(s.readAll())))
            sock.disconnected.connect(finish)
            # Вторая копия пишет пару строк и сразу отключается. На Windows данные и
            # разрыв могут прийти ещё внутри nextPendingConnection — до подписки на
            # сигналы, и тогда они уже не придут. Поэтому забираем то, что есть, сами.
            buf.extend(bytes(sock.readAll()))
            if sock.state() == QLocalSocket.UnconnectedState:
                finish()
            else:
                QTimer.singleShot(2000, finish)  # на случай, если разрыв так и не заметили

    def _done(self, sock, buf: bytearray):
        try:
            buf.extend(bytes(sock.readAll()))
            sock.disconnectFromServer()
            sock.deleteLater()
        except RuntimeError:
            pass
        data = buf.decode("utf-8", errors="replace")
        incoming = [line.rstrip("\r") for line in data.split("\n") if line.strip()]
        if not self._burst_timer.isActive() and not self._pending:
            self._burst_timer.start()
            self.files_received.emit(incoming)
            return
        self._burst_timer.start()
        self._pending += incoming
        self._timer.start()

    def _flush(self):
        files, self._pending = self._pending, []
        self.files_received.emit(files)


class StartupRouter:
    """Куда отдавать файлы, пришедшие от других копий программы.

    Пока окна ещё нет — копим. Первые секунды после запуска файлы от «соседей»
    добавляются к своим: при выделении нескольких видео в Проводнике каждое
    запускает свою копию, и все они должны попасть в один плейлист, а не
    заменить первый файл (у фото склейки нет). open_fn — MainWindow.request_open
    или PhotoApp.open."""

    MERGE_SECONDS = 3.0

    def __init__(self, startup_files: list[str], clock=time.monotonic):
        self._clock = clock
        self._startup = [str(Path(p).resolve()) for p in startup_files if p]
        self._early: list[str] = []
        self._open = None
        self._since = None

    def attach(self, open_fn) -> None:
        self._open = open_fn
        self._since = self._clock()
        if self._early:
            early, self._early = self._early, []
            QTimer.singleShot(0, lambda: self.route(early))

    def route(self, received: list) -> None:
        if self._open is None:
            self._early += received
            return
        files = list(received)
        if (self._startup and files and self._clock() - self._since < self.MERGE_SECONDS
                and not is_photo(self._startup[0]) and not is_photo(files[0])):
            files = self._startup + [f for f in files if f not in self._startup]
            self._startup = files
        self._open(files)


FFMPEG_BANNER = r"""@echo off
title ffmpeg - Silven
echo ffmpeg from Silven is ready. Current folder: %CD%
if defined IN echo The open video is in %%IN%%, for example:
if defined IN echo     ffmpeg -i "%%IN%%" -vn -c:a copy sound.m4a
echo Help: ffmpeg -h    Close: exit
echo.
"""


def ffmpeg_terminal_command(ffmpeg_dir: Path, folder: Path, video: str | None,
                            platform: str = sys.platform) -> tuple[list[str], dict, str]:
    """(команда, окружение, рабочая папка) для консоли с ffmpeg.
    ffmpeg из программы — первым в PATH, путь к открытому видео — в переменной IN
    (через окружение, а не в тексте команды: так не мешают пробелы, & и % в имени)."""
    env = dict(os.environ)
    env["PATH"] = str(ffmpeg_dir) + os.pathsep + env.get("PATH", "")
    if video:
        env["IN"] = video
    else:
        env.pop("IN", None)
    if platform == "win32":
        banner = Path(tempfile.gettempdir()) / "silven-ffmpeg.cmd"
        # newline="" — переводы строк ровно \r\n, как нужно cmd (без лишнего \r)
        banner.write_text(FFMPEG_BANNER.replace("\n", "\r\n"), encoding="ascii", newline="")
        return ["cmd.exe", "/K", str(banner)], env, str(folder)
    if platform == "darwin":
        return ["open", "-a", "Terminal", str(folder)], env, str(folder)
    import shutil

    term = shutil.which("x-terminal-emulator") or shutil.which("gnome-terminal") or shutil.which("xterm")
    if term is None:
        raise OSError("No terminal program found")
    return [term], env, str(folder)


def open_ffmpeg_terminal(ffmpeg_dir: Path, folder: Path, video: str | None) -> None:
    """Открыть консоль, где можно вручную набрать команду ffmpeg."""
    cmd, env, cwd = _pkg_attr("ffmpeg_terminal_command", ffmpeg_terminal_command)(ffmpeg_dir, folder, video)
    flags = 0x00000010 if IS_WIN else 0  # CREATE_NEW_CONSOLE — своё окно консоли
    subprocess.Popen(cmd, env=env, cwd=cwd, creationflags=flags)


def _mode_command(flag: str | None, paths: list[str]) -> list[str]:
    """Команда запуска отдельного процесса программы (--photo / --audio / основной)."""
    extra = [flag] if flag else []
    if getattr(sys, "frozen", False):
        return [sys.executable, *extra, *paths]
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")  # без окна консоли
    if IS_WIN and pythonw.exists():
        exe = pythonw
    return [str(exe), "-m", "silven", *extra, *paths]


def _open_in_mode(flag: str | None, mode: str, paths: list[str], *, new_window: bool = False) -> None:
    """Открыть файлы в нужном процессе режима: в уже запущенном или в новом."""
    resolved = [str(Path(p).resolve()) for p in paths]
    if not new_window and _pkg_attr("send_to_running", send_to_running)(resolved, mode):
        return
    root = Path(__file__).resolve().parent.parent.parent  # для запуска из исходников (-m silven)
    flags = 0x00000008 if IS_WIN else 0  # DETACHED_PROCESS: живёт сам по себе
    args = (["--new-window"] if new_window else []) + resolved
    cmd = _pkg_attr("_mode_command", _mode_command)(flag, args)
    subprocess.Popen(cmd, cwd=str(root), creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True)


def photo_viewer_command(paths: list[str]) -> list[str]:
    """Команда запуска просмотра фото (тот же exe с ключом --photo)."""
    return _pkg_attr("_mode_command", _mode_command)("--photo", paths)


def open_in_photo_viewer(paths: list[str], *, new_window: bool = False) -> None:
    """Открыть фото в просмотре фото: в уже запущенном, иначе запустить его.
    Плеер дальше в него не вмешивается — это отдельный процесс."""
    _pkg_attr("_open_in_mode", _open_in_mode)("--photo", PHOTO, paths, new_window=new_window)


def audio_player_command(paths: list[str]) -> list[str]:
    """Команда запуска аудиоплеера (тот же exe с ключом --audio)."""
    return _pkg_attr("_mode_command", _mode_command)("--audio", paths)


def open_in_audio_player(paths: list[str], *, new_window: bool = False) -> None:
    """Открыть аудио или плейлист в отдельном аудиоплеере (--audio)."""
    _pkg_attr("_open_in_mode", _open_in_mode)("--audio", AUDIO, paths, new_window=new_window)


def video_player_command(paths: list[str]) -> list[str]:
    """Команда запуска видеоплеера (тот же exe с ключом --video)."""
    return _pkg_attr("_mode_command", _mode_command)("--video", paths)


def open_in_video_player(paths: list[str], *, new_window: bool = False) -> None:
    """Открыть видео в основном видеоплеере (из других режимов)."""
    _pkg_attr("_open_in_mode", _open_in_mode)(None, VIDEO, paths, new_window=new_window)


def warmup_command() -> list[str]:
    """Команда запуска фонового резидента (--warmup)."""
    return _pkg_attr("_mode_command", _mode_command)("--warmup", [])


def spawn_warmup() -> None:
    """Запустить фоновый резидентный процесс (--warmup), если он ещё не работает."""
    root = Path(__file__).resolve().parent.parent.parent
    flags = 0x00000008 if IS_WIN else 0  # DETACHED_PROCESS
    cmd = _pkg_attr("warmup_command", warmup_command)()
    subprocess.Popen(cmd, cwd=str(root), creationflags=flags,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True)


def launch_command(photo: bool = False, *, mode: str | None = None) -> tuple[str, str]:
    """(команда открытия файла, путь к значку). mode: VIDEO / PHOTO / AUDIO."""
    target_mode = mode if mode is not None else (PHOTO if photo else VIDEO)
    flag = " --photo" if target_mode == PHOTO else (" --audio" if target_mode == AUDIO else "")
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return f'"{exe}"{flag} "%1"', f'"{exe}",0'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    pkg_dir = Path(__file__).resolve().parent.parent
    run_py = pkg_dir.parent / "run.py"
    icon = pkg_dir / "assets" / "app.ico"
    return f'"{pythonw}" "{run_py}"{flag} "%1"', f'"{icon}"'
