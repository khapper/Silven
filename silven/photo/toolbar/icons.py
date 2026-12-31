"""Векторные 16×16 иконки панели инструментов редактора фото."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient

from ... import theme
from ..draw import SHAPE_TOOLS


def make_draw_icon(kind: str, color: str = theme.TEXT) -> QIcon:
    """Чёткие векторные 16×16 иконки для видов рисования, фигур и текста."""
    pm = QPixmap(32, 32)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    col = QColor(color)
    pen = QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if kind == "highlighter":
        # Скошенный маркер со штрихом подсветки
        p.drawLine(QPointF(2.5, 13.5), QPointF(9.5, 13.5))
        body = QPainterPath()
        body.moveTo(4.2, 11.4)
        body.lineTo(11.4, 4.2)
        body.lineTo(13.6, 6.4)
        body.lineTo(6.4, 13.6)
        body.closeSubpath()
        p.drawPath(body)
        p.setBrush(col)
        p.drawPolygon([QPointF(3.2, 12.6), QPointF(4.2, 11.4), QPointF(6.4, 13.6), QPointF(2.6, 13.6)])
    elif kind == "soft_brush":
        # Мягкое размытое пятно с ореолом
        grad = QRadialGradient(QPointF(8.0, 8.0), 6.2)
        c_mid = QColor(col)
        c_mid.setAlpha(180)
        c_edge = QColor(col)
        c_edge.setAlpha(0)
        grad.setColorAt(0.0, col)
        grad.setColorAt(0.55, c_mid)
        grad.setColorAt(1.0, c_edge)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QPointF(8.0, 8.0), 6.2, 6.2)
    elif kind == "blur":
        # Концентрическая капля / фокусировка размытия
        p.drawEllipse(QPointF(8.0, 8.0), 5.6, 5.6)
        p.setPen(QPen(col, 1.1, Qt.DashLine))
        p.drawEllipse(QPointF(8.0, 8.0), 3.1, 3.1)
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawEllipse(QPointF(8.0, 8.0), 1.3, 1.3)
    elif kind == "pixelate":
        # Сетка 3×3 для мозаики / пикселизации
        for r in range(3):
            for c in range(3):
                if (r + c) % 2 == 0:
                    p.fillRect(QRectF(2.5 + c * 3.8, 2.5 + r * 3.8, 3.4, 3.4), col)
                else:
                    c_soft = QColor(col)
                    c_soft.setAlpha(95)
                    p.fillRect(QRectF(2.5 + c * 3.8, 2.5 + r * 3.8, 3.4, 3.4), c_soft)
    elif kind in ("arrow", "shape_arrow"):
        p.drawLine(QPointF(3.0, 13.0), QPointF(13.0, 3.0))
        p.drawLine(QPointF(7.2, 3.0), QPointF(13.0, 3.0))
        p.drawLine(QPointF(13.0, 3.0), QPointF(13.0, 8.8))
    elif kind in ("line", "shape_line"):
        p.drawLine(QPointF(2.6, 13.2), QPointF(13.4, 2.8))
    elif kind in ("rect", "shape_rect"):
        p.drawRoundedRect(QRectF(2.5, 3.2, 11.0, 9.6), 1.5, 1.5)
    elif kind in ("ellipse", "shape_ellipse"):
        p.drawEllipse(QRectF(2.5, 3.2, 11.0, 9.6))
    elif kind == "text":
        f = QFont("Segoe UI", 10)
        f.setBold(True)
        p.setFont(f)
        p.drawText(QRectF(0, 0, 16, 16), Qt.AlignCenter, "T")
    elif kind.startswith("align_"):
        mode = kind[6:]
        for y, w in ((4.0, 11.0), (8.0, 7.5), (12.0, 9.5)):
            if mode == "center":
                x = 8.0 - w * 0.5
            elif mode == "right":
                x = 13.5 - w
            else:
                x = 2.5
            p.drawLine(QPointF(x, y), QPointF(x + w, y))

    p.end()
    return QIcon(pm)



def _make_tool_icon(kind: str, color: str = theme.TEXT) -> QIcon:
    """Чёткие векторные 16×16 иконки в едином стиле вместо неоднозначных глифов шрифта."""
    if kind in ("highlighter", "soft_brush", "blur", "pixelate", "text", *SHAPE_TOOLS) or kind.startswith("align_"):
        return make_draw_icon(kind, color)
    pm = QPixmap(32, 32)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    col = QColor(color)
    pen = QPen(col, 1.45, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    if kind in ("undo", "redo"):
        if kind == "redo":
            p.translate(16, 0)
            p.scale(-1, 1)
        p.drawLine(2, 6, 6, 2)
        p.drawLine(2, 6, 6, 10)
        path = QPainterPath(QPointF(2, 6))
        path.lineTo(9, 6)
        path.quadTo(14, 6, 14, 11)
        path.lineTo(14, 13)
        p.drawPath(path)
    elif kind == "crop":
        p.drawLine(4, 1, 4, 12)
        p.drawLine(4, 12, 15, 12)
        p.drawLine(1, 4, 12, 4)
        p.drawLine(12, 4, 12, 15)
    elif kind == "close":
        p.drawLine(3, 3, 13, 13)
        p.drawLine(3, 13, 13, 3)
    elif kind == "save":
        p.drawRoundedRect(QRectF(2, 2, 12, 12), 1.5, 1.5)
        p.drawRect(QRectF(5, 2, 6, 4))
        p.drawRect(QRectF(5, 9, 6, 5))
    elif kind == "export":
        # Стрелка вверх из открытого лотка — экспорт копии с настройками
        p.drawLine(QPointF(8.0, 10.2), QPointF(8.0, 2.2))
        p.drawLine(QPointF(5.0, 5.2), QPointF(8.0, 2.2))
        p.drawLine(QPointF(11.0, 5.2), QPointF(8.0, 2.2))
        tray = QPainterPath(QPointF(2.5, 9.5))
        tray.lineTo(QPointF(2.5, 13.0))
        tray.lineTo(QPointF(13.5, 13.0))
        tray.lineTo(QPointF(13.5, 9.5))
        p.drawPath(tray)
    elif kind == "compare":
        # Разделённый пополам кадр «До / После»
        fill = QColor(col)
        fill.setAlpha(95)
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(2.2, 2.8, 11.6, 10.4), 1.8, 1.8)
        p.setClipPath(clip)
        p.fillRect(QRectF(2.0, 2.5, 6.0, 11.0), fill)
        p.restore()
        p.drawRoundedRect(QRectF(2.2, 2.8, 11.6, 10.4), 1.8, 1.8)
        p.drawLine(QPointF(8.0, 1.4), QPointF(8.0, 14.6))
    elif kind == "pan":
        # Стильная ладошка / рука для панорамирования холста
        path = QPainterPath()
        path.moveTo(4.0, 9.5)
        path.lineTo(4.0, 5.2)
        path.moveTo(6.5, 8.2)
        path.lineTo(6.5, 3.0)
        path.moveTo(9.0, 8.2)
        path.lineTo(9.0, 2.5)
        path.moveTo(11.5, 8.8)
        path.lineTo(11.5, 4.2)
        p.drawPath(path)
        palm = QPainterPath()
        palm.moveTo(3.8, 9.0)
        palm.lineTo(2.4, 7.6)
        palm.quadTo(1.7, 8.4, 2.7, 9.8)
        palm.lineTo(5.0, 13.0)
        palm.quadTo(6.2, 14.2, 8.5, 14.2)
        palm.quadTo(11.8, 14.2, 12.2, 10.6)
        palm.lineTo(12.2, 8.5)
        p.drawPath(palm)
    elif kind == "move":
        # 4-сторонняя стрелка перемещения слоя
        p.drawLine(QPointF(8.0, 2.2), QPointF(8.0, 13.8))
        p.drawLine(QPointF(2.2, 8.0), QPointF(13.8, 8.0))
        for pts in (
            ((6.1, 4.1), (8.0, 2.0), (9.9, 4.1)),
            ((6.1, 11.9), (8.0, 14.0), (9.9, 11.9)),
            ((4.1, 6.1), (2.0, 8.0), (4.1, 9.9)),
            ((11.9, 6.1), (14.0, 8.0), (11.9, 9.9)),
        ):
            path = QPainterPath()
            path.moveTo(*pts[0])
            path.lineTo(*pts[1])
            path.lineTo(*pts[2])
            p.drawPath(path)
    elif kind == "brush":
        # Диагональная кисточка
        p.drawLine(QPointF(5.5, 10.5), QPointF(13.0, 3.0))
        p.drawLine(QPointF(6.8, 11.8), QPointF(14.0, 4.6))
        tip = QPainterPath()
        tip.moveTo(5.4, 10.4)
        tip.quadTo(3.4, 10.8, 2.4, 13.4)
        tip.quadTo(5.2, 13.2, 6.8, 11.8)
        tip.closeSubpath()
        p.setBrush(col)
        p.drawPath(tip)
    elif kind in ("text_background", "text_outline", "text_shadow"):
        if kind == "text_background":
            p.setBrush(col)
            p.drawRoundedRect(QRectF(1, 2, 14, 12), 3, 3)
            p.setPen(QPen(QColor(theme.BG), 1.4))
            p.drawLine(QPointF(5, 11), QPointF(8, 5))
            p.drawLine(QPointF(8, 5), QPointF(11, 11))
            p.drawLine(QPointF(6, 9), QPointF(10, 9))
        elif kind == "text_shadow":
            sh = QColor(col)
            sh.setAlpha(105)
            p.setPen(QPen(sh, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(QPointF(6.6, 12.6), QPointF(9.6, 6.6))
            p.drawLine(QPointF(9.6, 6.6), QPointF(12.6, 12.6))
            p.drawLine(QPointF(7.6, 10.6), QPointF(11.6, 10.6))
            p.setPen(QPen(col, 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.drawLine(QPointF(4.2, 10.6), QPointF(7.2, 4.6))
            p.drawLine(QPointF(7.2, 4.6), QPointF(10.2, 10.6))
            p.drawLine(QPointF(5.2, 8.6), QPointF(9.2, 8.6))
        else:
            p.setPen(QPen(col, 1.1))
            p.drawLine(QPointF(5, 11), QPointF(8, 5))
            p.drawLine(QPointF(8, 5), QPointF(11, 11))
            p.drawLine(QPointF(6, 9), QPointF(10, 9))
    elif kind == "eraser":
        # Широкий двухсекционный брусок-ластик (резко отличается от кисти и пипетки)
        p.save()
        p.translate(8.0, 8.2)
        p.rotate(-35.0)
        top_half = QRectF(-3.6, -5.2, 7.2, 5.2)
        bot_half = QRectF(-3.6, 0.0, 7.2, 4.6)
        p.setBrush(col)
        p.drawRoundedRect(top_half, 1.2, 1.2)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(bot_half, 1.2, 1.2)
        p.restore()
        p.drawLine(QPointF(2.5, 13.6), QPointF(13.5, 13.6))
    elif kind == "restore":
        # Восстанавливающий ластик: брусок + акцентный плюсик возврата
        p.save()
        p.translate(6.8, 8.6)
        p.rotate(-35.0)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(-3.0, -4.4, 6.0, 4.4), 1.0, 1.0)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(-3.0, 0.0, 6.0, 3.8), 1.0, 1.0)
        p.restore()
        p.setPen(QPen(QColor("#30d158"), 1.8, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(12.2, 2.2), QPointF(12.2, 6.2))
        p.drawLine(QPointF(10.2, 4.2), QPointF(14.2, 4.2))
    elif kind == "magic_erase":
        p.drawLine(QPointF(2.5, 13.5), QPointF(10.5, 5.5))
        p.drawLine(QPointF(5.2, 10.8), QPointF(6.7, 12.3))
        for x, y, radius in ((11.6, 3.6, 2.2), (12.8, 10.5, 1.4), (5.1, 4.5, 1.1)):
            p.drawLine(QPointF(x - radius, y), QPointF(x + radius, y))
            p.drawLine(QPointF(x, y - radius), QPointF(x, y + radius))
    elif kind == "heal":
        p.translate(8, 8)
        p.rotate(-45)
        p.drawRoundedRect(QRectF(-7, -3.2, 14, 6.4), 3.0, 3.0)
        p.drawRect(QRectF(-2.2, -2.0, 4.4, 4.0))
        p.drawPoint(QPointF(-4.7, 0))
        p.drawPoint(QPointF(4.7, 0))
    elif kind in ("lasso", "magnetic_lasso"):
        loop = QPainterPath(QPointF(5.5, 10.5))
        loop.cubicTo(-2, 9.5, 2.5, 1.0, 9.2, 2.7)
        loop.cubicTo(16.0, 4.0, 13.3, 11.6, 5.5, 10.5)
        loop.cubicTo(2.0, 10.5, 3.0, 15.0, 7.7, 13.6)
        p.drawPath(loop)
        if kind == "magnetic_lasso":
            p.fillRect(QRectF(8.0, 1.0, 3.2, 3.2), col)
            p.fillRect(QRectF(10.4, 7.3, 3.2, 3.2), col)
    elif kind == "confirm":
        p.drawLine(QPointF(2.5, 8.3), QPointF(6.2, 12.0))
        p.drawLine(QPointF(6.2, 12.0), QPointF(13.7, 3.8))
    elif kind == "erase_outside":
        p.setPen(QPen(col, 1.1))
        p.drawRect(QRectF(1.5, 1.5, 13, 13))
        p.setBrush(col)
        p.drawEllipse(QRectF(5, 5, 6, 6))
    elif kind in ("delete_selection", "deselect"):
        p.setPen(QPen(col, 1.1, Qt.DashLine))
        p.drawRoundedRect(QRectF(2, 2, 11, 10), 2, 2)
        p.setPen(QPen(col, 1.8, Qt.SolidLine, Qt.RoundCap))
        if kind == "delete_selection":
            p.drawLine(QPointF(7.5, 13), QPointF(14, 13))
        else:
            p.drawLine(QPointF(2, 14), QPointF(14, 2))
    elif kind == "eyedropper":
        # Пипетка
        p.drawLine(QPointF(3.2, 12.8), QPointF(9.4, 6.6))
        p.drawLine(QPointF(4.8, 13.2), QPointF(10.6, 7.4))
        p.drawLine(QPointF(2.6, 13.4), QPointF(3.6, 12.4))
        p.drawLine(QPointF(8.4, 5.2), QPointF(11.0, 7.8))
        bulb = QPainterPath()
        bulb.moveTo(9.4, 6.2)
        bulb.lineTo(11.6, 3.8)
        bulb.quadTo(13.2, 2.2, 14.0, 3.2)
        bulb.quadTo(14.8, 4.2, 13.2, 5.8)
        bulb.lineTo(10.8, 7.6)
        p.setBrush(col)
        p.drawPath(bulb)
    elif kind == "trash":
        # Корзина удаления слоя 2 — чёткий векторный значок ведра
        p.drawLine(QPointF(3.2, 4.4), QPointF(12.8, 4.4))
        p.drawLine(QPointF(6.2, 2.4), QPointF(9.8, 2.4))
        p.drawLine(QPointF(6.2, 2.4), QPointF(5.8, 4.4))
        p.drawLine(QPointF(9.8, 2.4), QPointF(10.2, 4.4))
        body = QPainterPath()
        body.moveTo(4.3, 4.6)
        body.lineTo(5.1, 13.4)
        body.lineTo(10.9, 13.4)
        body.lineTo(11.7, 4.6)
        p.drawPath(body)
        p.drawLine(QPointF(6.8, 6.8), QPointF(6.9, 11.2))
        p.drawLine(QPointF(9.2, 6.8), QPointF(9.1, 11.2))
    elif kind == "shape_mode_outline":
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(2.8, 3.8, 10.4, 8.4), 1.8, 1.8)
    elif kind == "shape_mode_fill":
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(2.8, 3.8, 10.4, 8.4), 2.0, 2.0)
    elif kind == "shape_mode_both":
        fill = QColor(col)
        fill.setAlpha(115)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(2.8, 3.8, 10.4, 8.4), 1.8, 1.8)
    elif kind == "swap_colors":
        # Две стрелки обмена цветов (X)
        p.drawLine(QPointF(3.0, 5.2), QPointF(12.2, 5.2))
        p.drawLine(QPointF(9.8, 3.0), QPointF(12.2, 5.2))
        p.drawLine(QPointF(9.8, 7.4), QPointF(12.2, 5.2))
        p.drawLine(QPointF(13.0, 10.8), QPointF(3.8, 10.8))
        p.drawLine(QPointF(6.2, 8.6), QPointF(3.8, 10.8))
        p.drawLine(QPointF(6.2, 13.0), QPointF(3.8, 10.8))
    elif kind == "fill":
        # Наклонённое ведро заливки + капля краски
        p.save()
        p.translate(7.0, 8.0)
        p.rotate(-38.0)
        p.drawRoundedRect(QRectF(-3.8, -3.6, 7.4, 7.2), 1.3, 1.3)
        p.drawLine(QPointF(-3.8, -1.2), QPointF(3.6, -1.2))
        p.restore()
        drop = QPainterPath(QPointF(12.8, 8.0))
        drop.quadTo(14.8, 11.2, 12.8, 13.4)
        drop.quadTo(10.8, 11.2, 12.8, 8.0)
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        p.drawPath(drop)
    elif kind == "magic_recolor":
        # Капля цвета + магическая искра перекрашивания
        drop = QPainterPath(QPointF(6.4, 3.0))
        drop.quadTo(11.4, 8.6, 6.4, 13.6)
        drop.quadTo(1.4, 8.6, 6.4, 3.0)
        p.drawPath(drop)
        for x, y, radius in ((12.2, 4.0, 2.2), (12.8, 10.6, 1.4)):
            p.drawLine(QPointF(x - radius, y), QPointF(x + radius, y))
            p.drawLine(QPointF(x, y - radius), QPointF(x, y + radius))

    p.end()
    return QIcon(pm)

