<div align="center">

<img src="silven/assets/logo.png" alt="Silven" width="88" />

# Silven

Windows video, audio & photo player with quick editing (PySide6 + libmpv + FFmpeg).

[![Latest Release](https://img.shields.io/github/v/release/khapper/Silven?style=for-the-badge&color=6e7bf2&label=Download)](https://github.com/khapper/Silven/releases/latest)
[![Platform](https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-2b2d3a?style=for-the-badge)](https://github.com/khapper/Silven/releases/latest)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-30c0a2?style=for-the-badge)](LICENSE)

<br />

<img src="media/video-editor.jpg" alt="Silven Video Player & Editor" width="100%" />

</div>

---

## Screenshots

<table>
  <tr>
    <td width="50%" align="center">
      <img src="media/video-player.jpg" alt="Video Player" />
      <br /><sub>Video — Clean playback, instant seek preview, frame stepping &amp; A–B loop</sub>
    </td>
    <td width="50%" align="center">
      <img src="media/video-mini.jpg" alt="Video Mini Player (PiP)" />
      <br /><sub>Video Mini Player (Picture-in-Picture)</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="media/audio-playlists.jpg" alt="Audio Player — Playlists" />
      <br /><sub>Audio — Saved Playlists, search, M3U export</sub>
    </td>
    <td width="50%" align="center">
      <img src="media/audio-queue.jpg" alt="Audio Player — Queue" />
      <br /><sub>Audio — Queue, shuffle, tag &amp; cover editor</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="media/photo-editor.jpg" alt="Photo Editor" />
      <br /><sub>Photo Editor — Translucent backdrop, Magic Eraser, brushes, shapes, text &amp; selection</sub>
    </td>
    <td width="50%" align="center">
      <img src="media/photo-viewer.jpg" alt="Photo Viewer" />
      <br /><sub>Photo — Translucent backdrop, Picture-only mode, editor</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="media/photo-export.png" alt="Photo Export Copy" />
      <br /><sub>Photo Export Copy — Resize, JPEG/WebP/PNG, target file size &amp; EXIF</sub>
    </td>
    <td width="50%" align="center">
      <img src="media/tag-editor.png" alt="Audio Tags & Cover Editor" />
      <br /><sub>Lossless Audio Tags &amp; Cover Editor</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="media/audio-mini.png" alt="Audio Mini Player" width="320" />
      <br /><sub>Audio Mini Player</sub>
    </td>
  </tr>
</table>

---

## Features

### Video
- Playback via `libmpv` — frame stepping, A–B loop, speed control, multi-track audio mixer, voice clean, subtitle drag & drop, Picture-in-Picture mini mode.
- Quick editing — Trim (`I`/`O`), Cut out parts (`X`), Speed segments with ramp (`Z`), Crop / Rotate / Flip (`C`), Insert clips/photos, Join Clips with transitions.
- Export — lossless trim when possible, or H.264 / H.265 (10-bit) / AV1 via **AMD AMF, NVIDIA NVENC, Intel QSV**, or 2-pass CPU with target size limits (`10 / 25 / 30 / 50 MB` or custom).

### Audio
- Queue and Saved Playlists, drag & drop folders or `.m3u/.m3u8`, persistent shuffle order, quick search, M3U export.
- Lossless tag & cover editor (MP3, M4A, FLAC, Ogg/Opus).
- ReplayGain, Windows Media Controls (SMTC), taskbar buttons, and compact mini-player.

### Photo
- Zoom to cursor, EXIF auto-rotation, AVIF/HEIC/WebP support via FFmpeg, Picture-only mode (`Enter`).
- Built-in editor: overlay layers, crop, rotate, brush / eraser / restore, magic erase.

### Windows Integration
- Per-user installation (`%LocalAppData%\Programs\Silven`, no admin rights required) with clean uninstall.
- Separate Explorer icons for Video, Audio, and Photo files.
- Single-instance hand-off and optional background tray warmup.
- Optional once-a-day update check (notification only, opens GitHub Releases — no auto-downloads).

---

## Install

1. Download **`Silven-Setup-*.exe`** from [**Releases**](https://github.com/khapper/Silven/releases/latest).
2. Run the installer. Optionally keep **Register in Windows Default Apps** checked for distinct file icons.

---

## Build from Source

Requires **Windows 10/11 x64**, **Python 3.12+**, and optionally **Inno Setup 6**.

```powershell
# 1. Setup venv and download libmpv + FFmpeg
.\setup.bat

# 2. Run from source
.\Silven.bat

# 3. Build dist\Silven\Silven.exe
.\build_exe.bat
```

---

## License

Licensed under [**GPL-3.0**](LICENSE).

Bundled third-party components in release builds:
- **PySide6 (Qt 6)** — LGPL v3
- **libmpv** — LGPL v2.1+ / GPL v2+
- **FFmpeg** — GPL v3
- **Inter font** — SIL OFL 1.1
