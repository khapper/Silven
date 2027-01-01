"""Общее для автотестов: Qt без окон на экране, mpv без вывода картинки и звука,
отдельные настройки (не трогают настройки программы) и тестовые файлы,
которые генерирует ffmpeg из lib\\ (или из PATH)."""
from __future__ import annotations

import locale
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Временные файлы тестов — в .pytest_cache проекта, а не в системном TEMP и не в
# корне проекта. Если TEMP в окружении недоступен (служба, песочница, чужой профиль),
# Python берёт текущую папку и после прогона в проекте остаются десятки tmpXXXX и
# сотни мегабайт кодированных клипов. Заодно сюда же уходят журналы ffmpeg.
# Каждый запуск получает новый каталог. Старый basetemp на Windows может оставаться
# заблокированным. Воркеры xdist наследуют путь и используют свои подкаталоги gwN.
_XDIST_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")
_TMP_ROOT = Path(os.environ.get("SILVEN_TEST_TMP") or ROOT / ".pytest_cache").resolve()
_TMP_ROOT.mkdir(parents=True, exist_ok=True)
# conftest может импортироваться повторно как tests.conftest.
_run_dir = os.environ.get("_SILVEN_TEST_RUN")
if _run_dir is None:
    _BASE_TMP = Path(tempfile.mkdtemp(prefix="silven-run-", dir=_TMP_ROOT))
    os.environ["_SILVEN_TEST_RUN"] = str(_BASE_TMP)
else:
    _BASE_TMP = Path(_run_dir)
TMP = (_BASE_TMP / _XDIST_WORKER) if _XDIST_WORKER else _BASE_TMP
TMP.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(TMP)
for _name in ("TMPDIR", "TEMP", "TMP"):
    os.environ[_name] = str(TMP)

from silven import app as silven_app  # noqa: E402

silven_app._prepare_libmpv()  # путь к libmpv-2.dll из lib\

_QT_ENV_READY = False


def pytest_configure(config):
    if config.option.basetemp is None and not _XDIST_WORKER:
        config.option.basetemp = str(_BASE_TMP / "pytest")


def _ensure_qt_env() -> None:
    """Инициализировать QCoreApplication/QSettings лениво, чтобы pure-Python тесты работали без Qt DLL."""
    global _QT_ENV_READY
    if _QT_ENV_READY:
        return
    from PySide6.QtCore import QCoreApplication, QSettings

    # Защита от повторного импорта conftest под двумя именами (conftest и tests.conftest).
    if QCoreApplication.organizationName() == "Silven-tests":
        _QT_ENV_READY = True
        return

    app_name = f"Silven-tests-{_XDIST_WORKER}" if _XDIST_WORKER else "Silven-tests"
    QCoreApplication.setOrganizationName("Silven-tests")
    QCoreApplication.setApplicationName(app_name)

    # Настройки тестов — ini-файл во временной папке, а не реестр Windows: тесты не должны
    # трогать настоящие настройки программы, а в ограниченных окружениях (служба, песочница,
    # чужой профиль) запись в HKEY_CURRENT_USER может быть запрещена — тогда QSettings молча
    # не сохраняет ничего, и любой тест, которому нужна настройка, виснет на диалоге выбора
    # папки или падает на значении по умолчанию.
    settings_dir = tempfile.mkdtemp(prefix="silven-test-settings-")
    QSettings.setDefaultFormat(QSettings.IniFormat)
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, settings_dir)
    _QT_ENV_READY = True


def pytest_runtest_setup(item):
    if item.get_closest_marker("no_qt") is None:
        _ensure_qt_env()


# --- ожидание --------------------------------------------------------------------
def wait(ms: int):
    _ensure_qt_env()
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def until(cond, timeout_ms: int = 15000, step: int = 15) -> bool:
    waited = 0
    while not cond():
        if waited >= timeout_ms:
            return False
        wait(step)
        waited += step
    return True


# --- приложение -----------------------------------------------------------------
@pytest.fixture(scope="session")
def qapp():
    _ensure_qt_env()
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv[:1])
    from silven import theme

    theme.apply(app)
    locale.setlocale(locale.LC_NUMERIC, "C")  # mpv требует «C» для чисел
    app.setQuitOnLastWindowClosed(False)
    QSettings().clear()
    # GUI tests share one event loop. Don't leave update timers for the next test.
    # QStandardPaths is independent of the temporary QSettings directory.
    # Keep background copies out of the user's profile and separate per worker.
    with (
        patch("silven.updater.should_check_now", return_value=False),
        patch("silven.settings.data_dir", return_value=TMP / "app-data"),
    ):
        yield app
    QSettings().clear()


# Встроенные Lua-скрипты mpv (OSC, статистика, консоль, ytdl…) тестам не нужны.
# На Windows LuaJIT сообщает о своих ошибках исключением 0xe24c4a02 и сам его ловит,
# но faulthandler из pytest печатает на каждое такое исключение страницу трассировок.
# Названия опций зависят от версии mpv — выключаем те, что есть.
LUA_SCRIPT_OPTIONS = (
    "osc", "ytdl", "load-scripts", "load-stats-overlay", "load-console", "load-osd-console",
    "load-auto-profiles", "load-select", "load-commands", "load-context-menu",
    "load-positioning",
)


def pytest_unconfigure(config):
    """Главный процесс удаляет только свой каталог после завершения всех воркеров."""
    if _run_dir is None:
        os.environ.pop("_SILVEN_TEST_RUN", None)
        shutil.rmtree(_BASE_TMP, ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
def headless_mpv(request):
    """mpv без окна вывода и звука — тесты не зависят от видеокарты."""
    if request.session.items and all(i.get_closest_marker("no_qt") is not None for i in request.session.items):
        yield
        return
    _ensure_qt_env()
    import mpv

    real = mpv.MPV
    locale.setlocale(locale.LC_NUMERIC, "C")
    # Какие из опций есть в этой версии — спрашиваем у mpv, который так и не запускается
    # (без mpv_initialize): запущенный сам загрузил бы те же Lua-скрипты.
    handle = mpv._mpv_create()
    known = set()
    for name in LUA_SCRIPT_OPTIONS:
        try:
            mpv._mpv_set_option_string(handle, name.encode(), b"no")
            known.add(name)
        except Exception:  # нет такой опции в этой версии mpv
            pass
    mpv._mpv_terminate_destroy(handle)
    no_lua = {name.replace("-", "_"): False for name in LUA_SCRIPT_OPTIONS if name in known}

    class HeadlessMPV(real):
        def __init__(self, *args, **kw):
            kw.update(no_lua)
            kw["vo"] = "null"
            kw["ao"] = "null"
            super().__init__(*args, **kw)

    mpv.MPV = HeadlessMPV
    yield
    mpv.MPV = real


@pytest.fixture
def quits(qapp, monkeypatch):
    """Счётчик вызовов QApplication.quit (сам выход в тестах не нужен)."""
    calls = []
    monkeypatch.setattr(qapp, "quit", lambda: calls.append(1))
    return calls


@pytest.fixture(autouse=True)
def _cleanup_leaked_widgets(request):
    """Удаляем оставшиеся после теста top-level виджеты (SettingsDialog и т.п.),
    чтобы QApplication.allWidgets() не разрастался до тысяч объектов к концу прогона."""
    yield
    if request.node.get_closest_marker("no_qt") is not None or not _QT_ENV_READY:
        return
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        return
    flt = getattr(app, "_outlined_tooltip_filter", None)
    keep = getattr(flt, "_tip", None)
    for w in list(app.topLevelWidgets()):
        if w is keep:
            continue
        try:
            w.hide()
            w.deleteLater()
        except RuntimeError:
            pass
    app.processEvents()


@pytest.fixture(autouse=True)
def photo_viewer_calls(request, monkeypatch):
    """Плеер отдаёт фото просмотру фото — отдельному процессу. В тестах процесс
    не запускаем, а записываем, что плеер попросил открыть."""
    calls: list[list[str]] = []
    if request.node.get_closest_marker("no_qt") is not None:
        return calls
    monkeypatch.setattr("silven.winintegration.open_in_photo_viewer",
                        lambda paths: calls.append(list(paths)))
    return calls


@pytest.fixture(autouse=True)
def audio_player_calls(request, monkeypatch):
    """Плеер отдаёт аудио и плейлисты аудиоплееру (--audio). В тестах записываем вызовы."""
    calls: list[list[str]] = []
    if request.node.get_closest_marker("no_qt") is not None:
        return calls
    monkeypatch.setattr("silven.winintegration.open_in_audio_player",
                        lambda paths: calls.append(list(paths)))
    return calls


@pytest.fixture
def photo_app(qapp, quits):
    """Просмотр фото (как в процессе Silven.exe --photo); после теста закрывает окна."""
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QMessageBox

    from silven.photo import PhotoApp

    QSettings().clear()
    viewer = PhotoApp()
    yield viewer
    with patch.object(QMessageBox, "question", return_value=QMessageBox.Discard):
        for pw in list(viewer.windows):
            pw.close()
    wait(100)


@pytest.fixture
def make_window(qapp, quits):
    """Создаёт главное окно; после теста закрывает всё, что осталось."""
    from PySide6.QtCore import QSettings

    from silven.window import MainWindow

    made = []

    def make(files=None, show=True):
        QSettings().clear()
        w = MainWindow(files or [])
        if show:
            w.show()
            w.resize(1100, 700)
        wait(200)
        made.append(w)
        return w

    yield make
    for w in made:
        w._quit_confirmed = True
        if w.exporter.running:
            w.exporter.cancel()
            w.exporter.wait()
        w.close()
        w.player.terminate()
        w.deleteLater()
    wait(100)


# --- тестовые файлы ----------------------------------------------------------------
def _ffmpeg() -> str | None:
    from silven.media import find_ffmpeg
    from silven.paths import LIB_DIR

    return find_ffmpeg(LIB_DIR)


@pytest.fixture(scope="session")
def ffmpeg():
    exe = _ffmpeg()
    if not exe:
        pytest.skip("ffmpeg не найден (lib\\ffmpeg.exe или PATH)")
    return exe


@pytest.fixture(scope="session")
def media(tmp_path_factory, ffmpeg):
    """Папка с видео (8 с, со звуком) и картинками разных форматов."""
    _ensure_qt_env()
    from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter

    d = tmp_path_factory.mktemp("media")
    flags = 0x08000000 if sys.platform == "win32" else 0
    for name, color in (("1.mp4", "red"), ("2.mp4", "green"), ("12.mp4", "blue")):
        subprocess.run([
            ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=30,drawbox=c={color}:t=20",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
            "-t", "8", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(d / name),
        ], check=True, creationflags=flags)
    photos = d / "photos"
    photos.mkdir()
    for i, ext in enumerate(("jpg", "png", "webp", "bmp")):
        img = QImage(800, 500, QImage.Format_RGB32)
        p = QPainter(img)
        g = QLinearGradient(0, 0, 800, 500)
        g.setColorAt(0, QColor.fromHsv(i * 80, 160, 220))
        g.setColorAt(1, QColor(20, 20, 40))
        p.fillRect(img.rect(), g)
        p.end()
        assert img.save(str(photos / f"{i + 1}.{ext}")), ext
    return d
