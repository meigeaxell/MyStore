"""Регрессионные тесты утилиты ежемесячного закрытия (пароль, PDF, безопасная очистка)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
import app.monthly_close as mc
import app.repositories.product_repository as prod_repo
import app.services.purchase_service as purchase_mod
import app.services.settings_service as settings_mod
from app.database.base import Base
from app.models.cash_movement import CashMovement
from app.models.cash_register import CashTransaction
from app.models.category import Category
from app.models.expense import Expense
from app.models.product import Product
from app.models.purchase import Purchase
from app.models.sale import Sale
from app.models.stock_item import StockItem
from app.services.finance_service import FinanceService
from app.services.purchase_service import create_purchase
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService


@pytest.fixture()
def close_db(tmp_path, monkeypatch):
    db_file = tmp_path / "monthly_close_test.db"
    engine = create_engine(
        f"sqlite:///{db_file.as_posix()}",
        future=True,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    monkeypatch.setattr(mc, "SessionLocal", sf)
    monkeypatch.setattr(mc, "engine", engine)
    monkeypatch.setattr(prod_repo, "SessionLocal", sf)
    monkeypatch.setattr(purchase_mod, "SessionLocal", sf)
    monkeypatch.setattr(settings_mod, "SessionLocal", sf)
    yield sf, tmp_path
    engine.dispose()


def test_password_setup_verify_and_change(close_db):
    sf, _ = close_db
    with sf() as session:
        assert mc.has_password(session) is False
        assert mc.verify_password(session, "1234") is False

        with pytest.raises(ValueError):
            mc.set_password(session, "123")

        mc.set_password(session, "secret-1")
        session.commit()

        assert mc.has_password(session) is True
        assert mc.verify_password(session, "secret-1") is True
        assert mc.verify_password(session, "wrong") is False

        # Смена пароля
        mc.set_password(session, "new-pass-2")
        session.commit()

        assert mc.verify_password(session, "secret-1") is False
        assert mc.verify_password(session, "new-pass-2") is True


def test_monthly_pdf_export_and_safe_purge_preserves_cash_debts_and_costs(close_db):
    sf, tmp_path = close_db

    # 1. Создаём каталог и начальный баланс кассы
    with sf() as session:
        cat_acc = Category(name="Aksessuarlar", code="ACC", is_active=True)
        cat_ph = Category(name="Smartfonlar", code="PHONE", is_active=True)
        session.add_all([cat_acc, cat_ph])
        session.flush()

        case = Product(
            name="Silicone Case",
            sku="CASE-MC",
            category_id=cat_acc.id,
            stock_quantity=0,
            is_active=True,
        )
        phone = Product(
            name="iPhone 16 Pro",
            sku="IP16P-MC",
            category_id=cat_ph.id,
            stock_quantity=0,
            is_phone_unit=True,
            is_active=True,
        )
        session.add_all([case, phone])
        regs = SalesService.ensure_default_registers(session)
        regs["TMT"].balance = Decimal("10000.00")
        regs["USD"].balance = Decimal("5000.00")
        session.commit()
        case_id, phone_id = case.id, phone.id

    nov_dt = datetime(2026, 11, 10, 12, 0)
    dec_dt = datetime(2026, 12, 2, 11, 0)

    # 2. Закрытая (оплаченная) закупка в ноябре: 10 чехлов по 100 TMT + 2 телефона по $800
    pur_closed = create_purchase(
        items=[{"product_id": case_id, "quantity": 10, "unit_cost": Decimal("100.00")}],
        currency="TMT",
        exchange_rate=Decimal("20.0000"),
        payments=[{"currency": "TMT", "amount": Decimal("1000.00"), "exchange_rate": Decimal("20.0000")}],
        supplier_name="Closed Supplier",
        purchase_date=nov_dt,
    )
    pur_phones_closed = create_purchase(
        items=[
            {
                "product_id": phone_id,
                "quantity": 2,
                "unit_cost": Decimal("800.00"),
                "imeis": ["356938035643809", "490154203237518"],
            }
        ],
        currency="USD",
        exchange_rate=Decimal("20.0000"),
        payments=[{"currency": "USD", "amount": Decimal("1600.00"), "exchange_rate": Decimal("20.0000")}],
        supplier_name="Phone Supplier",
        purchase_date=nov_dt,
    )
    # 3. Открытая закупка в ноябре (в долг поставщику) — ДОЛЖНА ОСТАТЬСЯ!
    pur_open = create_purchase(
        items=[{"product_id": case_id, "quantity": 2, "unit_cost": Decimal("110.00")}],
        currency="TMT",
        exchange_rate=Decimal("20.0000"),
        payments=[],
        supplier_name="Open Debt Supplier",
        purchase_date=nov_dt,
    )

    with sf() as session:
        # Оплаченная продажа в ноябре (3 чехла по 200 TMT + 1 телефон за 20000 TMT)
        sale_closed = SalesService.create_sale(
            session=session,
            items=[
                {"product_id": case_id, "quantity": 3, "unit_price": Decimal("200.00")},
                {
                    "product_id": phone_id,
                    "quantity": 1,
                    "unit_price": Decimal("20000.00"),
                    "imei": "356938035643809",
                },
            ],
            currency="TMT",
            exchange_rate=Decimal("20.0000"),
            payments=[{"currency": "TMT", "amount": Decimal("20600.00"), "exchange_rate": Decimal("20.0000")}],
            customer_name="Paid Client",
        )
        sale_closed.sale_date = nov_dt

        # Открытая Simurg-продажа в ноябре — ДОЛЖНА ОСТАТЬСЯ!
        sale_open_simurg = SalesService.create_sale(
            session=session,
            items=[{"product_id": case_id, "quantity": 1, "unit_price": Decimal("250.00")}],
            currency="TMT",
            exchange_rate=Decimal("20.0000"),
            payments=[],
            allow_credit=True,
            is_simurg=True,
            customer_name="Simurg Open",
        )
        sale_open_simurg.sale_date = nov_dt

        # Закрытая продажа в декабре (другой месяц) — НЕ ДОЛЖНА ЗАТРОНУТЬСЯ!
        sale_dec = SalesService.create_sale(
            session=session,
            items=[{"product_id": case_id, "quantity": 1, "unit_price": Decimal("200.00")}],
            currency="TMT",
            exchange_rate=Decimal("20.0000"),
            payments=[{"currency": "TMT", "amount": Decimal("200.00"), "exchange_rate": Decimal("20.0000")}],
            customer_name="Dec Client",
        )
        sale_dec.sale_date = dec_dt

        # Расход в ноябре (1000 TMT) и в декабре (500 TMT)
        exp_nov = FinanceService.record_expense(
            session=session,
            category="Kärende",
            amount=Decimal("1000.00"),
            currency="TMT",
            exchange_rate=Decimal("20.0000"),
            description="November rent",
        )
        exp_nov.expense_date = nov_dt
        exp_dec = FinanceService.record_expense(
            session=session,
            category="Logistika",
            amount=Decimal("500.00"),
            currency="TMT",
            exchange_rate=Decimal("20.0000"),
            description="December delivery",
        )
        exp_dec.expense_date = dec_dt
        session.commit()

        cash_before = FinanceService.get_register_balances(session)

        # Собираем отчёт за 2026-11 и рендерим реальный PDF
        report = mc.collect_monthly_report(session, 2026, 11)
        assert report["kpi"]["active_sales_count"] == 2
        assert report["kpi"]["revenue_eq_tmt"] == Decimal("20850.00")
        assert report["kpi"]["expenses_eq_tmt"] == Decimal("1000.00")
        assert report["closable_sales_count"] == 1
        assert len(report["open_sales"]) == 1
        assert report["closable_purchases_count"] == 2
        assert len(report["open_purchases"]) == 1

        pdf_file = tmp_path / "monthly_2026-11.pdf"
        mc.render_monthly_pdf(report, pdf_file)
        pdf_bytes = pdf_file.read_bytes()
        assert pdf_file.exists() and len(pdf_bytes) > 1024
        assert pdf_bytes.startswith(b"%PDF-")
        assert b"/FontFile2" in pdf_bytes

        # Имитируем товар без предзаписанного product_default_costs — purge должен заморозить его сам
        from sqlalchemy import delete as sa_delete

        from app.models.settings import Setting

        session.execute(sa_delete(Setting).where(Setting.key == "product_default_costs"))
        session.flush()

        # Безопасное обнуление ноября
        stats = mc.purge_closed_month(session, 2026, 11)
        session.commit()

        assert stats["sales_deleted"] == 1
        assert stats["sales_kept_open"] == 1
        assert stats["purchases_deleted"] == 2
        assert stats["purchases_kept_open"] == 1
        assert stats["expenses_deleted"] == 1
        assert stats["frozen_product_costs"] == 1
        assert stats["detached_stock_items"] >= 1

        # 1. Касса НЕ изменилась ни на тийин
        cash_after = FinanceService.get_register_balances(session)
        assert cash_after["tmt_balance"] == cash_before["tmt_balance"]
        assert cash_after["usd_balance"] == cash_before["usd_balance"]

        # 2. Закрытые продажи/закупки удалены; открытые и декабрьские сохранены
        remaining_sale_ids = set(session.scalars(select(Sale.id)).all())
        assert remaining_sale_ids == {sale_open_simurg.id, sale_dec.id}

        remaining_pur_ids = set(session.scalars(select(Purchase.id)).all())
        assert remaining_pur_ids == {pur_open}
        assert pur_closed not in remaining_pur_ids
        assert pur_phones_closed not in remaining_pur_ids

        remaining_exp_ids = set(session.scalars(select(Expense.id)).all())
        assert remaining_exp_ids == {exp_dec.id}

        # 3. Оставшийся на складе IMEI телефон сохранён с unit_cost=$800 и purchase_id=None
        rem_phones = session.scalars(select(StockItem).where(StockItem.status == "in_stock")).all()
        assert len(rem_phones) == 1
        assert rem_phones[0].imei1 == "490154203237518"
        assert rem_phones[0].purchase_id is None
        assert Decimal(str(rem_phones[0].unit_cost)) == Decimal("800.00")

        # 4. Себестоимость штучного товара заморозилась в product_default_costs
        frozen = SettingsService.get_product_default_cost(case_id, session=session)
        assert frozen is not None and frozen[0] > Decimal("0.00")

        # 5. Открытые долги (Simurg + поставщик) корректно считаются после очистки
        sim_sum = FinanceService.get_simurg_summary(session)
        assert sim_sum["total_debt"]["TMT"] == Decimal("250.00")
        sup_list = FinanceService.get_supplier_payables_list(session)
        assert len(sup_list) == 1 and sup_list[0]["store_debt_to_supplier"] == Decimal("220.00")

        # 6. Журнал кассы закрытой продажи удалён, а декабрьская транзакция сохранилась
        rem_txs = session.scalars(select(CashTransaction)).all()
        assert all(tx.sale_id != sale_closed.id for tx in rem_txs)
        rem_mvs = session.scalars(select(CashMovement)).all()
        assert all(mv.sale_id != sale_closed.id for mv in rem_mvs)

        # 7. Будущая продажа оставшегося телефона после очистки правильно считает себестоимость (не 0!)
        future_sale = SalesService.create_sale(
            session=session,
            items=[
                {
                    "product_id": phone_id,
                    "quantity": 1,
                    "unit_price": Decimal("19000.00"),
                    "imei": "490154203237518",
                }
            ],
            currency="TMT",
            exchange_rate=Decimal("20.0000"),
            payments=[{"currency": "TMT", "amount": Decimal("19000.00"), "exchange_rate": Decimal("20.0000")}],
        )
        session.flush()
        # 19000 - (800 * 20) = 3000 TMT прибыли
        assert future_sale.total_amount == Decimal("19000.00")
        from app.models.sale_item import SaleItem

        fsi = session.scalar(select(SaleItem).where(SaleItem.sale_id == future_sale.id))
        assert fsi is not None and Decimal(str(fsi.unit_cost)) == Decimal("800.00")
