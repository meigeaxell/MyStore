"""Календарная тепловая карта месяца (CalendarHeatmap) для новой главной панели."""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from app.services.dashboard_service import heat_levels
from app.ui import theme
from app.ui.dashboard.models import ZERO, Bucket
from app.ui.dashboard.timescale import WEEKDAY_SHORT
from app.ui.dashboard.widgets.bar_chart import format_axis_val
from app.ui.widgets import money_str


class CalendarHeatmap(QWidget):
    """Сетка 7×(5..6) дней месяца с квантильной тепловой шкалой HEAT0..4."""

    daySelected = Signal(object)  # date

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Aýlyk satyş kalendary")
        self.setMinimumHeight(215)

        self._year = date.today().year
        self._month = date.today().month
        self._buckets: list[Bucket] = []
        self._levels: list[int] = []
        self._values: list[Decimal] = []
        self._item_filter = "all"
        self._metric = "revenue"
        self._today = date.today()
        self._hovered_day_idx = -1
        self._focused_day_idx = -1
        self._cell_rects: list[QRectF] = []

        self._hdr_font = QFont(self.font())
        self._hdr_font.setPointSizeF(8.2)
        self._hdr_font.setBold(True)
        self._day_font = QFont(self.font())
        self._day_font.setPointSizeF(8.6)
        self._day_font.setBold(True)
        self._val_font = QFont(self.font())
        self._val_font.setPointSizeF(9.0)
        self._val_font.setWeight(QFont.Weight.DemiBold)
        self._legend_font = QFont(self.font())
        self._legend_font.setPointSizeF(8.0)

    def set_data(
        self,
        year: int,
        month: int,
        buckets: list[Bucket],
        item_filter: str = "all",
        metric: str = "revenue",
        today: date | None = None,
    ) -> None:
        self._year = year
        self._month = month
        self._buckets = buckets
        self._item_filter = item_filter
        self._metric = metric
        self._today = today or date.today()
        self._values = [
            b.slice(item_filter).profit.eq_tmt if metric == "profit" else b.slice(item_filter).sales.eq_tmt
            for b in buckets
        ]
        self._levels = heat_levels(self._values)
        self._hovered_day_idx = -1
        if self._focused_day_idx >= len(buckets):
            self._focused_day_idx = -1
        self.update()

    def _compute_cells(self) -> tuple[int, list[QRectF]]:
        first_wd, days_in_month = calendar.monthrange(self._year, self._month)
        rows = (first_wd + days_in_month + 6) // 7
        header_h = 20.0
        legend_h = 22.0
        gap = 5.0
        avail_w = max(70.0, float(self.width()) - 4.0)
        avail_h = max(80.0, float(self.height()) - header_h - legend_h - 4.0)
        cell_w = (avail_w - gap * 6.0) / 7.0
        cell_h = (avail_h - gap * max(0, rows - 1)) / max(1, rows)

        rects: list[QRectF] = []
        for d_idx in range(days_in_month):
            pos = first_wd + d_idx
            r = pos // 7
            c = pos % 7
            x = 2.0 + c * (cell_w + gap)
            y = header_h + r * (cell_h + gap)
            rects.append(QRectF(x, y, cell_w, cell_h))
        return rows, rects

    def _day_index_at(self, pos_x: float, pos_y: float) -> int:
        for i, rc in enumerate(self._cell_rects):
            if rc.contains(pos_x, pos_y):
                return i
        return -1

    def _is_clickable_day(self, day_idx: int) -> bool:
        if day_idx < 0 or day_idx >= len(self._buckets):
            return False
        d = date(self._year, self._month, day_idx + 1)
        if d > self._today:
            return False
        sl = self._buckets[day_idx].slice(self._item_filter)
        return sl.sales.eq_tmt > ZERO or sl.profit.eq_tmt != ZERO or sl.purchases.eq_tmt > ZERO

    def mouseMoveEvent(self, event) -> None:
        idx = self._day_index_at(event.position().x(), event.position().y())
        if idx != self._hovered_day_idx:
            self._hovered_day_idx = idx
            clickable = self._is_clickable_day(idx)
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor
            )
            if 0 <= idx < len(self._buckets):
                b = self._buckets[idx]
                sl = b.slice(self._item_filter)
                tip = (
                    f"<b>{b.title}</b> • Çekler: {sl.receipts_count}<br>"
                    f"Satyş: ${money_str(sl.sales.usd)} | {money_str(sl.sales.tmt)} TMT<br>"
                    f"Peýda: ${money_str(sl.profit.usd)} | {money_str(sl.profit.tmt)} TMT"
                )
                if sl.purchases.eq_tmt > ZERO:
                    tip += f"<br>Alyş: ${money_str(sl.purchases.usd)} | {money_str(sl.purchases.tmt)} TMT"
                QToolTip.showText(event.globalPosition().toPoint(), tip, self)
            else:
                QToolTip.hideText()
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._day_index_at(event.position().x(), event.position().y())
            if self._is_clickable_day(idx):
                self._focused_day_idx = idx
                self.daySelected.emit(date(self._year, self._month, idx + 1))
                event.accept()
                return
        super().mousePressEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hovered_day_idx != -1:
            self._hovered_day_idx = -1
            self.setCursor(Qt.CursorShape.ArrowCursor)
            QToolTip.hideText()
            self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:
        n = len(self._buckets)
        if n <= 0:
            super().keyPressEvent(event)
            return
        cur = max(self._focused_day_idx, 0)
        key = event.key()
        if key == Qt.Key.Key_Right:
            self._focused_day_idx = min(n - 1, cur + 1)
            self.update()
            return
        if key == Qt.Key.Key_Left:
            self._focused_day_idx = max(0, cur - 1)
            self.update()
            return
        if key == Qt.Key.Key_Down:
            self._focused_day_idx = min(n - 1, cur + 7)
            self.update()
            return
        if key == Qt.Key.Key_Up:
            self._focused_day_idx = max(0, cur - 7)
            self.update()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._is_clickable_day(self._focused_day_idx):
            self.daySelected.emit(date(self._year, self._month, self._focused_day_idx + 1))
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        _rows, rects = self._compute_cells()
        self._cell_rects = rects
        gap = 5.0
        avail_w = max(70.0, float(self.width()) - 4.0)
        cell_w = (avail_w - gap * 6.0) / 7.0

        # Заголовки дней недели (Пн..Вс)
        p.setFont(self._hdr_font)
        p.setPen(QColor(theme.MUTED))
        for c, wd in enumerate(WEEKDAY_SHORT):
            x = 2.0 + c * (cell_w + gap)
            p.drawText(QRectF(x, 0.0, cell_w, 18.0), Qt.AlignmentFlag.AlignCenter, wd)

        # Ячейки дней
        has_any_nonzero = any(v > ZERO for v in self._values)
        for i, rc in enumerate(rects):
            d_obj = date(self._year, self._month, i + 1)
            is_future = d_obj > self._today
            is_today = d_obj == self._today
            is_hov = i == self._hovered_day_idx
            is_foc = i == self._focused_day_idx
            lvl = self._levels[i] if i < len(self._levels) else 0
            val = self._values[i] if i < len(self._values) else ZERO

            bg = QColor(theme.HEAT_SCALE[max(0, min(4, lvl))])
            p.save()
            if is_future:
                p.setOpacity(0.45)

            if is_today:
                p.setPen(QPen(QColor(theme.NAVY), 2.0))
            elif is_hov or is_foc:
                p.setPen(QPen(QColor(theme.SALES_TEXT), 1.6))
            else:
                p.setPen(QPen(QColor(theme.BORDER), 0.8))
            p.setBrush(bg)
            p.drawRoundedRect(rc, 6.0, 6.0)

            day_fg = QColor(theme.WHITE if lvl == 4 else theme.TEXT)
            p.setFont(self._day_font)
            p.setPen(day_fg)
            p.drawText(
                rc.adjusted(6.0, 3.0, -4.0, -4.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                str(i + 1),
            )

            # Компактная сумма внутри ячейки при достаточной ширине и высоте
            if lvl >= 1 and rc.width() >= 60.0 and rc.height() >= 30.0 and val > ZERO:
                p.setFont(self._val_font)
                val_fg = QColor(theme.WHITE if lvl == 4 else theme.SALES_TEXT)
                p.setPen(val_fg)
                p.drawText(
                    rc.adjusted(4.0, 4.0, -6.0, -3.0),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom,
                    format_axis_val(float(val)),
                )
            p.restore()

        # Нижняя легенда «Az ... Köp» (или пустое состояние)
        ly = float(self.height()) - 18.0
        p.setFont(self._legend_font)
        if not has_any_nonzero:
            p.setPen(QColor(theme.MUTED))
            p.drawText(
                QRectF(4.0, ly, float(self.width()) - 8.0, 16.0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                "Bu aýda satyş bolmady",
            )
        else:
            p.setPen(QColor(theme.MUTED))
            right_x = float(self.width()) - 4.0
            p.drawText(
                QRectF(right_x - 32.0, ly, 32.0, 16.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                "Köp",
            )
            sq_x = right_x - 36.0 - 5 * 15.0
            for idx_c, hex_c in enumerate(theme.HEAT_SCALE):
                p.setPen(QPen(QColor(theme.BORDER), 0.7))
                p.setBrush(QColor(hex_c))
                p.drawRoundedRect(QRectF(sq_x + idx_c * 15.0, ly + 2.0, 12.0, 12.0), 3.0, 3.0)
            p.setPen(QColor(theme.MUTED))
            p.drawText(
                QRectF(sq_x - 34.0, ly, 30.0, 16.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                "Az",
            )

        p.end()
