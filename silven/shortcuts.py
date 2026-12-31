"""Список действий с горячими клавишами (по умолчанию + свои из настроек).

Имена клавиш — те же, что выдаёт keys.key_name(): "SPACE", "Ctrl+o", "Shift+LEFT", "[" …
Свои назначения хранятся в QSettings как «shortcuts/<id>» = "клавиша1|клавиша2".
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSettings


@dataclass(frozen=True)
class Action:
    id: str
    title: str
    group: str
    default: tuple[str, ...]
    repeat: bool = False   # повторять, пока клавиша зажата


ACTIONS: list[Action] = [
    # --- Playback ---
    Action("play_pause", "Play / pause", "Playback", ("SPACE", "k")),
    Action("seek_back", "Seek back (step in General)", "Playback", ("LEFT",), True),
    Action("seek_fwd", "Seek forward (step in General)", "Playback", ("RIGHT",), True),
    Action("seek_back_1", "Back 1 second", "Playback", ("Shift+LEFT",), True),
    Action("seek_fwd_1", "Forward 1 second", "Playback", ("Shift+RIGHT",), True),
    Action("seek_back_10", "Back 10 seconds", "Playback", ("j",), True),
    Action("seek_fwd_10", "Forward 10 seconds", "Playback", ("l",), True),
    Action("seek_back_60", "Back 1 minute", "Playback", ("Ctrl+LEFT",), True),
    Action("seek_fwd_60", "Forward 1 minute", "Playback", ("Ctrl+RIGHT",), True),
    Action("go_start", "Go to start", "Playback", ("HOME",)),
    Action("chapter_prev", "Previous chapter", "Playback", ("Shift+PGUP",)),
    Action("chapter_next", "Next chapter", "Playback", ("Shift+PGDWN",)),
    Action("frame_back", "Previous frame", "Playback", (",",), True),
    Action("frame_fwd", "Next frame", "Playback", (".",), True),
    Action("speed_down", "Slower playback", "Playback", ("[",), True),
    Action("speed_up", "Faster playback", "Playback", ("]",), True),
    Action("speed_reset", "Normal speed (100%)", "Playback", ("BS",)),
    Action("ab_loop", "A–B loop", "Playback", ("a",)),
    # --- Sound & subtitles ---
    Action("volume_up", "Volume up", "Sound & subtitles", ("UP",), True),
    Action("volume_down", "Volume down", "Sound & subtitles", ("DOWN",), True),
    Action("mute", "Mute", "Sound & subtitles", ("m",)),
    Action("audio_cycle", "Next audio track", "Sound & subtitles", ("Shift+a",)),
    Action("subs_cycle", "Next subtitle track / off", "Sound & subtitles", ("v",)),
    Action("subs_load", "Load subtitle file…", "Sound & subtitles", ("Shift+v",)),
    Action("subs_later", "Subtitles later (+0.1 s)", "Sound & subtitles", ("Ctrl+]",), True),
    Action("subs_earlier", "Subtitles earlier (−0.1 s)", "Sound & subtitles", ("Ctrl+[",), True),
    # --- Editing ---
    Action("edit_panel", "Show / hide edit panel", "Editing", ("e",)),
    Action("mark_in", "Set in point", "Editing", ("i",)),
    Action("mark_out", "Set out point", "Editing", ("o",)),
    Action("zoom_trim", "Zoom timeline to clip / show all", "Editing", ("w",)),
    Action("cut", "Cut out part (start → end)", "Editing", ("x",)),
    Action("speed_segment", "Speed segment (start → end)", "Editing", ("z",)),
    Action("crop", "Crop", "Editing", ("c",)),
    Action("rotate", "Rotate 90°", "Editing", ("r",)),
    Action("undo", "Undo", "Editing", ("Ctrl+z",), True),
    Action("reset_all", "Reset all edits", "Editing", ("Ctrl+BS",)),
    Action("save_copy", "Save copy", "Editing", ("Ctrl+s",)),
    Action("replace", "Replace original", "Editing", ("Ctrl+Shift+s",)),
    Action("ffmpeg_terminal", "ffmpeg terminal (type your own command)", "Editing", ("Ctrl+t",)),
    Action("join_add", "Add clip to join (or update the open piece)", "Editing", ("Ctrl+j",)),
    Action("join_window", "Join clips window", "Editing", ("Ctrl+Shift+j",)),
    Action("insert_media", "Insert a photo or video at the playhead", "Editing", ("Ctrl+i",)),
    # --- Window & files ---
    Action("fullscreen", "Full screen", "Window & files", ("f", "ENTER")),
    Action("exit_fullscreen", "Exit full screen", "Window & files", ("ESC",)),
    Action("on_top", "Always on top", "Window & files", ("t",)),
    Action("screenshot", "Screenshot", "Window & files", ("s",)),
    Action("copy_frame", "Copy frame to clipboard", "Window & files", ("Ctrl+c",)),
    Action("next_file", "Next file", "Window & files", ("n", "PGDWN")),
    Action("prev_file", "Previous file", "Window & files", ("p", "PGUP")),
    Action("open", "Open files", "Window & files", ("Ctrl+o",)),
    Action("delete_file", "Move file to Recycle Bin", "Window & files", ("DEL",)),
    Action("close_video", "Close video", "Window & files", ("Ctrl+w",)),
    Action("settings", "Settings", "Window & files", ("Ctrl+,",)),
    Action("stats", "Technical info", "Window & files", ("F3",)),
    Action("help", "Keyboard shortcuts", "Window & files", ("F1", "h")),
    Action("quit", "Quit", "Window & files", ("q", "Ctrl+q")),
]
BY_ID = {a.id: a for a in ACTIONS}
GROUPS = list(dict.fromkeys(a.group for a in ACTIONS))
MAX_KEYS = 2

AUDIO_ACTIONS = [
    Action("play_pause", "Play / pause", "Playback", ("SPACE",)),
    Action("next", "Next track", "Playback", ("n", "PGDWN")),
    Action("previous", "Previous track", "Playback", ("p", "PGUP")),
    Action("seek_back", "Seek back", "Playback", (), True),
    Action("seek_fwd", "Seek forward", "Playback", (), True),
    Action("volume_up", "Volume up", "Playback", (), True),
    Action("volume_down", "Volume down", "Playback", (), True),
    Action("mute", "Mute", "Playback", ("m",)),
    Action("repeat", "Cycle repeat mode", "Playback", ()),
    Action("shuffle", "Toggle shuffle", "Playback", ()),
    Action("queue", "Show / hide queue", "Window & files", ("l",)),
    Action("favorite", "Toggle favorite", "Playback", ("f",)),
    Action("edit_tags", "Edit tags & cover", "Window & files", ("e", "Ctrl+e")),
    Action("mini", "Mini player", "Window & files", ()),
    Action("on_top", "Always on top", "Window & files", ("t",)),
    Action("open", "Open audio files or playlist", "Window & files", ("Ctrl+o",)),
    Action("folder", "Select playlist folder", "Window & files", ("Ctrl+Shift+o",)),
    Action("settings", "Settings", "Window & files", ()),
    Action("help", "Keyboard shortcuts", "Window & files", ("F1",)),
    Action("close", "Close", "Window & files", ("Ctrl+w", "q", "Ctrl+q")),
]

PHOTO_ACTIONS = [
    # --- Navigation & zoom ---
    Action("next_file", "Next photo", "Navigation & zoom", ("RIGHT", "PGDWN", "SPACE", "n")),
    Action("prev_file", "Previous photo", "Navigation & zoom", ("LEFT", "PGUP", "p")),
    Action("first_file", "First photo", "Navigation & zoom", ("HOME",)),
    Action("last_file", "Last photo", "Navigation & zoom", ("END",)),
    Action("zoom_in", "Zoom in", "Navigation & zoom", ("UP", "="), True),
    Action("zoom_out", "Zoom out", "Navigation & zoom", ("DOWN", "-"), True),
    Action("zoom_fit", "Fit to window", "Navigation & zoom", ("0",)),
    Action("zoom_100", "Actual size (100%)", "Navigation & zoom", ("1",)),
    # --- Editing & layers ---
    Action("toggle_editor", "Show / hide photo editor", "Editing & layers", ()),
    Action("rotate_cw", "Rotate right 90°", "Editing & layers", ("r",)),
    Action("rotate_ccw", "Rotate left 90°", "Editing & layers", ("Shift+r",)),
    Action("crop", "Crop", "Editing & layers", ("c",)),
    Action("brush", "Brush tool", "Editing & layers", ("d",)),
    Action("shapes", "Shapes tool", "Editing & layers", ()),
    Action("text_tool", "Text tool", "Editing & layers", ()),
    Action("eraser", "Eraser tool", "Editing & layers", ("b",)),
    Action("restore", "Restore erased tool", "Editing & layers", ("u",)),
    Action("eyedropper", "Eyedropper", "Editing & layers", ("i",)),
    Action("quick_eyedropper", "Quick eyedropper (hold)", "Editing & layers", ("ALT",)),
    Action("swap_colors", "Swap last two colors", "Editing & layers", ("x",)),
    Action("magnetic_lasso_straight", "Magnetic lasso: straight line (hold)", "Editing & layers", ("ALT",)),
    Action("brush_smaller", "Smaller brush / eraser", "Editing & layers", ("[",), True),
    Action("brush_larger", "Larger brush / eraser", "Editing & layers", ("]",), True),
    Action("overlay_file", "Overlay image (Layer 2)…", "Editing & layers", ()),
    Action("copy_image", "Copy image or selection", "Editing & layers", ("Ctrl+c",)),
    Action("copy_merged", "Copy merged image", "Editing & layers", ("Ctrl+Shift+c",)),
    Action("cut_selection", "Cut selection", "Editing & layers", ("Ctrl+x",)),
    Action("redo", "Redo edit", "Editing & layers", ("Ctrl+y", "Ctrl+Shift+z"), True),
    Action("paste_layer", "Paste image as Layer 2", "Editing & layers", ("Ctrl+v",)),
    Action("undo", "Undo edit", "Editing & layers", ("Ctrl+z",), True),
    Action("compare_original", "Before / After (hold)", "Editing & layers", ("\\",)),
    Action("save_copy", "Save a copy", "Editing & layers", ("Ctrl+s",)),
    Action("export_copy", "Export copy… (resize / compress)", "Editing & layers", ("Ctrl+Shift+s",)),
    # --- Window & files ---
    Action("pure_mode", "Picture-only mode", "Window & files", ("ENTER",)),
    Action("fullscreen", "Full screen", "Window & files", ("f", "F11")),
    Action("exit_mode", "Exit full screen / picture-only", "Window & files", ("ESC",)),
    Action("on_top", "Always on top", "Window & files", ("t",)),
    Action("open", "Open files…", "Window & files", ("Ctrl+o",)),
    Action("delete_file", "Move photo to Recycle Bin", "Window & files", ("DEL",)),
    Action("settings", "Settings", "Window & files", ("Ctrl+,",)),
    Action("photo_info", "Photo info / EXIF", "Window & files", ("F3",)),
    Action("help", "Keyboard shortcuts", "Window & files", ("F1", "h")),
    Action("close", "Close photo", "Window & files", ("Ctrl+w", "q", "Ctrl+q")),
]


def _mode_spec(mode: str | None = None, *, audio: bool = False) -> tuple[list[Action], str, int]:
    resolved = "audio" if audio else (mode or "video")
    if resolved == "audio":
        return AUDIO_ACTIONS, "audio_shortcuts", 3
    if resolved == "photo":
        return PHOTO_ACTIONS, "photo_shortcuts", 4
    return ACTIONS, "shortcuts", MAX_KEYS


def load(*, audio: bool = False, mode: str | None = None) -> dict[str, list[str]]:
    actions, prefix, cap = _mode_spec(mode, audio=audio)
    q = QSettings()
    out = {}
    for a in actions:
        value = q.value(f"{prefix}/{a.id}")
        if value is None:
            out[a.id] = list(a.default)
        else:
            out[a.id] = [k for k in str(value).split("|") if k][:cap]
    # Не перехватываем F, если пользователь уже назначил её другому действию.
    if actions is AUDIO_ACTIONS and not q.contains(f"{prefix}/favorite"):
        if any("f" in keys for name, keys in out.items() if name != "favorite"):
            out["favorite"] = []
    return out


def save(bindings: dict[str, list[str]], *, audio: bool = False, mode: str | None = None):
    actions, prefix, _cap = _mode_spec(mode, audio=audio)
    q = QSettings()
    for a in actions:
        keys = bindings.get(a.id, [])
        if list(keys) == list(a.default):
            q.remove(f"{prefix}/{a.id}")
        else:
            q.setValue(f"{prefix}/{a.id}", "|".join(keys))


_NAMES = {
    "SPACE": "Space", "LEFT": "←", "RIGHT": "→", "UP": "↑", "DOWN": "↓", "ENTER": "Enter",
    "ESC": "Esc", "BS": "Backspace", "TAB": "Tab", "DEL": "Delete", "PGUP": "Page Up", "PGDWN": "Page Down",
    "HOME": "Home", "END": "End", "WHEEL_UP": "Wheel Up", "WHEEL_DOWN": "Wheel Down",
    "ALT": "Alt", "CTRL": "Ctrl", "SHIFT": "Shift",
}

HOLD_ACTIONS = {"magnetic_lasso_straight", "quick_eyedropper", "compare_original"}


def display(key: str) -> str:
    """'Ctrl+Shift+s' → 'Ctrl + Shift + S', 'LEFT' → '←'."""
    parts = key.split("+")
    if key.endswith("+") and len(parts) > 1:  # сама клавиша «+»
        parts = parts[:-2] + ["+"]
    base = parts[-1]
    base = _NAMES.get(base, base.upper() if len(base) == 1 else base)
    return " + ".join(parts[:-1] + [base])
