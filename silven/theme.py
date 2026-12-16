"""Тема в духе macOS (тёмный режим): цвета, шрифты, значки, стили."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtGui import QColor, QFont
    from PySide6.QtWidgets import QApplication

# --- палитра (системные цвета Apple, тёмный режим) --------------------------
BG = "#000000"          # фон под видео
SURFACE = "#1c1c1e"     # панели
ELEVATED = "#2c2c2e"    # кнопки, карточки
ELEVATED_HI = "#3a3a3c" # наведение
SEPARATOR = "#38383a"
TEXT = "#f5f5f7"
SECONDARY = "#98989d"
TERTIARY = "#636366"
ACCENT = "#6e7bf2"      # лавандово-синий, ночное небо
ACCENT_HI = "#8590f5"   # наведение на акцентную кнопку
TRIM = "#ffd60a"        # systemYellow — как рамка обрезки в QuickTime
SLOW = "#64d2ff"        # systemCyan — участки скорости (и замедление, и ускорение)
LOOP = "#ff9f0a"        # systemOrange
DANGER = "#ff453a"      # systemRed
SUCCESS = "#30d158"     # systemGreen

TRANSLUCENT = True  # полупрозрачный фон дополнительных окон (фото, аудиоплеер)

# --- настраиваемый вид (Settings → Appearance) ------------------------------
# Значения по умолчанию; customize() меняет их, restyle() применяет на лету.
DEFAULT_LOOK = {
    "accent": ACCENT,        # акцентный цвет (кнопки, выделение, ползунки)
    "tint": "#0a0a0e",       # тон «стекла» под панелями
    "tint_alpha": 0.62,      # его плотность: 0 — прозрачно, 1 — сплошной цвет
    "panel": "#1e1e22",      # цвет нижних панелей
    "panel_alpha": 0.86,     # плотность панели управления (у монтажа чуть меньше)
}
TINT = DEFAULT_LOOK["tint"]
TINT_ALPHA = DEFAULT_LOOK["tint_alpha"]
PANEL = DEFAULT_LOOK["panel"]
PANEL_ALPHA = DEFAULT_LOOK["panel_alpha"]


def _rgba(color: str, alpha: float) -> str:
    from PySide6.QtGui import QColor

    c = QColor(color)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {max(0.0, min(alpha, 1.0)):.2f})"


def customize(accent=None, tint=None, tint_alpha=None, panel=None, panel_alpha=None) -> None:
    """Поменять настраиваемые цвета (неправильные значения пропускаются)."""
    from PySide6.QtGui import QColor

    global ACCENT, ACCENT_HI, TINT, TINT_ALPHA, PANEL, PANEL_ALPHA
    if accent and QColor(accent).isValid():
        ACCENT = QColor(accent).name()
        ACCENT_HI = QColor(accent).lighter(112).name()
    if tint and QColor(tint).isValid():
        TINT = QColor(tint).name()
    if tint_alpha is not None:
        TINT_ALPHA = max(0.0, min(float(tint_alpha), 1.0))
    if panel and QColor(panel).isValid():
        PANEL = QColor(panel).name()
    if panel_alpha is not None:
        PANEL_ALPHA = max(0.0, min(float(panel_alpha), 1.0))


def tint_color(alpha_scale: float = 1.0, *, tint_alpha: float | None = None) -> QColor:
    """Тон «стекла» (для фона, который рисуется вручную, — например, в просмотре фото)."""
    from PySide6.QtGui import QColor

    c = QColor(TINT)
    base = TINT_ALPHA if tint_alpha is None else max(0.0, min(float(tint_alpha), 1.0))
    alpha = 1.0 if base >= 0.999 else max(0.0, min(base * alpha_scale, 1.0))
    c.setAlphaF(alpha)
    return c


def dim_rail() -> QColor:
    """Непрозрачный «погашенный» цвет дорожки — чуть светлее панели."""
    from PySide6.QtGui import QColor

    base, white = QColor(PANEL), 0.10
    return QColor(round(base.red() + (255 - base.red()) * white),
                  round(base.green() + (255 - base.green()) * white),
                  round(base.blue() + (255 - base.blue()) * white))

# Кодовые точки Segoe Fluent Icons / Segoe MDL2 Assets (Windows 10/11).
# Важно: только экранированные последовательности, без самих символов в файле.
_MDL2 = {
    "play": "\ue768",
    "pause": "\ue769",
    "prev_frame": "\ue892",
    "next_frame": "\ue893",
    "volume": "\ue767",
    "mute": "\ue74f",
    "fullscreen": "\ue740",
    "windowed": "\ue73f",
    "camera": "\ue722",
    "open": "\ue8e5",
    "cut": "\ue8c6",
    "settings": "\ue713",
    "close": "\ue711",
    "undo": "\ue7a7",
    "back": "\ue72b",
    "rewind": "\ueb9e",
    "fast_forward": "\ueb9d",
    "prev_file": "\ue892",
    "next_file": "\ue893",
    "queue": "\ue8fd",
    "chev_left": "\ue76b",
    "chev_right": "\ue76c",
    "rotate": "\ue7ad",
    "crop": "\ue7a8",
    "keyboard": "\ue765",
    "home": "\ue80f",
    "pin": "\ue718",
    "mini": "\ue8a7",
    "win_min": "\ue921",
    "win_max": "\ue922",
    "win_restore": "\ue923",
    "win_close": "\ue8bb",
    "edit": "\ue70f",
    "eraser": "\ue75c",
    "pan": "\ue7c8",
    "move": "\ue7c2",
    "add": "\ue710",
    "paste": "\ue77f",
    "trash": "\ue74d",
    "save": "\ue74e",
    "layers": "\ue81e",
    "more": "\ue712",
}
# Запасной вариант для систем без этих шрифтов.
_FALLBACK = {
    "play": "▶",
    "pause": "❚❚",
    "prev_frame": "◂",
    "next_frame": "▸",
    "volume": "🔊",
    "mute": "🔇",
    "fullscreen": "⛶",
    "windowed": "⧉",
    "camera": "📷",
    "open": "📂",
    "cut": "✂",
    "settings": "⚙",
    "close": "✕",
    "undo": "↶",
    "back": "‹",
    "rewind": "\u23ea",
    "fast_forward": "\u23e9",
    "prev_file": "\u23ee",
    "next_file": "\u23ed",
    "queue": "\u2630",
    "chev_left": "\u2039",
    "chev_right": "\u203a",
    "rotate": "\u21bb",
    "crop": "\u2317",
    "keyboard": "\u2328",
    "home": "\u2302",
    "pin": "\U0001f4cc",
    "mini": "\u29c9",
    "win_min": "\u2500",
    "win_max": "\u25a1",
    "win_restore": "\u2750",
    "win_close": "\u2715",
    "edit": "\u270e",
    "eraser": "\u232b",
    "pan": "\u270b",
    "move": "\u2725",
    "add": "+",
    "paste": "\U0001f4cb",
    "trash": "\U0001f5d1",
    "save": "\U0001f4be",
    "layers": "\u2750",
    "more": "\u22ef",
}
assert set(_MDL2) == set(_FALLBACK), "наборы значков должны совпадать"

_icon_family: str | None = None
_icons = _FALLBACK
_icon_checked = False
UI_FAMILY = "Segoe UI"
FONTS_DIR = Path(__file__).resolve().parent / "assets" / "fonts"


def __getattr__(name: str):
    """Ленивый экспорт SEMIBOLD без загрузки PySide6.QtGui при импорте модуля."""
    if name == "SEMIBOLD":
        from PySide6.QtGui import QFont

        val = QFont.DemiBold  # «полужирный» интерфейса (есть в Inter-SemiBold.ttf)
        globals()["SEMIBOLD"] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _ensure_icons() -> None:
    from PySide6.QtGui import QFontDatabase

    global _icon_family, _icons, _icon_checked
    if _icon_checked:
        return
    _icon_checked = True
    for fam in ("Segoe MDL2 Assets", "Segoe Fluent Icons"):
        if QFontDatabase.hasFamily(fam):
            _icon_family = fam
            _icons = _MDL2
            break


def icon_font(size: float = 12) -> QFont | None:
    from PySide6.QtGui import QFont

    _ensure_icons()
    if _icon_family is None:
        return None
    f = QFont(_icon_family)
    f.setPointSizeF(size)
    return f


def icon(name: str) -> str:
    _ensure_icons()
    return _icons[name]


def apply(app: QApplication) -> None:
    from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette

    global _icon_family, _icons, UI_FAMILY
    app.setStyle("Fusion")

    # Свой шрифт: все нужные начертания (обычный, полужирный, жирный) есть в
    # файлах программы, поэтому Qt не перебирает шрифты системы в поисках замены.
    bundled = None
    if "--system-fonts" not in sys.argv:
        for name in ("Inter-Regular.ttf", "Inter-SemiBold.ttf", "Inter-Bold.ttf"):
            fid = QFontDatabase.addApplicationFont(str(FONTS_DIR / name))
            if fid >= 0 and bundled is None:
                bundled = QFontDatabase.applicationFontFamilies(fid)[0]
    if bundled:
        UI_FAMILY, size = bundled, 9
    else:  # файлов нет или --system-fonts
        size = 9.5 if sys.platform == "win32" else 10
        # hasFamily проверяет одно семейство; families() перебрал бы все шрифты
        for fam in ("Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Inter"):
            if QFontDatabase.hasFamily(fam):
                UI_FAMILY = fam
                break
    font = QFont(UI_FAMILY)
    font.setPointSizeF(size)
    font.setHintingPreference(QFont.PreferNoHinting)
    app.setFont(font)

    pal = QPalette()
    for role, color in (
        (QPalette.Window, SURFACE), (QPalette.WindowText, TEXT),
        (QPalette.Base, ELEVATED), (QPalette.AlternateBase, SURFACE),
        (QPalette.Text, TEXT), (QPalette.Button, ELEVATED), (QPalette.ButtonText, TEXT),
        (QPalette.Highlight, ACCENT), (QPalette.HighlightedText, "#ffffff"),
        (QPalette.ToolTipBase, ELEVATED), (QPalette.ToolTipText, TEXT),
        (QPalette.PlaceholderText, TERTIARY), (QPalette.Link, ACCENT),
        (QPalette.Mid, SEPARATOR), (QPalette.Dark, "#111113"),
    ):
        pal.setColor(role, QColor(color))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor(TERTIARY))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(TERTIARY))
    pal.setColor(QPalette.Disabled, QPalette.WindowText, QColor(TERTIARY))
    app.setPalette(pal)

    app.setStyleSheet(stylesheet())
    _install_outlined_tooltips(app)


def _install_outlined_tooltips(app: QApplication) -> None:
    """Показывать всплывающие подсказки чистым текстом с тёмной обводкой вместо квадратного окна."""
    if getattr(app, "_outlined_tooltip_filter", None) is not None:
        return
    import atexit
    import math

    from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
    from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import QApplication, QWidget

    def _wrap_lines(text: str, fm: QFontMetrics, max_w: int = 340) -> list[str]:
        out: list[str] = []
        for raw in text.splitlines() or [text]:
            if fm.horizontalAdvance(raw) <= max_w:
                out.append(raw)
                continue
            cur = ""
            for word in raw.split(" "):
                cand = f"{cur} {word}" if cur else word
                if cur and fm.horizontalAdvance(cand) > max_w:
                    out.append(cur)
                    cur = word
                else:
                    cur = cand
            if cur or not out:
                out.append(cur)
        return out

    class _OutlinedToolTip(QWidget):
        """Прозрачная текстовая подсказка с мягкой тенью и тёмной обводкой букв."""

        def __init__(self):
            super().__init__(
                None,
                Qt.ToolTip | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint | Qt.WindowDoesNotAcceptFocus,
            )
            self.setAttribute(Qt.WA_TranslucentBackground, True)
            self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self.setAttribute(Qt.WA_ShowWithoutActivating, True)
            self._path = QPainterPath()
            self._owner: QWidget | None = None
            self._anchor = QPoint()
            self._hiding = False
            self._hide_timer = QTimer(self, singleShot=True, interval=4500)
            self._hide_timer.timeout.connect(self.hide_tip)

        def hide_tip(self):
            if self._hiding:
                return
            self._hiding = True
            try:
                self._hide_timer.stop()
                self._owner = None
                if self.isVisible():
                    self.hide()
            finally:
                self._hiding = False

        def show_text(self, text: str, global_pos: QPoint, owner: QWidget):
            font = QFont(QApplication.font())
            font.setPointSizeF(max(font.pointSizeF(), 9.0))
            font.setWeight(QFont.Medium)
            fm = QFontMetrics(font)
            lines = _wrap_lines(text, fm)
            path = QPainterPath()
            step_y = fm.lineSpacing()
            for i, line in enumerate(lines):
                if line:
                    path.addText(0.0, float(i * step_y), font, line)
            if path.isEmpty():
                self.hide_tip()
                return
            pad_x, pad_y = 7, 5
            br = path.boundingRect()
            self._path = path.translated(pad_x - br.left(), pad_y - br.top())
            w = max(1, math.ceil(br.width()) + pad_x * 2)
            h = max(1, math.ceil(br.height()) + pad_y * 2)

            screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
            avail = screen.availableGeometry() if screen is not None else self.screen().availableGeometry()
            x = global_pos.x() + 12
            y = global_pos.y() + 18
            if x + w > avail.right() - 4:
                x = global_pos.x() - w - 6
            if y + h > avail.bottom() - 4:
                y = global_pos.y() - h - 8
            x = max(avail.left() + 4, min(x, avail.right() - w - 4))
            y = max(avail.top() + 4, min(y, avail.bottom() - h - 4))

            self._owner = owner
            self._anchor = QPoint(global_pos)
            self.setFixedSize(w, h)
            self.move(x, y)
            self.show()
            self.raise_()
            self.update()
            self._hide_timer.start()

        def paintEvent(self, e):
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(self.rect(), Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            if not self._path.isEmpty():
                p.strokePath(self._path, QPen(QColor(0, 0, 0, 115), 4.2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.strokePath(self._path, QPen(QColor(12, 12, 16, 235), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.fillPath(self._path, QColor(TEXT))
            p.end()

    class _ToolTipFilter(QObject):
        def __init__(self, parent):
            super().__init__(parent)
            self._tip = _OutlinedToolTip()
            self._in_filter = False
            self._closed = False

        def cleanup(self):
            if self._closed:
                return
            self._closed = True
            try:
                inst = QApplication.instance()
                if inst is not None:
                    inst.removeEventFilter(self)
                self._tip.hide_tip()
                self._tip.close()
            except RuntimeError:
                pass

        def eventFilter(self, obj, e):
            if self._closed or self._in_filter or obj is self._tip:
                return False
            self._in_filter = True
            try:
                t = e.type()
                if t == QEvent.ToolTip:
                    if isinstance(obj, QWidget):
                        tip = obj.toolTip()
                        if tip:
                            self._tip.show_text(tip, e.globalPos(), obj)
                            return True
                    self._tip.hide_tip()
                    return False
                if self._tip.isVisible():
                    if t in (
                        QEvent.MouseButtonPress,
                        QEvent.MouseButtonDblClick,
                        QEvent.Wheel,
                        QEvent.KeyPress,
                        QEvent.WindowDeactivate,
                        QEvent.ApplicationDeactivate,
                    ):
                        self._tip.hide_tip()
                    elif t in (QEvent.Leave, QEvent.Hide) and obj is self._tip._owner:
                        self._tip.hide_tip()
                    elif t == QEvent.MouseMove:
                        owner = self._tip._owner
                        gpos = e.globalPosition().toPoint() if hasattr(e, "globalPosition") else e.globalPos()
                        if owner is None or not owner.isVisible():
                            self._tip.hide_tip()
                        else:
                            local = owner.mapFromGlobal(gpos)
                            if not owner.rect().contains(local) or (gpos - self._tip._anchor).manhattanLength() > 36:
                                self._tip.hide_tip()
            except RuntimeError:
                return False
            finally:
                self._in_filter = False
            return False

    flt = _ToolTipFilter(app)
    app.installEventFilter(flt)
    app.aboutToQuit.connect(flt.cleanup)
    atexit.register(flt.cleanup)
    app._outlined_tooltip_filter = flt


def restyle(app: QApplication) -> None:
    """Применить изменённые цвета ко всему открытому интерфейсу."""
    from PySide6.QtGui import QColor, QPalette

    pal = app.palette()
    pal.setColor(QPalette.Highlight, QColor(ACCENT))
    pal.setColor(QPalette.Link, QColor(ACCENT))
    app.setPalette(pal)
    app.setStyleSheet(stylesheet())
    for w in app.allWidgets():
        w.update()


# Всплывающие окна (меню, списки, подсказки). На Windows 11 их углы скругляет сама
# система (см. winintegration.style_native_window) и рисует рамку. Если вдобавок
# скруглить их в стилях, под скруглением Windows остаётся квадратный фон окна —
# получаются «два наложенных угла». Поэтому там рамку и радиус в стилях не задаём.
WIN11 = sys.platform == "win32" and sys.getwindowsversion().build >= 22000
POPUP_FRAME = ("border: none; border-radius: 0;" if WIN11
               else f"border: 1px solid {SEPARATOR}; border-radius: 0;")

def playback_button_style(size: int, selector: str = "QToolButton") -> str:
    return f"{selector} {{ padding: 0; border: none; background: transparent; color: {TEXT}; }}"


def stylesheet() -> str:
    """Стили всего интерфейса (собираются заново при смене цветов)."""
    from PySide6.QtGui import QColor

    settings_bg = QColor(PANEL).darker(130).name()
    return f"""
QWidget {{ outline: none; }}
QToolTip {{
    color: {TEXT}; background: {ELEVATED}; {POPUP_FRAME} padding: 4px 8px;
}}

/* ---------- кнопки (общие) ---------- */
QPushButton {{
    color: {TEXT}; background: {ELEVATED}; border: none; border-radius: 7px;
    padding: 6px 14px; min-height: 18px;
}}
QPushButton:hover {{ background: {ELEVATED_HI}; }}
QPushButton:pressed {{ background: #48484a; }}
QPushButton:disabled {{ color: {TERTIARY}; background: #242426; }}
QPushButton[primary="true"] {{ background: {ACCENT}; color: #ffffff; font-weight: 600; }}
QPushButton[primary="true"]:hover {{ background: {ACCENT_HI}; }}
QPushButton[primary="true"]:disabled {{ background: #1c3a5c; color: #7f9bbb; }}
QPushButton[danger="true"] {{ color: {DANGER}; }}
QPushButton[danger="true"]:disabled {{ color: {TERTIARY}; }}
QPushButton[flat="true"] {{ background: transparent; color: {ACCENT}; padding: 6px 8px; }}
QPushButton[flat="true"]:hover {{ background: rgba(110,123,242,0.14); }}

/* ---------- поля и списки ---------- */
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{
    color: {TEXT}; background: {ELEVATED}; border: none; border-radius: 7px;
    padding: 5px 10px; min-height: 18px; selection-background-color: {ACCENT};
}}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{ background: {ELEVATED_HI}; }}
QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    color: {TERTIARY}; background: rgba(255, 255, 255, 0.04);
}}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ image: none; width: 0; }}
QComboBox QAbstractItemView {{
    background: {ELEVATED}; color: {TEXT}; {POPUP_FRAME}
    padding: 4px; selection-background-color: {ACCENT};
}}
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 0; border: none; }}

QMenu {{
    background: {ELEVATED}; color: {TEXT}; {POPUP_FRAME} padding: 5px;
}}
/* Панель просмотра фото */
#PhotoToolbar, #PhotoEditBar {{ background: {_rgba(PANEL, PANEL_ALPHA + 0.02)}; border: 1px solid rgba(255,255,255,0.09);
                 border-radius: 18px; }}
#TextOptionsPopup {{ background: transparent; border: none; }}
#PhotoToolbar QToolButton, #PhotoEditBar QToolButton, #TextOptionsPopup QToolButton {{ color: {TEXT}; background: transparent; border: none;
                             border-radius: 8px; padding: 5px 7px; min-width: 18px; }}
#PhotoEditBar QToolButton#PhotoEditButton {{ min-width: 18px; max-width: 18px; padding: 5px 6px; }}
#PhotoEditBar QToolButton#PhotoSplitButton {{ padding: 5px 17px 5px 7px; }}
#PhotoToolbar QToolButton:hover, #PhotoEditBar QToolButton:hover, #TextOptionsPopup QToolButton:hover {{ background: rgba(255,255,255,0.10); }}
#PhotoToolbar QToolButton:checked, #PhotoEditBar QToolButton:checked {{ background: {ACCENT}; color: #ffffff; }}
#PhotoEditBar QFrame#PhotoPillGroup {{ background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.07); border-radius: 9px; }}
#PhotoEditBar QFrame#PhotoPillGroup QToolButton {{ border-radius: 7px; padding: 4px 6px; }}
#PhotoEditBar QFrame#PhotoPillGroup QToolButton#PhotoEditButton {{ min-width: 16px; max-width: 16px; padding: 4px 5px; }}
#PhotoEditBar QFrame#PhotoPillGroup QToolButton:checked,
#PhotoEditBar QToolButton[pillOption="true"]:checked,
#TextOptionsPopup QToolButton:checked {{ background: rgba(255,255,255,0.20); color: #ffffff; }}
#PhotoEditBar QFrame#PhotoPillGroup QToolButton[layerTab="true"]:checked {{ background: {ACCENT}; color: #ffffff; }}
#TextOptionsPopup QToolButton#TextPresetBtn {{ background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08); border-radius: 9px; padding: 6px 8px; }}
#TextOptionsPopup QToolButton#TextPresetBtn:hover {{ background: rgba(255,255,255,0.11); border-color: rgba(255,255,255,0.16); }}
#PhotoToolbar QToolButton:disabled, #PhotoEditBar QToolButton:disabled, #TextOptionsPopup QToolButton:disabled {{ color: #48484a; }}
#PhotoToolbar QLabel#PhotoCounter, #PhotoEditBar QLabel#PhotoCounter, #TextOptionsPopup QLabel#PhotoCounter {{ color: {SECONDARY}; }}
#PhotoToolbar QFrame#PhotoSep, #PhotoEditBar QFrame#PhotoSep {{ background: rgba(255,255,255,0.20); }}
#PhotoEditBar QFrame#PhotoInnerSep {{ background: rgba(255,255,255,0.14); }}
#PhotoEditBar QFrame#PhotoRowSep, #TextOptionsPopup QFrame#PhotoRowSep {{ background: rgba(255,255,255,0.10); }}

/* Меню программы: окно прозрачное, скруглённый фон рисуем сами (widgets.RoundMenu) */
RoundMenu {{ border: 1px solid #48484a; border-radius: 10px; }}
QMenu::item {{ padding: 5px 26px 5px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: {ACCENT}; color: #ffffff; }}
QMenu::item:disabled {{ color: {TERTIARY}; }}
QMenu::separator {{ height: 1px; background: {SEPARATOR}; margin: 5px 8px; }}
QMenu::indicator {{ width: 0; }}
QMenu::item:checked {{ color: {ACCENT}; font-weight: 600; }}
QMenu::item:checked:selected {{ color: #ffffff; }}

QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 14px; margin: 2px 3px 2px 3px; }}
QScrollBar::handle:vertical {{ background: #55555a; border-radius: 4px; min-height: 36px; }}
QScrollBar::handle:vertical:hover {{ background: #76767d; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QMessageBox {{ background: {SURFACE}; }}
QMessageBox QLabel {{ color: {TEXT}; }}
QCheckBox {{ color: {SECONDARY}; spacing: 8px; }}
QCheckBox::indicator {{
    width: 16px; height: 16px; border-radius: 4px; background: {ELEVATED};
    border: 1px solid #48484a;
}}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}

/* ---------- нижний блок ---------- */
#Bottom {{ background: {PANEL}; border-top: 1px solid #000000; }}
/* «Стекло» (настройка Translucent window): размытый рабочий стол за окном,
   нижние панели — полупрозрачные скруглённые плашки, как в просмотре фото */
#Central[glass="false"] {{ background: {PANEL}; }}
#Central[glass="true"] {{ background: {_rgba(TINT, TINT_ALPHA)}; }}
#Central[restoring="true"] {{ background: #101115; }}
#Central[pip="true"] {{ background: #101115; }}
#Central[glass="true"] #Bottom {{ background: transparent; border: none; }}
#Central[glass="true"] #ControlBar {{
    background: {_rgba(PANEL, PANEL_ALPHA)}; border: 1px solid rgba(255,255,255,0.08); border-radius: 16px;
}}
#Central[glass="true"] #EditBar {{
    background: {_rgba(PANEL, PANEL_ALPHA - 0.10)}; border: 1px solid rgba(255,255,255,0.07); border-radius: 16px;
}}
#Bottom[hud="true"] {{ background: transparent; border: none; }}
/* Полный экран: те же плашки, что и в «стекле», только поверх видео */
#Bottom[hud="true"] #ControlBar {{
    background: {_rgba(PANEL, PANEL_ALPHA + 0.04)}; border: 1px solid rgba(255,255,255,0.10); border-radius: 16px;
}}
#Bottom[hud="true"] #ControlBar[mini="true"] {{
    background: rgba(18,19,24,0.86); border: 1px solid rgba(255,255,255,0.16); border-radius: 12px;
}}
#Bottom[hud="true"] #EditBar {{
    background: {_rgba(PANEL, PANEL_ALPHA - 0.02)}; border: 1px solid rgba(255,255,255,0.09); border-radius: 16px;
}}
#ControlBar, #EditBar {{ background: transparent; }}

#ControlBar QToolButton {{
    color: {TEXT}; background: transparent; border: none; border-radius: 7px;
    padding: 2px 5px; min-width: 18px; min-height: 20px;
}}
#ControlBar QToolButton:hover {{ background: rgba(255,255,255,0.08); }}
#ControlBar QToolButton:pressed {{ background: rgba(255,255,255,0.14); }}
#ControlBar QToolButton:checked {{ color: {ACCENT}; }}
#ControlBar QToolButton:disabled {{ color: #48484a; }}
#ControlBar QToolButton::menu-indicator {{ image: none; width: 0; }}
#ControlBar[mini="true"] QToolButton {{ padding: 0px; }}
#ControlBar QToolButton#PlayButton {{ padding: 0; border: none; background: transparent; }}
#ControlBar QToolButton#SkipButton {{ min-width: 34px; max-width: 34px; padding: 2px 2px; font-size: 12px; }}
#ControlBar[mini="true"] QToolButton#SkipButton {{ min-width: 30px; max-width: 30px; padding: 2px; }}
#ControlBar[mini="true"] QToolButton#FileNavButton {{ padding: 0px; }}
#ControlBar QToolButton#FrameButton {{ color: {TEXT}; font-size: 12px; padding: 2px 7px; }}
#ControlBar QToolButton#FrameButton:hover {{ color: {TEXT}; }}
#ControlBar QToolButton#FileNavButton {{ color: {TEXT}; padding: 2px 5px; }}
#ControlBar QToolButton#FileNavButton:hover {{ color: {TEXT}; }}
#ControlBar QToolButton#FileNavButton:disabled {{ color: #74747a; }}
#ControlBar QToolButton#SpeedButton {{ font-weight: 600; padding: 2px 0px; }}
#ControlBar QToolButton#SpeedButton[changed="true"] {{ color: {ACCENT}; }}
#ControlBar QToolButton#MoreButton[changed="true"] {{ color: {ACCENT}; }}
#ControlBar QToolButton#SubsButton {{
    font-size: 10px; font-weight: 700; color: {TEXT};
    border: 1.5px solid {SECONDARY}; border-radius: 4px; padding: 0 4px; min-width: 16px; min-height: 14px; margin: 4px 4px;
}}
#ControlBar QToolButton#SubsButton[active="true"] {{ border-color: {ACCENT}; }}
#ControlBar QToolButton#SubsButton:hover {{ background: rgba(255,255,255,0.08); }}
#ControlBar QToolButton#AbButton {{ font-weight: 600; color: {TEXT}; }}
#ControlBar QToolButton#AbButton[state="a"], #ControlBar QToolButton#AbButton[state="ab"] {{ color: {LOOP}; }}
#ControlBar QLabel#Time {{ color: {SECONDARY}; font-size: 11px; }}
#ControlBar QLabel#Time:hover {{ color: {TEXT}; }}

/* ---------- панель монтажа ---------- */
#EditBar {{ border-bottom: 1px solid rgba(255,255,255,0.06); }}
#EditCard {{
    background: rgba(255,255,255,0.035); border: 1px solid rgba(255,255,255,0.07);
    border-radius: 10px;
}}
#EditCard QLabel {{ color: {SECONDARY}; background: transparent; }}
#EditCard QLabel#CardTitle {{ font-size: 10px; font-weight: 700; color: {SECONDARY}; }}
#EditCard QLabel#CardHint {{ color: {TERTIARY}; font-size: 11px; }}
#EditCard QPushButton {{ padding: 5px 12px; }}
#EditCard QPushButton::menu-indicator {{ image: none; width: 0; }}
#EditCard QPushButton#TrimTime {{
    background: transparent; color: {TRIM}; padding: 2px 2px; font-weight: 600; min-height: 0;
}}
#EditCard QPushButton#TrimTime:hover {{ text-decoration: underline; }}
#EditCard QPushButton#TrimTime:disabled {{ color: {TERTIARY}; font-weight: 400; }}
#EditCard QPushButton#SlowMark {{ color: {SLOW}; }}
#EditCard QPushButton#SlowMark[pending="true"] {{ background: {SLOW}; color: #000000; font-weight: 600; }}
#EditCard QPushButton#LinkButton {{
    background: transparent; color: {ACCENT}; padding: 2px 8px 2px 0; min-height: 0; text-align: left;
}}
#EditCard QPushButton#LinkButton:hover {{ text-decoration: underline; background: transparent; }}
#EditCard QPushButton#LinkButton:disabled {{ color: {TERTIARY}; }}
#EditCard QProgressBar {{ background: {ELEVATED}; border: none; border-radius: 3px; }}
#EditCard QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
#EditCard QToolButton#NudgeButton {{
    color: {SECONDARY}; background: transparent; border: none; border-radius: 5px;
    font-size: 15px; padding: 0 3px; min-width: 12px;
}}
#EditCard QToolButton#NudgeButton:hover {{ color: {TEXT}; background: rgba(255,255,255,0.08); }}
#EditCard QPushButton#CutMark {{ color: {DANGER}; }}
#EditCard QPushButton#CutMark[pending="true"] {{ background: {DANGER}; color: #ffffff; font-weight: 600; }}
#EditCard QLabel#CardText {{ color: {TEXT}; }}
#EditBar QLabel#Summary {{ color: {SECONDARY}; }}
#EditBar QPushButton#HeaderLink, #EditBar QPushButton#HeaderDanger {{
    background: transparent; padding: 2px 4px; min-height: 0; color: {ACCENT};
}}
#EditBar QPushButton#HeaderDanger {{ color: {DANGER}; }}
#EditBar QPushButton#HeaderLink:hover, #EditBar QPushButton#HeaderDanger:hover {{
    text-decoration: underline; background: transparent;
}}
#EditBar QPushButton#HeaderLink:disabled, #EditBar QPushButton#HeaderDanger:disabled {{ color: {TERTIARY}; }}
#EditCard QPushButton:checked {{ background: {ELEVATED_HI}; color: {SUCCESS}; }}
#EditCard QPushButton#CropButton {{ color: {SUCCESS}; }}
#EditCard QPushButton#CropButton[active="true"] {{ background: {SUCCESS}; color: #000000; font-weight: 600; }}
#EditCard QPushButton#SizeClearButton {{
    background: transparent; color: {TERTIARY}; border: none; border-radius: 9px;
    padding: 0; font-size: 11px; font-weight: bold; min-width: 18px; max-width: 18px;
    min-height: 18px; max-height: 18px;
}}
#EditCard QPushButton#SizeClearButton:hover {{
    background: rgba(255, 255, 255, 0.16); color: {TEXT};
}}
#EditCard QPushButton#SizeClearButton:pressed {{
    background: rgba(255, 255, 255, 0.28); color: {TEXT};
}}
#Notice {{
    background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.08);
    border-radius: 10px;
}}
#Notice[kind="error"] {{ border-color: rgba(255,69,58,0.45); background: rgba(255,69,58,0.08); }}
#Notice QLabel#NoticeTitle {{ color: {TEXT}; font-weight: 600; }}
#Notice QLabel#NoticeDetail {{ color: {SECONDARY}; font-size: 11px; }}
#Notice QPushButton#NoticeButton {{ padding: 4px 12px; }}
#Notice QToolButton#NoticeClose {{
    color: {SECONDARY}; background: transparent; border: none; border-radius: 5px; padding: 2px 6px;
}}
#Notice QToolButton#NoticeClose:hover {{ color: {TEXT}; background: rgba(255,255,255,0.08); }}
#Notice QProgressBar {{ background: rgba(255,255,255,0.08); border: none; border-radius: 3px; }}
#Notice QProgressBar::chunk {{ background: {ACCENT}; border-radius: 3px; }}
#EditBar QLabel#Status {{ color: {TEXT}; }}
#EditBar QLabel#Status[error="true"] {{ color: {DANGER}; }}
#EditBar QPushButton#LinkButton {{
    background: transparent; color: {ACCENT}; padding: 2px 0; min-height: 0;
}}
#EditBar QPushButton#LinkButton:hover {{ text-decoration: underline; background: transparent; }}
#EditBar QProgressBar {{ background: {ELEVATED}; border: none; border-radius: 2px; }}
#EditBar QProgressBar::chunk {{ background: {ACCENT}; border-radius: 2px; }}
#ControlBar QLabel#HoverTime {{
    color: #ffffff; background: rgba(60,60,64,0.95); border-radius: 4px;
    padding: 1px 6px; font-size: 11px; font-weight: 600;
}}

/* ---------- заставка ---------- */
#Placeholder {{ background: {BG}; }}
#Placeholder QLabel#Title {{ color: {TEXT}; font-size: 26px; font-weight: 600; }}
#Placeholder QLabel#Hint {{ color: {SECONDARY}; font-size: 13px; }}
#Placeholder QLabel#Error {{ color: {DANGER}; }}
#Placeholder QLabel#RecentHeader {{ color: {SECONDARY}; font-size: 11px; font-weight: 600; }}
#Placeholder QPushButton[primary="true"] {{ padding: 8px 22px; font-size: 13px; border-radius: 8px; }}
#RecentList {{ background: rgba(28, 28, 32, 0.78); border-radius: 10px; }}
#RecentItem {{ background: transparent; border-radius: 7px; }}
#RecentItem:hover {{ background: rgba(255, 255, 255, 0.08); }}

/* ---------- настройки ---------- */
#SettingsDialog {{ background: {settings_bg}; }}
#SettingsDialog QLabel#SectionTitle {{
    color: {SECONDARY}; font-size: 11px; font-weight: 600; letter-spacing: 0.5px; padding: 0 0 2px 14px;
}}
#Card {{
    background: rgba(255, 255, 255, 0.045);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 11px;
}}
#Segmented {{
    background: rgba(255, 255, 255, 0.05);
    border: 1px solid rgba(255, 255, 255, 0.09);
    border-radius: 8px;
}}
#Segmented QPushButton#SegmentButton {{
    background: transparent; border: 1px solid transparent; border-radius: 6px;
    padding: 4px 16px; min-height: 18px; color: {SECONDARY}; font-weight: 600;
}}
#Segmented QPushButton#SegmentButton:hover:!checked {{
    color: {TEXT}; background: rgba(255, 255, 255, 0.06);
}}
#Segmented QPushButton#SegmentButton:checked {{
    background: {_rgba(ACCENT, 0.34)};
    border: 1px solid {_rgba(ACCENT, 0.58)};
    color: #ffffff; font-weight: 600;
}}
#SettingsFooter {{
    background: rgba(0, 0, 0, 0.18);
    border-top: 1px solid rgba(255, 255, 255, 0.07);
}}
#SettingsDialog QComboBox, #SettingsDialog QSpinBox, #SettingsDialog QDoubleSpinBox, #SettingsDialog QLineEdit {{
    background: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 7px;
}}
#SettingsDialog QComboBox:hover, #SettingsDialog QSpinBox:hover, #SettingsDialog QDoubleSpinBox:hover, #SettingsDialog QLineEdit:hover {{
    background: rgba(255, 255, 255, 0.11);
    border-color: rgba(255, 255, 255, 0.16);
}}
#SettingsDialog QComboBox:focus, #SettingsDialog QSpinBox:focus, #SettingsDialog QDoubleSpinBox:focus, #SettingsDialog QLineEdit:focus {{
    border-color: {ACCENT};
    background: rgba(255, 255, 255, 0.10);
}}
#Card QPushButton, #SettingsFooter QPushButton {{
    background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.10);
}}
#Card QPushButton:hover, #SettingsFooter QPushButton:hover {{
    background: rgba(255, 255, 255, 0.13);
    border-color: rgba(255, 255, 255, 0.16);
}}
#Card QPushButton:pressed, #SettingsFooter QPushButton:pressed {{
    background: rgba(255, 255, 255, 0.18);
}}
#Card QPushButton:disabled, #SettingsFooter QPushButton:disabled {{
    background: rgba(255, 255, 255, 0.03);
    border-color: rgba(255, 255, 255, 0.05);
    color: {TERTIARY};
}}
#Card QPushButton[primary="true"], #SettingsFooter QPushButton[primary="true"] {{
    background: {ACCENT}; border: 1px solid {_rgba(ACCENT_HI, 0.65)}; color: #ffffff; font-weight: 600;
}}
#Card QPushButton[primary="true"]:hover, #SettingsFooter QPushButton[primary="true"]:hover {{
    background: {ACCENT_HI};
}}
#Card QPushButton[primary="true"]:disabled, #SettingsFooter QPushButton[primary="true"]:disabled {{
    background: #1c3a5c; border-color: transparent; color: #7f9bbb;
}}
#Card QPushButton[flat="true"] {{
    background: transparent; border: none; color: {ACCENT}; padding: 6px 8px;
}}
#Card QPushButton[flat="true"]:hover {{ background: {_rgba(ACCENT, 0.16)}; }}
QPushButton#CompactBtn {{ padding: 4px 6px; }}
QLabel#BgThumb {{
    background: rgba(0, 0, 0, 0.35);
    border: 1px solid rgba(255, 255, 255, 0.09);
    border-radius: 5px;
    color: {SECONDARY};
}}
QPushButton#KeyChip, #Card QPushButton#KeyChip {{
    background: rgba(255, 255, 255, 0.08);
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 6px;
    padding: 3px 10px; min-height: 16px; min-width: 28px; font-weight: 600;
}}
QPushButton#KeyChip:hover, #Card QPushButton#KeyChip:hover {{
    border-color: {ACCENT}; background: rgba(255, 255, 255, 0.12);
}}
QPushButton#KeyChip[state="add"], #Card QPushButton#KeyChip[state="add"] {{
    background: transparent; border: 1px dashed rgba(255, 255, 255, 0.20); color: {TERTIARY}; font-weight: 400;
}}
QPushButton#KeyChip[state="capture"], #Card QPushButton#KeyChip[state="capture"] {{
    background: {ACCENT}; border-color: {ACCENT}; color: #ffffff;
}}
#Card QLabel#RowLabel {{ color: {TEXT}; }}
#SettingsDialog QLabel#Credit {{ color: {TERTIARY}; font-size: 11px; }}
#SettingsDialog QLabel#ExportSummary {{ color: {TEXT}; font-weight: 600; }}
#SettingsDialog QLabel#ExportWarning {{ color: {LOOP}; font-size: 11px; }}
#SettingsDialog QLabel#ExportWarning[bad="true"] {{ color: {DANGER}; }}
#SettingsDialog QLabel#RowHint[bad="true"] {{ color: {DANGER}; }}
#SettingsDialog QLabel#RowLabel {{ color: {TEXT}; }}
QListWidget#JoinList {{ background: {SURFACE}; border: none; border-radius: 10px; padding: 4px; }}
QListWidget#JoinList::item {{ border-radius: 8px; }}
QListWidget#JoinList::item:selected {{ background: {ELEVATED}; }}
QLabel#JoinThumb {{ background: #000000; border-radius: 4px; }}
QToolButton#JoinRemove {{ background: transparent; color: {SECONDARY}; border: none; padding: 4px 6px; }}
QToolButton#JoinRemove:hover {{ color: {DANGER}; }}
#Card QLabel#RowHint, #SettingsDialog QLabel#RowHint {{ color: {SECONDARY}; font-size: 11px; }}
#Card QFrame#RowSep {{ background: rgba(255, 255, 255, 0.07); max-height: 1px; min-height: 1px; border: none; }}
QLabel#AccentDot {{ background: {ACCENT}; border-radius: 3px; }}
QToolButton#Swatch {{ border: 2px solid transparent; border-radius: 11px; padding: 0; }}
QToolButton#Swatch:hover {{ border-color: rgba(255,255,255,0.35); }}
QToolButton#Swatch:checked {{ border-color: #ffffff; }}
"""
