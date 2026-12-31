"""Профили прослушивания. Экспорт использует собственные настройки."""
from __future__ import annotations

import sys

VIDEO_SOUND = (("Off", "original"), ("Clear dialogue", "dialogue"), ("Night mode", "night"))
REPLAY_GAIN = (("Off", "no"), ("ReplayGain", "track"))
AUTO_AUDIO_DEVICE = "auto"


def _probe_wasapi_devices():
    """Весь жизненный цикл опроса WASAPI проходит в одном рабочем потоке."""
    import mpv

    probe = mpv.MPV(config=False, vo="null", idle=True, osc=False, load_scripts=False, ytdl=False)
    try:
        return probe.audio_device_list or []
    finally:
        probe.terminate()


def audio_output_devices(player) -> list[tuple[str, str]]:
    """Вернуть доступные устройства вывода [(id, label)] для UI (auto + wasapi/* на Windows)."""
    out: list[tuple[str, str]] = [(AUTO_AUDIO_DEVICE, "System Default")]
    if player is None:
        return out
    try:
        if sys.platform == "win32" and getattr(player, "mpv", None) is not None:
            # После чтения audio-device-list завершение libmpv может снять COM
            # с потока Qt, ломая буфер обмена у остальных окон. Изолируем и
            # запрос, и уничтожение временного экземпляра, не трогая плеер.
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="wasapi") as pool:
                raw = pool.submit(_probe_wasapi_devices).result()
        else:
            raw = player.get("audio-device-list", []) or []
    except Exception:
        return out
    seen = {AUTO_AUDIO_DEVICE}
    for item in raw:
        if not isinstance(item, dict):
            continue
        dev_id = str(item.get("name") or "").strip()
        if not dev_id or dev_id in seen:
            continue
        if sys.platform == "win32":
            if not dev_id.startswith("wasapi/"):
                continue
        elif dev_id in ("openal",):
            continue
        desc = str(item.get("description") or dev_id).strip() or dev_id
        out.append((dev_id, desc))
        seen.add(dev_id)
    return out


def audio_output_choices(player, saved_id: str) -> list[tuple[str, str]]:
    """Варианты для выпадающего списка: сохраняет отключённое устройство с пометкой (disconnected)."""
    choices = audio_output_devices(player)
    norm_id = str(saved_id or AUTO_AUDIO_DEVICE).strip() or AUTO_AUDIO_DEVICE
    if norm_id != AUTO_AUDIO_DEVICE and all(dev_id != norm_id for dev_id, _ in choices):
        choices.append((norm_id, f"{norm_id} (disconnected)"))
    return choices


def apply_audio_output(
    player,
    device_id: str,
    exclusive: bool,
    *,
    reload: bool = False,
) -> tuple[bool, bool]:
    """Применить устройство вывода и WASAPI Exclusive к libmpv.

    Возвращает (connected, reloaded): connected=False если сохранённое устройство
    сейчас отключено и временно использован auto.
    """
    if player is None:
        return True, False
    norm_id = str(device_id or AUTO_AUDIO_DEVICE).strip() or AUTO_AUDIO_DEVICE
    connected = norm_id == AUTO_AUDIO_DEVICE or any(
        dev_id == norm_id for dev_id, _ in audio_output_devices(player)
    )
    target_id = norm_id if connected else AUTO_AUDIO_DEVICE
    target_excl = bool(exclusive) if sys.platform == "win32" else False

    cur_id = str(player.get("audio-device", AUTO_AUDIO_DEVICE) or AUTO_AUDIO_DEVICE)
    cur_excl = bool(player.get("audio-exclusive", False))
    dev_changed = cur_id != target_id
    excl_changed = cur_excl != target_excl

    if dev_changed:
        player.set("audio-device", target_id)
    if sys.platform == "win32" and excl_changed:
        player.set("audio-exclusive", target_excl)

    reloaded = False
    if reload and bool(player.get("path")) and (excl_changed or (dev_changed and target_excl)):
        reloaded = bool(player.cmd("ao-reload"))
    return connected, reloaded


def populate_audio_output_menu(
    menu,
    player,
    *,
    device_id: str,
    exclusive: bool,
    on_select_device,
    on_toggle_exclusive,
) -> None:
    """Заполнить подменю «Audio Output» списком устройств и переключателем WASAPI Exclusive."""
    norm_id = str(device_id or AUTO_AUDIO_DEVICE).strip() or AUTO_AUDIO_DEVICE
    for dev_id, label in audio_output_choices(player, norm_id):
        act = menu.addAction(label.replace("&", "&&"), lambda d=dev_id: on_select_device(d))
        act.setCheckable(True)
        act.setChecked(dev_id == norm_id)
    if sys.platform == "win32":
        menu.addSeparator()
        excl = menu.addAction("WASAPI Exclusive Mode", lambda: on_toggle_exclusive(not bool(exclusive)))
        excl.setCheckable(True)
        excl.setChecked(bool(exclusive))


def video_filter(profile, layout):
    limiter = "alimiter=limit=0.93:level=0:latency=1"
    if profile == "night":
        return "acompressor=threshold=0.1:ratio=4:attack=10:release=280:makeup=2," + limiter
    if profile != "dialogue":
        return ""
    if layout == "stereo":
        return "dialoguenhance,pan=stereo|FL=FL+0.45*FC|FR=FR+0.45*FC," + limiter
    channels = {
        "5.1": "FL FR FC LFE BL BR", "5.1(side)": "FL FR FC LFE SL SR",
        "7.1": "FL FR FC LFE BL BR SL SR", "3.0": "FL FR FC",
    }.get(layout)
    if not channels:
        return ""
    mix = "|".join("FC=1.5*FC" if ch == "FC" else f"{ch}={ch}" for ch in channels.split())
    return f"pan={layout}|{mix},{limiter}"
