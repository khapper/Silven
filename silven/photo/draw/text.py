"""Текстовые аннотации (TextStyle, TextBox), вёрстка строк и редактор на холсте (CanvasTextEdit)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPalette, QPen, QTextLayout, QTextOption, QTransform
from PySide6.QtWidgets import QTextEdit

from ... import theme

TEXT_BG_MODES = ("none", "dark", "light", "tint")
CURATED_FONTS = (
    "Segoe UI",
    "Arial",
    "Impact",
    "Consolas",
    "Georgia",
    "Times New Roman",
    "Comic Sans MS",
)

TEXT_BG_LABELS = {
    "none": "No background",
    "dark": "Dark pill",
    "light": "Light pill",
    "tint": "Color tint",
}


@dataclass
class TextStyle:
    """Параметры оформления текстовой подписи."""

    font_family: str = "Segoe UI"
    font_size: int = 36
    bold: bool = False
    italic: bool = False
    align: str = "left"       # left | center | right
    bg_mode: str = "none"     # none | dark | light | tint
    outline: bool = False

    underline: bool = False
    shadow: bool = False
    outline_percent: int = 14
    background_opacity: int = 85
    spacing: int = 122

    def remember(self):
        from dataclasses import asdict
        from PySide6.QtCore import QSettings
        QSettings().setValue("photo/textStyle", asdict(self))

    @classmethod
    def preferred(cls, size):
        from PySide6.QtCore import QSettings
        saved = QSettings().value("photo/textStyle")
        style = cls(font_size=size)
        if isinstance(saved, dict):
            for key, default in vars(style).items():
                value = saved.get(key)
                if type(value) is type(default):
                    setattr(style, key, value)
        if style.bg_mode not in TEXT_BG_MODES:
            style.bg_mode = "none"
        style.font_size = max(6, min(999, style.font_size))
        return style

    def copy(self) -> TextStyle:
        return replace(self)

    def make_font(self, pixel_size: float | None = None) -> QFont:
        f = QFont(self.font_family)
        f.setPixelSize(max(6, round(self.font_size if pixel_size is None else pixel_size)))
        f.setBold(self.bold)
        f.setItalic(self.italic)
        f.setUnderline(self.underline)
        return f

    def qt_alignment(self) -> Qt.AlignmentFlag:
        if self.align == "center":
            return Qt.AlignHCenter
        if self.align == "right":
            return Qt.AlignRight
        return Qt.AlignLeft



@dataclass
class TextBox:
    """Модель редактируемого текстового блока в координатах базового холста."""

    rect: QRectF
    style: TextStyle
    color: QColor = field(default_factory=lambda: QColor("#ffffff"))
    opacity: float = 1.0
    text: str = ""
    auto_width: bool = False

    angle: float = 0.0

    def copy(self) -> TextBox:
        return replace(self, rect=QRectF(self.rect), style=self.style.copy(), color=QColor(self.color))

    def transform(self) -> QTransform:
        c = self.rect.center()
        return QTransform().translate(c.x(), c.y()).rotate(self.angle).translate(-c.x(), -c.y())

    def padding(self) -> tuple[float, float]:
        if self.style.bg_mode == "none":
            return (0.0, 0.0)
        fs = max(8.0, float(self.style.font_size))
        return (max(8.0, fs * 0.42), max(4.0, fs * 0.24))



def _layout_lines(text, font, max_width):
    """Yield the wrapped text, its QTextCursor offset and the shaping data."""
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
    offset = 0
    for paragraph in text.split("\n"):
        layout = QTextLayout(paragraph, font)
        layout.setTextOption(option)
        encoded = paragraph.encode("utf-16-le")
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(max(1.0, max_width))
        layout.endLayout()
        for index in range(layout.lineCount()):
            line = layout.lineAt(index)
            start = line.textStart()
            fragment = encoded[2 * start:2 * (start + line.textLength())].decode("utf-16-le")
            yield fragment, offset, line, layout
        offset += len(encoded) // 2 + 1



def _wrap_lines_for_width(text: str, font: QFont, max_w: float) -> list[str]:
    return [entry[0] for entry in _layout_lines(text, font, max_w)]



def _text_rows(box):
    font = box.style.make_font()
    fm = QFontMetricsF(font)
    px, py = box.padding()
    inner = box.rect.adjusted(px, py, -px, -py)
    height = max(fm.lineSpacing(), box.style.font_size * box.style.spacing / 100)
    shift = {"center": 0.5, "right": 1.0}.get(box.style.align, 0.0)
    for index, (text, offset, line, layout) in enumerate(_layout_lines(box.text, font, max(24, inner.width()))):
        x = inner.left() + max(0.0, inner.width() - fm.horizontalAdvance(text)) * shift
        y = inner.top() + index * height
        # The layout owns the QTextLine and must stay alive while a row is used.
        yield text, QPointF(x, y), height, offset, line, layout



def text_position(box, point):
    local = box.transform().inverted()[0].map(point)
    position = 0
    for _, origin, height, offset, line, _layout in _text_rows(box):
        position = offset + line.xToCursor(local.x() - origin.x())
        if local.y() < origin.y() + height:
            break
    return position



def measure_text_box_size(
    text: str,
    style: TextStyle,
    min_width: float = 120.0,
    *,
    auto_width: bool = False,
    max_width: float = 0.0,
) -> QSize:
    """Рассчитать фактический размер блока (с отступами плашки) по ширине."""
    font = style.make_font()
    fm = QFontMetricsF(font)
    pad_x, pad_y = (0.0, 0.0) if style.bg_mode == "none" else (
        max(8.0, style.font_size * 0.42), max(4.0, style.font_size * 0.24),
    )
    target_w = min_width
    if auto_width:
        raw_w = max((fm.horizontalAdvance(line) for line in (text or " ").split("\n")), default=24.0)
        unwrapped_total = max(min_width, raw_w + pad_x * 2 + 8.0)
        target_w = min(max_width, unwrapped_total) if max_width > 0.0 else unwrapped_total
    inner_w = max(24.0, target_w - pad_x * 2)
    lines = _wrap_lines_for_width(text or " ", font, inner_w)
    line_h = max(fm.lineSpacing(), style.font_size * style.spacing / 100)
    total_w = target_w
    total_h = max(line_h, len(lines) * line_h) + pad_y * 2
    return QSize(math.ceil(total_w), math.ceil(total_h))



def paint_text_box(
    p: QPainter,
    box: TextBox,
    *,
    draw_text: bool = True,
    draw_bg: bool = True,
    draw_outline: bool = True,
    cursor=None,
) -> None:
    """Отрисовать фон-плашку, обводку текста и/или сам текст в координатах изображения."""
    p.save()
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)
    alpha_mul = max(0.05, min(1.0, float(box.opacity)))
    pad_x, pad_y = box.padding()
    rect = QRectF(box.rect)
    p.setTransform(box.transform(), True)
    bg_alpha = round(255 * alpha_mul * box.style.background_opacity / 100)

    if draw_bg and box.style.bg_mode != "none":
        radius = max(6.0, box.style.font_size * 0.28)
        bg_mode = box.style.bg_mode
        if bg_mode == "dark":
            bg_col = QColor(18, 18, 22, bg_alpha)
            border_pen = Qt.NoPen
        elif bg_mode == "light":
            bg_col = QColor(250, 250, 252, bg_alpha)
            border_pen = Qt.NoPen
        else:
            c = box.color
            bg_col = QColor(c.red(), c.green(), c.blue(), bg_alpha)
            border_col = QColor(c.red(), c.green(), c.blue(), bg_alpha)
            border_pen = QPen(border_col, max(1.5, box.style.font_size * 0.06))
        p.setPen(border_pen)
        p.setBrush(bg_col)
        p.drawRoundedRect(rect, radius, radius)

    if box.text or cursor is not None:
        font = box.style.make_font()
        fm = QFontMetricsF(font)
        p.setFont(font)
        rows = list(_text_rows(box))
        text_col = QColor(box.color.red(), box.color.green(), box.color.blue(), round(255 * alpha_mul))
        stroke_col = (
            QColor(14, 14, 18, round(235 * alpha_mul))
            if box.color.lightnessF() >= 0.45
            else QColor(255, 255, 255, round(235 * alpha_mul))
        )
        stroke_w = max(1.0, box.style.font_size * box.style.outline_percent / 100)

        outline_path = QPainterPath() if (draw_outline and box.style.outline) else None

        def _draw_lines(collect_path: QPainterPath | None, render: bool) -> None:
            if render:
                p.setPen(text_col)
            for text, origin, _, _, _, _ in rows:
                if text:
                    point = origin + QPointF(0, fm.ascent())
                    if collect_path is not None:
                        collect_path.addText(point, font, text)
                    if render:
                        p.drawText(point, text)

        if cursor is not None:
            caret = None
            for _, origin, height, offset, line, _layout in rows:
                start = line.textStart()
                end = start + line.textLength()
                if cursor.hasSelection():
                    lo = max(start, cursor.selectionStart() - offset)
                    hi = min(end, cursor.selectionEnd() - offset)
                    if hi > lo:
                        left = line.cursorToX(lo)[0]
                        right = line.cursorToX(hi)[0]
                        selection = QRectF(origin.x() + left, origin.y(), right - left, height)
                        p.fillRect(selection.normalized(), QColor(90, 110, 250, 140))
                elif start <= cursor.position() - offset <= end:
                    x = line.cursorToX(cursor.position() - offset)[0]
                    caret = origin + QPointF(x, 0)
            if caret is not None:
                p.setPen(QPen(text_col, 0))
                p.drawLine(caret, caret + QPointF(0, fm.height()))

        if box.style.shadow and draw_text:
            p.save()
            shift = max(1.0, box.style.font_size * 0.055)
            p.translate(shift, shift)
            original = text_col
            text_col = QColor(0, 0, 0, round(165 * alpha_mul))
            _draw_lines(None, True)
            text_col = original
            p.restore()
        if outline_path is not None:
            _draw_lines(outline_path, False)
            if not outline_path.isEmpty():
                p.setPen(QPen(stroke_col, stroke_w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.setBrush(Qt.NoBrush)
                p.drawPath(outline_path)
            if draw_text:
                _draw_lines(None, True)
        elif draw_text:
            _draw_lines(None, True)
    p.restore()



class CanvasTextEdit(QTextEdit):
    """Инлайн-редактор текста поверх холста (Enter — перенос, Ctrl+Enter — применить, Esc — отмена)."""

    committed = Signal()
    cancelled = Signal()
    content_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._visual_key: tuple | None = None
        self.setFrameShape(QTextEdit.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setAcceptRichText(False)
        self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(0.0)
        self.setObjectName("PhotoTextEditor")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.viewport().setAutoFillBackground(False)
        self.textChanged.connect(self.content_changed)
        if parent is not None:
            self.cursorPositionChanged.connect(parent.update)
            self.selectionChanged.connect(parent.update)

    def paintEvent(self, event):
        # The canvas draws glyphs, selection and caret in the export coordinate system.
        pass

    def apply_visuals(self, box: TextBox, scale: float) -> None:
        s = max(0.05, float(scale))
        px = max(6, round(box.style.font_size * s))
        alpha = round(255 * max(0.05, min(1.0, float(box.opacity))))
        col = box.color
        key = (
            px,
            box.style.font_family,
            box.style.bold,
            box.style.italic,
            box.style.align,
            col.red(),
            col.green(),
            col.blue(),
            alpha,
        )
        if key == self._visual_key:
            return
        self._visual_key = key
        was_blocked = self.blockSignals(True)
        try:
            font = box.style.make_font(px)
            self.setFont(font)
            doc = self.document()
            doc.setDefaultFont(font)
            opt = doc.defaultTextOption()
            opt.setAlignment(box.style.qt_alignment())
            doc.setDefaultTextOption(opt)
            text_col = QColor(col.red(), col.green(), col.blue(), alpha)
            pal = self.palette()
            pal.setColor(QPalette.Text, text_col)
            pal.setColor(QPalette.Highlight, QColor(theme.ACCENT))
            pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
            self.setPalette(pal)
            self.viewport().setPalette(pal)
        finally:
            self.blockSignals(was_blocked)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            e.accept()
            self.cancelled.emit()
            return
        if e.key() in (Qt.Key_Return, Qt.Key_Enter) and (e.modifiers() & Qt.ControlModifier):
            e.accept()
            self.committed.emit()
            return
        super().keyPressEvent(e)

