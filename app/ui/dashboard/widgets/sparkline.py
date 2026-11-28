"""Компактный 14-дневный мини-график (Sparkline) для KPI-карточек."""

from __future__ import annotations

from decimal import Decimal

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from app.ui import theme


class Sparkline(QWidget):
    """Отрисовывает гладкую линию тренда (96×28 px) без осей."""

    def __init__(self, color: str = theme.SALES, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._points: list[float] = []
        self._color = QColor(color)
        self.setFixedSize(96, 28)

    def set_points(self, points: list[Decimal] | list[float], color: str | None = None) -> None:
        self._points = [float(v) for v in points]
        if color is not None:
            self._color = QColor(color)
        self.setVisible(len(self._points) >= 2)
        self.update()

    def paintEvent(self, _event) -> None:
        if len(self._points) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        pad_x, pad_y = 3.0, 4.0
        usable_w = max(1.0, w - 2.0 * pad_x)
        usable_h = max(1.0, h - 2.0 * pad_y)

        lo = min(self._points)
        hi = max(self._points)
        span = hi - lo

        n = len(self._points)
        coords: list[QPointF] = []
        for i, val in enumerate(self._points):
            x = pad_x + (usable_w * i) / (n - 1)
            norm = 0.5 if span <= 1e-9 else (val - lo) / span
            y = pad_y + usable_h * (1.0 - norm)
            coords.append(QPointF(x, y))

        line_path = QPainterPath()
        line_path.moveTo(coords[0])
        for pt in coords[1:]:
            line_path.lineTo(pt)

        area_path = QPainterPath(line_path)
        area_path.lineTo(coords[-1].x(), h - pad_y + 2.0)
        area_path.lineTo(coords[0].x(), h - pad_y + 2.0)
        area_path.closeSubpath()

        grad = QLinearGradient(0.0, pad_y, 0.0, h)
        c_top = QColor(self._color)
        c_top.setAlpha(52)
        c_bot = QColor(self._color)
        c_bot.setAlpha(4)
        grad.setColorAt(0.0, c_top)
        grad.setColorAt(1.0, c_bot)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawPath(area_path)

        pen = QPen(self._color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(line_path)

        # Конечная точка
        last = coords[-1]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawEllipse(last, 2.5, 2.5)
        p.end()
