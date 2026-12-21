"""Точка входа: пути, libmpv, один экземпляр, журнал ошибок, тема, главное окно.

Флаги командной строки (удобно для установщика):
  Silven.exe файл1 файл2 …   открыть файлы
  Silven.exe --register      зарегистрировать как видеоплеер в Windows и выйти
  Silven.exe --unregister    убрать регистрацию и выйти
  Silven.exe --new-window    не передавать файлы уже открытому окну
  Silven.exe --photo файл    просмотр фото (отдельный процесс, без плеера и libmpv);
                                без ключа фото тоже открываются в нём, если первый файл — фото
"""
from __future__ import annotations

import locale
import logging
import os
import sys
import threading
import time
import traceback
from datetime import datetime

from . import APP_NAME
from .paths import ASSETS_DIR, LIB_DIR, log_dir


def _prepare_libmpv() -> None:
    """Делаем так, чтобы python-mpv нашёл libmpv-2.dll."""
    if LIB_DIR.is_dir():
        os.environ["PATH"] = str(LIB_DIR) + os.pathsep + os.environ.get("PATH", "")
        if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(LIB_DIR))


def _install_excepthook() -> None:
    """В exe нет консоли — непойманные ошибки пишем в журнал и показываем окно."""
    shown = {"done": False}

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        log_file = log_dir() / "errors.log"
        try:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}]\n{text}")
        except OSError:
            pass
        sys.__stderr__ and sys.__stderr__.write(text)
        if shown["done"]:
            return
        shown["done"] = True
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance():
                QMessageBox.critical(
                    None, f"{APP_NAME} — error",
                    f"Something went wrong: {exc}\n\nDetails were written to the log:\n{log_file}",
                )
        except Exception:
            pass

    sys.excepthook = hook

    # Ошибки фоновых потоков (экспорт, миниатюры, mpv) — только в журнал:
    # окно с сообщением из чужого потока показывать нельзя.
    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        try:
            with open(log_dir() / "errors.log", "a", encoding="utf-8") as f:
                f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] thread {args.thread and args.thread.name}\n{text}")
        except OSError:
            pass
        sys.__stderr__ and sys.__stderr__.write(text)

    threading.excepthook = thread_hook


HANG_SECONDS = 20


def _watch_hangs(app) -> None:
    """Окно перестало отвечать (главный поток стоит HANG_SECONDS) — пишем в hang.log,
    где стоит каждый поток. Пока программа жива, таймер раз в 5 с отодвигает срок
    записи; на работу программы он не влияет — только для разбора зависаний.
    (После сна компьютера может появиться лишняя запись — её можно не смотреть.)"""
    import faulthandler

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication

    path = log_dir() / "hang.log"
    try:
        big = path.exists() and path.stat().st_size > 128_000
        f = open(path, "w" if big else "a", encoding="utf-8")
        f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] start, pid {os.getpid()}\n")
        f.flush()
    except OSError:
        return

    def beat():
        if QApplication.activeModalWidget() is not None:
            faulthandler.cancel_dump_traceback_later()
            return
        faulthandler.dump_traceback_later(HANG_SECONDS, file=f)

    timer = QTimer(app, interval=5000, timerType=Qt.VeryCoarseTimer)
    timer.timeout.connect(beat)
    timer.start()
    beat()
    def on_quit():
        # При выходе взводим 8-секундный таймаут для отлова зависаний в libmpv.terminate()
        faulthandler.dump_traceback_later(8, file=f)

    app.aboutToQuit.connect(on_quit)
    app._hang_log = f  # файл открыт, пока жива программа


def _setup_logging(debug: bool) -> None:
    """Предупреждения (то, что раньше молча проглатывалось) — в warnings.log;
    с --debug в файл и в консоль (если консоль есть) пишутся подробные логи."""
    from logging.handlers import RotatingFileHandler

    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.WARNING)
    try:
        fh = RotatingFileHandler(log_dir() / "warnings.log", maxBytes=256_000, backupCount=1,
                                 encoding="utf-8")
        fh.setLevel(logging.DEBUG if debug else logging.WARNING)
        fh.setFormatter(logging.Formatter("[%(asctime)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
        root.addHandler(fh)
    except OSError:
        pass
    if debug and sys.__stderr__:
        sh = logging.StreamHandler(sys.__stderr__)
        sh.setFormatter(logging.Formatter("%(name)s: %(message)s"))
        root.addHandler(sh)


class _StartupTimer:
    """Лёгкий таймер этапов запуска (включается через --debug / --startup-log / SILVEN_STARTUP_LOG)."""

    def __init__(self, enabled: bool, t0: float | None = None) -> None:
        self.enabled = enabled
        self.t0 = time.perf_counter() if t0 is None else t0
        self.marks: list[tuple[str, float]] = []
        self._flushed = False

    def mark(self, stage: str) -> None:
        if self.enabled:
            self.marks.append((stage, (time.perf_counter() - self.t0) * 1000.0))

    def format_report(self, mode: str) -> str:
        total = self.marks[-1][1] if self.marks else 0.0
        lines = [f"[{datetime.now():%Y-%m-%d %H:%M:%S}] mode={mode} pid={os.getpid()} total={total:.1f} ms"]
        prev = 0.0
        for stage, elapsed in self.marks:
            lines.append(f"  {stage:<16}: {elapsed:7.1f} ms (+{elapsed - prev:6.1f} ms)")
            prev = elapsed
        return "\n".join(lines) + "\n"

    def flush(self, mode: str, log_file=None) -> str | None:
        if not self.enabled or self._flushed:
            return None
        self._flushed = True
        report = self.format_report(mode)
        logging.getLogger("silven.startup").info(
            "Startup (%s): %s",
            mode,
            ", ".join(f"{s}={ms:.1f}ms" for s, ms in self.marks),
        )
        target = log_file if log_file is not None else (log_dir() / "startup.log")
        try:
            mode_open = "w" if target.exists() and target.stat().st_size > 65_536 else "a"
            with open(target, mode_open, encoding="utf-8") as f:
                f.write(report)
        except OSError:
            pass
        return report


def _startup_log_requested(flags: set[str]) -> bool:
    env = os.environ.get("SILVEN_STARTUP_LOG", "").strip().lower()
    return "--debug" in flags or "--startup-log" in flags or env in ("1", "true", "yes")


def _create_qapp():
    """Создаёт QApplication с общими атрибутами, именем и иконкой приложения."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    # Не используем системный диалог Windows Explorer (IFileOpenDialog): он может
    # зависать в главном потоке на COM/Shell-расширениях и полупрозрачных окнах.
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    app = QApplication(sys.argv)
    app.setApplicationDisplayName(APP_NAME)
    icon_path = ASSETS_DIR / "app.ico"
    if icon_path.is_file():
        icon = QIcon(str(icon_path))
        if not icon.isNull():
            app.setWindowIcon(icon)
    return app


def _restore_warmup_autostart() -> None:
    """Восстановить запись автозапуска после установки или смены пути к exe."""
    from . import winintegration as wi

    if not wi.IS_WIN or os.environ.get("SILVEN_SETTINGS"):
        return
    try:
        if not wi.is_autostart_enabled():
            wi.set_autostart(True)
    except OSError:
        logging.getLogger("silven.startup").warning("Could not restore Windows autostart", exc_info=True)


def _run_resident(app, cfg, mode, files, startup, *, open_initial: bool) -> int:
    from PySide6.QtCore import QTimer

    from . import theme, winintegration as wi
    from .resident import ResidentHost

    theme.customize(**cfg.look(mode))
    theme.apply(app)
    styler = wi.WindowStyler(app)
    app.installEventFilter(styler)
    app.setQuitOnLastWindowClosed(False)
    _watch_hangs(app)
    startup.mark("qt_app")
    host = ResidentHost(app, _ensure_libmpv, startup_log=startup.enabled)
    app._silven_resident_host_ref = host
    startup.mark("warmup_ready")
    startup.flush("warmup")
    if open_initial:
        handler = {
            wi.HUB: host.open_hub,
            wi.VIDEO: host.open_video,
            wi.AUDIO: host.open_audio,
            wi.PHOTO: host.open_photo,
        }[mode]
        QTimer.singleShot(0, host, lambda: handler(files))
    if cfg.background_warmup:
        QTimer.singleShot(0, _restore_warmup_autostart)
    return app.exec()


def main() -> int:
    t0 = time.perf_counter()
    args = sys.argv[1:]
    flags = {a for a in args if a.startswith("--")}
    files = [a for a in args if not a.startswith("--")]
    startup = _StartupTimer(_startup_log_requested(flags), t0=t0)

    if "--register" in flags or "--unregister" in flags:
        from . import winintegration as wi

        try:
            wi.unregister() if "--unregister" in flags else wi.register()
        except OSError as exc:
            print(exc, file=sys.stderr)
            return 1
        if "--register" in flags and "--unregister" not in flags and not os.environ.get("SILVEN_SETTINGS"):
            from PySide6.QtCore import QCoreApplication
            from .settings import Settings

            QCoreApplication.setOrganizationName(APP_NAME)
            QCoreApplication.setApplicationName(APP_NAME)
            if Settings().background_warmup:
                _restore_warmup_autostart()
        return 0

    if "--debug" in flags:
        _install_excepthook()
        _setup_logging(True)
    startup.mark("bootstrap")
    # Шрифты: свой Inter (assets/fonts) через FreeType. Стандартный для Qt 6.8+
    # движок DirectWrite при старте перебирает все шрифты Windows (~250 мс), а GDI
    # делает то же при первом полужирном тексте. FreeType читает только наши файлы.
    # --system-fonts — запасной вариант: системный Segoe UI, как раньше.
    if sys.platform == "win32" and "--system-fonts" not in flags:
        os.environ.setdefault("QT_QPA_PLATFORM", "windows:fontengine=freetype")

    from .media import is_audio_folder, is_audio_or_playlist, is_photo

    warmup_mode = "--warmup" in flags
    photo_mode = not warmup_mode and (
        "--photo" in flags
        or ("--audio" not in flags and "--video" not in flags and bool(files and is_photo(files[0])))
    )
    audio_mode = not warmup_mode and not photo_mode and (
        "--audio" in flags
        or ("--video" not in flags and bool(files and (is_audio_or_playlist(files[0]) or is_audio_folder(files[0]))))
    )
    video_mode = not warmup_mode and not photo_mode and not audio_mode and (
        "--video" in flags or bool(files)
    )
    hub_mode = not warmup_mode and not photo_mode and not audio_mode and not video_mode

    from PySide6.QtCore import QCoreApplication, QTimer

    # SILVEN_SETTINGS — другое место для настроек (автотесты запускают программу
    # отдельным процессом и не должны трогать ваши настройки)
    settings_name = os.environ.get("SILVEN_SETTINGS") or APP_NAME
    QCoreApplication.setOrganizationName(settings_name)
    QCoreApplication.setApplicationName(settings_name)

    from . import winintegration as wi
    from .settings import Settings

    cfg = Settings()
    if warmup_mode:
        if "--autostart" in flags and not cfg.background_warmup:
            return 0
        if not wi.acquire_primary("warmup"):
            return 0
        if "--debug" not in flags:
            _install_excepthook()
            _setup_logging(False)
        return _run_resident(_create_qapp(), cfg, wi.VIDEO, [], startup, open_initial=False)

    # Уже открыт нужный режим (хаб / видео / фото / аудио)? Отдаём файлы ему до создания GUI
    mode = (
        wi.PHOTO if photo_mode
        else (wi.AUDIO if audio_mode else (wi.VIDEO if video_mode else wi.HUB))
    )
    single = cfg.single_instance and "--new-window" not in flags
    if single:
        status = wi.acquire_or_hand_off(files, mode)
        if status == "handed_off":
            startup.mark("hand_off")
            startup.flush(f"{mode}-handoff")
            return 0
        if status == "busy":
            if "--debug" not in flags:
                _setup_logging(False)
            logging.getLogger("silven.ipc").warning(
                "Primary instance for mode=%s holds the mutex and did not answer IPC; exiting",
                mode,
            )
            startup.mark("hand_off_busy")
            startup.flush(f"{mode}-busy")
            return 1
    if "--debug" not in flags:
        _install_excepthook()
        _setup_logging(False)
    startup.mark("settings_ipc")

    app = _create_qapp()
    warmup_enabled = cfg.background_warmup and not os.environ.get("SILVEN_SETTINGS")
    if warmup_enabled and single:
        from PySide6.QtWidgets import QSystemTrayIcon

        if QSystemTrayIcon.isSystemTrayAvailable() and wi.acquire_primary("warmup"):
            return _run_resident(app, cfg, mode, files, startup, open_initial=True)

    if warmup_enabled:
        QTimer.singleShot(0, _restore_warmup_autostart)
        if single:
            app.setProperty("_silven_spawn_warmup_on_quit", True)

    from . import theme

    # Сервер — сразу, ещё до тяжёлого создания окна: другие копии, запущенные
    # в эти же доли секунды, найдут его. Пришедшие раньше окна файлы копим.
    router = wi.StartupRouter(files)
    server = wi.InstanceServer(app, mode=mode) if single else None
    if server is not None:
        server.files_received.connect(router.route)

    theme.customize(**cfg.look(mode))  # цвета и прозрачность из настроек режима
    theme.apply(app)
    styler = wi.WindowStyler(app)
    app.installEventFilter(styler)
    # Окна закрываются сами по себе; когда завершать программу, решает главное
    # окно плеера (closeEvent), аудиоокно или просмотр фото.
    app.setQuitOnLastWindowClosed(False)
    _watch_hangs(app)
    startup.mark("qt_app")

    def on_event_loop() -> None:
        startup.mark("event_loop")
        startup.flush(mode)

    QTimer.singleShot(0, on_event_loop)

    if hub_mode:
        code = _run_hub(
            app,
            cfg,
            router,
            startup,
            new_window="--new-window" in flags,
            hub_server=server,
        )
    elif photo_mode:
        code = _run_photo_viewer(app, files, router, startup)
    elif audio_mode:
        code = _run_audio_player(app, files, router, startup)
    else:
        code = _run_player(app, files, router, startup)
    if app.property("_silven_spawn_warmup_on_quit"):
        try:
            wi.spawn_warmup()
        except OSError:
            pass
    return code


def _run_hub(
    app,
    cfg,
    router,
    startup: _StartupTimer | None = None,
    *,
    new_window: bool = False,
    hub_server=None,
) -> int:
    """Стартовый хаб (чистый запуск без флагов и файлов)."""
    from PySide6.QtWidgets import QMessageBox

    from . import APP_NAME, theme, winintegration as wi
    from .hub import HubWindow

    win = HubWindow(cfg)
    state: dict[str, HubWindow] = {"win": win}

    def _on_ipc_paths(paths: list[str]) -> None:
        cur = state["win"]
        if paths:
            cur._open_files(paths)
            return
        from .widgets.common import restore_minimized

        restore_minimized(cur)
        cur.raise_()
        cur.activateWindow()

    def _recreate_hub() -> None:
        old = state["win"]
        new_win = HubWindow(cfg)
        new_win.restore_window_state_from(old)
        new_win.set_recreate_handler(_recreate_hub)
        new_win.launch_batches_requested.connect(lambda *_: app.quit())
        state["win"] = new_win
        old._recreating = True
        new_win.show()
        new_win.raise_()
        new_win.activateWindow()
        old.close()
        old.deleteLater()

    win.set_recreate_handler(_recreate_hub)
    win.launch_batches_requested.connect(lambda *_: app.quit())

    router.attach(_on_ipc_paths)
    win.show()
    if startup is not None:
        startup.mark("window_show")
    code = app.exec()
    cur = state["win"]
    batches = list(cur.chosen_batches)
    cur.deleteLater()
    if not batches:
        return code

    # Перечитываем актуальный cfg.single_instance после возможных правок в настройках хаба.
    single = bool(cfg.single_instance) and not new_window

    if hub_server is not None:
        try:
            hub_server.server.close()
        except Exception:
            pass
    wi.release_primary(wi.HUB)

    # При нескольких смешанных режимах (например PNG + MP3 + MP4) дополнительные режимы
    # запускаем через штатные IPC/процесс-хелперы, чтобы не терять файлы и соблюдать Single Instance.
    if len(batches) > 1:
        spawners = {
            wi.PHOTO: wi.open_in_photo_viewer,
            wi.AUDIO: wi.open_in_audio_player,
            wi.VIDEO: wi.open_in_video_player,
        }
        failed: list[str] = []
        for extra_mode, extra_files in batches[1:]:
            fn = spawners.get(extra_mode)
            if fn is not None:
                try:
                    fn(extra_files, new_window=not single)
                except OSError as exc:
                    logging.getLogger("silven.hub").warning(
                        "Failed to launch %s batch (%d files): %s",
                        extra_mode,
                        len(extra_files),
                        exc,
                    )
                    failed.append(f"• {extra_mode.title()} ({len(extra_files)}): {exc}")
        if failed:
            QMessageBox.warning(
                None,
                APP_NAME,
                "Some files could not be opened:\n" + "\n".join(failed),
            )

    next_mode, next_files = batches[0]
    if single:
        status = wi.acquire_or_hand_off(next_files, next_mode)
        if status == "handed_off":
            return 0
        if status == "busy":
            QMessageBox.warning(None, APP_NAME, f"The {next_mode} player did not respond.")
            return 1
        mode_router = wi.StartupRouter(next_files)
        mode_server = wi.InstanceServer(app, mode=next_mode)
        mode_server.files_received.connect(mode_router.route)
        app._silven_mode_server = mode_server
    else:
        mode_router = wi.StartupRouter(next_files)

    theme.customize(**cfg.look(next_mode))
    theme.restyle(app)
    if next_mode == wi.PHOTO:
        return _run_photo_viewer(app, next_files, mode_router, None)
    if next_mode == wi.AUDIO:
        return _run_audio_player(app, next_files, mode_router, None)
    return _run_player(app, next_files, mode_router, None)


def _run_photo_viewer(app, files: list[str], router, startup: _StartupTimer | None = None) -> int:
    """Просмотр фото: только окна фото — ни плеера, ни libmpv."""
    from .photo import PhotoApp

    viewer = PhotoApp(app)
    router.attach(viewer.open)
    viewer.open(files)
    if not viewer.windows:  # запустили без фото — выбрать файл; отказались — выходим
        viewer.open_dialog()
        if not viewer.windows:
            return 0
    if startup is not None:
        startup.mark("window_show")
    return app.exec()


def _ensure_libmpv(show_error: bool = True) -> bool:
    from PySide6.QtWidgets import QMessageBox

    _prepare_libmpv()
    # mpv требует "C"-локаль для чисел (Qt может её поменять).
    locale.setlocale(locale.LC_NUMERIC, "C")

    try:
        import mpv  # noqa: F401 — только проверяем, что libmpv загружается
    except Exception as exc:  # libmpv не найден или не загрузился
        if show_error:
            QMessageBox.critical(
                None,
                APP_NAME,
                "Could not load libmpv.\n\n"
                "Run setup.bat — it downloads libmpv-2.dll into the lib folder.\n\n"
                f"Details: {exc}",
            )
        return False
    return True


def _run_audio_player(app, files: list[str], router, startup: _StartupTimer | None = None) -> int:
    """Компактный аудиоплеер: headless libmpv + Qt-окно с обложкой, очередью и редактором тегов."""
    if not _ensure_libmpv():
        return 1
    if startup is not None:
        startup.mark("libmpv")
    from .audio import AudioApp

    player = AudioApp(app)
    router.attach(player.open)
    player.open(files)
    if not player.has_tracks():
        player.restore_playlist()
    if not player.has_tracks():  # запустили без аудио и нет сохранённой папки — выбрать файлы; отменили — выходим
        player.open_dialog()
        if not player.has_tracks():
            return 0
    if startup is not None:
        startup.mark("window_show")
    return app.exec()


def _run_player(app, files: list[str], router, startup: _StartupTimer | None = None) -> int:
    if not _ensure_libmpv():
        return 1
    if startup is not None:
        startup.mark("libmpv")

    from .window import MainWindow

    if startup is not None:
        startup.mark("window_import")
    win = MainWindow(files, startup_mark=startup.mark if startup is not None else None)
    if startup is not None:
        startup.mark("window_init")
    router.attach(win.request_open)
    win.show()
    if startup is not None:
        startup.mark("window_show")
    return app.exec()
