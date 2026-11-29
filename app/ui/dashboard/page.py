"""Новая главная панель MobileStore (NewDashboardPage) на базе DashboardState и фонового загрузчика."""

from __future__ import annotations

from datetime import date

from PySide6.QtCore import QThreadPool, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.database.engine import SessionLocal
from app.services.dashboard_service import DashboardService
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.dashboard.cache import DashboardCache
from app.ui.dashboard.loader import DashboardLoadTask
from app.ui.dashboard.models import DashboardData
from app.ui.dashboard.state import DashboardState
from app.ui.dashboard.timescale import TIMELINE_META, build_timescale
from app.ui.dashboard.widgets.analytics_cards import (
    AlertBanner,
    PlanProgressCard,
    SlowStockCard,
    StockRunwayCard,
    StoreStatusStrip,
    TopProductsCard,
)
from app.ui.dashboard.widgets.chart_card import ChartCard
from app.ui.dashboard.widgets.kpi_card import KpiCard
from app.ui.dashboard_page import LowStockDialog, StockValuationByCategoryDialog
from app.ui.widgets import make_button, make_icon_button, money_str


class NewDashboardPage(QWidget):
    """Новая главная панель: быстрый SQL, кэш 60с, фоновая загрузка, нулевое пересоздание виджетов."""

    navigateRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.state = DashboardState(self)
        self._cache = DashboardCache(ttl_seconds=60.0)
        self._data: DashboardData | None = None
        self._request_seq = 0
        self._compact_mode: bool | None = None

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(40)
        self._debounce.timeout.connect(self._trigger_load)

        self.state.dataNeeded.connect(self._schedule_load)
        self.state.viewChanged.connect(self._on_view_changed)

        self._build_ui()
        # Первая загрузка синхронно/фоном: запускаем фоновый запрос
        self._trigger_load(force=True)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        self._body = QWidget()
        self._root = QVBoxLayout(self._body)
        self._root.setContentsMargins(20, 14, 20, 18)
        self._root.setSpacing(12)

        # 1. Шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self._greet_lbl = QLabel("Hoş geldiňiz!")
        self._greet_lbl.setStyleSheet(f"font-size: 16pt; font-weight: 800; color: {theme.NAVY};")
        self._today_lbl = QLabel("Şu günki çekler: —")
        self._today_lbl.setObjectName("mutedText")
        title_col.addWidget(self._greet_lbl)
        title_col.addWidget(self._today_lbl)
        head.addLayout(title_col, 1)

        self._loading_lbl = QLabel("Ýüklenýär…")
        self._loading_lbl.setStyleSheet(
            f"background: {theme.ACCENT_BG}; color: {theme.SALES_TEXT}; "
            "border-radius: 10px; padding: 3px 10px; font-size: 8.5pt; font-weight: 700;"
        )
        self._loading_lbl.setVisible(False)
        head.addWidget(self._loading_lbl)

        self._range_btn = make_button("Döwür saýla ▾", "ghost")
        self._range_btn.setFixedHeight(32)
        self._range_btn.setToolTip("Döwri we masştaby saýlaň")
        self._range_menu = QMenu(self)
        for lvl, label in (
            ("hour", "Şu gün (Sagatlar)"),
            ("day", "Şu aý (Günler / Kalendar)"),
            ("week", "Soňky 12 hepde"),
            ("month", "Şu ýyl (Aýlar)"),
            ("year", "Soňky 5 ýyl (Ýyllar)"),
        ):
            act = self._range_menu.addAction(label)
            act.triggered.connect(lambda _=False, lv=lvl: self.state.set_period(lv, date.today()))
        self._range_btn.setMenu(self._range_menu)
        head.addWidget(self._range_btn)

        refresh_btn = make_icon_button("Täzele", "refresh", "ghost")
        refresh_btn.setFixedHeight(32)
        refresh_btn.clicked.connect(lambda: self.refresh_data(force=True))
        head.addWidget(refresh_btn)

        self._root.addLayout(head)

        # Inline-ошибка загрузки
        self._err_bar = QFrame()
        self._err_bar.setStyleSheet(
            f"QFrame {{ background: {theme.DANGER_BG}; border: 1px solid {theme.DANGER_BORDER}; border-radius: 8px; }}"
        )
        err_l = QHBoxLayout(self._err_bar)
        err_l.setContentsMargins(12, 6, 12, 6)
        self._err_lbl = QLabel("Maglumatlary ýükläp bolmady")
        self._err_lbl.setStyleSheet(f"color: {theme.DANGER_TEXT}; font-weight: 600;")
        retry_btn = make_button("Täzeden synanyş", "ghost")
        retry_btn.setFixedHeight(26)
        retry_btn.clicked.connect(lambda: self.refresh_data(force=True))
        err_l.addWidget(self._err_lbl, 1)
        err_l.addWidget(retry_btn)
        self._err_bar.setVisible(False)
        self._root.addWidget(self._err_bar)

        # 2. Баннер критического остатка (только stock == 0)
        self.alert_banner = AlertBanner(self)
        self.alert_banner.orderClicked.connect(lambda: self.navigateRequested.emit("Alyşlar"))
        self.alert_banner.allItemsClicked.connect(self._open_low_stock_dialog)
        self._root.addWidget(self.alert_banner)

        # 3. Ряд KPI из 5 компактных карточек (включая интерактивные Çykdajylar)
        self._kpi_grid = QGridLayout()
        self._kpi_grid.setSpacing(10)
        self.kpi_sales = KpiCard("Satyşlar", theme.SALES, theme.SALES_TEXT, semantic_delta=True)
        self.kpi_profit = KpiCard("Peýda", theme.PROFIT, theme.PROFIT_TEXT, semantic_delta=True)
        self.kpi_purchases = KpiCard("Alyşlar", theme.PURCHASES, theme.PURCHASES, semantic_delta=False)
        self.kpi_expenses = KpiCard(
            "Çykdajylar",
            theme.DANGER,
            theme.DANGER_TEXT,
            semantic_delta=True,
            invert_delta=True,
            equiv_tooltip="Operasion çykdajylar • Täze ýazmak üçin «+» basyň",
            quick_action_tooltip="Täze çykdajy ýazmak",
        )
        self.kpi_cash = KpiCard(
            "Kassa",
            theme.NAVY,
            theme.NAVY,
            semantic_delta=False,
            equiv_tooltip="Häzirki kurs boýunça umumy kassa ekwiwalenti",
        )
        self.kpi_sales.clicked.connect(lambda: self.navigateRequested.emit("Hasabatlar"))
        self.kpi_profit.clicked.connect(lambda: self.navigateRequested.emit("Hasabatlar"))
        self.kpi_purchases.clicked.connect(lambda: self.navigateRequested.emit("Alyşlar"))
        self.kpi_expenses.clicked.connect(lambda: self.navigateRequested.emit("Çykdajylar"))
        self.kpi_expenses.quickActionClicked.connect(self._open_quick_expense_dialog)
        self.kpi_cash.clicked.connect(lambda: self.navigateRequested.emit("Maliýe"))

        self._kpi_cards = (
            self.kpi_sales,
            self.kpi_profit,
            self.kpi_purchases,
            self.kpi_expenses,
            self.kpi_cash,
        )
        for idx, card in enumerate(self._kpi_cards):
            self._kpi_grid.addWidget(card, 0, idx)
            self._kpi_grid.setColumnStretch(idx, 1)
        self._root.addLayout(self._kpi_grid)

        # 4. Полоса Simurg / Поставщики / Оценка склада / Склад сейчас
        self.status_strip = StoreStatusStrip(self)
        self.status_strip.simurgClicked.connect(lambda: self.navigateRequested.emit("Simurg"))
        self.status_strip.suppliersClicked.connect(lambda: self.navigateRequested.emit("Maliýe"))
        self.status_strip.stockValuationClicked.connect(self._open_stock_valuation_dialog)
        self.status_strip.stockClicked.connect(lambda: self.navigateRequested.emit("Harytlar we sklad"))
        self._root.addWidget(self.status_strip)

        # 5. Главный ряд: График/Календарь + Топ-5
        self._main_grid = QGridLayout()
        self._main_grid.setSpacing(12)
        self.chart_card = ChartCard(self.state, self)
        self.top_card = TopProductsCard(self)
        self._root.addLayout(self._main_grid, 2)

        # 6. Нижний ряд: Runway + Залежавшийся + План месяца
        self._bottom_grid = QGridLayout()
        self._bottom_grid.setSpacing(12)
        self.runway_card = StockRunwayCard(self)
        self.runway_card.orderClicked.connect(lambda: self.navigateRequested.emit("Alyşlar"))
        self.runway_card.allItemsClicked.connect(self._open_low_stock_dialog)

        self.slow_card = SlowStockCard(self)
        self.slow_card.allItemsClicked.connect(lambda: self.navigateRequested.emit("Harytlar we sklad"))

        self.plan_card = PlanProgressCard(self)
        self.plan_card.setPlanClicked.connect(lambda: self.navigateRequested.emit("Meýilnama"))
        self._root.addLayout(self._bottom_grid, 1)

        self._apply_responsive_layout(compact=False)

        self._scroll.setWidget(self._body)
        outer.addWidget(self._scroll)

    def _apply_responsive_layout(self, compact: bool) -> None:
        if self._compact_mode == compact:
            return
        self._compact_mode = compact

        for grid in (self._main_grid, self._bottom_grid):
            while grid.count():
                grid.takeAt(0)

        if compact:
            self._main_grid.addWidget(self.chart_card, 0, 0)
            self._main_grid.addWidget(self.top_card, 1, 0)
            self._main_grid.setColumnStretch(0, 1)
            self._main_grid.setColumnStretch(1, 0)

            self._bottom_grid.addWidget(self.runway_card, 0, 0)
            self._bottom_grid.addWidget(self.slow_card, 1, 0)
            self._bottom_grid.addWidget(self.plan_card, 2, 0)
            self._bottom_grid.setColumnStretch(0, 1)
            self._bottom_grid.setColumnStretch(1, 0)
            self._bottom_grid.setColumnStretch(2, 0)
        else:
            self._main_grid.addWidget(self.chart_card, 0, 0)
            self._main_grid.addWidget(self.top_card, 0, 1)
            self._main_grid.setColumnStretch(0, 16)
            self._main_grid.setColumnStretch(1, 10)

            self._bottom_grid.addWidget(self.runway_card, 0, 0)
            self._bottom_grid.addWidget(self.slow_card, 0, 1)
            self._bottom_grid.addWidget(self.plan_card, 0, 2)
            self._bottom_grid.setColumnStretch(0, 12)
            self._bottom_grid.setColumnStretch(1, 10)
            self._bottom_grid.setColumnStretch(2, 10)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout(self.width() < 1000)

    def _cache_key(self) -> tuple:
        rate = SettingsService.get_default_exchange_rate()
        cfg = SettingsService.get_dashboard_analytics_config()
        goals_raw = SettingsService.get("dashboard_monthly_goals", "")
        split_p = SettingsService.get_split_dashboard_profit()
        return (
            self.state.level,
            self.state.focus_date,
            str(rate),
            str(cfg.get("monthly_sales_plan_tmt") or ""),
            goals_raw,
            split_p,
            cfg.get("runway_window_days"),
            cfg.get("lead_time_days"),
            cfg.get("slow_stock_days"),
        )

    def _schedule_load(self) -> None:
        cached = self._cache.get(self._cache_key())
        if cached is not None:
            self._debounce.stop()
            self._apply_data(cached, animate=True)
            return
        self._debounce.start()

    def refresh_data(self, force: bool = False) -> None:
        """Обновляет панель (при возврате на вкладку — тихий reload только если кэш устарел)."""
        if force:
            self._cache.invalidate()
        self._trigger_load(force=force)

    def load_sync(self) -> DashboardData:
        """Синхронная загрузка (удобно для тестов и мгновенного рендера)."""
        scale = build_timescale(self.state.level, self.state.focus_date)
        rate = SettingsService.get_default_exchange_rate()
        cfg = SettingsService.get_dashboard_analytics_config()
        with SessionLocal() as session:
            data = DashboardService.load(session=session, scale=scale, exchange_rate=rate, analytics_cfg=cfg)
        self._cache.put(self._cache_key(), data)
        self._apply_data(data, animate=False)
        return data

    def _trigger_load(self, force: bool = False) -> None:
        key = self._cache_key()
        if not force:
            cached = self._cache.get(key)
            if cached is not None:
                self._apply_data(cached, animate=True)
                return

        self._request_seq += 1
        req_id = self._request_seq
        self._loading_lbl.setVisible(True)
        self._err_bar.setVisible(False)

        task = DashboardLoadTask(req_id, self.state.level, self.state.focus_date)
        task.signals.loaded.connect(self._on_loaded)
        task.signals.failed.connect(self._on_failed)
        QThreadPool.globalInstance().start(task)

    def _on_loaded(self, req_id: int, data: DashboardData) -> None:
        if req_id != self._request_seq:
            return
        self._loading_lbl.setVisible(False)
        self._err_bar.setVisible(False)
        self._cache.put(self._cache_key(), data)
        self._apply_data(data, animate=True)

    def _on_failed(self, req_id: int, err_text: str) -> None:
        if req_id != self._request_seq:
            return
        self._loading_lbl.setVisible(False)
        self._err_lbl.setText(f"Maglumatlary ýükläp bolmady: {err_text}")
        self._err_bar.setVisible(True)

    def _on_view_changed(self) -> None:
        """Переключение фильтра / метрики / вида графика — без единого SQL-запроса."""
        if self._data is None:
            return
        self.chart_card.refresh_view(animate=True)
        self.top_card.set_data(self._data, item_filter=self.state.item_filter)

    def _apply_data(self, data: DashboardData, animate: bool = True) -> None:
        self._data = data
        self._loading_lbl.setVisible(False)
        self._err_bar.setVisible(False)
        _badge, period_label, _gran = TIMELINE_META[data.scale.level]

        self._range_btn.setText(f"{data.scale.chart_title} ▾")
        today_parts = [f"Şu günki çekler: {data.today_receipts_count}"]
        if data.today_sales_tmt > 0 or data.today_sales_usd == 0:
            today_parts.append(f"{money_str(data.today_sales_tmt)} TMT")
        if data.today_sales_usd > 0:
            today_parts.append(f"${money_str(data.today_sales_usd)} USD")
        self._today_lbl.setText("  •  ".join(today_parts))

        self.alert_banner.set_items(data.critical_stock)

        self.kpi_sales.set_title(f"Satyşlar ({period_label})")
        self.kpi_profit.set_title(f"Peýda ({period_label})")
        self.kpi_purchases.set_title(f"Alyşlar ({period_label})")
        self.kpi_expenses.set_title(f"Çykdajylar ({period_label})")

        # Опциональная разбивка прибыли IMEI vs Ştuk прямо на карточке Peýda
        p_imei = data.profit_by_filter.get("imei")
        p_piece = data.profit_by_filter.get("piece")
        imei_tmt = p_imei.eq_tmt if p_imei is not None else data.period_profit_by_filter.get("imei", 0)
        piece_tmt = p_piece.eq_tmt if p_piece is not None else data.period_profit_by_filter.get("piece", 0)
        split_tip = f"IMEI peýdasy: {money_str(imei_tmt)} TMT\nŞtuk/Serwis peýdasy: {money_str(piece_tmt)} TMT"
        if SettingsService.get_split_dashboard_profit():
            self.kpi_profit.set_split_line(
                f"IMEI: {money_str(imei_tmt)}  •  Ştuk: {money_str(piece_tmt)}",
                tooltip=split_tip,
            )
        else:
            self.kpi_profit.set_split_line(None, tooltip=split_tip)

        self.kpi_sales.set_data(data.kpi["sales"])
        self.kpi_profit.set_data(data.kpi["profit"])
        self.kpi_purchases.set_data(data.kpi["purchases"])
        if "expenses" in data.kpi:
            self.kpi_expenses.set_data(data.kpi["expenses"])
        self.kpi_cash.set_data(data.kpi["cash"])

        self.status_strip.set_data(data)
        self.chart_card.set_data(data, animate=animate)
        self.top_card.set_data(data, item_filter=self.state.item_filter)
        self.runway_card.set_data(data.runway)
        self.slow_card.set_data(data.slow_stock)
        self.plan_card.set_data(data.plan, goals=data.goals)

    def _open_quick_expense_dialog(self) -> None:
        from app.ui.finance_page import ExpenseDialog

        dlg = ExpenseDialog(self)
        if dlg.exec():
            self.refresh_data(force=True)

    def _open_stock_valuation_dialog(self) -> None:
        if self._data is None:
            return
        dlg = StockValuationByCategoryDialog(self._data.stock_val, self)
        dlg.exec()

    def _open_low_stock_dialog(self) -> None:
        if self._data is None or not self._data.low_stock_all:
            self.navigateRequested.emit("Harytlar we sklad")
            return
        dlg = LowStockDialog(self._data.low_stock_all, self)
        dlg.exec()
        if dlg.navigate_target:
            self.navigateRequested.emit(dlg.navigate_target)
