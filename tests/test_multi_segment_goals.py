"""Тесты многосегментных месячных целей (Aýlyk meýilnama)."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal

import app.services.search_engine  # noqa: F401 - регистрирует SearchSynonym и ProductOcrAlias в Base.metadata
from app.models.category import Category
from app.models.product import Product
from app.models.stock_item import StockItem
from app.services.dashboard_service import DashboardService
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService
from app.ui.dashboard.timescale import build_timescale
from tests.test_v17_features import isolated_db  # noqa: F401


def test_normalize_goal_segments():
    assert SettingsService.normalize_goal_segments(["service", "new_phone"]) == ["new_phone", "service"]
    assert SettingsService.normalize_goal_segments(["piece", "piece", "service"]) == ["piece", "service"]
    assert SettingsService.normalize_goal_segments(["all", "service"]) == ["all"]
    assert SettingsService.normalize_goal_segments([]) == ["all"]
    assert SettingsService.normalize_goal_segments(None, legacy_segment="used_phone") == ["used_phone"]
    assert SettingsService.normalize_goal_segments("service, piece") == ["piece", "service"]
    assert SettingsService.normalize_goal_segments(["unknown_x", "bad"]) == ["all"]


def test_monthly_goals_multi_segment_roundtrip_and_legacy_compat(isolated_db):  # noqa: F811
    SettingsService.set_monthly_goals([
        {
            "id": "g_multi",
            "label": "Tel + Serwis",
            "metric": "sales",
            "segments": ["service", "new_phone"],
            "target": "5000.00",
            "currency": "TMT",
            "enabled": True,
        }
    ])
    goals = SettingsService.get_monthly_goals()
    assert len(goals) == 1
    assert goals[0]["segments"] == ["new_phone", "service"]
    assert goals[0]["segment"] == "new_phone"

    # Обратная совместимость со старым JSON (только "segment", без "segments")
    SettingsService.set(
        "dashboard_monthly_goals",
        json.dumps([
            {
                "id": "legacy1",
                "label": "Legacy",
                "metric": "sales",
                "segment": "piece",
                "target": "2000.00",
                "currency": "TMT",
                "enabled": True,
            }
        ]),
    )
    legacy_goals = SettingsService.get_monthly_goals()
    assert len(legacy_goals) == 1
    assert legacy_goals[0]["segments"] == ["piece"]
    assert legacy_goals[0]["segment"] == "piece"


def test_dashboard_multi_segment_goal_union_and_no_double_counting(isolated_db):  # noqa: F811
    with isolated_db() as session, session.begin():
        cat_acc = Category(name="Aksessuar", code="AKS")
        cat_phone = Category(name="Telefon Täze", code="PHONE_NEW")
        cat_srv = Category(name="Serwis", code="SRV")
        session.add_all([cat_acc, cat_phone, cat_srv])
        session.flush()

        acc = Product(
            category_id=cat_acc.id,
            sku="ACC-1",
            name="USB Kabel",
            stock_quantity=5,
            is_phone_unit=False,
            is_active=True,
        )
        srv = Product(
            category_id=cat_srv.id,
            sku="SRV-1",
            name="Ekran çalyşmak",
            stock_quantity=0,
            is_service=True,
            is_phone_unit=False,
            is_active=True,
        )
        phone = Product(
            category_id=cat_phone.id,
            sku="PHN-1",
            name="Samsung S24",
            stock_quantity=1,
            is_phone_unit=True,
            is_active=True,
        )
        session.add_all([acc, srv, phone])
        session.flush()

        st = StockItem(
            product_id=phone.id,
            imei1="359999888877779",
            condition="new",
            status="in_stock",
            unit_cost=Decimal("400.00"),
            cost_currency="USD",
            cost_exchange_rate=Decimal("18.0000"),
        )
        session.add(st)
        session.flush()

        regs = SalesService.ensure_default_registers(session)
        sale = SalesService.create_sale(
            session=session,
            items=[
                {"product_id": phone.id, "quantity": 1, "unit_price": Decimal("9000.00"), "imei": "359999888877779", "currency": "TMT"},
                {"product_id": acc.id, "quantity": 2, "unit_price": Decimal("150.00"), "unit_cost": Decimal("100.00"), "cost_currency": "TMT", "currency": "TMT"},
                {"product_id": srv.id, "quantity": 1, "unit_price": Decimal("200.00"), "unit_cost": Decimal("0.00"), "cost_currency": "TMT", "currency": "TMT"},
            ],
            payments=[
                {
                    "cash_register_id": regs["TMT"].id,
                    "currency": "TMT",
                    "amount": Decimal("9500.00"),
                    "exchange_rate": Decimal("18.0000"),
                }
            ],
            currency="TMT",
            exchange_rate=Decimal("18.0000"),
        )
        sale.sale_date = datetime.now()
        session.flush()

    SettingsService.set_monthly_goals([
        {
            "id": "g_ps",
            "label": "",
            "metric": "sales",
            "segments": ["piece", "service"],
            "target": "1000.00",
            "currency": "TMT",
            "enabled": True,
        },
        {
            "id": "g_ps_profit",
            "label": "Peýda Ştuk+Serwis",
            "metric": "profit",
            "segments": ["piece", "service"],
            "target": "600.00",
            "currency": "TMT",
            "enabled": True,
        },
        {
            "id": "g_overlap",
            "label": "IMEI + Täze",
            "metric": "sales",
            "segments": ["imei", "new_phone"],
            "target": "18000.00",
            "currency": "TMT",
            "enabled": True,
        },
    ])

    with isolated_db() as session:
        data = DashboardService.load(session, build_timescale("day", date.today()), today=date.today())
        g_ps = next(g for g in data.goals if g.goal_id == "g_ps")
        g_ps_profit = next(g for g in data.goals if g.goal_id == "g_ps_profit")
        g_overlap = next(g for g in data.goals if g.goal_id == "g_overlap")

        # Объединение двух разных сегментов (Ştuk 300 + Serwis 200 = 500)
        assert g_ps.fact == Decimal("500.00")
        assert g_ps.progress_pct == 50
        assert g_ps.segment == "piece,service"
        assert "+" in g_ps.label

        # Прибыль по объединению сегментов (Ştuk 100 + Serwis 200 = 300)
        assert g_ps_profit.fact == Decimal("300.00")
        assert g_ps_profit.progress_pct == 50

        # Пересекающиеся сегменты (imei и new_phone) — без двойного счёта (9000, а не 18000!)
        assert g_overlap.fact == Decimal("9000.00")
        assert g_overlap.progress_pct == 50
        assert g_overlap.segment == "imei,new_phone"


def test_settings_page_multi_segment_ui(isolated_db, monkeypatch):  # noqa: F811
    from PySide6.QtWidgets import QApplication

    from app.ui.settings_page import SettingsPage

    monkeypatch.setattr("app.services.search_engine.SessionLocal", isolated_db)
    _app = QApplication.instance() or QApplication([])
    page = SettingsPage()
    page.goal_segment_picker.set_segments(["new_phone", "service"])
    page.goal_target_spin.setValue(7500.0)
    page.goal_label_input.setText("")
    page._add_custom_goal()

    goals = SettingsService.get_monthly_goals()
    assert any(g["segments"] == ["new_phone", "service"] for g in goals)
    last_row = page.goals_table.rowCount() - 1
    col3_text = page.goals_table.item(last_row, 3).text()
    assert "Täze tel." in col3_text and "Serwis" in col3_text
    page.close()

