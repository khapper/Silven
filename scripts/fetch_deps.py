"""Скачивает в папку lib/ всё, что нужно плееру:
  - libmpv-2.dll — движок воспроизведения (сборка shinchiro/mpv-winbuild-cmake);
  - ffmpeg.exe   — сохранение клипов (сборка gyan.dev, запасной вариант — BtbN).

Запуск: python scripts/fetch_deps.py [--force]

Архивы .7z сжаты с фильтром BCJ2, который не умеют распаковывать Python-библиотеки,
поэтому используется внешняя программа, по очереди:
  1) tar.exe из Windows (умеет 7z на свежих Windows 11);
  2) установленный 7-Zip;
  3) 7zr.exe — консольная версия 7-Zip (~600 КБ), скачивается с 7-zip.org в lib/.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

LIB_DIR = Path(__file__).resolve().parent.parent / "lib"
SEVENZR_URL = "https://www.7-zip.org/a/7zr.exe"

MPV_REPO = "shinchiro/mpv-winbuild-cmake"
# mpv-dev-x86_64-20250101-git-abc1234.7z  (без "-v3": та сборка только для новых CPU)
MPV_ASSET_RE = re.compile(r"^mpv-dev-x86_64-\d{8}-git-[0-9a-f]+\.7z$")

FFMPEG_SOURCES = [
    # (адрес, примерный размер). Полная сборка — ради быстрого AV1 (SVT-AV1);
    # в маленькой essentials его нет (только медленный libaom) — она запасная.
    ("https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-full.7z", "~80 МБ"),
    ("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
     "ffmpeg-master-latest-win64-gpl.zip", "~200 МБ"),
    ("https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.7z", "~35 МБ"),
]


MIN_SPEED = 100 * 1024   # байт/с: медленнее этого — считаем, что источник «висит»
STALL_SECONDS = 20       # столько ждём хоть каких-то данных


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "silven-setup"})
    return urllib.request.urlopen(req, timeout=STALL_SECONDS)


def _download(url: str, dest: Path) -> None:
    """Скачивает с прогрессом. Если загрузка встала или ползёт — OSError."""
    part = dest.with_name(dest.name + ".part")
    try:
        with _get(url) as r, open(part, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done, started, last_print = 0, time.monotonic(), 0.0
            while True:
                chunk = r.read(256 * 1024)  # таймаут сокета ловит полную остановку
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                elapsed = time.monotonic() - started
                speed = done / max(elapsed, 0.001)
                if elapsed - last_print >= 1:
                    last_print = elapsed
                    size = f" / {total / 1048576:.0f}" if total else ""
                    rate = (f"{speed / 1048576:.1f} МБ/с" if speed >= 1048576
                            else f"{speed / 1024:.0f} КБ/с")
                    print(f"\r  {done / 1048576:.1f}{size} МБ, {rate}   ", end="", flush=True)
                if elapsed > 15 and speed < MIN_SPEED:
                    raise OSError(f"слишком медленно ({speed / 1024:.0f} КБ/с)")
            print()
        part.replace(dest)
    except (OSError, TimeoutError) as exc:
        print()
        raise OSError(str(exc) or "нет ответа") from exc
    finally:
        part.unlink(missing_ok=True)


def _run(cmd: list[str]) -> bool:
    try:
        return subprocess.run(cmd, capture_output=True).returncode == 0
    except OSError:
        return False


def _find(out: Path, name: str) -> Path | None:
    return next((p for p in out.rglob(name) if p.is_file()), None)


def _extract_7z(archive: Path, out: Path, name: str) -> Path | None:
    """Достаёт файл name из .7z, перебирая доступные распаковщики."""
    def tar(a, o):
        return ["tar", "-xf", str(a), "-C", str(o), name, f"*/{name}"]

    def seven_zip(a, o):
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            exe = Path(base or "") / "7-Zip" / "7z.exe"
            if base and exe.exists():
                return [str(exe), "e", str(a), f"-o{o}", name, "-r", "-y"]
        return None

    def sevenzr(a, o):
        exe = LIB_DIR / "7zr.exe"
        if not exe.exists():
            print("  скачиваю 7zr.exe (консольный 7-Zip)…")
            _download(SEVENZR_URL, exe)
        return [str(exe), "e", str(a), f"-o{o}", name, "-r", "-y"]

    for label, make in (("tar", tar), ("7-Zip", seven_zip), ("7zr", sevenzr)):
        try:
            cmd = make(archive, out)
        except Exception as exc:
            print(f"  {label}: не получилось ({exc})")
            continue
        if cmd is None:
            continue
        print(f"  распаковываю через {label}…")
        _run(cmd)
        found = _find(out, name)
        if found:
            return found
    return None


def _extract(archive: Path, out: Path, name: str) -> Path | None:
    out.mkdir(parents=True, exist_ok=True)
    if archive.suffix.lower() == ".zip":
        with zipfile.ZipFile(archive) as z:
            member = next((m for m in z.namelist() if m.endswith("/" + name) or m == name), None)
            if member is None:
                return None
            z.extract(member, out)
            return out / member
    return _extract_7z(archive, out, name)


def fetch(name: str, sources: list[tuple[str, str]], force: bool) -> bool:
    target = LIB_DIR / name
    if target.exists() and not force:
        print(f"{name} уже на месте.")
        return True
    LIB_DIR.mkdir(exist_ok=True)
    for url, size in sources:
        tmp = Path(tempfile.mkdtemp(prefix="silven-"))
        try:
            archive = tmp / url.rsplit("/", 1)[-1]
            print(f"Скачиваю {archive.name} ({size})…")
            try:
                _download(url, archive)
            except OSError as exc:
                print(f"  не скачалось: {exc} — пробую другой источник")
                continue
            found = _extract(archive, tmp / "x", name)
            if found:
                shutil.copy2(found, target)
                print(f"Готово: {target}")
                return True
            kept = LIB_DIR / archive.name
            shutil.move(str(archive), kept)
            print(f"  не удалось распаковать. Архив сохранён: {kept}")
            print(f"  Распакуйте его 7-Zip'ом и положите {name} в {LIB_DIR}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return False


def _has_fast_av1(ffmpeg: Path) -> bool:
    """Есть ли в ffmpeg кодировщик SVT-AV1."""
    try:
        out = subprocess.run([str(ffmpeg), "-hide_banner", "-encoders"],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return True  # не смогли спросить — не трогаем
    return "libsvtav1" in out


def mpv_sources() -> list[tuple[str, str]]:
    print("Ищу последнюю сборку libmpv…")
    with _get(f"https://api.github.com/repos/{MPV_REPO}/releases/latest") as r:
        release = json.load(r)
    asset = next((a for a in release["assets"] if MPV_ASSET_RE.match(a["name"])), None)
    if asset is None:
        print(f"Не нашёл архив mpv-dev-x86_64. Скачайте вручную: https://github.com/{MPV_REPO}/releases")
        return []
    return [(asset["browser_download_url"], f"{asset['size'] / 1024 / 1024:.0f} МБ")]


def main() -> int:
    force = "--force" in sys.argv
    ok = True
    if force or not (LIB_DIR / "libmpv-2.dll").exists():
        ok &= fetch("libmpv-2.dll", mpv_sources(), force)
    else:
        print("libmpv-2.dll уже на месте.")
    ff = LIB_DIR / "ffmpeg.exe"
    if not force and ff.exists() and not _has_fast_av1(ff):
        print("В ffmpeg.exe нет быстрого AV1 (SVT-AV1) — скачиваю полную сборку.")
        print("  (если не получится, останется нынешний ffmpeg)")
        ok &= fetch("ffmpeg.exe", FFMPEG_SOURCES, True)
    else:
        ok &= fetch("ffmpeg.exe", FFMPEG_SOURCES, force)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
