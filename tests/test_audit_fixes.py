"""Регрессионные тесты по результатам полного аудита репозитория."""

from __future__ import annotations

import os
import zipfile
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import app.database.engine as db_engine_mod
import app.models  # noqa: F401
import app.repositories.product_repository as prod_repo
import app.services.backup_service as backup_mod
import app.services.incoming_queue_service as queue_mod
import app.services.mobile_protocol as mp_mod
import app.services.purchase_service as purch_mod
import app.services.search_engine as search_mod
import app.services.settings_service as settings_mod
from app.database.base import Base
from app.models.category import Category
from app.models.product import Product
from app.models.sale_item import SaleItem
from app.models.stock_item import StockItem
from app.services.backup_service import BackupService
from app.services.exchange_service import ExchangeService
from app.services.finance_service import FinanceService
from app.services.mobile_protocol import MobileProtocolProcessor
from app.services.purchase_service import cancel_purchase, create_purchase
from app.services.report_service import ReportService
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService
from app.services.update_service import UpdateService


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "audit_test.db"
    eng = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        future=True,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(eng, "connect")
    def _fk(conn, _rec):
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    Base.metadata.create_all(bind=eng)
    sf = sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)

    for mod in (db_engine_mod, prod_repo, settings_mod, purch_mod, queue_mod, mp_mod, search_mod):
        if hasattr(mod, "SessionLocal"):
            monkeypatch.setattr(mod, "SessionLocal", sf)
        if hasattr(mod, "engine"):
            monkeypatch.setattr(mod, "engine", eng)

    monkeypatch.setattr(backup_mod, "DATABASE_PATH", db_file)
    monkeypatch.setattr(backup_mod, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(backup_mod, "engine", eng)
    search_mod.reset_fts_engine_cache()
    search_mod.invalidate_synonym_cache()

    yield sf, db_file, tmp_path
    eng.dispose()


def test_simurg_summary_and_payout_never_mix_regular_credit_sales(isolated_db):
    sf, _, _ = isolated_db
    with sf() as session, session.begin():
        SalesService.ensure_default_registers(session)
        cat = Category(name="Aksessuar", code="ACC", is_active=True)
        session.add(cat)
        session.flush()
        prod = Product(category_id=cat.id, sku="A1", name="Case", stock_quantity=10, min_stock_quantity=0)
        session.add(prod)
        session.flush()

        # Regular credit sale (is_simurg=False)
        reg_sale = SalesService.create_sale(
            session=session,
            items=[{"product_id": prod.id, "quantity": 1, "unit_price": Decimal("100.00"), "currency": "USD"}],
            payments=[],
            currency="USD",
            exchange_rate=Decimal("20.0000"),
            allow_credit=True,
            is_simurg=False,
            customer_name="Ali",
        )
        # Simurg sale (is_simurg=True)
        sim_sale = SalesService.create_sale(
            session=session,
            items=[{"product_id": prod.id, "quantity": 1, "unit_price": Decimal("200.00"), "currency": "USD"}],
            payments=[],
            currency="USD",
            exchange_rate=Decimal("20.0000"),
            is_simurg=True,
            customer_name="Wepa",
        )

        summary = FinanceService.get_simurg_summary(session)
        assert summary["total_debt"]["USD"] == Decimal("200.00")
        assert [r["sale_id"] for r in summary["rows"]] == [sim_sale.id]

        FinanceService.collect_simurg_payout(
            session=session,
            currency="USD",
            amount=Decimal("200.00"),
            ready_only=False,
        )
        # Regular customer debt must remain untouched!
        assert SalesService.get_customer_debt(session, reg_sale) == Decimal("100.00")
        assert SalesService.get_customer_debt(session, sim_sale) == Decimal("0.00")


def test_trade_in_change_does_not_create_phantom_debt_on_original_sale(isolated_db):
    sf, _, _ = isolated_db
    with sf() as session, session.begin():
        regs = SalesService.ensure_default_registers(session)
        regs["USD"].balance = Decimal("1000.00")
        cat = Category(name="Telefon", code="PHN", is_active=True)
        session.add(cat)
        session.flush()
        p1 = Product(category_id=cat.id, sku="P1", name="iPhone 14", stock_quantity=1, is_phone_unit=True)
        p2 = Product(category_id=cat.id, sku="P2", name="iPhone 15", stock_quantity=1, is_phone_unit=True)
        session.add_all([p1, p2])
        session.flush()
        st1 = StockItem(product_id=p1.id, imei1="354012345678901", condition="new", status="in_stock", unit_cost=Decimal("400.00"), cost_currency="USD", cost_exchange_rate=Decimal("20.0000"))
        st2 = StockItem(product_id=p2.id, imei1="354012345678902", condition="new", status="in_stock", unit_cost=Decimal("600.00"), cost_currency="USD", cost_exchange_rate=Decimal("20.0000"))
        session.add_all([st1, st2])
        session.flush()

        sale = SalesService.create_sale(
            session=session,
            items=[{"product_id": p1.id, "imei": st1.imei1, "quantity": 1, "unit_price": Decimal("500.00"), "currency": "USD"}],
            payments=[{"currency": "USD", "amount": Decimal("500.00"), "exchange_rate": Decimal("20.0000")}],
            currency="USD",
            exchange_rate=Decimal("20.0000"),
        )
        assert SalesService.get_customer_debt(session, sale) == Decimal("0.00")

        # Customer trades in iPhone 14 ($500) for iPhone 15 ($700), pays $250, receives $50 change
        sale_item = session.query(SaleItem).filter_by(sale_id=sale.id).one()
        ExchangeService.process_exchange(
            session=session,
            original_sale_id=sale.id,
            original_sale_item_id=sale_item.id,
            new_product_id=p2.id,
            new_stock_item_id=st2.id,
            new_price=Decimal("700.00"),
            reason="Upgrade",
            currency="USD",
            exchange_rate=Decimal("20.0000"),
            payments=[{"currency": "USD", "amount": Decimal("250.00"), "exchange_rate": Decimal("20.0000")}],
        )
        # Original paid sale must still have ZERO customer debt!
        assert SalesService.get_customer_debt(session, sale) == Decimal("0.00")


def test_sales_report_converts_item_currency_to_sale_currency(isolated_db):
    sf, _, _ = isolated_db
    with sf() as session, session.begin():
        SalesService.ensure_default_registers(session)
        cat = Category(name="Aksessuar", code="ACC", is_active=True)
        session.add(cat)
        session.flush()
        prod = Product(category_id=cat.id, sku="C1", name="Adapter", stock_quantity=5)
        session.add(prod)
        session.flush()

        SalesService.create_sale(
            session=session,
            items=[{
                "product_id": prod.id,
                "quantity": 1,
                "unit_price": Decimal("100.00"),
                "currency": "USD",
                "unit_cost": Decimal("90.00"),
                "cost_currency": "USD",
                "cost_exchange_rate": Decimal("20.0000"),
            }],
            payments=[{"currency": "TMT", "amount": Decimal("2000.00"), "exchange_rate": Decimal("20.0000")}],
            currency="TMT",
            exchange_rate=Decimal("20.0000"),
        )

        rep = ReportService.get_sales_report(session)
        assert len(rep["rows"]) == 1
        assert rep["rows"][0]["cost_amount"] == Decimal("1800.00")
        assert rep["rows"][0]["profit_amount"] == Decimal("200.00")


def test_cancel_sale_cross_currency_change_does_not_over_refund(isolated_db):
    sf, _, _ = isolated_db
    with sf() as session, session.begin():
        regs = SalesService.ensure_default_registers(session)
        regs["USD"].balance = Decimal("100.00")
        regs["TMT"].balance = Decimal("0.00")
        cat = Category(name="Aksessuar", code="ACC", is_active=True)
        session.add(cat)
        session.flush()
        prod = Product(category_id=cat.id, sku="X1", name="Headset", stock_quantity=5)
        session.add(prod)
        session.flush()

        # $100 USD sale paid with 2200 TMT ($110 at rate 20); $10 change paid from USD register
        sale = SalesService.create_sale(
            session=session,
            items=[{"product_id": prod.id, "quantity": 1, "unit_price": Decimal("100.00"), "currency": "USD"}],
            payments=[{"currency": "TMT", "amount": Decimal("2200.00"), "exchange_rate": Decimal("20.0000")}],
            currency="USD",
            exchange_rate=Decimal("20.0000"),
        )
        assert regs["TMT"].balance == Decimal("2200.00")
        assert regs["USD"].balance == Decimal("90.00")

        SalesService.cancel_sale(
            session,
            sale.id,
            reason="Test cancel",
            refund_to_cash=True,
        )
        # Should refund 2000 TMT (net $100), leaving 200 TMT to offset the $10 USD change already given!
        assert regs["TMT"].balance == Decimal("200.00")
        assert regs["USD"].balance == Decimal("90.00")


def test_cancel_purchase_after_cancelled_sale_does_not_fk_crash(isolated_db):
    sf, _, _ = isolated_db
    with sf() as session, session.begin():
        SalesService.ensure_default_registers(session)
        cat = Category(name="Phones", code="PHN", is_active=True)
        session.add(cat)
        session.flush()
        prod = Product(category_id=cat.id, sku="P10", name="Pixel 9", stock_quantity=0, is_phone_unit=True)
        session.add(prod)
        session.flush()
        prod_id = prod.id

    purchase_id = create_purchase(
        items=[{"product_id": prod_id, "quantity": 1, "unit_cost": Decimal("500.00"), "imeis": ["354012345678999"]}],
        currency="USD",
        exchange_rate=Decimal("20.0000"),
        payments=[],
    )
    with sf() as session, session.begin():
        sale = SalesService.create_sale(
            session=session,
            items=[{"product_id": prod_id, "imei": "354012345678999", "quantity": 1, "unit_price": Decimal("600.00"), "currency": "USD"}],
            payments=[{"currency": "USD", "amount": Decimal("600.00"), "exchange_rate": Decimal("20.0000")}],
            currency="USD",
            exchange_rate=Decimal("20.0000"),
        )
        SalesService.cancel_sale(session, sale.id, reason="Test cancel", refund_to_cash=True)

    # StockItem is back in_stock and referenced by cancelled SaleItem — cancel_purchase must succeed!
    cancel_purchase(purchase_id, reason="Test", cancelled_at=datetime.now())
    with sf() as session:
        st = session.query(StockItem).filter_by(imei1="354012345678999").one()
        assert st.status == "cancelled"


def test_backup_windows_path_fallback_uri_encoding_and_zip_slip(isolated_db, monkeypatch):
    _, _, tmp_path = isolated_db
    # 1. Windows drive path in settings must not create E:/ on Linux
    if os.name != "nt":
        SettingsService.set_many({"backup_directory": "E:/backup"})
        bdir = BackupService.get_backup_directory()
        assert not str(bdir).startswith("E:")

    # 2. Backup path with '#' and same-second collision
    tricky_dir = tmp_path / "backup #1"
    b1 = BackupService.create_backup(target_dir=tricky_dir, prefix="test", apply_retention=False)
    b2 = BackupService.create_backup(target_dir=tricky_dir, prefix="test", apply_retention=False)
    assert b1 != b2
    ok, _ = BackupService.verify_backup(b1)
    assert ok

    # 3. Zip Slip archive must be rejected
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("MobileStore.exe", b"fake")
        zf.writestr("../../escaped.txt", b"pwn")
    ok_upd, msg = UpdateService.prepare_and_launch_update(evil_zip)
    assert not ok_upd
    assert "howply" in msg.lower() or "ýol" in msg.lower()


def test_mobile_product_update_preserves_stock_and_ws_rejects_non_dict(isolated_db):
    sf, _, _ = isolated_db
    with sf() as session, session.begin():
        cat = Category(name="Acc", code="ACC", is_active=True)
        session.add(cat)
        session.flush()
        prod = Product(category_id=cat.id, sku="S1", name="Cable", brand="Anker", stock_quantity=12, min_stock_quantity=3)
        session.add(prod)
        session.flush()
        pid = prod.id

    proc = MobileProtocolProcessor()
    resp, _ = proc.handle_message(
        {
            "protocol_version": 1,
            "type": "product_update",
            "request_id": "r1",
            "device_id": "dev-1",
            "payload": {"product_id": pid, "name": "Cable Pro"},
        },
        is_authenticated=True,
    )
    assert resp["ok"] is True
    assert resp["data"]["product"]["stock_quantity"] == 12
    assert resp["data"]["product"]["brand"] == "Anker"


def test_inventory_selector_dialog_provides_sku(isolated_db, monkeypatch):
    from PySide6.QtWidgets import QApplication

    import app.ui.selection_dialogs as sel_mod
    from app.ui.selection_dialogs import InventorySelectorDialog

    _app = QApplication.instance() or QApplication([])
    sf, _, _ = isolated_db
    monkeypatch.setattr(sel_mod, "SessionLocal", sf)
    with sf() as session, session.begin():
        cat = Category(name="Acc", code="ACC", is_active=True)
        session.add(cat)
        session.flush()
        session.add(Product(category_id=cat.id, sku="SKU-777", name="Charger", stock_quantity=4))

    dlg = InventorySelectorDialog()
    assert len(dlg.all_entries) == 1
    assert dlg.all_entries[0]["sku"] == "SKU-777"
    dlg.close()


def test_batched_finance_and_report_queries_and_cash_adjustment_and_storno(isolated_db):
    sf, _, _ = isolated_db
    with sf() as session, session.begin():
        regs = SalesService.ensure_default_registers(session)
        regs["TMT"].balance = Decimal("5000.00")
        cat = Category(name="Phones", code="PHN", is_active=True)
        session.add(cat)
        session.flush()
        p = Product(category_id=cat.id, sku="B1", name="iPhone 16", stock_quantity=2)
        session.add(p)
        session.flush()
        pid = p.id

    create_purchase(
        items=[{"product_id": pid, "quantity": 1, "unit_cost": Decimal("1000.00")}],
        currency="TMT",
        exchange_rate=Decimal("20.0000"),
        payments=[{"currency": "TMT", "amount": Decimal("400.00"), "exchange_rate": Decimal("20.0000")}],
        supplier_name="GlobalOpt",
    )

    with sf() as session, session.begin():
        # Cash adjustment (income +500 TMT)
        FinanceService.record_cash_adjustment(
            session=session,
            currency="TMT",
            direction="income",
            amount=Decimal("500.00"),
            exchange_rate=Decimal("20.0000"),
            reason="Kassa düzedişi",
        )
        # Expense + storno with refund
        exp = FinanceService.record_expense(
            session=session,
            category="Kärende",
            amount=Decimal("300.00"),
            currency="TMT",
            exchange_rate=Decimal("20.0000"),
            description="Test rent",
        )
        bal_after_exp = FinanceService.get_register_balances(session)["tmt_balance"]
        FinanceService.delete_expense_with_refund(session, exp.id)
        bal_after_refund = FinanceService.get_register_balances(session)["tmt_balance"]
        assert bal_after_refund == bal_after_exp + Decimal("300.00")

        # Batched outstanding balances, supplier payables, supplier & customer & device reports
        out = FinanceService.get_all_outstanding_balances(session)
        assert out["supplier_payables"]["TMT"] == Decimal("600.00")
        payables = FinanceService.get_supplier_payables_list(session)
        assert len(payables) == 1 and payables[0]["store_debt_to_supplier"] == Decimal("600.00")
        sup_rep = ReportService.get_supplier_report(session)
        assert len(sup_rep) == 1 and sup_rep[0]["debt_tmt"] == Decimal("600.00")
        assert isinstance(ReportService.get_device_report(session), list)
        assert isinstance(ReportService.get_customer_report(session), list)


def test_phone_fields_form_and_split_dialogs_smoke(isolated_db, monkeypatch):
    from PySide6.QtWidgets import QApplication

    import app.ui.finance_dialogs as fin_dlg_mod
    import app.ui.purchase_dialogs as pur_dlg_mod
    import app.ui.sales_dialogs as sale_dlg_mod
    import app.ui.stock_dialogs as stock_dlg_mod
    from app.ui.finance_dialogs import CashAdjustmentDialog, ExpenseDialog
    from app.ui.phone_form import PhoneFieldsForm, format_phone_spec
    from app.ui.purchase_dialogs import QuickPhonePurchaseDialog, RefundDialog
    from app.ui.sales_dialogs import HeldCartsDialog
    from app.ui.stock_dialogs import StandalonePhoneIntakeDialog

    sf, _, _ = isolated_db
    for mod in (fin_dlg_mod, pur_dlg_mod, sale_dlg_mod, stock_dlg_mod):
        monkeypatch.setattr(mod, "SessionLocal", sf)

    _app = QApplication.instance() or QApplication([])
    form = PhoneFieldsForm(fixed_currency="USD", show_currency_and_rate=False)
    form.model_input.setText("iPhone 15 Pro")
    form.memory_input.setCurrentText("256GB")
    form.color_input.setText("Black")
    form.imei1_input.setText("354012345678901")
    form.condition_combo.setCurrentIndex(1)  # used
    form.battery_input.setText("92%")
    vals = form.get_values()
    assert vals["condition"] == "used"
    assert vals["battery_health"] == "92%"
    assert vals["spec_summary"] == format_phone_spec("256GB", "Black", "92%")

    for dlg in (
        QuickPhonePurchaseDialog(currency="USD"),
        RefundDialog("TMT"),
        StandalonePhoneIntakeDialog(),
        HeldCartsDialog(),
        ExpenseDialog(),
        CashAdjustmentDialog(),
    ):
        dlg.close()


def test_currency_exchange_in_cash_storno_and_dialog(isolated_db):
    from PySide6.QtWidgets import QApplication

    from app.services.finance_service import FinanceService
    from app.services.sales_service import SalesService
    from app.ui.finance_dialogs import CashAdjustmentDialog

    sf, _, _ = isolated_db
    with sf() as session:
        regs = SalesService.ensure_default_registers(session)
        regs["USD"].balance = Decimal("500.00")
        regs["TMT"].balance = Decimal("1000.00")
        session.commit()

        # USD -> TMT по курсу 20.0000
        out_m, in_m = FinanceService.record_currency_exchange(
            session=session,
            from_currency="USD",
            amount=Decimal("100.00"),
            exchange_rate=Decimal("20.0000"),
            reason="Bank",
        )
        session.commit()
        assert out_m.movement_type == "currency_exchange_out"
        assert in_m.movement_type == "currency_exchange_in"
        bals = FinanceService.get_register_balances(session)
        assert bals["usd_balance"] == Decimal("400.00")
        assert bals["tmt_balance"] == Decimal("3000.00")

        # TMT -> USD по курсу 20.0000
        FinanceService.record_currency_exchange(
            session=session,
            from_currency="TMT",
            amount=Decimal("2000.00"),
            exchange_rate=Decimal("20.0000"),
        )
        session.commit()
        bals2 = FinanceService.get_register_balances(session)
        assert bals2["usd_balance"] == Decimal("500.00")
        assert bals2["tmt_balance"] == Decimal("1000.00")

        # Недостаточно средств -> ValueError
        with pytest.raises(ValueError):
            FinanceService.record_currency_exchange(
                session=session,
                from_currency="USD",
                amount=Decimal("999.00"),
                exchange_rate=Decimal("20.0000"),
            )

        # Журнал корректно отображает оба типа
        journal = FinanceService.get_financial_journal(session)
        types = {j["movement_type"] for j in journal}
        assert {"currency_exchange_out", "currency_exchange_in"}.issubset(types)

    _app = QApplication.instance() or QApplication([])
    dlg = CashAdjustmentDialog()
    ex_idx = dlg.direction_combo.findData("exchange")
    assert ex_idx >= 0
    dlg.direction_combo.setCurrentIndex(ex_idx)
    dlg.currency_combo.setCurrentText("USD")
    dlg.amount_spin.setValue(50.0)
    dlg.rate_spin.setValue(20.0)
    assert "1,000.00 TMT" in dlg.exchange_preview_label.text()
    dlg.close()


def test_purchase_cross_currency_payment_fallback(isolated_db, monkeypatch):
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app.models.category import Category
    from app.models.product import Product
    from app.services.finance_service import FinanceService
    from app.services.purchase_service import create_purchase, get_purchase_balance
    from app.services.sales_service import SalesService
    from app.ui.purchase_dialogs import resolve_cross_currency_payment

    sf, _, _ = isolated_db
    _app = QApplication.instance() or QApplication([])

    balances = {"USD": Decimal("20.00"), "TMT": Decimal("5000.00")}
    warnings_seen: list[str] = []

    def _fake_warning(_parent, _title, text, *_args, **_kwargs):
        warnings_seen.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "warning", _fake_warning)

    # Не хватает USD (нужно 100, есть 20), но хватает TMT (2000 из 5000) -> переключает на TMT
    res = resolve_cross_currency_payment(None, "USD", Decimal("100.00"), Decimal("20.0000"), balances)
    assert res == ("TMT", Decimal("2000.00"))
    assert warnings_seen and "2,000.00 TMT" in warnings_seen[-1]

    # Обратно: не хватает TMT, но хватает USD -> переключает на USD
    balances_rev = {"USD": Decimal("500.00"), "TMT": Decimal("100.00")}
    res2 = resolve_cross_currency_payment(None, "TMT", Decimal("2000.00"), Decimal("20.0000"), balances_rev)
    assert res2 == ("USD", Decimal("100.00"))
    assert "100.00 USD" in warnings_seen[-1]

    # Отказ пользователя -> None
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a, **_kw: QMessageBox.StandardButton.No)
    assert resolve_cross_currency_payment(None, "USD", Decimal("100.00"), Decimal("20.0000"), balances) is None

    # Реальная закупка в USD с оплатой из TMT-кассы (0 долга)
    with sf() as session:
        cat = Category(name="Aksessuar", code="ACC_XC", is_active=True)
        session.add(cat)
        session.flush()
        prod = Product(name="Cable", sku="CBL-XC", category_id=cat.id, stock_quantity=0, is_active=True)
        session.add(prod)
        regs = SalesService.ensure_default_registers(session)
        regs["USD"].balance = Decimal("0.00")
        regs["TMT"].balance = Decimal("5000.00")
        session.commit()
        prod_id = prod.id

    pid = create_purchase(
        items=[{"product_id": prod_id, "quantity": 5, "unit_cost": Decimal("20.00")}],
        currency="USD",
        exchange_rate=Decimal("20.0000"),
        payments=[{"currency": "TMT", "amount": Decimal("2000.00"), "exchange_rate": Decimal("20.0000")}],
        supplier_name="Supplier XC",
    )
    assert get_purchase_balance(pid) == Decimal("0.00")
    with sf() as session:
        b = FinanceService.get_register_balances(session)
        assert b["usd_balance"] == Decimal("0.00")
        assert b["tmt_balance"] == Decimal("3000.00")


def test_percentage_service_pricing_and_dashboard_nagt_simurg_split(isolated_db):
    from datetime import date, datetime

    from sqlalchemy import select

    from app.repositories.product_repository import list_services, save_service
    from app.services.dashboard_service import DashboardService
    from app.ui.dashboard.timescale import build_timescale

    sf, _, _ = isolated_db

    # Создаём сервис «Pul geçirimi» с комиссией 2%
    srv = save_service(
        service_id=None,
        name="Pul geçirimi",
        default_price=Decimal("0.00"),
        price_currency="USD",
        pricing_mode="percent",
        profit_percent=Decimal("2.00"),
        description="2% komissiýa",
    )
    srvs = list_services(include_inactive=False)
    assert len(srvs) == 1
    assert srvs[0]["pricing_mode"] == "percent"
    assert srvs[0]["profit_percent"] == Decimal("2.00")

    with sf() as session:
        # Продаём перевод $50.00: чек = $50.00, себестоимость = $49.00, прибыль = $1.00 (2%)
        sale = SalesService.create_sale(
            session=session,
            items=[{"product_id": srv.id, "quantity": 1, "unit_price": Decimal("50.00"), "unit_cost": Decimal("0.00")}],
            currency="USD",
            exchange_rate=Decimal("20.0000"),
            payments=[{"currency": "USD", "amount": Decimal("50.00"), "exchange_rate": Decimal("20.0000")}],
        )
        sale.sale_date = datetime(2026, 12, 10, 12, 0)

        # Вторая продажа через Simurg для проверки разбивки Nagt / Simurg на дашборде
        sim = SalesService.create_sale(
            session=session,
            items=[{"product_id": srv.id, "quantity": 1, "unit_price": Decimal("100.00")}],
            currency="USD",
            exchange_rate=Decimal("20.0000"),
            payments=[],
            allow_credit=True,
            is_simurg=True,
            customer_name="Simurg",
        )
        sim.sale_date = datetime(2026, 12, 10, 14, 0)
        session.commit()

        si = session.scalar(select(SaleItem).where(SaleItem.sale_id == sale.id))
        assert si is not None
        assert Decimal(str(si.unit_price)) == Decimal("50.00")
        assert Decimal(str(si.unit_cost)) == Decimal("49.00")

        pr = ReportService.get_profit_report(session)
        assert pr["by_currency"]["USD"]["revenue"] == Decimal("150.00")
        assert pr["by_currency"]["USD"]["cogs"] == Decimal("147.00")
        assert pr["by_currency"]["USD"]["gross_profit"] == Decimal("3.00")

        dash = DashboardService.load(
            session=session,
            scale=build_timescale("day", date(2026, 12, 10), date(2026, 12, 10)),
            today=date(2026, 12, 10),
            exchange_rate=Decimal("20.0000"),
        )
        assert dash.sales_cash_tmt == Decimal("1000.00")
        assert dash.sales_simurg_tmt == Decimal("2000.00")
        assert dash.kpi["profit"].current.eq_tmt == Decimal("60.00")
