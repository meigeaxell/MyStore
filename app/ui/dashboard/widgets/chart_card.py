"""Карточка графика и календарной тепловой карты (ChartCard) с интуитивным переключением таймлайнов."""

from __future__ import annotations

from datetime import date, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QStackedWidget,
    QWidget,
)

from app.ui import theme
from app.ui.dashboard.models import DashboardData, Money
from app.ui.dashboard.state import DashboardState
from app.ui.dashboard.timescale import (
    CHART_ITEM_FILTERS,
    MONTH_NAMES_FULL,
    TIMELINE_ORDER,
    shift_month,
)
from app.ui.dashboard.widgets.bar_chart import NewBarChart
from app.ui.dashboard.widgets.calendar_heatmap import CalendarHeatmap
from app.ui.report_widgets import SegmentedBar
from app.ui.widgets import Card, money_str

_LEVEL_LABELS = ("Ýyl", "Aý", "Hepde", "Gün", "Sagat")  # соответствует TIMELINE_ORDER = ("year", "month", "week", "day", "hour")


def _make_chip(text: str, checkable: bool = True, width: int | None = None) -> QPushButton:
    btn = QPushButton(text)
    btn.setObjectName("chip")
    btn.setCheckable(checkable)
    btn.setAutoDefault(False)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if width is not None:
        btn.setFixedWidth(width)
    return btn


class ChartCard(Card):
    """Обёртка над CalendarHeatmap и NewBarChart с простым и мгновенным переключением масштаба."""

    def __init__(self, state: DashboardState, parent: QWidget | None = None) -> None:
        super().__init__(margins=(16, 12, 16, 12), spacing=8)
        if parent is not None:
            self.setParent(parent)
        self._state = state
        self._data: DashboardData | None = None

        # 1. Верхняя панель: кликабельный выбор периода слева + SegmentedBar масштабов справа (без ◀ − + ▶)
        head = QHBoxLayout()
        head.setSpacing(8)

        self._period_btn = QPushButton("Günler boýunça ▾")
        self._period_btn.setAutoDefault(False)
        self._period_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._period_btn.setToolTip("Döwri (aý / gün / ýyl) çalt saýlamak üçin basyň")
        self._period_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; color: {theme.NAVY}; border: 1px solid transparent; "
            "border-radius: 8px; padding: 4px 10px; font-size: 11.2pt; font-weight: 800; text-align: left; }"
            f"QPushButton:hover {{ background: {theme.SURFACE_SUBTLE}; border-color: {theme.BORDER}; }}"
        )
        self._period_btn.clicked.connect(self._open_period_menu)
        head.addWidget(self._period_btn)

        self._today_btn = _make_chip("Şu gün", checkable=False)
        self._today_btn.setToolTip("Häzirki döwre gaýtar")
        self._today_btn.clicked.connect(self._state.reset_today)
        self._today_btn.setVisible(False)
        head.addWidget(self._today_btn)

        head.addStretch(1)

        # Прямой переключатель масштабов в 1 клик (Ýyl | Aý | Hepde | Gün | Sagat)
        self._scale_bar = SegmentedBar(list(_LEVEL_LABELS), self)
        self._scale_bar.currentChanged.connect(self._on_scale_bar_changed)
        head.addWidget(self._scale_bar)
        self.body.addLayout(head)

        # 2. Компактная строка: вид (Kalendar | Sütünler) + метрика слева, фильтр (Ählisi / IMEI / Ştuk) справа
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(5)

        self._view_group = QButtonGroup(self)
        self._cal_btn = _make_chip("Kalendar")
        self._bar_btn = _make_chip("Sütünler")
        self._cal_btn.setToolTip("Aýlyk ýylylyk kartasy")
        self._bar_btn.setToolTip("Sütün we peýda grafigi")
        self._view_group.addButton(self._cal_btn)
        self._view_group.addButton(self._bar_btn)
        self._cal_btn.clicked.connect(lambda: self._state.set_chart_view("calendar"))
        self._bar_btn.clicked.connect(lambda: self._state.set_chart_view("bars"))
        ctrl_row.addWidget(self._cal_btn)
        ctrl_row.addWidget(self._bar_btn)

        self._metric_sep = self._vsep()
        ctrl_row.addWidget(self._metric_sep)
        self._metric_group = QButtonGroup(self)
        self._rev_btn = _make_chip("Satyş")
        self._prof_btn = _make_chip("Peýda")
        self._metric_group.addButton(self._rev_btn)
        self._metric_group.addButton(self._prof_btn)
        self._rev_btn.clicked.connect(lambda: self._state.set_metric("revenue"))
        self._prof_btn.clicked.connect(lambda: self._state.set_metric("profit"))
        ctrl_row.addWidget(self._rev_btn)
        ctrl_row.addWidget(self._prof_btn)

        ctrl_row.addStretch(1)

        self._filter_group = QButtonGroup(self)
        self._filter_btns: dict[str, QPushButton] = {}
        for key, label in CHART_ITEM_FILTERS:
            btn = _make_chip(label)
            btn.clicked.connect(lambda _=False, k=key: self._state.set_item_filter(k))
            self._filter_group.addButton(btn)
            self._filter_btns[key] = btn
            ctrl_row.addWidget(btn)

        self.body.addLayout(ctrl_row)

        # 3. Кликабельная легенда серий (для режима столбцов)
        self._legend_widget = QWidget()
        leg_row = QHBoxLayout(self._legend_widget)
        leg_row.setContentsMargins(0, 0, 0, 0)
        leg_row.setSpacing(8)

        self._series_btns: dict[str, QPushButton] = {}
        for key, label, color, checked in (
            ("sales", "Satyşlar", theme.SALES, True),
            ("profit", "Peýda", theme.PROFIT, True),
            ("purchases", "Alyşlar", theme.PURCHASES, False),
        ):
            sb = QPushButton(f"● {label}")
            sb.setCheckable(True)
            sb.setChecked(checked)
            sb.setAutoDefault(False)
            sb.setCursor(Qt.CursorShape.PointingHandCursor)
            sb.setToolTip(f"Grafikde «{label}» görkez / gizle")
            sb.toggled.connect(lambda on, k=key: self._on_series_toggled(k, on))
            self._series_btns[key] = sb
            leg_row.addWidget(sb)

        leg_row.addStretch(1)
        self._legend_totals = QLabel("")
        self._legend_totals.setObjectName("mutedText")
        leg_row.addWidget(self._legend_totals)
        self.body.addWidget(self._legend_widget)

        # 4. Стек: календарь и график столбцов
        self._stack = QStackedWidget()
        self.heatmap = CalendarHeatmap(self)
        self.bar_chart = NewBarChart(self)
        self._stack.addWidget(self.heatmap)
        self._stack.addWidget(self.bar_chart)
        self.body.addWidget(self._stack, 1)

        # Связи виджетов -> DashboardState
        self.heatmap.daySelected.connect(lambda d: self._state.set_period("hour", d))
        self.bar_chart.levelZoomRequested.connect(self._on_chart_zoom)
        self.bar_chart.panRequested.connect(self._on_chart_pan)
        self.bar_chart.barClicked.connect(self._on_bar_clicked)

        self._style_series_buttons()

    @staticmethod
    def _vsep() -> QFrame:
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFixedHeight(18)
        return sep

    def _on_scale_bar_changed(self, idx: int) -> None:
        if 0 <= idx < len(TIMELINE_ORDER):
            lvl = TIMELINE_ORDER[idx]
            if lvl != self._state.level:
                self._state.set_period(lvl, self._state.focus_date)

    def _open_period_menu(self) -> None:
        menu = QMenu(self)
        today = date.today()
        lvl = self._state.level

        act_now = menu.addAction("Şu gün / häzirki döwür")
        act_now.triggered.connect(self._state.reset_today)
        menu.addSeparator()

        if lvl == "day":
            # Последние 12 месяцев
            for back in range(12):
                y, m = shift_month(today.year, today.month, -back)
                d = date(y, m, min(today.day, 28))
                lbl = f"{MONTH_NAMES_FULL[m - 1]} {y}"
                act = menu.addAction(lbl)
                act.setCheckable(True)
                act.setChecked(self._state.focus_date.year == y and self._state.focus_date.month == m)
                act.triggered.connect(lambda _=False, dt=d: self._state.set_period("day", dt))
        elif lvl == "hour":
            # Последние 14 дней
            for back in range(14):
                d = today - timedelta(days=back)
                lbl = "Şu gün" if back == 0 else ("Düýn" if back == 1 else d.strftime("%d.%m.%Y"))
                act = menu.addAction(lbl)
                act.setCheckable(True)
                act.setChecked(self._state.focus_date == d)
                act.triggered.connect(lambda _=False, dt=d: self._state.set_period("hour", dt))
        elif lvl == "month":
            # Последние 5 лет
            for back in range(5):
                y = today.year - back
                d = date(y, today.month if back == 0 else 12, 1)
                act = menu.addAction(f"{y} ýyl")
                act.setCheckable(True)
                act.setChecked(self._state.focus_date.year == y)
                act.triggered.connect(lambda _=False, dt=d: self._state.set_period("month", dt))
        elif lvl == "week":
            for back in range(6):
                d = today - timedelta(weeks=back * 4)
                lbl = "Soňky 12 hepde" if back == 0 else f"{d.strftime('%d.%m.%Y')} çenli 12 hepde"
                act = menu.addAction(lbl)
                act.triggered.connect(lambda _=False, dt=d: self._state.set_period("week", dt))
        else:
            for back in range(3):
                y = today.year - back * 5
                d = date(y, 1, 1)
                act = menu.addAction(f"{y - 4} — {y}")
                act.triggered.connect(lambda _=False, dt=d: self._state.set_period("year", dt))

        menu.exec(self._period_btn.mapToGlobal(self._period_btn.rect().bottomLeft()))

    def _style_series_buttons(self) -> None:
        colors = {
            "sales": (theme.SALES, theme.ACCENT_BG, theme.SALES_TEXT),
            "profit": (theme.PROFIT, theme.PROFIT_BG, theme.PROFIT_TEXT),
            "purchases": (theme.PURCHASES, theme.PURCHASES_BG, theme.PURCHASES),
        }
        for key, btn in self._series_btns.items():
            dot_c, bg_c, fg_c = colors[key]
            if btn.isChecked():
                btn.setStyleSheet(
                    f"QPushButton {{ background: {bg_c}; color: {fg_c}; border: 1px solid {dot_c}; "
                    "border-radius: 11px; padding: 2px 10px; font-size: 8.4pt; font-weight: 700; }"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {theme.SURFACE_SUBTLE}; color: {theme.MUTED}; "
                    f"border: 1px solid {theme.BORDER}; border-radius: 11px; padding: 2px 10px; "
                    "font-size: 8.4pt; font-weight: 500; }"
                )

    def _on_series_toggled(self, key: str, checked: bool) -> None:
        self.bar_chart.set_series_visible(key, checked)
        self._style_series_buttons()

    def _on_chart_zoom(self, direction: int, anchor_x: float) -> None:
        target_d: date | None = None
        if self._data and self._data.buckets:
            idx = max(0, min(len(self._data.buckets) - 1, int(anchor_x * len(self._data.buckets))))
            target_d = self._data.buckets[idx].focus_date
        self._state.zoom(direction, target_date=target_d)

    def _on_chart_pan(self, direction: int) -> None:
        if direction == 0:
            self._state.reset_today()
        else:
            self._state.pan(direction)

    def _on_bar_clicked(self, idx: int) -> None:
        if self._data is None or not (0 <= idx < len(self._data.buckets)):
            return
        if self._state.level == "hour":
            return
        fd = self._data.buckets[idx].focus_date
        self._state.zoom(1, target_date=fd)

    def set_data(self, data: DashboardData, animate: bool = True) -> None:
        self._data = data
        self.refresh_view(animate=animate)

    def refresh_view(self, animate: bool = True) -> None:
        if self._data is None:
            return
        data = self._data
        lvl = self._state.level
        flt = self._state.item_filter
        metric = self._state.metric
        is_day_level = lvl == "day"
        use_calendar = is_day_level and self._state.chart_view == "calendar"

        self._period_btn.setText(f"{data.scale.chart_title} ▾")
        today = date.today()
        is_current = (
            (lvl == "day" and self._state.focus_date.year == today.year and self._state.focus_date.month == today.month)
            or (lvl == "hour" and self._state.focus_date == today)
            or (lvl == "month" and self._state.focus_date.year == today.year)
            or (lvl in ("week", "year") and self._state.focus_date >= today - timedelta(days=2))
        )
        self._today_btn.setVisible(not is_current)

        lvl_idx = TIMELINE_ORDER.index(lvl)
        self._scale_bar.set_current_index(lvl_idx, emit=False)

        self._cal_btn.setVisible(is_day_level)
        self._bar_btn.setVisible(is_day_level)
        self._cal_btn.setChecked(use_calendar)
        self._bar_btn.setChecked(not use_calendar)

        self._metric_sep.setVisible(use_calendar)
        self._rev_btn.setVisible(use_calendar)
        self._prof_btn.setVisible(use_calendar)
        self._rev_btn.setChecked(metric == "revenue")
        self._prof_btn.setChecked(metric == "profit")

        for k, btn in self._filter_btns.items():
            btn.setChecked(k == flt)

        can_out = lvl_idx > 0
        can_in = lvl_idx < len(TIMELINE_ORDER) - 1
        self.bar_chart.set_zoom_bounds(can_in, can_out)

        tot_sal = Money()
        tot_prof = Money()
        tot_pur = Money()
        for b in data.buckets:
            sl = b.slice(flt)
            tot_sal = tot_sal.add(sl.sales)
            tot_prof = tot_prof.add(sl.profit)
            tot_pur = tot_pur.add(sl.purchases)

        self._legend_totals.setText(
            f"<span style='color:{theme.SALES_TEXT}; font-weight:700;'>{money_str(tot_sal.eq_tmt)} TMT</span>"
            f"  •  <span style='color:{theme.PROFIT_TEXT}; font-weight:700;'>{money_str(tot_prof.eq_tmt)} TMT</span>"
            f"  •  <span style='color:{theme.PURCHASES}; font-weight:700;'>{money_str(tot_pur.eq_tmt)} TMT</span>"
        )
        self._legend_widget.setVisible(not use_calendar)

        if use_calendar:
            self.heatmap.set_data(
                year=data.scale.start.year,
                month=data.scale.start.month,
                buckets=data.buckets,
                item_filter=flt,
                metric=metric,
            )
            self._stack.setCurrentWidget(self.heatmap)
        else:
            self.bar_chart.set_data(
                buckets=data.buckets,
                labels=data.scale.labels,
                item_filter=flt,
                animate=animate,
            )
            self._stack.setCurrentWidget(self.bar_chart)
