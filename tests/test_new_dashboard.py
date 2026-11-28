"""Тесты новой главной панели MobileStore (TimeScale, расчёты, контраст, SQL, виджеты)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.repositories import product_repository
from app.services import dashboard_service, purchase_service, settings_service
from app.services.dashboard_service import (
    DashboardService,
    calc_delta_pct,
    compute_purchase_line,
    compute_sale_line,
    heat_levels,
)
from app.services.sales_service import SalesService
from app.ui import theme
from app.ui.dashboard.timescale import (
    build_timescale,
    can_pan_forward,
    previous_period_range,
    shift_focus,
    zoom_level,
)
from app.ui.dashboard.widgets.bar_chart import layout_bars, nice_ticks


def _rel_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = _rel_luminance(fg), _rel_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


@pytest.fixture
def isolated_dash_db(tmp_path, monkeypatch):
    db_path = tmp_path / "dash_test.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    monkeypatch.setattr(product_repository, "SessionLocal", session_factory)
    monkeypatch.setattr(purchase_service, "SessionLocal", session_factory)
    monkeypatch.setattr(settings_service, "SessionLocal", session_factory)
    monkeypatch.setattr(dashboard_service, "get_low_stock_products_detailed", list)

    return engine, session_factory


def test_timescale_all_levels_and_leap_year():
    today = date(2026, 11, 28)

    # hour
    ts_h = build_timescale("hour", today, today)
    assert len(ts_h.labels) == 24
    assert ts_h.index_of(datetime(2026, 11, 28, 0, 0, 0)) == 0
    assert ts_h.index_of(datetime(2026, 11, 28, 23, 59, 59)) == 23
    assert ts_h.index_of(datetime(2026, 11, 27, 23, 59, 59)) is None

    # day (високосный февраль 2028 -> 29 дней)
    ts_feb = build_timescale("day", date(2028, 2, 15), date(2028, 2, 29))
    assert len(ts_feb.labels) == 29
    assert ts_feb.index_of(datetime(2028, 2, 29, 23, 59, 59)) == 28

    # week
    ts_w = build_timescale("week", today, today)
    assert len(ts_w.labels) == 12
    assert ts_w.index_of(ts_w.start) == 0
    assert ts_w.index_of(ts_w.end) == 11

    # month
    ts_m = build_timescale("month", today, today)
    assert len(ts_m.labels) == 12
    assert ts_m.index_of(datetime(2026, 1, 1, 0, 0)) == 0
    assert ts_m.index_of(datetime(2026, 12, 31, 23, 59)) == 11

    # year
    ts_y = build_timescale("year", today, today)
    assert len(ts_y.labels) == 5
    assert ts_y.labels == ["2022", "2023", "2024", "2025", "2026"]

    # navigation
    assert zoom_level("day", 1) == "hour"
    assert zoom_level("hour", 1) == "hour"
    assert zoom_level("year", -1) == "year"
    assert can_pan_forward("day", date(2026, 10, 15), today) is True
    assert can_pan_forward("day", today, today) is False
    assert shift_focus("day", today, -1, today) == date(2026, 10, 28)

    # like-for-like previous period
    c_s, c_e, p_s, p_e = previous_period_range("day", date(2026, 11, 28), today)
    assert c_s.date() == date(2026, 11, 1) and c_e.date() == date(2026, 11, 28)
    assert p_s.date() == date(2026, 10, 1) and p_e.date() == date(2026, 10, 28)


def test_pure_calculations_delta_heat_ticks_bars_and_contrast():
    # delta
    assert calc_delta_pct(Decimal(120), Decimal(100)) == (20, False)
    assert calc_delta_pct(Decimal(80), Decimal(100)) == (-20, False)
    assert calc_delta_pct(Decimal(50), Decimal(0)) == (None, True)
    assert calc_delta_pct(Decimal(0), Decimal(0)) == (None, False)

    # heat_levels: all zeros, <4 nonzero, outlier protection
    assert heat_levels([Decimal(0), Decimal(0)]) == [0, 0]
    assert heat_levels([Decimal(0), Decimal(100), Decimal(0)]) == [0, 4, 0]
    lvls = heat_levels([Decimal(10), Decimal(20), Decimal(30), Decimal(40), Decimal(100000)])
    assert lvls[0] == 1 and lvls[-1] == 4 and lvls[2] in (2, 3)

    # nice_ticks & layout_bars
    t1 = nice_ticks(0, 7)
    assert t1[0] == 0.0 and t1[-1] >= 7.0
    t2 = nice_ticks(0, 230000)
    assert t2[0] == 0.0 and t2[-1] >= 230000.0
    t_neg = nice_ticks(-50, 200)
    assert t_neg[0] <= -50.0 and 0.0 in t_neg and t_neg[-1] >= 200.0

    bw1, gap1 = layout_bars(40.0, 1)
    bw2, gap2 = layout_bars(40.0, 2)
    assert gap1 == 0.0 and gap2 == 2.0 and bw1 > bw2

    # compute_sale_line & compute_purchase_line
    sl = compute_sale_line(
        quantity=2,
        unit_price=Decimal("100.00"),
        discount=Decimal("10.00"),
        item_currency="TMT",
        unit_cost=Decimal("4.00"),
        cost_currency="USD",
        cost_exchange_rate=Decimal("18.20"),
        sale_currency="TMT",
        sale_exchange_rate=Decimal("18.20"),
        default_rate=Decimal("18.20"),
        prof_ratio=Decimal(1),
        is_imei=False,
    )
    assert sl.rev_in_sale_curr == Decimal("190.00")
    assert sl.cost_in_sale_curr == Decimal("145.60")
    assert sl.profit_in_sale_curr == Decimal("44.40")

    p_cur, p_amt, p_eq = compute_purchase_line(
        unit_cost=Decimal("10.00"),
        eff_qty=5,
        purchase_currency="USD",
        purchase_exchange_rate=Decimal("18.20"),
        default_rate=Decimal("18.20"),
    )
    assert (p_cur, p_amt, p_eq) == ("USD", Decimal("50.00"), Decimal("910.00"))

    # WCAG AA contrast (>= 4.5:1) for key dashboard text/bg pairs
    for fg, bg in (
        (theme.SALES_TEXT, theme.WHITE),
        (theme.PROFIT_TEXT, theme.PROFIT_BG),
        (theme.DANGER_TEXT, theme.DANGER_BG),
        (theme.WARN_TEXT, theme.WARN_BG),
        (theme.WHITE, theme.HEAT4),
        (theme.TEXT, theme.WHITE),
    ):
        assert _contrast_ratio(fg, bg) >= 4.5, f"Low contrast for {fg} on {bg}"


def test_dashboard_service_consistency_and_sql_budget(isolated_dash_db):
    engine, session_factory = isolated_dash_db
    cat = product_repository.create_category("Aksessuar")
    prod = product_repository.save_product(
        product_id=None, name="Case Pro", category_id=cat.id, brand="Blueo", min_stock_quantity=5
    )

    today = date(2026, 11, 28)
    purchase_service.create_purchase(
        items=[{"product_id": prod.id, "quantity": 20, "unit_cost": "2.00"}],
        currency="USD",
        exchange_rate="18.2000",
        supplier_name="",
        purchase_date=datetime(2026, 11, 20, 10, 0),
    )

    with session_factory() as s:
        sale = SalesService.create_sale(
            session=s,
            items=[{"product_id": prod.id, "quantity": 5, "unit_price": "100.00"}],
            currency="TMT",
            exchange_rate="18.2000",
            payments=[{"currency": "TMT", "amount": "500.00", "exchange_rate": "18.2000"}],
        )
        sale.sale_date = datetime(2026, 11, 25, 14, 0)
        # Неоплаченная Simurg продажа — прибыль должна быть 0!
        sim_sale = SalesService.create_sale(
            session=s,
            items=[{"product_id": prod.id, "quantity": 2, "unit_price": "150.00"}],
            currency="TMT",
            exchange_rate="18.2000",
            payments=[],
            allow_credit=True,
            is_simurg=True,
            customer_name="Simurg",
        )
        sim_sale.sale_date = datetime(2026, 11, 26, 15, 0)
        s.commit()

    # Считаем количество SQL-запросов
    sql_count = 0

    def _count_sql(*_args):
        nonlocal sql_count
        sql_count += 1

    event.listen(engine, "before_cursor_execute", _count_sql)
    try:
        scale = build_timescale("day", today, today)
        with session_factory() as s:
            data = DashboardService.load(
                session=s,
                scale=scale,
                today=today,
                exchange_rate=Decimal("18.2000"),
                analytics_cfg={
                    "runway_window_days": 30,
                    "lead_time_days": 3,
                    "slow_stock_days": 30,
                    "monthly_sales_plan_tmt": Decimal("2000.00"),
                },
            )
    finally:
        event.remove(engine, "before_cursor_execute", _count_sql)

    assert sql_count <= 25, f"Too many SQL queries: {sql_count}"

    # Суммы бакетов строго совпадают с KPI
    sum_sales = sum((b.slice("all").sales.eq_tmt for b in data.buckets), Decimal("0.00"))
    sum_profit = sum((b.slice("all").profit.eq_tmt for b in data.buckets), Decimal("0.00"))
    sum_pur = sum((b.slice("all").purchases.eq_tmt for b in data.buckets), Decimal("0.00"))

    assert sum_sales == data.kpi["sales"].current.eq_tmt == Decimal("800.00")
    # Прибыль только от наличного чека: 500 - 5*(2*18.2) = 500 - 182 = 318.00 (Simurg = 0)
    assert sum_profit == data.kpi["profit"].current.eq_tmt == Decimal("318.00")
    assert sum_pur == data.kpi["purchases"].current.eq_tmt == Decimal("728.00")

    # Топ-5 <= общей прибыли периода
    top_sum = sum((r.profit_eq_tmt for r in data.top_products_by_filter["all"]), Decimal("0.00"))
    assert top_sum == Decimal("318.00")
    assert data.plan is not None and data.plan.fact_tmt == Decimal("800.00")


def test_new_dashboard_widgets_offscreen_render_and_no_widget_leak():
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication, QWidget

    from app.ui.dashboard.models import Bucket, KpiValue, Money, SliceMetrics
    from app.ui.dashboard.widgets.bar_chart import NewBarChart
    from app.ui.dashboard.widgets.calendar_heatmap import CalendarHeatmap
    from app.ui.dashboard.widgets.kpi_card import KpiCard

    app = QApplication.instance() or QApplication([])

    # 1. BarChart smoke render (empty, normal, negative profit)
    chart = NewBarChart()
    chart.resize(640, 260)
    chart.set_data([], [], animate=False)
    img = QImage(640, 260, QImage.Format.Format_ARGB32)
    chart.render(img)

    b1 = Bucket("01", date(2026, 11, 1))
    b1.by_filter["all"] = SliceMetrics(
        sales=Money(tmt=Decimal(500), eq_tmt=Decimal(500)),
        profit=Money(tmt=Decimal(-50), eq_tmt=Decimal(-50)),
        purchases=Money(usd=Decimal(100), eq_tmt=Decimal(1820)),
        receipts_count=2,
    )
    chart.set_series_visible("purchases", True)
    chart.set_data([b1], ["01"], animate=False)
    chart.render(img)

    # 2. CalendarHeatmap smoke render
    hm = CalendarHeatmap()
    hm.resize(640, 260)
    ts = build_timescale("day", date(2026, 11, 28), date(2026, 11, 28))
    bks = [Bucket(ts.titles[i], ts.focus_dates[i]) for i in range(len(ts.labels))]
    bks[0].by_filter["all"].sales = Money(tmt=Decimal(1200), eq_tmt=Decimal(1200))
    hm.set_data(2026, 11, bks, "all", "revenue", today=date(2026, 11, 28))
    hm.render(img)

    # 3. KpiCard: многократный set_data не плодит дочерние виджеты
    kc = KpiCard("Satyşlar", theme.SALES, theme.SALES_TEXT)
    base_children = len(kc.findChildren(QWidget))
    for i in range(50):
        kc.set_data(
            KpiValue(
                "sales",
                Money(tmt=Decimal(i * 10), eq_tmt=Decimal(i * 10)),
                Decimal(100),
                10,
                False,
                [Decimal(x) for x in range(14)],
            )
        )
    assert len(kc.findChildren(QWidget)) == base_children
    app.processEvents()
