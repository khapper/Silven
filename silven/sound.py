"""Профили прослушивания. Экспорт использует собственные настройки."""

VIDEO_SOUND = (("Off", "original"), ("Clear dialogue", "dialogue"), ("Night mode", "night"))
REPLAY_GAIN = (("Off", "no"), ("ReplayGain", "track"))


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
