"""Интеграционные тесты скорости запуска и логирования этапов старта (--startup-log)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

from conftest import ROOT, until


def _run_cold_startup(tmp_path: Path, args: list[str], expected_stages: tuple[str, ...], mode: str) -> str:
    """Запустить отдельный холодный процесс Silven с --startup-log и проверить отчёт."""
    local_dir = tmp_path / f"local-{mode}"
    local_dir.mkdir(parents=True, exist_ok=True)
    uid = uuid.uuid4().hex[:8]
    env = dict(
        os.environ,
        QT_QPA_PLATFORM="offscreen",
        SILVEN_SETTINGS="Silven-tests",
        LOCALAPPDATA=str(local_dir),
        USERNAME=f"silven-start-{uid}",
        USER=f"silven-start-{uid}",
    )
    startup_log = local_dir / "Silven" / "startup.log"
    proc = subprocess.Popen(
        [sys.executable, "-m", "silven", "--startup-log", *args],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ok = until(
            lambda: startup_log.is_file()
            and re.search(r"event_loop\s*:\s*\d+(?:\.\d+)?\s*ms\s*\(\+\s*\d+(?:\.\d+)?\s*ms\)\r?\n",
                          startup_log.read_text(encoding="utf-8")) is not None,
            timeout_ms=20_000,
        )
        assert ok, f"startup.log did not reach event_loop for mode={mode}"
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

    text = startup_log.read_text(encoding="utf-8")
    assert f"mode={mode} " in text
    for stage in expected_stages:
        assert stage in text, f"Missing stage {stage!r} in:\n{text}"
    m = re.search(r"total=(\d+(?:\.\d+)?) ms", text)
    assert m is not None and float(m.group(1)) < 15_000.0, text
    return text


def test_cold_startup_with_logging_all_modes(qapp, media, ffmpeg, tmp_path):
    """Холодный запуск video / --audio / --photo пишет тайминги всех этапов в startup.log."""
    flags = 0x08000000 if sys.platform == "win32" else 0
    track = tmp_path / "tone.m4a"
    subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=0.3", "-c:a", "aac", str(track)],
        check=True,
        creationflags=flags,
    )

    video_log = _run_cold_startup(
        tmp_path,
        ["--video"],
        ("bootstrap", "settings_ipc", "qt_app", "libmpv", "window_import", "window_ui", "player_init", "window_init", "window_show", "event_loop"),
        "video",
    )
    audio_log = _run_cold_startup(
        tmp_path,
        ["--audio", str(track)],
        ("bootstrap", "settings_ipc", "qt_app", "libmpv", "window_show", "event_loop"),
        "audio",
    )
    photo_log = _run_cold_startup(
        tmp_path,
        ["--photo", str(media / "photos" / "1.jpg")],
        ("bootstrap", "settings_ipc", "qt_app", "window_show", "event_loop"),
        "photo",
    )
    assert "libmpv" not in photo_log
    print("\n" + video_log + audio_log + photo_log)
