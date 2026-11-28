"""Карточка графика и календарной тепловой карты (ChartCard)."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QWidget,
)

from app.ui import theme
from app.ui.dashboard.models import DashboardData, Money
from app.ui.dashboard.state import DashboardState
from app.ui.dashboard.timescale import (
    CHART_ITEM_FILTERS,
    TIMELINE_META,
    TIMELINE_ORDER,
    can_pan_forward,
)
from app.ui.dashboard.widgets.bar_chart import NewBarChart
from app.ui.dashboard.widgets.calendar_heatmap import CalendarHeatmap
from app.ui.widgets import Card, money_str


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
    """Обёртка над CalendarHeatmap и NewBarChart с единым DashboardState."""

    def __init__(self, state: DashboardState, parent: QWidget | None = None) -> None:
        super().__init__(margins=(16, 12, 16, 12), spacing=8)
        if parent is not None:
            self.setParent(parent)
        self._state = state
        self._data: DashboardData | None = None

        # 1. Верхняя панель: заголовок слева, навигация ◀ − [Günler] + ▶ справа
        head = QHBoxLayout()
        head.setSpacing(5)
        self._title_lbl = QLabel("Günler boýunça")
        self._title_lbl.setObjectName("cardTitle")
        head.addWidget(self._title_lbl, 1)

        self._prev_btn = _make_chip("◀", checkable=False, width=28)
        self._prev_btn.setToolTip("Öňki döwür")
        self._prev_btn.clicked.connect(lambda: self._state.pan(-1))

        self._zoom_out_btn = _make_chip("−", checkable=False, width=28)
        self._zoom_out_btn.setToolTip("Uzaklaşdyr (Sagatlar → Günler → Hepdeler → Aýlar → Ýyllar)")
        self._zoom_out_btn.clicked.connect(lambda: self._state.zoom(-1))

        self._level_btn = _make_chip("Günler", checkable=False)
        self._level_btn.setMinimumWidth(68)
        self._level_btn.setToolTip("Şu güne gaýtar")
        self._level_btn.clicked.connect(self._state.reset_today)

        self._zoom_in_btn = _make_chip("+", checkable=False, width=28)
        self._zoom_in_btn.setToolTip("Ýakynlaşdyr (Ýyllar → Aýlar → Hepdeler → Günler → Sagatlar)")
        self._zoom_in_btn.clicked.connect(lambda: self._state.zoom(1))

        self._next_btn = _make_chip("▶", checkable=False, width=28)
        self._next_btn.setToolTip("Indiki döwür")
        self._next_btn.clicked.connect(lambda: self._state.pan(1))

        for b in (self._prev_btn, self._zoom_out_btn, self._level_btn, self._zoom_in_btn, self._next_btn):
            head.addWidget(b)
        self.body.addLayout(head)

        # 2. Вторая компактная строка: вид (Kalendar | Sütünler) + метрика слева, фильтр (Ählisi / IMEI / Ştuk) справа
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

        # 2. Кликабельная легенда серий (для режима столбцов)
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

        # 3. Стек: календарь и график столбцов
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

        self._title_lbl.setText(data.scale.chart_title)

        # Синхронизация кнопок состояния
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

        lvl_idx = TIMELINE_ORDER.index(lvl)
        can_out = lvl_idx > 0
        can_in = lvl_idx < len(TIMELINE_ORDER) - 1
        self._zoom_out_btn.setEnabled(can_out)
        self._zoom_in_btn.setEnabled(can_in)
        self._next_btn.setEnabled(can_pan_forward(lvl, self._state.focus_date))
        self._level_btn.setText(TIMELINE_META[lvl][2])
        self.bar_chart.set_zoom_bounds(can_in, can_out)

        # Итоги выбранного фильтра в легенде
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
