"""Операции оболочки: Проводник, ярлыки и Корзина."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def create_desktop_shortcut(desktop: Path, mode: str) -> Path:
    """Создать или обновить ярлык на рабочем столе для выбранного режима (video / audio / photo)."""
    if sys.platform != "win32" or not desktop.is_dir():
        raise OSError("The Windows desktop folder is unavailable.")

    from .. import APP_NAME
    from ..paths import ASSETS_DIR, FROZEN, ROOT
    from .ipc import audio_player_command, photo_viewer_command, video_player_command

    specs = {
        "video": (f"{APP_NAME} Video.lnk", video_player_command, f"Open {APP_NAME} Video", "video.ico"),
        "audio": (f"{APP_NAME} Audio.lnk", audio_player_command, f"Open {APP_NAME} Audio", "audio.ico"),
        "photo": (f"{APP_NAME} Photo.lnk", photo_viewer_command, f"Open {APP_NAME} Photo", "photo.ico"),
    }
    if mode not in specs:
        raise ValueError(f"Unsupported shortcut mode: {mode}")
    filename, cmd_fn, description, ico_name = specs[mode]

    target, *args = cmd_fn([])
    path = desktop / filename
    mode_ico = ASSETS_DIR / ico_name
    icon_loc = str(mode_ico) + ",0" if mode_ico.is_file() else (str(target if FROZEN else ASSETS_DIR / "app.ico") + ",0")
    env = dict(
        os.environ,
        SILVEN_SHORTCUT_PATH=str(path),
        SILVEN_SHORTCUT_TARGET=target,
        SILVEN_SHORTCUT_ARGS=subprocess.list2cmdline(args),
        SILVEN_SHORTCUT_DIRECTORY=str(ROOT),
        SILVEN_SHORTCUT_ICON=icon_loc,
        SILVEN_SHORTCUT_DESC=description,
    )
    # Пути передаются через окружение, чтобы PowerShell не интерпретировал символы в них.
    script = """
        $ErrorActionPreference = 'Stop'
        [Console]::OutputEncoding = [Text.Encoding]::UTF8
        $shell = New-Object -ComObject WScript.Shell
        $link = $shell.CreateShortcut($env:SILVEN_SHORTCUT_PATH)
        $link.TargetPath = $env:SILVEN_SHORTCUT_TARGET
        $link.Arguments = $env:SILVEN_SHORTCUT_ARGS
        $link.WorkingDirectory = $env:SILVEN_SHORTCUT_DIRECTORY
        $link.IconLocation = $env:SILVEN_SHORTCUT_ICON
        $link.Description = $env:SILVEN_SHORTCUT_DESC
        $link.Save()
    """
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
            env=env, creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True, check=True, timeout=10,
        )
    except subprocess.CalledProcessError as exc:
        raise OSError(exc.stderr.decode("utf-8", errors="replace").strip()
                      or "Windows could not save the shortcut.") from exc
    except subprocess.TimeoutExpired as exc:
        raise OSError("Windows timed out while creating the shortcut.") from exc
    if not path.is_file():
        raise OSError("Windows could not save the shortcut.")
    return path


def create_audio_desktop_shortcut(desktop: Path) -> Path:
    """Создать или обновить ярлык отдельного аудиорежима."""
    return create_desktop_shortcut(desktop, "audio")


def _select_shell_file(path: Path) -> bool:
    """Передаём оболочке полный PIDL, чтобы она могла использовать открытое окно."""
    import ctypes

    shell = ctypes.windll.shell32
    pidl = ctypes.c_void_p()
    if shell.SHParseDisplayName(ctypes.c_wchar_p(str(path)), None, ctypes.byref(pidl), 0, None) != 0:
        return False
    try:
        return shell.SHOpenFolderAndSelectItems(pidl, 0, None, 0) == 0
    finally:
        ctypes.windll.ole32.CoTaskMemFree(pidl)


def _ensure_explorer_selection_visible(path: Path):
    # После загрузки большой папки Проводник иногда восстанавливает старую прокрутку.
    # Не меняем выбор пользователя, если он уже перешёл к другому файлу.
    script = r"""
$target = $env:SILVEN_REVEAL_FILE
$folder = [IO.Path]::GetDirectoryName($target)
$shell = New-Object -ComObject Shell.Application
for ($i = 0; $i -lt 12; $i++) {
    Start-Sleep -Milliseconds 150
    foreach ($window in $shell.Windows()) {
        try {
            $view = $window.Document
            if ($view.Folder.Self.Path -ne $folder) { continue }
            $items = $view.SelectedItems()
            if ($items.Count -eq 1 -and $items.Item(0).Path -eq $target) {
                $view.SelectItem($items.Item(0), 0x19)
                exit
            }
        } catch { continue }
    }
}
"""
    exe = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        subprocess.Popen(
            [str(exe), "-NoProfile", "-NonInteractive", "-Command", script],
            env=dict(os.environ, SILVEN_REVEAL_FILE=str(path)),
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def reveal_in_explorer(path: Path):
    if sys.platform == "win32":
        if path.is_file():
            path = path.absolute()
            if not _select_shell_file(path):
                subprocess.Popen(["explorer", "/select,", str(path)])
            _ensure_explorer_selection_visible(path)
        else:
            os.startfile(str(path))
    else:
        subprocess.Popen(["xdg-open", str(path if path.is_dir() else path.parent)])


class TrashCancelled(OSError):
    """Пользователь отказался удалять файл насовсем (у диска нет Корзины)."""


def _query_recycle_bin_count(root: str) -> int | None:
    """Количество элементов в Корзине указанного диска или None, если Корзина недоступна."""
    if sys.platform != "win32" or not root:
        return None
    import ctypes
    from ctypes import wintypes

    class SHQUERYRBINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("i64Size", ctypes.c_longlong),
            ("i64NumItems", ctypes.c_longlong),
        ]

    try:
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(root)
        if drive_type != 3:  # DRIVE_FIXED
            return None
        info = SHQUERYRBINFO()
        info.cbSize = ctypes.sizeof(SHQUERYRBINFO)
        hr = ctypes.windll.shell32.SHQueryRecycleBinW(root, ctypes.byref(info))
        return int(info.i64NumItems) if hr == 0 else None
    except Exception:
        return None


def move_to_trash(path: Path, hwnd: int = 0) -> bool:
    """Переносит файл в Корзину (Windows). Возвращает True, если перенос в Корзину подтверждён,
    и False, если пользователь согласился на безвозвратное удаление на диске без Корзины.

    У флешек и сетевых дисков Корзины нет: там Windows удалила бы файл насовсем
    без вопросов. Флаг FOF_WANTNUKEWARNING заставляет её сначала спросить;
    если пользователь отказался — TrashCancelled, файл остаётся на месте.
    hwnd — окно, поверх которого показать этот вопрос."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR),
            ]

        FO_DELETE, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT, FOF_NOERRORUI = 3, 0x40, 0x10, 0x4, 0x400
        FOF_WANTNUKEWARNING = 0x4000  # спросить, если файл удалится насовсем (нет Корзины)
        ERROR_CANCELLED = 0x4C7
        resolved = path.resolve()
        before_count = _query_recycle_bin_count(resolved.anchor)
        op = SHFILEOPSTRUCTW()
        op.hwnd = hwnd or None
        op.wFunc = FO_DELETE
        op.pFrom = str(resolved) + "\0"  # строка должна заканчиваться двумя нулями
        op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
                     | FOF_WANTNUKEWARNING)
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if (rc == ERROR_CANCELLED or op.fAnyOperationsAborted) and path.exists():
            raise TrashCancelled("the original was not deleted: this drive has no Recycle Bin")
        if rc != 0 or op.fAnyOperationsAborted or path.exists():
            raise OSError(f"could not move to the Recycle Bin (code {rc})")
        if before_count is None:
            return False
        after_count = _query_recycle_bin_count(resolved.anchor)
        return after_count is not None and after_count > before_count
    else:
        try:
            from send2trash import send2trash
        except ImportError as exc:
            raise OSError("Recycle Bin is not available on this system") from exc
        send2trash(str(path))
        return True
