"""Единое состояние (DashboardState) новой главной панели."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QObject, Signal

from app.ui.dashboard.timescale import CHART_ITEM_FILTERS, TIMELINE_ORDER, shift_focus, zoom_level


class DashboardState(QObject):
    """Единственный источник истины для периода, фильтра и режима отображения."""

    dataNeeded = Signal()
    viewChanged = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.level: str = "day"
        self.focus_date: date = date.today()
        self.item_filter: str = "all"
        self.metric: str = "revenue"  # "revenue" | "profit"
        self.chart_view: str = "calendar"  # "calendar" | "bars" (актуально для level == "day")

    def set_period(self, level: str, focus_date: date) -> None:
        lvl = level if level in TIMELINE_ORDER else self.level
        today = date.today()
        fd = min(focus_date, today)
        if lvl != self.level or fd != self.focus_date:
            self.level = lvl
            self.focus_date = fd
            self.dataNeeded.emit()

    def pan(self, delta: int) -> None:
        new_fd = shift_focus(self.level, self.focus_date, delta)
        if new_fd != self.focus_date:
            self.focus_date = new_fd
            self.dataNeeded.emit()

    def zoom(self, delta: int, target_date: date | None = None) -> None:
        new_lvl = zoom_level(self.level, delta)
        new_fd = min(target_date or self.focus_date, date.today())
        if new_lvl != self.level or new_fd != self.focus_date:
            self.level = new_lvl
            self.focus_date = new_fd
            self.dataNeeded.emit()

    def reset_today(self) -> None:
        today = date.today()
        if self.focus_date != today:
            self.focus_date = today
            self.dataNeeded.emit()

    def set_item_filter(self, item_filter: str) -> None:
        valid = {k for k, _ in CHART_ITEM_FILTERS}
        if item_filter in valid and item_filter != self.item_filter:
            self.item_filter = item_filter
            self.viewChanged.emit()

    def set_metric(self, metric: str) -> None:
        if metric in ("revenue", "profit") and metric != self.metric:
            self.metric = metric
            self.viewChanged.emit()

    def set_chart_view(self, chart_view: str) -> None:
        if chart_view in ("calendar", "bars") and chart_view != self.chart_view:
            self.chart_view = chart_view
            self.viewChanged.emit()
