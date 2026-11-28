"""Обновлённый столбчато-линейный график (NewBarChart) для новой главной панели.

Решает проблемы B1–B8 и C1–C3:
- сгруппированные столбцы Alyşlar (слева) и Satyşlar (справа), без перекрытия;
- закупки скрыты по умолчанию, чтобы крупные приходы не сплющивали продажи;
- линия прибыли Peýda поверх столбцов (с поддержкой отрицательных значений и нулевой линии);
- красивые деления оси Y (`nice_ticks`) + подпись единицы «TMT»;
- плавная анимация переходов по реальному dt (`QElapsedTimer`);
- плавающий tooltip рядом с курсором с продажами, прибылью И закупками;
- семантический зум колесом (с троттлингом 250 мс) + клик по столбцу + клавиатура.
"""

from __future__ import annotations

import math
import time as _time

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from app.ui import theme
from app.ui.dashboard.models import Bucket
from app.ui.widgets import money_str


def format_axis_val(val: float) -> str:
    sign = "−" if val < 0 else ""
    av = abs(val)
    if av >= 1_000_000:
        return f"{sign}{av / 1_000_000:.1f}M".replace(".0M", "M")
    if av >= 1_000:
        return f"{sign}{av / 1_000:.1f}K".replace(".0K", "K")
    if av >= 10:
        return f"{sign}{round(av)}"
    if av > 0:
        return f"{sign}{av:.1f}".rstrip("0").rstrip(".")
    return "0"


def nice_ticks(lo: float, hi: float, target: int = 5) -> list[float]:
    """Строит красивые деления оси Y с шагами 1, 2, 2.5, 5, 10 × 10^k."""
    lo_f = float(lo)
    hi_f = float(hi)
    if hi_f <= lo_f:
        hi_f = lo_f + 10.0
    raw_span = hi_f - lo_f
    raw_step = raw_span / max(1, target)
    exp = math.floor(math.log10(max(raw_step, 1e-9)))
    base = 10.0 ** exp
    norm = raw_step / base
    if norm <= 1.0:
        step = 1.0 * base
    elif norm <= 2.0:
        step = 2.0 * base
    elif norm <= 2.5:
        step = 2.5 * base
    elif norm <= 5.0:
        step = 5.0 * base
    else:
        step = 10.0 * base

    t_min = math.floor(lo_f / step) * step if lo_f < 0 else 0.0
    t_max = math.ceil(hi_f / step) * step
    ticks: list[float] = []
    cur = t_min
    guard = 0
    while cur <= t_max + step * 1e-6 and guard < 30:
        val = 0.0 if abs(cur) < step * 1e-6 else round(cur, 6)
        ticks.append(val)
        cur += step
        guard += 1
    if len(ticks) < 2:
        ticks = [0.0, max(5.0, step)]
    return ticks


def layout_bars(slot: float, series_count: int) -> tuple[float, float]:
    """Возвращает (bar_width, gap) для 1 или 2 видимых серий столбцов."""
    if series_count >= 2:
        bw = max(4.0, min(22.0, slot * 0.34))
        return bw, 2.0
    bw = max(5.0, min(38.0, slot * 0.58))
    return bw, 0.0


class NewBarChart(QWidget):
    """Сгруппированный столбчатый график + линия прибыли с плавным обновлением через set_data."""

    levelZoomRequested = Signal(int, float)
    panRequested = Signal(int)
    barClicked = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Satyş we peýda grafigi")
        self.setMinimumHeight(215)

        self._labels: list[str] = []
        self._buckets: list[Bucket] = []
        self._item_filter: str = "all"

        self._series_visible: dict[str, bool] = {
            "sales": True,
            "purchases": False,  # Скрыты по умолчанию (B2)
            "profit": True,
        }

        # Текущие и целевые массивы для плавной dt-анимации
        self._cur_sales: list[float] = []
        self._tgt_sales: list[float] = []
        self._cur_purchases: list[float] = []
        self._tgt_purchases: list[float] = []
        self._cur_profit: list[float] = []
        self._tgt_profit: list[float] = []

        self._cur_y_min = 0.0
        self._tgt_y_min = 0.0
        self._cur_y_max = 100.0
        self._tgt_y_max = 100.0
        self._scale_initialized = False

        self._can_zoom_in = True
        self._can_zoom_out = True
        self._hovered_idx = -1
        self._selected_idx = -1
        self._hover_pos = QPointF(0.0, 0.0)
        self._last_wheel_ts = 0.0

        self._drag_active = False
        self._drag_start_x = 0.0
        self._drag_offset_x = 0.0

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._tick_anim)
        self._elapsed = QElapsedTimer()

        # Переиспользуемые шрифты и кисти
        self._axis_font = QFont(self.font())
        self._axis_font.setPointSizeF(8.3)
        self._bold_axis_font = QFont(self._axis_font)
        self._bold_axis_font.setBold(True)
        self._popup_head_font = QFont(self.font())
        self._popup_head_font.setPointSizeF(8.7)
        self._popup_head_font.setBold(True)
        self._popup_body_font = QFont(self.font())
        self._popup_body_font.setPointSizeF(8.3)

    def set_zoom_bounds(self, can_zoom_in: bool, can_zoom_out: bool) -> None:
        self._can_zoom_in = bool(can_zoom_in)
        self._can_zoom_out = bool(can_zoom_out)

    def is_series_visible(self, name: str) -> bool:
        return bool(self._series_visible.get(name, False))

    def set_series_visible(self, name: str, visible: bool) -> None:
        if name not in self._series_visible:
            return
        if self._series_visible[name] == bool(visible):
            return
        self._series_visible[name] = bool(visible)
        self._recompute_y_targets()
        self._start_anim()

    def set_data(
        self,
        buckets: list[Bucket],
        labels: list[str],
        item_filter: str = "all",
        animate: bool = True,
    ) -> None:
        self._buckets = buckets
        self._labels = labels
        self._item_filter = item_filter
        n = len(labels)

        self._tgt_sales = [float(b.slice(item_filter).sales.eq_tmt) for b in buckets]
        self._tgt_purchases = [float(b.slice(item_filter).purchases.eq_tmt) for b in buckets]
        self._tgt_profit = [float(b.slice(item_filter).profit.eq_tmt) for b in buckets]

        if len(self._cur_sales) != n or not animate:
            self._cur_sales = list(self._tgt_sales)
            self._cur_purchases = list(self._tgt_purchases)
            self._cur_profit = list(self._tgt_profit)

        if self._hovered_idx >= n:
            self._hovered_idx = -1
        if self._selected_idx >= n:
            self._selected_idx = -1

        self._recompute_y_targets()
        if not animate or not self._scale_initialized:
            self._cur_y_min = self._tgt_y_min
            self._cur_y_max = self._tgt_y_max
            self._scale_initialized = True
            self._anim_timer.stop()
            self.update()
        else:
            self._start_anim()

    def _recompute_y_targets(self) -> None:
        vals_hi: list[float] = []
        vals_lo: list[float] = [0.0]
        if self._series_visible["sales"] and self._tgt_sales:
            vals_hi.append(max(self._tgt_sales))
        if self._series_visible["purchases"] and self._tgt_purchases:
            vals_hi.append(max(self._tgt_purchases))
        if self._series_visible["profit"] and self._tgt_profit:
            vals_hi.append(max(self._tgt_profit))
            vals_lo.append(min(self._tgt_profit))

        raw_hi = max(vals_hi, default=10.0)
        raw_lo = min(vals_lo, default=0.0)
        if raw_hi <= 0.0 and raw_lo >= 0.0:
            raw_hi = 10.0
        ticks = nice_ticks(raw_lo, max(raw_hi, 1.0), target=5)
        self._tgt_y_min = ticks[0]
        self._tgt_y_max = ticks[-1]

    def _start_anim(self) -> None:
        self._elapsed.start()
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def _tick_anim(self) -> None:
        dt = max(0.001, min(0.08, self._elapsed.restart() / 1000.0))
        a = 1.0 - math.exp(-18.0 * dt)
        done = True

        for cur_arr, tgt_arr in (
            (self._cur_sales, self._tgt_sales),
            (self._cur_purchases, self._tgt_purchases),
            (self._cur_profit, self._tgt_profit),
        ):
            for i in range(len(tgt_arr)):
                diff = tgt_arr[i] - cur_arr[i]
                if abs(diff) > 0.25:
                    cur_arr[i] += diff * a
                    done = False
                else:
                    cur_arr[i] = tgt_arr[i]

        for attr_c, attr_t in (("_cur_y_min", "_tgt_y_min"), ("_cur_y_max", "_tgt_y_max")):
            c_v = getattr(self, attr_c)
            t_v = getattr(self, attr_t)
            if abs(t_v - c_v) > max(0.25, abs(t_v) * 0.002):
                setattr(self, attr_c, c_v + (t_v - c_v) * a)
                done = False
            else:
                setattr(self, attr_c, t_v)

        if done:
            self._anim_timer.stop()
        self.update()

    def _geometry_box(self) -> tuple[int, int, int, int, int, int]:
        left, right, top, bottom = 56, 14, 26, 26
        w = max(20, self.width() - left - right)
        h = max(20, self.height() - top - bottom)
        return left, right, top, bottom, w, h

    def _index_at_x(self, pos_x: float) -> int:
        left, _r, _t, _b, w, _h = self._geometry_box()
        n = len(self._labels)
        if n <= 0 or pos_x < left or pos_x > left + w:
            return -1
        slot = w / n
        idx = int((pos_x - left) / slot)
        return idx if 0 <= idx < n else -1

    def wheelEvent(self, event) -> None:
        dy = event.angleDelta().y()
        if dy == 0:
            super().wheelEvent(event)
            return
        direction = 1 if dy > 0 else -1
        if (direction > 0 and not self._can_zoom_in) or (direction < 0 and not self._can_zoom_out):
            event.ignore()
            return
        now = _time.monotonic()
        if (now - self._last_wheel_ts) < 0.25:
            event.accept()
            return
        self._last_wheel_ts = now
        left, _r, _t, _b, w, _h = self._geometry_box()
        anchor_x = max(0.0, min(1.0, (event.position().x() - left) / max(1, w)))
        self.levelZoomRequested.emit(direction, anchor_x)
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_active = True
            self._drag_start_x = event.position().x()
            self._drag_offset_x = 0.0
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        self._hover_pos = pos
        if self._drag_active:
            self._drag_offset_x = pos.x() - self._drag_start_x
            if abs(self._drag_offset_x) > 8:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
            return

        new_idx = self._index_at_x(pos.x())
        if new_idx != self._hovered_idx:
            self._hovered_idx = new_idx
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if new_idx >= 0 else Qt.CursorShape.ArrowCursor
            )
        if new_idx >= 0:
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_active and event.button() == Qt.MouseButton.LeftButton:
            dx = event.position().x() - self._drag_start_x
            self._drag_active = False
            self._drag_offset_x = 0.0
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if abs(dx) >= 60:
                self.panRequested.emit(-1 if dx > 0 else 1)
            elif abs(dx) < 8:
                idx = self._index_at_x(event.position().x())
                if idx >= 0:
                    self._selected_idx = idx
                    self.barClicked.emit(idx)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.panRequested.emit(0)  # 0 = возврат к сегодняшнему дню
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def leaveEvent(self, event) -> None:
        self._drag_active = False
        self._drag_offset_x = 0.0
        if self._hovered_idx != -1:
            self._hovered_idx = -1
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def keyPressEvent(self, event) -> None:
        n = len(self._labels)
        if n <= 0:
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_Right:
            self._selected_idx = 0 if self._selected_idx < 0 else min(n - 1, self._selected_idx + 1)
            self._hovered_idx = self._selected_idx
            self.update()
            return
        if event.key() == Qt.Key.Key_Left:
            self._selected_idx = n - 1 if self._selected_idx < 0 else max(0, self._selected_idx - 1)
            self._hovered_idx = self._selected_idx
            self.update()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and 0 <= self._selected_idx < n:
            self.barClicked.emit(self._selected_idx)
            return
        super().keyPressEvent(event)

    def _val_to_y(self, val: float, top: int, h: int, y_min: float, y_span: float) -> float:
        return top + h - ((val - y_min) / y_span) * h

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        left, _right, top, _bottom, w, h = self._geometry_box()

        y_min = self._cur_y_min
        y_max = max(y_min + 1.0, self._cur_y_max)
        y_span = y_max - y_min
        ticks = nice_ticks(y_min, y_max, target=5)

        self._draw_grid(p, left, top, w, h, y_min, y_span, ticks)

        n = len(self._labels)
        has_any_data = any(
            abs(v) > 1e-6
            for arr, key in (
                (self._tgt_sales, "sales"),
                (self._tgt_purchases, "purchases"),
                (self._tgt_profit, "profit"),
            )
            if self._series_visible[key]
            for v in arr
        )

        if n == 0 or not has_any_data:
            self._draw_empty(p, left, top, w, h)
            p.end()
            return

        slot = w / n
        shift_x = max(-45.0, min(45.0, self._drag_offset_x * 0.35)) if self._drag_active else 0.0

        p.save()
        p.setClipRect(QRectF(left, top, w, h + 1))
        self._draw_bars(p, left, top, h, slot, y_min, y_span, shift_x)
        if self._series_visible["profit"]:
            self._draw_profit_line(p, left, top, h, slot, y_min, y_span, shift_x)
        p.restore()

        self._draw_x_labels(p, left, top, w, h, slot, shift_x)

        active_idx = self._hovered_idx
        if 0 <= active_idx < n and not self._drag_active:
            self._draw_tooltip(p, left, top, w, h, slot, active_idx)

        p.end()

    def _draw_grid(
        self,
        p: QPainter,
        left: int,
        top: int,
        w: int,
        h: int,
        y_min: float,
        y_span: float,
        ticks: list[float],
    ) -> None:
        p.setFont(self._axis_font)
        # Подпись единицы «TMT» над осью Y
        p.setPen(QColor(theme.MUTED))
        p.drawText(
            QRectF(0, 4, left - 8, 16),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "TMT",
        )

        for t_val in ticks:
            y = self._val_to_y(t_val, top, h, y_min, y_span)
            if y < top - 4 or y > top + h + 4:
                continue
            is_zero = abs(t_val) < 1e-6
            pen = (
                QPen(QColor(theme.BORDER_STRONG), 1.2, Qt.PenStyle.SolidLine)
                if is_zero
                else QPen(QColor(theme.BORDER), 1.0, Qt.PenStyle.DashLine)
            )
            p.setPen(pen)
            p.drawLine(left, round(y), left + w, round(y))
            p.setPen(QColor(theme.MUTED))
            p.drawText(
                QRectF(0, y - 8, left - 8, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                format_axis_val(t_val),
            )

    def _draw_bars(
        self,
        p: QPainter,
        left: int,
        top: int,
        h: int,
        slot: float,
        y_min: float,
        y_span: float,
        shift_x: float,
    ) -> None:
        show_pur = self._series_visible["purchases"]
        show_sal = self._series_visible["sales"]
        bar_series = int(show_pur) + int(show_sal)
        bw, gap = layout_bars(slot, bar_series)
        y_zero = self._val_to_y(0.0, top, h, y_min, y_span)

        n = len(self._labels)
        for i in range(n):
            cx = left + (i + 0.5) * slot + shift_x
            is_hov = i == self._hovered_idx

            if is_hov:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(245, 138, 46, 22))
                p.drawRoundedRect(QRectF(cx - slot / 2 + 2, top, max(4.0, slot - 4), h), 6, 6)

            if bar_series == 0:
                continue

            if show_pur and show_sal:
                pur_x = cx - gap / 2.0 - bw
                sal_x = cx + gap / 2.0
            else:
                pur_x = cx - bw / 2.0
                sal_x = cx - bw / 2.0

            if show_pur and i < len(self._cur_purchases):
                val = self._cur_purchases[i]
                if val > 0.0:
                    raw_bh = (val / y_span) * h
                    bh = max(2.0, raw_bh)
                    rect = QRectF(pur_x, y_zero - bh, bw, bh)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(theme.PURCHASES))
                    p.drawRoundedRect(rect, 3.5, 3.5)

            if show_sal and i < len(self._cur_sales):
                val = self._cur_sales[i]
                if val > 0.0:
                    raw_bh = (val / y_span) * h
                    bh = max(2.0, raw_bh)
                    rect = QRectF(sal_x, y_zero - bh, bw, bh)
                    p.setPen(QPen(QColor(theme.NAVY), 1.3) if is_hov else Qt.PenStyle.NoPen)
                    p.setBrush(QColor(theme.SALES))
                    p.drawRoundedRect(rect, 3.5, 3.5)

    def _draw_profit_line(
        self,
        p: QPainter,
        left: int,
        top: int,
        h: int,
        slot: float,
        y_min: float,
        y_span: float,
        shift_x: float,
    ) -> None:
        n = len(self._cur_profit)
        if n == 0:
            return
        pts: list[tuple[QPointF, float]] = []
        for i in range(n):
            cx = left + (i + 0.5) * slot + shift_x
            val = self._cur_profit[i]
            cy = self._val_to_y(val, top, h, y_min, y_span)
            pts.append((QPointF(cx, cy), val))

        if len(pts) >= 2:
            path = QPainterPath()
            path.moveTo(pts[0][0])
            for pt, _ in pts[1:]:
                path.lineTo(pt)
            pen = QPen(
                QColor(theme.PROFIT),
                2.1,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        for i, (pt, val) in enumerate(pts):
            is_hov = i == self._hovered_idx
            if abs(val) < 1e-6 and not is_hov:
                continue
            r = 4.2 if is_hov else 3.0
            fill = QColor(theme.DANGER if val < 0 else theme.PROFIT)
            p.setPen(QPen(QColor(theme.WHITE), 1.5))
            p.setBrush(fill)
            p.drawEllipse(pt, r, r)

    def _draw_x_labels(
        self,
        p: QPainter,
        left: int,
        top: int,
        w: int,
        h: int,
        slot: float,
        shift_x: float,
    ) -> None:
        n = len(self._labels)
        step = 1 if n <= 14 else (2 if n <= 24 else 3)
        p.save()
        p.setClipRect(QRectF(left - 16, top + h, w + 32, 26))
        for i, lbl in enumerate(self._labels):
            cx = left + (i + 0.5) * slot + shift_x
            is_hov = i == self._hovered_idx
            if i % step == 0 or is_hov:
                p.setFont(self._bold_axis_font if is_hov else self._axis_font)
                p.setPen(QColor(theme.NAVY if is_hov else theme.MUTED))
                p.drawText(
                    QRectF(cx - max(slot, 38) / 2, top + h + 5, max(slot, 38), 16),
                    Qt.AlignmentFlag.AlignCenter,
                    lbl,
                )
        p.restore()

    def _draw_empty(self, p: QPainter, left: int, top: int, w: int, h: int) -> None:
        p.setFont(self._popup_body_font)
        p.setPen(QColor(theme.MUTED))
        p.drawText(
            QRectF(left, top, w, h),
            Qt.AlignmentFlag.AlignCenter,
            "Bu döwürde satyş bolmady",
        )

    def _draw_tooltip(
        self,
        p: QPainter,
        left: int,
        top: int,
        w: int,
        h: int,
        slot: float,
        idx: int,
    ) -> None:
        if idx >= len(self._buckets):
            return
        b = self._buckets[idx]
        sl = b.slice(self._item_filter)

        title_line = f"{b.title}  •  Çekler: {sl.receipts_count}"
        sal_line = f"Satyş: ${money_str(sl.sales.usd)}  |  {money_str(sl.sales.tmt)} TMT"
        prof_line = f"Peýda: ${money_str(sl.profit.usd)}  |  {money_str(sl.profit.tmt)} TMT"
        pur_line = f"Alyş:  ${money_str(sl.purchases.usd)}  |  {money_str(sl.purchases.tmt)} TMT"

        show_pur_row = sl.purchases.eq_tmt > 0 or self._series_visible["purchases"]
        popup_w = min(float(w), 310.0)
        popup_h = 78.0 if show_pur_row else 60.0

        cx = left + (idx + 0.5) * slot
        px = cx + 14.0
        if px + popup_w > left + w:
            px = cx - popup_w - 14.0
        px = max(float(left + 2), min(px, float(left + w) - popup_w - 2.0))

        py = max(float(top + 4), min(self._hover_pos.y() - popup_h / 2.0, float(top + h) - popup_h - 4.0))

        box = QRectF(px, py, popup_w, popup_h)
        p.setPen(QPen(QColor(theme.SALES), 1.3))
        p.setBrush(QColor(theme.NAVY))
        p.drawRoundedRect(box, 9, 9)

        p.setFont(self._popup_head_font)
        p.setPen(QColor("#FFE6CC"))
        p.drawText(
            QRectF(px + 10, py + 5, popup_w - 20, 16),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title_line,
        )

        p.setFont(self._popup_body_font)
        p.setPen(QColor(theme.WHITE))
        p.drawText(
            QRectF(px + 10, py + 23, popup_w - 20, 16),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            sal_line,
        )

        p.setPen(QColor("#6EE7B7" if sl.profit.eq_tmt >= 0 else "#FCA5A5"))
        p.drawText(
            QRectF(px + 10, py + 40, popup_w - 20, 16),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            prof_line,
        )

        if show_pur_row:
            p.setPen(QColor("#93C5FD"))
            p.drawText(
                QRectF(px + 10, py + 57, popup_w - 20, 16),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                pur_line,
            )
