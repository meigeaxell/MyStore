"""Тесты новых возможностей v1.7.0:
- Прибыль Simurg задним числом на дату продажи
- Бесштучные услуги (Servis) без остатков на складе
- Исключение IMEI-телефонов из Näçe güne ýeter (runway)
- Пользовательские цели Aýlyk meýilnama + KPI расходов + разделение прибыли IMEI/Ştuk
- Групповые операции на складе
- Универсальный полноэкранный просмотр таблиц
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from PySide6.QtWidgets import QApplication, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from app.database.base import Base
from app.database.engine import SessionLocal, engine
from app.models.category import Category
from app.models.product import Product
from app.models.stock_item import StockItem
from app.repositories.product_repository import (
    bulk_set_products_active,
    bulk_update_products_category,
    bulk_update_products_min_stock,
    list_products_inventory,
    list_services,
    save_product,
    save_service,
)
from app.services.dashboard_service import DashboardService
from app.services.finance_service import FinanceService
from app.services.report_service import ReportService
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService
from app.ui.dashboard.timescale import build_timescale
from app.ui.table_system import FullscreenTableDialog, attach_table_enhancements


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    db_file = tmp_path / "test_v17.db"
    test_engine = create_engine(f"sqlite:///{db_file.as_posix()}", future=True)
    Base.metadata.create_all(bind=test_engine)
    test_session_local = sessionmaker(
        bind=test_engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    monkeypatch.setattr("app.database.engine.engine", test_engine)
    monkeypatch.setattr("app.database.engine.SessionLocal", test_session_local)
    monkeypatch.setattr("app.repositories.product_repository.SessionLocal", test_session_local)
    monkeypatch.setattr("app.services.settings_service.SessionLocal", test_session_local)
    yield test_session_local
    test_engine.dispose()


def test_simurg_profit_backdated_to_sale_date(isolated_db):
    with isolated_db() as session, session.begin():
        cat = Category(name="Telefonlar", code="TEL")
        session.add(cat)
        session.flush()
        prod = Product(
            category_id=cat.id,
            sku="PHN-SIM1",
            name="iPhone 15",
            stock_quantity=1,
            is_active=True,
            is_phone_unit=True,
        )
        session.add(prod)
        session.flush()
        st = StockItem(
            product_id=prod.id,
            imei1="354012345678901",
            condition="new",
            status="in_stock",
            unit_cost=Decimal("500.00"),
            cost_currency="USD",
            cost_exchange_rate=Decimal("18.0000"),
        )
        session.add(st)
        session.flush()

        sale_dt = datetime(2026, 10, 15, 12, 0, 0)
        payout_dt = datetime(2026, 11, 5, 14, 0, 0)
        sale = SalesService.create_sale(
            session=session,
            items=[{
                "product_id": prod.id,
                "quantity": 1,
                "unit_price": Decimal("10800.00"),
                "imei": "354012345678901",
                "currency": "TMT",
            }],
            payments=[],
            currency="TMT",
            exchange_rate=Decimal("18.0000"),
            is_simurg=True,
            customer_name="Aman",
        )
        sale.sale_date = sale_dt
        session.flush()
        # Прибыль Simurg признаётся сразу (100% в дату продажи) ещё до получения выплаты
        r0, dt0 = ReportService._simurg_profit_recognition(session, sale)
        assert r0 == Decimal(1) and dt0 == sale_dt
        oct_before = DashboardService.load(session, build_timescale("day", date(2026, 10, 20)), today=date(2026, 10, 20))
        assert oct_before.kpi["profit"].current.eq_tmt == Decimal("1800.00")

        # Выплата приходит в следующем месяце (ноябрь)
        SalesService.add_sale_payment(
            session=session,
            sale_id=sale.id,
            currency="TMT",
            amount=Decimal("10800.00"),
            exchange_rate=Decimal("18.0000"),
            payment_date=payout_dt,
        )
        # Прибыль признаётся 100%, но ДАТОЙ ПРОДАЖИ (октябрь), задним числом!
        r1, dt1 = ReportService._simurg_profit_recognition(session, sale)
        assert r1 == Decimal(1)
        assert dt1 == sale_dt

        # Проверяем в DashboardService: октябрь видит прибыль, ноябрь — 0!
        oct_data = DashboardService.load(session, build_timescale("day", date(2026, 10, 20)), today=date(2026, 11, 10))
        nov_data = DashboardService.load(session, build_timescale("day", date(2026, 11, 10)), today=date(2026, 11, 10))
        assert oct_data.kpi["profit"].current.eq_tmt == Decimal("1800.00")
        assert nov_data.kpi["profit"].current.eq_tmt == Decimal("0.00")


def test_service_item_has_no_stock_and_can_be_sold_and_cancelled(isolated_db):
    srv = save_service(
        service_id=None,
        name="Ekran çalyşmak",
        default_price=Decimal("250.00"),
        price_currency="TMT",
        default_cost=Decimal("50.00"),
        cost_currency="TMT",
        description="iPhone ekran",
    )
    assert srv.is_service is True
    assert srv.stock_quantity == 0

    # Не отображается в складском списке
    inv_prods, _ = list_products_inventory(include_archived=True)
    assert all(p["id"] != srv.id for p in inv_prods)
    assert len(list_services()) == 1

    # Продаётся без наличия на складе и при отмене не прибавляет stock_quantity
    with isolated_db() as session, session.begin():
        regs = SalesService.ensure_default_registers(session)
        sale = SalesService.create_sale(
            session=session,
            items=[{
                "product_id": srv.id,
                "quantity": 2,
                "unit_price": Decimal("250.00"),
                "currency": "TMT",
            }],
            payments=[{
                "cash_register_id": regs["TMT"].id,
                "currency": "TMT",
                "amount": Decimal("500.00"),
                "exchange_rate": Decimal("18.0000"),
            }],
            currency="TMT",
            exchange_rate=Decimal("18.0000"),
        )
        p_after = session.get(Product, srv.id)
        assert p_after.stock_quantity == 0

        SalesService.cancel_sale(session, sale.id, reason="Test ýatyrma", refund_to_cash=True)
        p_after_cancel = session.get(Product, srv.id)
        assert p_after_cancel.stock_quantity == 0


def test_imei_phone_never_in_runway_and_custom_goals_and_expenses_kpi(isolated_db):
    with isolated_db() as session, session.begin():
        cat = Category(name="Aksessuar", code="AKS")
        cat_ph = Category(name="Telefon Täze", code="PHONE_NEW")
        session.add_all([cat, cat_ph])
        session.flush()

        # Проданный телефон по IMEI (stock == 0)
        phone = Product(
            category_id=cat_ph.id,
            sku="PHN-RUN1",
            name="Samsung S24",
            stock_quantity=1,
            min_stock_quantity=0,
            is_active=True,
            is_phone_unit=True,
        )
        acc = Product(
            category_id=cat.id,
            sku="ACC-RUN1",
            name="USB Kabel",
            stock_quantity=2,
            min_stock_quantity=5,
            is_active=True,
            is_phone_unit=False,
        )
        session.add_all([phone, acc])
        session.flush()
        st = StockItem(
            product_id=phone.id,
            imei1="359999888877771",
            condition="new",
            status="in_stock",
            unit_cost=Decimal("400.00"),
            cost_currency="USD",
            cost_exchange_rate=Decimal("18.0000"),
        )
        session.add(st)
        session.flush()

        regs = SalesService.ensure_default_registers(session)
        today_dt = datetime.now()
        sale_r = SalesService.create_sale(
            session=session,
            items=[
                {"product_id": phone.id, "quantity": 1, "unit_price": Decimal("9000.00"), "imei": "359999888877771", "currency": "TMT"},
                {"product_id": acc.id, "quantity": 2, "unit_price": Decimal("50.00"), "unit_cost": Decimal("20.00"), "cost_currency": "TMT", "currency": "TMT"},
            ],
            payments=[{
                "cash_register_id": regs["TMT"].id,
                "currency": "TMT",
                "amount": Decimal("9100.00"),
                "exchange_rate": Decimal("18.0000"),
            }],
            currency="TMT",
            exchange_rate=Decimal("18.0000"),
        )
        sale_r.sale_date = today_dt
        session.flush()
        FinanceService.record_expense(
            session=session,
            category="Kärende",
            amount=Decimal("500.00"),
            currency="TMT",
            exchange_rate=Decimal("18.0000"),
            description="Aýlyk kärende",
            expense_date=today_dt,
        )

    SettingsService.set_monthly_goals([
        {"id": "g1", "label": "Satyş (Ştuk)", "metric": "sales", "segment": "piece", "target": "1000.00", "currency": "TMT", "enabled": True},
        {"id": "g2", "label": "Peýda (IMEI)", "metric": "profit", "segment": "imei", "target": "3600.00", "currency": "TMT", "enabled": True},
    ])

    with isolated_db() as session:
        data = DashboardService.load(session, build_timescale("day", date.today()), today=date.today())
        runway_pids = [r.product_id for r in data.runway]
        assert phone.id not in runway_pids, "IMEI phone must NEVER appear in Näçe güne ýeter!"
        assert acc.id in runway_pids

        # Expenses KPI populated
        assert data.kpi["expenses"].current.eq_tmt == Decimal("500.00")

        # Profit split populated
        assert data.profit_by_filter["imei"].eq_tmt == Decimal("1800.00")
        assert data.profit_by_filter["piece"].eq_tmt == Decimal("60.00")

        # Custom goals populated accurately
        assert len(data.goals) == 2
        g_piece = next(g for g in data.goals if g.goal_id == "g1")
        g_imei = next(g for g in data.goals if g.goal_id == "g2")
        assert g_piece.fact == Decimal("100.00") and g_piece.progress_pct == 10
        assert g_imei.fact == Decimal("1800.00") and g_imei.progress_pct == 50


def test_bulk_product_operations_and_fullscreen_table(isolated_db):
    with isolated_db() as session, session.begin():
        c1 = Category(name="Kat 1", code="K1")
        c2 = Category(name="Kat 2", code="K2")
        session.add_all([c1, c2])
        session.flush()
        c1_id, c2_id = c1.id, c2.id

    p1 = save_product(None, name="Çehol A", category_id=c1_id)
    p2 = save_product(None, name="Çehol B", category_id=c1_id)

    assert bulk_update_products_category([p1.id, p2.id], c2_id) == 2
    assert bulk_update_products_min_stock([p1.id, p2.id], 7) == 2
    assert bulk_set_products_active([p1.id, p2.id], False) == 2

    with isolated_db() as session:
        for pid in (p1.id, p2.id):
            obj = session.get(Product, pid)
            assert obj.category_id == c2_id
            assert obj.min_stock_quantity == 7
            assert obj.is_active is False

    # Test FullscreenTableDialog reparenting & guaranteed restore
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    lay = QVBoxLayout(host)
    tbl = QTableWidget(2, 2)
    tbl.setItem(0, 0, QTableWidgetItem("Alpha"))
    tbl.setItem(1, 0, QTableWidgetItem("Beta"))
    attach_table_enhancements(tbl, title="Test Table")
    lay.addWidget(tbl)
    host.show()
    app.processEvents()

    dlg = FullscreenTableDialog(tbl, title="Test Table", parent=host)
    assert tbl.parentWidget() is dlg
    dlg._apply_filter("Alpha")
    assert not tbl.isRowHidden(0) and tbl.isRowHidden(1)
    dlg.accept()
    assert tbl.parentWidget() is host
    assert not tbl.isRowHidden(1)
    host.close()
    assert timedelta(days=1).days == 1
    assert engine is not None and SessionLocal is not None
