"""Общие константы и небольшие вспомогательные функции компактного аудиоплеера."""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QBuffer, QEasingCurve, QVariantAnimation, QIODevice, QMimeData, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QImageReader, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFileDialog, QMessageBox, QToolButton, QWidget

from .. import APP_NAME, theme
from ..audiotags import AudioTags
from ..cache import media_cache
from ..media import is_playlist, write_m3u
from ..theme import TRANSLUCENT  # noqa: F401 — re-exported for silven.audio

log = logging.getLogger("silven.audio")

IMAGE_OPEN_EXTS = ("jpg", "jpeg", "png", "webp", "bmp")

ROLE_INDEX = Qt.UserRole
ROLE_NUM = Qt.UserRole + 1
ROLE_TITLE = Qt.UserRole + 2
ROLE_ARTIST = Qt.UserRole + 3
ROLE_CURRENT = Qt.UserRole + 4
ROLE_PATH = Qt.UserRole + 5
ROLE_MISSING = Qt.UserRole + 6
ROLE_DURATION = Qt.UserRole + 7

AUDIO_OBSERVED = (
    "time-pos",
    "duration",
    "pause",
    "volume",
    "mute",
    "idle-active",
    "path",
    "metadata",
    "audio-codec-name",
    "audio-params",
    "eof-reached",
)

AUDIO_KEYS = [
    ("Space", "Play / Pause"),
    ("N / P, PgUp / PgDn", "Next / previous track in queue"),
    ("M, Mouse Wheel", "Mute, Volume"),
    ("L", "Show / hide playlist"),
    ("E / Ctrl+E", "Edit tags & cover art"),
    ("T", "Always on top"),
    ("Ctrl+O", "Open audio files or playlist"),
    ("Ctrl+Shift+O", "Select playlist folder"),
    ("Ctrl+W, Q", "Close"),
]


def export_m3u_dialog(
    parent: QWidget,
    directory: str | Path,
    name: str,
    tracks: list[str | Path],
    tag_provider: Callable[[Path], AudioTags | None] | None = None,
) -> Path | None:
    if not tracks:
        return None
    title = "Export M3U Playlist"
    safe_name = "".join(c for c in name if c not in '<>:"/\\|?*' and ord(c) >= 32).strip().rstrip(".")
    if not safe_name or getattr(os.path, "isreserved", lambda _: False)(safe_name):
        safe_name = "playlist"
    m3u8_filter, m3u_filter = "M3U8 playlist (*.m3u8)", "M3U playlist (*.m3u)"
    chosen, sel_filter = QFileDialog.getSaveFileName(
        parent, title, str(Path(directory) / f"{safe_name}.m3u8"),
        f"{m3u8_filter};;{m3u_filter}", options=QFileDialog.Option.DontConfirmOverwrite,
    )
    if not chosen:
        return None
    dst = Path(chosen)
    try:
        if not is_playlist(dst):
            dst = dst.with_suffix(".m3u" if sel_filter == m3u_filter else ".m3u8")
        overwrite = os.path.lexists(dst)
        if overwrite and not dst.is_dir():
            decision = QMessageBox.question(
                parent, title, f"Replace the existing playlist?\n\n{dst}",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if decision != QMessageBox.Yes:
                return None
        titles = {}
        if tag_provider is not None:
            for raw in tracks:
                p = Path(raw)
                tags = tag_provider(p)
                if tags is not None and tags.title:
                    titles[str(p)] = f"{tags.artist} - {tags.title}" if tags.artist else tags.title
        return write_m3u(dst, tracks, titles, overwrite=overwrite)
    except (OSError, ValueError) as exc:
        QMessageBox.warning(parent, APP_NAME, f"Could not save the M3U playlist.\n\n{dst}\n\n{exc}")
        return None


def alpha_color(hex_or_col: str | QColor, alpha: int) -> QColor:
    c = QColor(hex_or_col)
    c.setAlpha(max(0, min(255, alpha)))
    return c


def sample_cover_accent(img: QImage) -> QColor:
    """Вычислить мягкий акцентный цвет из обложки для фонового ореола окна."""
    fallback = QColor(theme.ACCENT)
    if img.isNull():
        return fallback
    tiny = img.scaled(16, 16, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_RGB32)
    r_sum = g_sum = b_sum = w_sum = 0.0
    for y in range(tiny.height()):
        for x in range(tiny.width()):
            c = tiny.pixelColor(x, y)
            # Предпочитаем насыщенные не-чёрные пиксели, чтобы серая рамка не гасила цвет
            w = 0.2 + c.saturationF() * 2.0 * (0.3 + min(c.valueF(), 0.9))
            r_sum += c.red() * w
            g_sum += c.green() * w
            b_sum += c.blue() * w
            w_sum += w
    if w_sum <= 0:
        return fallback
    col = QColor(int(r_sum / w_sum), int(g_sum / w_sum), int(b_sum / w_sum))
    if col.saturationF() < 0.12:
        return fallback
    col.setHsvF(col.hueF(), min(max(col.saturationF(), 0.35), 0.78), min(max(col.valueF(), 0.45), 0.85))
    return col


def derive_ui_accent(accent: QColor | None) -> tuple[QColor, QColor]:
    """Вернуть мягкую и читаемую пару (accent, accent_hi) для активных элементов UI на тёмном стекле."""
    if accent is None or not accent.isValid():
        return QColor(theme.ACCENT), QColor(theme.ACCENT_HI)
    h = accent.hueF()
    if h < 0.0 or accent.saturationF() < 0.12:
        return QColor(theme.ACCENT), QColor(theme.ACCENT_HI)
    s = accent.saturationF()
    v = accent.valueF()
    base = QColor.fromHsvF(h, min(max(s, 0.36), 0.72), min(max(v, 0.56), 0.82))
    hi = QColor.fromHsvF(h, min(max(s * 0.88, 0.30), 0.68), min(max(v + 0.18, 0.78), 0.96))
    return base, hi


def image_to_jpeg_bytes(img: QImage) -> bytes:
    """Нормализовать QImage в JPEG-байты для совместимости обложки в плеерах и Проводнике."""
    if img.isNull():
        return b""
    rgb = img.convertToFormat(QImage.Format_RGB888)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    ok = rgb.save(buf, "JPEG", 92)
    buf.close()
    return bytes(buf.data()) if ok else b""


def dropped_image_path(mime: QMimeData, *, existing_only: bool = True) -> Path | None:
    """Вернуть путь к первой картинке из drop-события или None."""
    if not mime.hasUrls():
        return None
    for u in mime.urls():
        p = Path(u.toLocalFile() or u.toString())
        if p.suffix.lower().lstrip(".") in IMAGE_OPEN_EXTS and (not existing_only or p.is_file()):
            return p
    return None


def fmt_short_duration(seconds: float) -> str:
    """Компактное время трека для списка очереди: 2:56 (или 1:05:12 для треков от часа)."""
    total = max(0, int(round(float(seconds))))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def format_track_entry(path: Path, tags: AudioTags | None) -> tuple[str, str, str, str]:
    """Вернуть (title, artist, album, display) для элемента очереди."""
    title = (tags.title if tags and tags.title else "") or path.stem
    artist = tags.artist if tags and tags.artist else ""
    album = tags.album if tags and tags.album else ""
    display = f"{title} — {artist}" if artist else title
    return title, artist, album, display


def square_thumb_image(img: QImage, px: int = 64) -> QImage:
    """Сделать компактную квадратную миниатюру px×px из обложки с обрезкой по центру."""
    if img.isNull():
        return QImage()
    if img.width() != px or img.height() != px:
        scaled = img.scaled(px, px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        x = max((scaled.width() - px) // 2, 0)
        y = max((scaled.height() - px) // 2, 0)
        out = scaled.copy(x, y, px, px)
    else:
        out = img
    if out.format() != QImage.Format_ARGB32_Premultiplied:
        out = out.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    return out


def decode_cover_image(data: bytes | None, *, max_side: int | None = None) -> QImage:
    """Декодировать обложку из байтов (потокобезопасно, с DCT-даунскейлом при чтении)."""
    if not data:
        return QImage()
    buf = QBuffer()
    buf.setData(data)
    if not buf.open(QIODevice.ReadOnly):
        return QImage()
    reader = QImageReader(buf)
    reader.setAutoTransform(True)
    if max_side and max_side > 0:
        size = reader.size()
        if size.isValid() and max(size.width(), size.height()) > max_side:
            reader.setScaledSize(size.scaled(QSize(max_side, max_side), Qt.KeepAspectRatio))
    img = reader.read()
    buf.close()
    if img.isNull():
        return QImage()
    if max_side and max_side > 0 and max(img.width(), img.height()) > max_side:
        img = img.scaled(max_side, max_side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return img


def decode_square_thumb(data: bytes | None, px: int = 64) -> QImage:
    """Декодировать байты обложки сразу в квадратную миниатюру px×px без полного буфера в памяти."""
    if not data:
        return QImage()
    buf = QBuffer()
    buf.setData(data)
    if not buf.open(QIODevice.ReadOnly):
        return QImage()
    reader = QImageReader(buf)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and size.width() > px and size.height() > px:
        reader.setScaledSize(size.scaled(QSize(px, px), Qt.KeepAspectRatioByExpanding))
    raw = reader.read()
    buf.close()
    return square_thumb_image(raw, px) if not raw.isNull() else QImage()


# --- дисковый кэш квадратных миниатюр обложек --------------------------------
def thumb_cache_dir() -> Path:
    """Папка дискового кэша миниатюр обложек (у автотестов изолирована по applicationName)."""
    return media_cache().covers


def thumb_cache_key(path: Path, px: int) -> str | None:
    """Ключ кэша по пути, mtime_ns, размеру файла и целевому размеру миниатюры."""
    try:
        st = path.stat()
    except OSError:
        return None
    norm = os.path.normcase(os.path.abspath(str(path)))
    payload = f"{norm}|{st.st_mtime_ns}|{st.st_size}|{px}".encode("utf-8", errors="surrogateescape")
    return hashlib.sha1(payload).hexdigest()[:24]


def load_cached_thumb(path: Path, px: int = 64, *, cache_dir: Path | None = None) -> QImage | None:
    """Загрузить готовую миниатюру px×px с диска, если файл не менялся."""
    key = thumb_cache_key(path, px)
    if not key:
        return None
    f = (cache_dir or thumb_cache_dir()) / f"{key}.jpg"
    if not f.is_file():
        return None
    img = QImage(str(f))
    if img.isNull():
        try:
            f.unlink()
        except OSError:
            pass
        return None
    if img.format() != QImage.Format_ARGB32_Premultiplied:
        img = img.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    return img


def save_cached_thumb(
    path: Path,
    px: int,
    img: QImage,
    *,
    cache_dir: Path | None = None,
    expected_key: str | None = None,
) -> None:
    """Атомарно сохранить миниатюру px×px в дисковый кэш (вызывать из фонового потока)."""
    if img.isNull():
        return
    key = thumb_cache_key(path, px)
    if not key or (expected_key is not None and key != expected_key):
        return
    manager = media_cache() if cache_dir is None else None
    generation = manager.generation("covers") if manager else 0
    d = cache_dir or thumb_cache_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    dst = d / f"{key}.jpg"
    tmp = d / f"{key}.{os.getpid()}.{threading.get_ident()}.tmp"
    rgb = img.convertToFormat(QImage.Format_RGB888)
    try:
        if rgb.save(str(tmp), "JPG", 88):
            with manager.guard("covers") if manager else nullcontext():
                if manager and generation != manager.generation("covers"):
                    tmp.unlink(missing_ok=True)
                    return
                os.replace(tmp, dst)
        else:
            tmp.unlink(missing_ok=True)
            return
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return
    if manager:
        manager.maintain()


def paint_repeat_icon(p: QPainter, cx: float, cy: float, col: QColor, mode: str) -> None:
    """Нарисовать векторную иконку повтора (off / all / one), единую для полного и мини-плеера."""
    pen = QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    # Верхняя дуга слева направо + наконечник ->
    top_y = cy - 5.2
    top_arc = QPainterPath()
    top_arc.moveTo(cx - 5.8, cy - 1.0)
    top_arc.lineTo(cx - 5.8, top_y + 2.0)
    top_arc.quadTo(cx - 5.8, top_y, cx - 3.6, top_y)
    top_arc.lineTo(cx + 5.2, top_y)
    p.drawPath(top_arc)
    p.drawLine(QPointF(cx + 2.8, top_y - 2.2), QPointF(cx + 5.4, top_y))
    p.drawLine(QPointF(cx + 2.8, top_y + 2.2), QPointF(cx + 5.4, top_y))

    # Нижняя дуга справа налево + наконечник <-
    bot_y = cy + 5.2
    bot_arc = QPainterPath()
    bot_arc.moveTo(cx + 5.8, cy + 1.0)
    bot_arc.lineTo(cx + 5.8, bot_y - 2.0)
    bot_arc.quadTo(cx + 5.8, bot_y, cx + 3.6, bot_y)
    bot_arc.lineTo(cx - 5.2, bot_y)
    p.drawPath(bot_arc)
    p.drawLine(QPointF(cx - 2.8, bot_y - 2.2), QPointF(cx - 5.4, bot_y))
    p.drawLine(QPointF(cx - 2.8, bot_y + 2.2), QPointF(cx - 5.4, bot_y))

    if mode == "one":
        # Чёткая векторная единичка по центру внутри петли
        p.setPen(QPen(col, 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawLine(QPointF(cx - 1.2, cy - 1.1), QPointF(cx + 0.2, cy - 2.3))
        p.drawLine(QPointF(cx + 0.2, cy - 2.3), QPointF(cx + 0.2, cy + 2.3))
        p.drawLine(QPointF(cx - 1.1, cy + 2.3), QPointF(cx + 1.4, cy + 2.3))
    elif mode == "all":
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawEllipse(QPointF(cx, cy + 8.5), 1.35, 1.35)


def draw_heart(p: QPainter, center: QPointF, size: float, filled: bool, *, white=False):
    """Векторное сердце одинаковой формы на кнопке и на миниатюрах."""
    p.save()
    # У острого кончика меньше визуальный вес, чем у двух верхних дуг.
    p.translate(center + QPointF(0, size * 0.045))
    p.scale(size / 20, size / 20)
    heart = QPainterPath()
    heart.moveTo(0, 8.5)
    heart.cubicTo(-2, 7, -9, 2, -9, -3.2)
    heart.cubicTo(-9, -8.8, -3, -10, 0, -5.7)
    heart.cubicTo(3, -10, 9, -8.8, 9, -3.2)
    heart.cubicTo(9, 2, 2, 7, 0, 8.5)
    heart.closeSubpath()
    color = QColor("#ff526a" if filled and not white else "#ffffff")
    p.setPen(QPen(color, 1.0 if filled else 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.setBrush(color if filled else Qt.NoBrush)
    p.drawPath(heart)
    p.restore()


def heart_animation(widget: QWidget) -> QVariantAnimation:
    anim = QVariantAnimation(widget)
    anim.setDuration(240)
    anim.setStartValue(1.0)
    anim.setKeyValueAt(0.38, 1.22)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.InOutQuad)
    anim.valueChanged.connect(lambda _: widget.update())
    return anim


class AudioVectorButton(QToolButton):
    """Кнопка с чёткой векторной иконкой (папка->очередь, тихий карандаш, повтор)."""

    def __init__(self, kind: str, *, fixed: tuple[int, int] = (28, 28), parent=None):
        super().__init__(parent)
        self._kind = kind
        self._beat = heart_animation(self) if kind == "favorite" else None
        self._state = "all"
        self._hovered = False
        self._pressed = False
        self._accent: QColor | None = None
        self._accent_hi: QColor | None = None
        self._reveal = 1.0
        self.setFixedSize(QSize(*fixed))
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_Hover)
        self.setMouseTracking(True)

    def set_accent(self, accent: QColor | None, accent_hi: QColor | None = None):
        acc = QColor(accent) if accent is not None and accent.isValid() else None
        acc_hi = QColor(accent_hi) if accent_hi is not None and accent_hi.isValid() else None
        if acc != self._accent or acc_hi != self._accent_hi:
            self._accent = acc
            self._accent_hi = acc_hi
            self.update()

    def set_favorite(self, active: bool, *, animate=False):
        self.set_state("liked" if active else "")
        self.setAccessibleName("Remove from Favorites" if active else "Add to Favorites")
        if self._beat is not None:
            self._beat.stop()
            self._beat.setCurrentTime(0)
            if active and animate:
                self._beat.start()

    def set_reveal(self, alpha: float):
        clamped = max(0.0, min(1.0, float(alpha)))
        if abs(clamped - self._reveal) > 1e-3:
            self._reveal = clamped
            self.update()

    def reveal_opacity(self) -> float:
        return self._reveal

    def set_state(self, state: str):
        if state != self._state:
            self._state = state
            self.update()

    def enterEvent(self, e):
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.isEnabled():
            self._pressed = True
            self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(e)

    def paintEvent(self, e):
        if self._kind == "favorite" and not self.isEnabled():
            return
        if self._kind == "pencil" and self._reveal <= 0.01 and not (self._hovered or self._pressed):
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self._kind == "pencil":
            p.setOpacity(1.0 if (self._hovered or self._pressed) else self._reveal)
        w, h = float(self.width()), float(self.height())
        cx, cy = w / 2.0, h / 2.0
        acc = self._accent if self._accent is not None else QColor(theme.ACCENT)
        acc_hi = self._accent_hi if self._accent_hi is not None else QColor(theme.ACCENT_HI)

        # Мягкая капсула/кружок при наведении и нажатии
        if self._kind == "shuffle" and self.isChecked():
            p.setPen(Qt.NoPen)
            bg = QColor(acc_hi if self._hovered else acc)
            if self._pressed:
                bg = bg.darker(115)
            p.setBrush(bg)
            p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 6.0, 6.0)
        elif self.isEnabled() and (self._pressed or self._hovered):
            alpha = 42 if self._pressed else (24 if self._kind == "pencil" else 28)
            radius = (
                7.0
                if self._kind in ("pencil", "shuffle", "queue_toggle", "folder", "plus", "more", "back", "play")
                else min(w, h) / 2.0
            )
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, alpha))
            p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), radius, radius)

        if self._kind == "favorite":
            filled = self._state == "liked"
            if not filled and not self._hovered:
                p.setOpacity(self._reveal * 0.8)
            scale = self._beat.currentValue() if self._beat is not None else 1.0
            if filled and not self._hovered:
                p.setOpacity(0.78)
            draw_heart(p, QPointF(cx, cy), 12 * scale, filled)
        elif self._kind == "folder":
            col = QColor(theme.TEXT if (self._hovered or self._pressed) else theme.SECONDARY)
            if not self.isEnabled():
                col = QColor(theme.TERTIARY)
            self._paint_folder(p, cx, cy, col)
        elif self._kind == "search":
            col = QColor(theme.TEXT if self._hovered or self._pressed else theme.SECONDARY)
            p.setPen(QPen(col, 1.5, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx - 1.4, cy - 1.4), 4.4, 4.4)
            p.drawLine(QPointF(cx + 1.8, cy + 1.8), QPointF(cx + 5.4, cy + 5.4))
        elif self._kind == "plus":
            col = QColor(theme.TEXT if (self._hovered or self._pressed) else theme.SECONDARY)
            if not self.isEnabled():
                col = QColor(theme.TERTIARY)
            self._paint_plus(p, cx, cy, col)
        elif self._kind == "more":
            col = QColor(theme.TEXT if (self._hovered or self._pressed) else theme.SECONDARY)
            if not self.isEnabled():
                col = QColor(theme.TERTIARY)
            self._paint_more(p, cx, cy, col)
        elif self._kind == "back":
            col = QColor(theme.TEXT if (self._hovered or self._pressed) else theme.SECONDARY)
            if not self.isEnabled():
                col = QColor(theme.TERTIARY)
            self._paint_back(p, cx, cy, col)
        elif self._kind == "play":
            col = QColor("#ffffff" if (self._hovered or self._pressed) else acc_hi)
            if not self.isEnabled():
                col = QColor(theme.TERTIARY)
            self._paint_play(p, cx, cy, col)
        elif self._kind == "queue_toggle":
            opened = self.isChecked()
            if opened:
                col = QColor("#ffffff" if (self._hovered or self._pressed) else acc_hi)
            else:
                col = QColor(theme.TEXT if (self._hovered or self._pressed) else theme.SECONDARY)
            self._paint_queue_toggle(p, cx, cy, col, opened=opened)
        elif self._kind == "pencil":
            if not self.isEnabled():
                col = QColor(255, 255, 255, 34)
            elif self._hovered or self._pressed:
                col = QColor(theme.TEXT)
            else:
                col = QColor(255, 255, 255, 130)
            self._paint_pencil(p, cx, cy, col)
        elif self._kind == "repeat":
            active = self._state in ("all", "one")
            if active:
                col = QColor("#ffffff" if self._hovered else acc_hi)
            else:
                col = QColor(theme.TEXT) if self._hovered else QColor(255, 255, 255, 88)
            self._paint_repeat(p, cx, cy, col, self._state)
        elif self._kind == "shuffle":
            if self.isChecked():
                col = QColor("#ffffff")
            elif self._hovered or self._pressed:
                col = QColor(theme.TEXT)
            else:
                col = QColor(theme.SECONDARY)
            self._paint_shuffle(p, cx, cy, col)
        p.end()

    @staticmethod
    def _paint_folder(p: QPainter, cx: float, cy: float, col: QColor):
        """Чистая контурная иконка папки без стрелки для выбора папки плейлиста."""
        pen = QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)

        fw, fh = 13.0, 10.6
        fx = cx - fw / 2.0
        fy = cy - fh / 2.0
        r = 1.5
        folder = QPainterPath()
        folder.moveTo(fx, fy + r)
        folder.quadTo(fx, fy, fx + r, fy)
        folder.lineTo(fx + 4.4, fy)
        folder.lineTo(fx + 5.8, fy + 1.8)
        folder.lineTo(fx + fw - r, fy + 1.8)
        folder.quadTo(fx + fw, fy + 1.8, fx + fw, fy + 1.8 + r)
        folder.lineTo(fx + fw, fy + fh - r)
        folder.quadTo(fx + fw, fy + fh, fx + fw - r, fy + fh)
        folder.lineTo(fx + r, fy + fh)
        folder.quadTo(fx, fy + fh, fx, fy + fh - r)
        folder.closeSubpath()
        p.drawPath(folder)

    @staticmethod
    def _paint_queue_toggle(p: QPainter, cx: float, cy: float, col: QColor, *, opened: bool):
        box = QRectF(cx - 7.5, cy - 5.5, 15.0, 11.0)
        div_x = cx + 1.2
        if opened:
            p.save()
            clip = QPainterPath()
            clip.addRoundedRect(box, 2.2, 2.2)
            p.setClipPath(clip)
            p.setPen(Qt.NoPen)
            p.setBrush(alpha_color(theme.ACCENT, 85))
            p.drawRect(QRectF(div_x, box.top(), box.right() - div_x, box.height()))
            p.restore()
        p.setPen(QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(box, 2.2, 2.2)
        p.drawLine(QPointF(div_x, box.top()), QPointF(div_x, box.bottom()))

    @staticmethod
    def _paint_pencil(p: QPainter, cx: float, cy: float, col: QColor):
        pen = QPen(col, 1.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)

        # Аккуратный тонкий карандашик 10×10 под 45°
        body = QPainterPath()
        body.moveTo(cx - 4.4, cy + 4.4)
        body.lineTo(cx - 3.8, cy + 1.5)
        body.lineTo(cx + 2.1, cy - 4.4)
        body.lineTo(cx + 4.4, cy - 2.1)
        body.lineTo(cx - 1.5, cy + 3.8)
        body.closeSubpath()
        p.drawPath(body)
        # Поперечная риска возле верхней грани (ластик)
        p.drawLine(QPointF(cx + 1.0, cy - 3.3), QPointF(cx + 3.3, cy - 1.0))

    @staticmethod
    def _paint_repeat(p: QPainter, cx: float, cy: float, col: QColor, mode: str):
        paint_repeat_icon(p, cx, cy, col, mode)

    @staticmethod
    def _paint_shuffle(p: QPainter, cx: float, cy: float, col: QColor):
        """Стандартная иконка перемешивания (две перекрещённые стрелки)."""
        pen = QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)

        # Нижняя-левая -> верхняя-правая
        p1 = QPainterPath()
        p1.moveTo(cx - 5.8, cy + 3.6)
        p1.lineTo(cx - 2.4, cy + 3.6)
        p1.cubicTo(cx - 0.3, cy + 3.6, cx + 0.3, cy - 3.6, cx + 2.4, cy - 3.6)
        p1.lineTo(cx + 5.6, cy - 3.6)
        p.drawPath(p1)

        # Верхняя-левая -> нижняя-правая
        p2 = QPainterPath()
        p2.moveTo(cx - 5.8, cy - 3.6)
        p2.lineTo(cx - 2.4, cy - 3.6)
        p2.cubicTo(cx - 0.3, cy - 3.6, cx + 0.3, cy + 3.6, cx + 2.4, cy + 3.6)
        p2.lineTo(cx + 5.6, cy + 3.6)
        p.drawPath(p2)

        for ay in (cy - 3.6, cy + 3.6):
            p.drawLine(QPointF(cx + 3.5, ay - 2.1), QPointF(cx + 5.8, ay))
            p.drawLine(QPointF(cx + 3.5, ay + 2.1), QPointF(cx + 5.8, ay))

    @staticmethod
    def _paint_plus(p: QPainter, cx: float, cy: float, col: QColor):
        pen = QPen(col, 1.55, Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(cx - 4.5, cy), QPointF(cx + 4.5, cy))
        p.drawLine(QPointF(cx, cy - 4.5), QPointF(cx, cy + 4.5))

    @staticmethod
    def _paint_more(p: QPainter, cx: float, cy: float, col: QColor):
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        for dx in (-4.4, 0.0, 4.4):
            p.drawEllipse(QPointF(cx + dx, cy), 1.35, 1.35)

    @staticmethod
    def _paint_back(p: QPainter, cx: float, cy: float, col: QColor):
        pen = QPen(col, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        path = QPainterPath()
        path.moveTo(cx + 2.4, cy - 4.6)
        path.lineTo(cx - 2.6, cy)
        path.lineTo(cx + 2.4, cy + 4.6)
        p.drawPath(path)

    @staticmethod
    def _paint_play(p: QPainter, cx: float, cy: float, col: QColor):
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        tri = QPainterPath()
        tri.moveTo(cx - 3.6, cy - 4.8)
        tri.lineTo(cx + 4.8, cy)
        tri.lineTo(cx - 3.6, cy + 4.8)
        tri.closeSubpath()
        p.drawPath(tri)


from ..marquee import (  # noqa: F401 — re-exported for audio submodules
    MARQUEE_CUR_PAUSE_S,
    MARQUEE_GAP,
    MARQUEE_HOVER_PAUSE_S,
    MARQUEE_INTERVAL_MS,
    MARQUEE_SPEED_PX_S,
    MarqueeLabel,
    MarqueeTickHandle,
    draw_marquee_text,
)


class QueueEdgeButton(QToolButton):
    """Slim queue handle. Its hit area stays fixed throughout the hover animation."""

    def __init__(self, parent, animations):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self._animations = animations
        self._hover = QVariantAnimation(self)
        self._hover.setDuration(220)
        self._hover.setEasingCurve(QEasingCurve.OutCubic)
        self._hover.valueChanged.connect(lambda _: self.update())
        self.toggled.connect(self._sync_label)
        self._sync_label(False)
        self._intro = QTimer(self, singleShot=True, interval=2400)
        self._intro.timeout.connect(self._sync_reveal)
        self._first_show = True
        self._cover_hovered = False

    def showEvent(self, event):
        super().showEvent(event)
        if self._first_show:
            self._first_show = False
            self._intro.start()
        self._sync_reveal()

    def set_cover_hovered(self, hovered: bool):
        if self._cover_hovered == hovered:
            return
        self._cover_hovered = hovered
        self._sync_reveal()

    def _sync_reveal(self):
        visible = self._intro.isActive() or self._cover_hovered
        self._fade(1.0 if self.underMouse() else 0.72 if visible else 0.0)

    def _sync_label(self, opened):
        label = "Hide queue" if opened else "Show queue"
        self.setAccessibleName(label)

    def _fade(self, target):
        start = self._hover.currentValue() or 0.0
        self._hover.stop()
        self._hover.setDuration(220 if self._animations() else 0)
        self._hover.setStartValue(start)
        self._hover.setEndValue(target)
        self._hover.start()

    def enterEvent(self, event):
        super().enterEvent(event)
        self._fade(1.0)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._sync_reveal()

    def paintEvent(self, event):
        hover = float(self._hover.currentValue() or 0.0)
        if hover <= 0.0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(min(1.0, hover / 0.72))
        pressed = 1.0 if self.isDown() else 0.0
        active = self.isChecked()
        rect = QRectF(self.rect())
        w, h = rect.width(), rect.height()
        # Полоса «приподнятого» края обложки начинается после мягкой падающей тени слева
        shadow_w = 5.0
        edge_x = shadow_w - 1.0 * hover
        r = min(16.0, max(0.0, w - edge_x), h / 2.0)

        # 1. Падающая тень слева от приподнятой грани (даёт глубину поверх обложки)
        shadow_grad = QLinearGradient(0.0, 0.0, edge_x + 1.0, 0.0)
        shadow_a = round(38 + 54 * hover)
        shadow_grad.setColorAt(0.0, QColor(0, 0, 0, 0))
        shadow_grad.setColorAt(0.55, QColor(0, 0, 0, round(shadow_a * 0.45)))
        shadow_grad.setColorAt(1.0, QColor(0, 0, 0, shadow_a))
        p.setPen(Qt.NoPen)
        p.setBrush(shadow_grad)
        p.drawRect(QRectF(0.0, 2.0, edge_x + 1.0, h - 4.0))

        # 2. Само приподнятое стекло со скруглением только справа (под CoverArtCard radius=16)
        path = QPainterPath()
        path.moveTo(edge_x, 0.0)
        path.lineTo(w - r, 0.0)
        path.quadTo(w, 0.0, w, r)
        path.lineTo(w, h - r)
        path.quadTo(w, h, w - r, h)
        path.lineTo(edge_x, h)
        path.closeSubpath()

        base_a = round(56 + 76 * hover + 26 * pressed)
        fill_grad = QLinearGradient(edge_x, 0.0, w, 0.0)
        fill_grad.setColorAt(0.0, QColor(24, 26, 36, round(base_a * 0.78)))
        fill_grad.setColorAt(0.45, QColor(16, 17, 25, round(base_a * 0.92)))
        fill_grad.setColorAt(1.0, QColor(12, 13, 20, base_a))
        p.setBrush(fill_grad)
        p.drawPath(path)

        # 3. Мягкий стеклянный блик поверх приподнятого кусочка (усиливается на hover)
        sheen = QLinearGradient(edge_x, 0.0, w, h * 0.55)
        sheen_a = round(12 + 24 * hover)
        sheen.setColorAt(0.0, QColor(255, 255, 255, sheen_a))
        sheen.setColorAt(0.42, QColor(255, 255, 255, round(sheen_a * 0.22)))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(sheen)
        p.drawPath(path)

        # 4. Чёткое световое ребро слева, плавно тающее к верхнему и нижнему краям
        sep_grad = QLinearGradient(0.0, 0.0, 0.0, h)
        sep_a = round(34 + 62 * hover)
        sep_grad.setColorAt(0.0, QColor(255, 255, 255, 0))
        sep_grad.setColorAt(0.12, QColor(255, 255, 255, sep_a))
        sep_grad.setColorAt(0.50, QColor(255, 255, 255, min(255, round(sep_a * 1.25))))
        sep_grad.setColorAt(0.88, QColor(255, 255, 255, sep_a))
        sep_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setPen(QPen(sep_grad, 1.0))
        p.drawLine(QPointF(edge_x + 0.5, 3.0), QPointF(edge_x + 0.5, h - 3.0))

        # 5. Длинный, тонкий, с мягким тупым углом шеврон по центру приподнятой полосы
        center_x = edge_x + (w - edge_x) * 0.5
        shift = (1.4 if active else -1.4) * hover
        p.translate(center_x + shift, h * 0.5)
        col = QColor("#ffffff")
        pen = QPen(col, 1.35)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setOpacity(p.opacity() * (0.62 + 0.38 * hover))
        dx = 2.6 if active else -2.6
        dy = 7.0
        p.drawLine(QPointF(dx, -dy), QPointF(-dx, 0.0))
        p.drawLine(QPointF(-dx, 0.0), QPointF(dx, dy))
        p.end()


def same_track_path(a: Path | str | None, b: Path | str | None) -> bool:
    """Сравнить два пути к аудиофайлу с учётом регистра Windows и resolve()."""
    if not a or not b:
        return False
    try:
        return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))
    except OSError:
        return os.path.normcase(str(a)) == os.path.normcase(str(b))

