"""Консольная утилита ежемесячного закрытия MobileStore (PDF-отчёт + безопасная очистка с паролем).

Запуск:
    Linux:   ./monthly_close.sh   или  .venv/bin/python -m app.monthly_close
    Windows: monthly_close.bat    или  MobileStoreClose.exe
"""

from __future__ import annotations

import argparse
import calendar
import getpass
import hashlib
import hmac
import os
import secrets
import sys
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from html import escape
from pathlib import Path

from sqlalchemy import delete, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import BACKUP_DIR, DATA_DIR, DATABASE_PATH, ensure_app_directories
from app.database.engine import SessionLocal, engine, initialize_database
from app.models.cash_movement import CashMovement
from app.models.cash_register import CashTransaction
from app.models.device_exchange import DeviceExchange
from app.models.expense import Expense
from app.models.product import Product
from app.models.purchase import Purchase
from app.models.purchase_item import PurchaseItem
from app.models.purchase_payment import PurchasePayment
from app.models.purchase_refund import PurchaseRefund
from app.models.sale import Sale
from app.models.sale_item import SaleItem
from app.models.sale_payment import SalePayment
from app.models.settings import Setting
from app.models.stock_item import StockItem
from app.services.backup_service import BackupService
from app.services.cash_service import _convert_currency
from app.services.finance_service import FinanceService
from app.services.purchase_service import (
    batch_purchase_paid_and_refunded,
    is_personal_source_purchase,
)
from app.services.report_service import ReportService
from app.services.sales_service import SalesService
from app.services.settings_service import SettingsService

PASSWORD_KEY = "monthly_close_password_hash"
CENT = Decimal("0.01")
ZERO = Decimal("0.00")
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1


def _d(val) -> Decimal:
    return Decimal(str(val or "0"))


def _m(val) -> Decimal:
    return _d(val).quantize(CENT, rounding=ROUND_HALF_UP)


def _rate(val, fallback: Decimal) -> Decimal:
    r = _d(val)
    return r if r > ZERO else fallback


def _chunked(ids: list[int], size: int = 400):
    for i in range(0, len(ids), size):
        yield ids[i : i + size]


def _default_rate(session: Session) -> Decimal:
    row = session.scalar(select(Setting).where(Setting.key == "default_exchange_rate"))
    try:
        r = Decimal(str(row.value)) if row and row.value else Decimal("20.0000")
        return r if r > ZERO else Decimal("20.0000")
    except Exception:  # noqa: BLE001
        return Decimal("20.0000")


# ---------------------------------------------------------------------------
# Пароль (scrypt + соль, хранится в таблице settings)
# ---------------------------------------------------------------------------


def has_password(session: Session) -> bool:
    row = session.scalar(select(Setting).where(Setting.key == PASSWORD_KEY))
    return bool(row and row.value and row.value.startswith("scrypt$"))


def _hash_password(password: str, salt: bytes) -> str:
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=32,
    )
    return f"scrypt${salt.hex()}${dk.hex()}"


def set_password(session: Session, password: str) -> None:
    if len(password) < 4:
        raise ValueError("Пароль должен содержать минимум 4 символа.")
    encoded = _hash_password(password, secrets.token_bytes(16))
    row = session.scalar(select(Setting).where(Setting.key == PASSWORD_KEY))
    if row is not None:
        row.value = encoded
    else:
        session.add(Setting(key=PASSWORD_KEY, value=encoded))
    session.flush()


def verify_password(session: Session, password: str) -> bool:
    row = session.scalar(select(Setting).where(Setting.key == PASSWORD_KEY))
    if not row or not row.value:
        return False
    parts = row.value.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
    except ValueError:
        return False
    candidate = _hash_password(password, salt)
    return hmac.compare_digest(candidate, row.value)


# ---------------------------------------------------------------------------
# Границы периода и сбор месячного отчёта
# ---------------------------------------------------------------------------


def parse_year_month(raw: str) -> tuple[int, int]:
    cleaned = raw.strip()
    parts = cleaned.split("-")
    if len(parts) != 2:
        raise ValueError("Укажите месяц в формате ГГГГ-ММ (например, 2026-11).")
    year, month = int(parts[0]), int(parts[1])
    if not (2000 <= year <= 2100 and 1 <= month <= 12):
        raise ValueError("Некорректный год или месяц.")
    return year, month


def previous_year_month(today: date | None = None) -> tuple[int, int]:
    ref = today or date.today()
    return (ref.year - 1, 12) if ref.month == 1 else (ref.year, ref.month - 1)


def month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    last_day = calendar.monthrange(year, month)[1]
    return (
        datetime.combine(date(year, month, 1), time.min),
        datetime.combine(date(year, month, last_day), time.max),
    )


def _purchase_debts(
    purchase: Purchase,
    paid: Decimal,
    refunded: Decimal,
) -> tuple[Decimal, Decimal]:
    """Возвращает (debt_to_supplier, supplier_debt_to_store)."""
    if purchase.status == "cancelled":
        return ZERO, max(ZERO, _m(paid - refunded))
    if is_personal_source_purchase(purchase):
        return ZERO, ZERO
    return max(ZERO, _m(_m(purchase.total_amount) - paid)), ZERO


def collect_monthly_report(session: Session, year: int, month: int) -> dict:
    """Собирает полную месячную сводку, динамику по дням и истории операций."""
    start_dt, end_dt = month_bounds(year, month)
    last_day = calendar.monthrange(year, month)[1]
    def_rate = _default_rate(session)

    sales = list(
        session.scalars(
            select(Sale)
            .where(Sale.sale_date.between(start_dt, end_dt))
            .order_by(Sale.sale_date.asc(), Sale.id.asc())
        ).all()
    )
    purchases = list(
        session.scalars(
            select(Purchase)
            .where(Purchase.purchase_date.between(start_dt, end_dt))
            .order_by(Purchase.purchase_date.asc(), Purchase.id.asc())
        ).all()
    )
    expenses = list(
        session.scalars(
            select(Expense)
            .where(Expense.expense_date.between(start_dt, end_dt))
            .order_by(Expense.expense_date.asc(), Expense.id.asc())
        ).all()
    )

    sale_bals = SalesService.batch_sale_balances(session, sales)
    pur_paid_map, pur_ref_map = batch_purchase_paid_and_refunded(session, purchases)

    # Позиции продаж и товаров
    sale_ids = [s.id for s in sales]
    sale_map = {s.id: s for s in sales}
    sale_items_meta: dict[int, list[str]] = {}
    sale_cost_tmt: dict[int, Decimal] = {}
    sale_profit_tmt: dict[int, Decimal] = {}
    segments = {k: {"revenue_tmt": ZERO, "profit_tmt": ZERO, "units": 0} for k in ("imei", "piece", "service", "simurg")}

    for chunk in _chunked(sale_ids):
        rows = session.execute(
            select(SaleItem, Product)
            .join(Product, SaleItem.product_id == Product.id)
            .where(SaleItem.sale_id.in_(chunk))
            .order_by(SaleItem.id.asc())
        ).all()
        for si, prod in rows:
            s = sale_map[si.sale_id]
            qty = int(si.quantity or 0)
            label = f"{prod.name}" + (f" ×{qty}" if qty > 1 else "")
            if si.imei:
                label += f" [{si.imei[-6:]}]"
            sale_items_meta.setdefault(s.id, []).append(label)

            if s.status == "cancelled":
                continue
            s_cur = (s.currency or "TMT").strip().upper()
            s_rate = _rate(s.exchange_rate, def_rate)
            i_cur = (si.currency or s_cur).strip().upper()
            c_cur = (si.cost_currency or s_cur).strip().upper()
            c_rate = _rate(si.cost_exchange_rate, s_rate)

            raw_rev = _d(si.unit_price) * qty - _d(si.discount)
            line_rev_s = _convert_currency(raw_rev, i_cur, s_cur, s_rate)
            line_cost_s = _m(_convert_currency(_d(si.unit_cost) * qty, c_cur, s_cur, c_rate))
            line_rev_tmt = _m(_convert_currency(line_rev_s, s_cur, "TMT", s_rate))
            line_cost_tmt = _m(_convert_currency(line_cost_s, s_cur, "TMT", s_rate))

            # Simurg признаёт прибыль пропорционально оплате
            ratio = Decimal(1)
            if bool(getattr(s, "is_simurg", False)):
                bal = sale_bals.get(s.id)
                total_s = _m(s.total_amount)
                paid_s = bal["paid"] if bal else ZERO
                ratio = min(Decimal(1), paid_s / total_s) if total_s > ZERO else ZERO

            line_profit_tmt = _m((line_rev_tmt - line_cost_tmt) * ratio)
            sale_cost_tmt[s.id] = _m(sale_cost_tmt.get(s.id, ZERO) + line_cost_tmt)
            sale_profit_tmt[s.id] = _m(sale_profit_tmt.get(s.id, ZERO) + line_profit_tmt)

            if getattr(prod, "is_service", False):
                seg = "service"
            elif getattr(prod, "is_phone_unit", False) or si.imei or si.stock_item_id:
                seg = "imei"
            else:
                seg = "piece"
            segments[seg]["revenue_tmt"] = _m(segments[seg]["revenue_tmt"] + line_rev_tmt)
            segments[seg]["profit_tmt"] = _m(segments[seg]["profit_tmt"] + line_profit_tmt)
            segments[seg]["units"] += qty
            if bool(getattr(s, "is_simurg", False)):
                segments["simurg"]["revenue_tmt"] = _m(segments["simurg"]["revenue_tmt"] + line_rev_tmt)
                segments["simurg"]["profit_tmt"] = _m(segments["simurg"]["profit_tmt"] + line_profit_tmt)
                segments["simurg"]["units"] += qty

    # Количество позиций по закупкам
    pur_ids = [p.id for p in purchases]
    pur_units: dict[int, int] = {}
    for chunk in _chunked(pur_ids):
        for pi in session.scalars(select(PurchaseItem).where(PurchaseItem.purchase_id.in_(chunk))).all():
            pur_units[pi.purchase_id] = pur_units.get(pi.purchase_id, 0) + int(pi.quantity or 0)

    # Аккумуляторы KPI и дневная динамика
    daily = {
        day: {
            "date": date(year, month, day).strftime("%Y-%m-%d"),
            "sales_count": 0,
            "revenue_tmt": ZERO,
            "profit_tmt": ZERO,
            "purchases_tmt": ZERO,
            "expenses_tmt": ZERO,
        }
        for day in range(1, last_day + 1)
    }

    rev_tmt_native = ZERO
    rev_usd_native = ZERO
    rev_eq_tmt = ZERO
    cost_eq_tmt = ZERO
    gross_profit_tmt = ZERO
    active_sales_count = 0
    closable_sales_count = 0
    open_sales_rows = []
    sales_rows = []

    for s in sales:
        cur = (s.currency or "TMT").strip().upper()
        sr = _rate(s.exchange_rate, def_rate)
        total = _m(s.total_amount)
        bal = sale_bals.get(s.id, {"paid": ZERO, "customer_debt": ZERO, "store_debt": ZERO})
        debt = bal["customer_debt"]
        sdebt = bal["store_debt"]
        closable = debt == ZERO and sdebt == ZERO
        if closable:
            closable_sales_count += 1

        eq_tmt = _m(_convert_currency(total, cur, "TMT", sr))
        prof_tmt = sale_profit_tmt.get(s.id, ZERO)
        if s.status != "cancelled":
            active_sales_count += 1
            if cur == "USD":
                rev_usd_native = _m(rev_usd_native + total)
            else:
                rev_tmt_native = _m(rev_tmt_native + total)
            rev_eq_tmt = _m(rev_eq_tmt + eq_tmt)
            cost_eq_tmt = _m(cost_eq_tmt + sale_cost_tmt.get(s.id, ZERO))
            gross_profit_tmt = _m(gross_profit_tmt + prof_tmt)
            d_ent = daily[s.sale_date.day]
            d_ent["sales_count"] += 1
            d_ent["revenue_tmt"] = _m(d_ent["revenue_tmt"] + eq_tmt)
            d_ent["profit_tmt"] = _m(d_ent["profit_tmt"] + prof_tmt)

        row_dict = {
            "id": s.id,
            "receipt_number": s.receipt_number,
            "date": s.sale_date.strftime("%Y-%m-%d %H:%M"),
            "customer": (s.customer_name or "—").strip(),
            "is_simurg": bool(getattr(s, "is_simurg", False)),
            "items": ", ".join(sale_items_meta.get(s.id, []))[:120],
            "currency": cur,
            "total": total,
            "paid": bal["paid"],
            "debt": debt if debt > ZERO else sdebt,
            "profit_tmt": prof_tmt,
            "status": s.status,
            "closable": closable,
        }
        sales_rows.append(row_dict)
        if not closable:
            open_sales_rows.append(row_dict)

    pur_tmt_native = ZERO
    pur_usd_native = ZERO
    pur_eq_tmt = ZERO
    active_purchases_count = 0
    closable_purchases_count = 0
    open_purchases_rows = []
    purchase_rows = []

    for p in purchases:
        cur = (p.currency or "USD").strip().upper()
        pr = _rate(p.exchange_rate, def_rate)
        total = _m(p.total_amount)
        paid = pur_paid_map.get(p.id, ZERO)
        refunded = pur_ref_map.get(p.id, ZERO)
        d_sup, s_sup = _purchase_debts(p, paid, refunded)
        closable = d_sup == ZERO and s_sup == ZERO
        if closable:
            closable_purchases_count += 1

        eq_tmt = _m(_convert_currency(total, cur, "TMT", pr))
        if p.status == "active":
            active_purchases_count += 1
            if cur == "USD":
                pur_usd_native = _m(pur_usd_native + total)
            else:
                pur_tmt_native = _m(pur_tmt_native + total)
            pur_eq_tmt = _m(pur_eq_tmt + eq_tmt)
            d_ent = daily[p.purchase_date.day]
            d_ent["purchases_tmt"] = _m(d_ent["purchases_tmt"] + eq_tmt)

        row_dict = {
            "id": p.id,
            "number": f"#{p.id}",
            "date": p.purchase_date.strftime("%Y-%m-%d %H:%M"),
            "supplier": (p.supplier_name or "Şahsy / Üpjünçisiz").strip(),
            "units": pur_units.get(p.id, 0),
            "currency": cur,
            "total": total,
            "paid": paid,
            "debt": d_sup if d_sup > ZERO else s_sup,
            "status": p.status,
            "closable": closable,
        }
        purchase_rows.append(row_dict)
        if not closable:
            open_purchases_rows.append(row_dict)

    exp_tmt_native = ZERO
    exp_usd_native = ZERO
    exp_eq_tmt = ZERO
    expense_rows = []

    for e in expenses:
        cur = (e.currency or "TMT").strip().upper()
        er = _rate(e.exchange_rate, def_rate)
        amt = _m(e.amount)
        eq_tmt = _m(_convert_currency(amt, cur, "TMT", er))
        if cur == "USD":
            exp_usd_native = _m(exp_usd_native + amt)
        else:
            exp_tmt_native = _m(exp_tmt_native + amt)
        exp_eq_tmt = _m(exp_eq_tmt + eq_tmt)
        d_ent = daily[e.expense_date.day]
        d_ent["expenses_tmt"] = _m(d_ent["expenses_tmt"] + eq_tmt)
        expense_rows.append(
            {
                "id": e.id,
                "date": e.expense_date.strftime("%Y-%m-%d %H:%M"),
                "category": e.category,
                "currency": cur,
                "amount": amt,
                "eq_tmt": eq_tmt,
                "description": (e.description or "").strip(),
            }
        )

    net_profit_tmt = _m(gross_profit_tmt - exp_eq_tmt)
    avg_check_tmt = _m(rev_eq_tmt / active_sales_count) if active_sales_count > 0 else ZERO
    margin_pct = _m((gross_profit_tmt / rev_eq_tmt) * Decimal(100)) if rev_eq_tmt > ZERO else ZERO

    active_days = [
        d
        for d in daily.values()
        if d["sales_count"] > 0 or d["purchases_tmt"] > ZERO or d["expenses_tmt"] > ZERO
    ]
    max_day_rev = max((d["revenue_tmt"] for d in active_days), default=ZERO)

    cash_balances = FinanceService.get_register_balances(session)
    stock_val = ReportService.get_stock_valuation(session, exchange_rate=def_rate)

    return {
        "year": year,
        "month": month,
        "period_label": f"{year:04d}-{month:02d}",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "exchange_rate": def_rate,
        "kpi": {
            "revenue_tmt": rev_tmt_native,
            "revenue_usd": rev_usd_native,
            "revenue_eq_tmt": rev_eq_tmt,
            "cost_eq_tmt": cost_eq_tmt,
            "gross_profit_tmt": gross_profit_tmt,
            "expenses_tmt": exp_tmt_native,
            "expenses_usd": exp_usd_native,
            "expenses_eq_tmt": exp_eq_tmt,
            "net_profit_tmt": net_profit_tmt,
            "purchases_tmt": pur_tmt_native,
            "purchases_usd": pur_usd_native,
            "purchases_eq_tmt": pur_eq_tmt,
            "active_sales_count": active_sales_count,
            "active_purchases_count": active_purchases_count,
            "expenses_count": len(expense_rows),
            "avg_check_tmt": avg_check_tmt,
            "margin_pct": margin_pct,
        },
        "segments": segments,
        "daily": active_days,
        "max_day_rev": max_day_rev,
        "sales": sales_rows,
        "purchases": purchase_rows,
        "expenses": expense_rows,
        "closable_sales_count": closable_sales_count,
        "open_sales": open_sales_rows,
        "closable_purchases_count": closable_purchases_count,
        "open_purchases": open_purchases_rows,
        "cash": cash_balances,
        "stock": stock_val,
    }


# ---------------------------------------------------------------------------
# PDF-генератор на встроенном PySide6.QtPrintSupport (0 доп. зависимостей)
# ---------------------------------------------------------------------------


def _fmt(val: Decimal) -> str:
    return f"{_m(val):,.2f}".replace(",", " ")


def build_monthly_html(report: dict) -> str:
    kpi = report["kpi"]
    segs = report["segments"]
    cash = report["cash"]
    stock = report["stock"]
    max_rev = report["max_day_rev"] or Decimal(1)

    def _kpi_card(title: str, main_val: str, sub: str, color: str = "#0F172A") -> str:
        return (
            f'<td style="border:1px solid #E2E8F0; border-radius:6px; padding:8px 10px; background:#F8FAFC; width:20%;">'
            f'<div style="font-size:7.5pt; color:#64748B; text-transform:uppercase;">{escape(title)}</div>'
            f'<div style="font-size:12pt; font-weight:700; color:{color}; margin:3px 0;">{escape(main_val)}</div>'
            f'<div style="font-size:7.5pt; color:#475569;">{escape(sub)}</div>'
            f"</td>"
        )

    kpi_row_1 = "".join(
        [
            _kpi_card(
                "Satyş (Выручка)",
                f"{_fmt(kpi['revenue_eq_tmt'])} TMT",
                f"{_fmt(kpi['revenue_tmt'])} TMT • ${_fmt(kpi['revenue_usd'])} • {kpi['active_sales_count']} çek",
                "#1D4ED8",
            ),
            _kpi_card(
                "Jemi peýda (Валовая)",
                f"{_fmt(kpi['gross_profit_tmt'])} TMT",
                f"Marža {kpi['margin_pct']}% • Ortaça çek {_fmt(kpi['avg_check_tmt'])} TMT",
                "#15803D",
            ),
            _kpi_card(
                "Çykdajylar (Расходы)",
                f"{_fmt(kpi['expenses_eq_tmt'])} TMT",
                f"{_fmt(kpi['expenses_tmt'])} TMT • ${_fmt(kpi['expenses_usd'])} • {kpi['expenses_count']} sany",
                "#B91C1C",
            ),
            _kpi_card(
                "Arassa peýda (Чистая)",
                f"{_fmt(kpi['net_profit_tmt'])} TMT",
                "Jemi peýda − Çykdajylar",
                "#15803D" if kpi["net_profit_tmt"] >= ZERO else "#B91C1C",
            ),
            _kpi_card(
                "Alyşlar (Поступления)",
                f"{_fmt(kpi['purchases_eq_tmt'])} TMT",
                f"{_fmt(kpi['purchases_tmt'])} TMT • ${_fmt(kpi['purchases_usd'])} • {kpi['active_purchases_count']} res.",
                "#0F172A",
            ),
        ]
    )

    seg_rows = "".join(
        f"<tr>"
        f'<td style="border-bottom:1px solid #E2E8F0; padding:4px 6px;">{escape(label)}</td>'
        f'<td style="border-bottom:1px solid #E2E8F0; padding:4px 6px; text-align:right;">{segs[key]["units"]}</td>'
        f'<td style="border-bottom:1px solid #E2E8F0; padding:4px 6px; text-align:right;">{_fmt(segs[key]["revenue_tmt"])} TMT</td>'
        f'<td style="border-bottom:1px solid #E2E8F0; padding:4px 6px; text-align:right; font-weight:600;">{_fmt(segs[key]["profit_tmt"])} TMT</td>'
        f"</tr>"
        for key, label in (
            ("imei", "IMEI telefonlar"),
            ("piece", "Ştuk harytlar / Aksessuarlar"),
            ("service", "Serwis hyzmatlary"),
            ("simurg", "Simurg (içinde)"),
        )
    )

    daily_rows = []
    for d in report["daily"]:
        pct = int(min(100, (d["revenue_tmt"] / max_rev) * Decimal(100))) if max_rev > ZERO else 0
        bar_html = (
            f'<table width="100%" cellspacing="0" cellpadding="0"><tr>'
            f'<td width="{max(pct, 1) if pct > 0 else 0}%" style="background:#2563EB; height:8px;"></td>'
            f'<td width="{100 - (max(pct, 1) if pct > 0 else 0)}%" style="background:#EEF2F6; height:8px;"></td>'
            f"</tr></table>"
        )
        daily_rows.append(
            f"<tr>"
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 6px;">{escape(d["date"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 6px; text-align:right;">{d["sales_count"]}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 6px; text-align:right;">{_fmt(d["revenue_tmt"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 6px; width:140px;">{bar_html}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 6px; text-align:right;">{_fmt(d["profit_tmt"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 6px; text-align:right;">{_fmt(d["purchases_tmt"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 6px; text-align:right;">{_fmt(d["expenses_tmt"])}</td>'
            f"</tr>"
        )
    daily_body = "".join(daily_rows) or '<tr><td colspan="7" style="padding:8px; color:#64748B;">Bu aýda hereket ýok</td></tr>'

    sale_tr = []
    for r in report["sales"]:
        tag = "Simurg" if r["is_simurg"] else "Adaty"
        state = "Ýapyk" if r["closable"] else "BERGI (saklanar)"
        if r["status"] == "cancelled":
            state = "Ýatyrylan" + ("" if r["closable"] else " / BERGI")
        sale_tr.append(
            f"<tr>"
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; white-space:nowrap;">{escape(r["receipt_number"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; white-space:nowrap;">{escape(r["date"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px;">{escape(r["customer"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; white-space:nowrap;">{tag}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; width:28%;">{escape(r["items"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right; white-space:nowrap;">{_fmt(r["total"])} {r["currency"]}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right; white-space:nowrap;">{_fmt(r["paid"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right; white-space:nowrap;">{_fmt(r["debt"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right; white-space:nowrap;">{_fmt(r["profit_tmt"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; white-space:nowrap;">{state}</td>'
            f"</tr>"
        )
    sales_body = "".join(sale_tr) or '<tr><td colspan="10" style="padding:8px; color:#64748B;">Satyş ýok</td></tr>'

    pur_tr = []
    for r in report["purchases"]:
        state = "Ýapyk" if r["closable"] else "BERGI (saklanar)"
        if r["status"] == "cancelled":
            state = "Ýatyrylan" + ("" if r["closable"] else " / BERGI")
        pur_tr.append(
            f"<tr>"
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px;">{escape(r["number"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px;">{escape(r["date"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px;">{escape(r["supplier"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right;">{r["units"]}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right;">{_fmt(r["total"])} {r["currency"]}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right;">{_fmt(r["paid"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right;">{_fmt(r["debt"])}</td>'
            f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px;">{state}</td>'
            f"</tr>"
        )
    pur_body = "".join(pur_tr) or '<tr><td colspan="8" style="padding:8px; color:#64748B;">Alyş ýok</td></tr>'

    exp_tr = [
        f"<tr>"
        f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px;">{escape(r["date"])}</td>'
        f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px;">{escape(r["category"])}</td>'
        f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right;">{_fmt(r["amount"])} {r["currency"]}</td>'
        f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px; text-align:right;">{_fmt(r["eq_tmt"])} TMT</td>'
        f'<td style="border-bottom:1px solid #E2E8F0; padding:3px 5px;">{escape(r["description"])}</td>'
        f"</tr>"
        for r in report["expenses"]
    ]
    exp_body = "".join(exp_tr) or '<tr><td colspan="5" style="padding:8px; color:#64748B;">Çykdajy ýok</td></tr>'

    th_style = "background:#0F172A; color:#FFFFFF; padding:5px 6px; text-align:left; font-size:8pt;"
    th_r = "background:#0F172A; color:#FFFFFF; padding:5px 6px; text-align:right; font-size:8pt;"

    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family: 'Segoe UI', 'Arial', 'Tahoma', 'DejaVu Sans', sans-serif; font-size: 8.5pt; color: #0F172A;">
  <h2 style="margin:0 0 2px 0; color:#0F172A;">MobileStore — Aýlyk hasabat ({escape(report['period_label'])})</h2>
  <p style="margin:0 0 12px 0; color:#64748B; font-size:8pt;">
    Taýýarlandy: {escape(report['generated_at'])} &nbsp;•&nbsp;
    Kurs: 1 USD = {report['exchange_rate']} TMT &nbsp;•&nbsp;
    Kassa (saklanýar): <b>{_fmt(cash['tmt_balance'])} TMT</b> / <b>${_fmt(cash['usd_balance'])}</b> &nbsp;•&nbsp;
    Ammar (saklanýar): <b>{_fmt(stock['total_in_tmt'])} TMT</b> (${_fmt(stock['total_in_usd'])})
  </p>

  <table width="100%" cellspacing="6" cellpadding="0" style="margin-bottom:12px;">
    <tr>{kpi_row_1}</tr>
  </table>

  <h3 style="margin:10px 0 4px 0; font-size:10pt;">Segmentler boýunça</h3>
  <table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; margin-bottom:12px;">
    <thead><tr>
      <th style="{th_style}">Segment</th>
      <th style="{th_r}">Sany</th>
      <th style="{th_r}">Satyş (TMT ekw.)</th>
      <th style="{th_r}">Peýda (TMT ekw.)</th>
    </tr></thead>
    <tbody>{seg_rows}</tbody>
  </table>

  <h3 style="margin:10px 0 4px 0; font-size:10pt;">Günler boýunça dinamika (TMT ekw.)</h3>
  <table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; margin-bottom:14px;">
    <thead><tr>
      <th style="{th_style}">Sene</th>
      <th style="{th_r}">Çek</th>
      <th style="{th_r}">Satyş</th>
      <th style="{th_style}">Grafik</th>
      <th style="{th_r}">Peýda</th>
      <th style="{th_r}">Alyş</th>
      <th style="{th_r}">Çykdajy</th>
    </tr></thead>
    <tbody>{daily_body}</tbody>
  </table>

  <h3 style="margin:12px 0 4px 0; font-size:10pt;">Satyş taryhy ({len(report['sales'])} çek • ýapyk: {report['closable_sales_count']} • bergili: {len(report['open_sales'])})</h3>
  <table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; margin-bottom:14px;">
    <thead><tr>
      <th style="{th_style}">Çek №</th>
      <th style="{th_style}">Sene</th>
      <th style="{th_style}">Müşderi</th>
      <th style="{th_style}">Görnüşi</th>
      <th style="{th_style}">Harytlar</th>
      <th style="{th_r}">Jemi</th>
      <th style="{th_r}">Tölendi</th>
      <th style="{th_r}">Bergi</th>
      <th style="{th_r}">Peýda (TMT)</th>
      <th style="{th_style}">Ýagdaýy</th>
    </tr></thead>
    <tbody>{sales_body}</tbody>
  </table>

  <h3 style="margin:12px 0 4px 0; font-size:10pt;">Alyş / Giriş taryhy ({len(report['purchases'])} resminama • ýapyk: {report['closable_purchases_count']} • bergili: {len(report['open_purchases'])})</h3>
  <table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; margin-bottom:14px;">
    <thead><tr>
      <th style="{th_style}">№</th>
      <th style="{th_style}">Sene</th>
      <th style="{th_style}">Üpjünçi</th>
      <th style="{th_r}">Sany</th>
      <th style="{th_r}">Jemi</th>
      <th style="{th_r}">Tölendi</th>
      <th style="{th_r}">Bergi</th>
      <th style="{th_style}">Ýagdaýy</th>
    </tr></thead>
    <tbody>{pur_body}</tbody>
  </table>

  <h3 style="margin:12px 0 4px 0; font-size:10pt;">Çykdajy taryhy ({len(report['expenses'])} sany)</h3>
  <table width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse; margin-bottom:10px;">
    <thead><tr>
      <th style="{th_style}">Sene</th>
      <th style="{th_style}">Kategoriýa</th>
      <th style="{th_r}">Jemi</th>
      <th style="{th_r}">TMT ekw.</th>
      <th style="{th_style}">Bellik</th>
    </tr></thead>
    <tbody>{exp_body}</tbody>
  </table>

  <p style="font-size:7.5pt; color:#64748B; margin-top:10px;">
    Bellik: Aýlyk arassalamada diňe ýapyk (bergisiz) satyşlar, alyşlar, çykdajylar we şol aýyň kassa žurnaly arassalanýar.
    Kassanyň galyndysy, ammar galyndylary, öz bahalary we açyk bergiler (Simurg/müşderi/üpjünçi) saklanýar.
  </p>
</body>
</html>"""


def render_monthly_pdf(report: dict, output_path: Path) -> Path:
    """Рендерит HTML-отчёт в PDF через PySide6 QPrinter без сторонних библиотек."""
    # На Linux используем offscreen (Fontconfig + FreeType работают штатно без X11/Wayland).
    # На Windows offscreen нельзя форсировать: его QPA-бэкенд не грузит C:\Windows\Fonts и рисует квадраты вместо букв.
    if sys.platform != "win32":
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    from PySide6.QtGui import QFont, QFontDatabase, QPageLayout, QPageSize, QTextDocument
    from PySide6.QtPrintSupport import QPrinter
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Страховка на случай запуска под offscreen на Windows: подгружаем системные TTF вручную
    chosen_family = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"
    if sys.platform == "win32":
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for pair in (("segoeui.ttf", "segoeuib.ttf"), ("arial.ttf", "arialbd.ttf"), ("tahoma.ttf", "tahomabd.ttf")):
            reg_path = fonts_dir / pair[0]
            if reg_path.exists():
                fid = QFontDatabase.addApplicationFont(str(reg_path))
                bold_path = fonts_dir / pair[1]
                if bold_path.exists():
                    QFontDatabase.addApplicationFont(str(bold_path))
                fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
                if fams:
                    chosen_family = fams[0]
                break

    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(output_path))
    printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    printer.setPageOrientation(QPageLayout.Orientation.Landscape)

    doc = QTextDocument()
    doc.setDefaultFont(QFont(chosen_family, 8))
    doc.setHtml(build_monthly_html(report))
    doc.print_(printer)

    if not output_path.exists() or output_path.stat().st_size < 1024:
        raise RuntimeError(f"PDF не был создан или оказался пустым: {output_path}")
    with output_path.open("rb") as fh:
        if not fh.read(5).startswith(b"%PDF-"):
            raise RuntimeError(f"Файл не является валидным PDF: {output_path}")
    return output_path


# ---------------------------------------------------------------------------
# Безопасное обнуление закрытого месяца (сохраняет кассу, остатки, себестоимость, долги)
# ---------------------------------------------------------------------------


def purge_closed_month(session: Session, year: int, month: int) -> dict:
    """Удаляет закрытые операции месяца в одной транзакции, не затрагивая кассу, остатки и долги."""
    start_dt, end_dt = month_bounds(year, month)

    sales = list(session.scalars(select(Sale).where(Sale.sale_date.between(start_dt, end_dt))).all())
    purchases = list(
        session.scalars(select(Purchase).where(Purchase.purchase_date.between(start_dt, end_dt))).all()
    )

    sale_bals = SalesService.batch_sale_balances(session, sales)
    closable_sale_ids = [
        s.id
        for s in sales
        if sale_bals[s.id]["customer_debt"] == ZERO and sale_bals[s.id]["store_debt"] == ZERO
    ]
    closable_sale_set = set(closable_sale_ids)

    pur_paid, pur_ref = batch_purchase_paid_and_refunded(session, purchases)
    closable_pur_ids = []
    for p in purchases:
        d_sup, s_sup = _purchase_debts(p, pur_paid.get(p.id, ZERO), pur_ref.get(p.id, ZERO))
        if d_sup == ZERO and s_sup == ZERO:
            closable_pur_ids.append(p.id)
    closable_pur_set = set(closable_pur_ids)

    # 1. Замораживаем себестоимость штучных товаров с остатком > 0 до удаления закупок
    frozen_product_costs = 0
    if closable_pur_ids:
        stocked_prods = session.scalars(
            select(Product).where(
                Product.is_active.is_(True),
                Product.stock_quantity > 0,
                Product.is_phone_unit.is_(False),
                Product.is_service.is_(False),
            )
        ).all()
        for prod in stocked_prods:
            if SettingsService.get_product_default_cost(prod.id, session=session) is not None:
                continue
            latest = session.execute(
                select(PurchaseItem.unit_cost, Purchase.currency)
                .join(Purchase, PurchaseItem.purchase_id == Purchase.id)
                .where(PurchaseItem.product_id == prod.id, Purchase.status == "active")
                .order_by(Purchase.purchase_date.desc(), PurchaseItem.id.desc())
            ).first()
            if latest:
                SettingsService.set_product_default_cost(prod.id, latest[0], latest[1], session=session)
                frozen_product_costs += 1

    # 2. Замораживаем себестоимость и отвязываем purchase_id у StockItem из удаляемых закупок
    detached_stock_items = 0
    candidate_orphan_stock_ids: set[int] = set()
    if closable_pur_ids:
        pur_map = {p.id: p for p in purchases if p.id in closable_pur_set}
        pi_cost_by_key: dict[tuple[int, int], Decimal] = {}
        for chunk in _chunked(closable_pur_ids):
            for pi in session.scalars(select(PurchaseItem).where(PurchaseItem.purchase_id.in_(chunk))).all():
                pi_cost_by_key[(pi.purchase_id, pi.product_id)] = _m(pi.unit_cost)
            for st in session.scalars(select(StockItem).where(StockItem.purchase_id.in_(chunk))).all():
                if st.unit_cost is None and st.purchase_id is not None:
                    c_val = pi_cost_by_key.get((st.purchase_id, st.product_id))
                    pur_obj = pur_map.get(st.purchase_id)
                    if c_val is not None and pur_obj is not None:
                        st.unit_cost = c_val
                        st.cost_currency = (pur_obj.currency or "USD").strip().upper()
                        st.cost_exchange_rate = pur_obj.exchange_rate
                st.purchase_id = None
                detached_stock_items += 1
                if st.status != "in_stock":
                    candidate_orphan_stock_ids.add(st.id)

    # 3. Запоминаем stock_item_id из удаляемых SaleItem (для подчистки проданных/отменённых)
    for chunk in _chunked(closable_sale_ids):
        for si_stock_id in session.scalars(
            select(SaleItem.stock_item_id).where(
                SaleItem.sale_id.in_(chunk),
                SaleItem.stock_item_id.is_not(None),
            )
        ).all():
            if si_stock_id is not None:
                candidate_orphan_stock_ids.add(int(si_stock_id))

    # 4. DeviceExchange: удаляем закрытые за период; у будущих обменов обнуляем FK на удалённые продажи
    exchanges_deleted = 0
    all_exchanges = session.scalars(select(DeviceExchange)).all()
    for ex in all_exchanges:
        in_period = start_dt <= ex.exchange_date <= end_dt
        orig_closable = ex.original_sale_id is None or ex.original_sale_id in closable_sale_set
        if in_period and orig_closable:
            session.delete(ex)
            exchanges_deleted += 1
        elif ex.original_sale_id in closable_sale_set:
            ex.original_sale_id = None
            ex.original_sale_item_id = None
    session.flush()

    # 5. Журнал кассы (CashTransaction и CashMovement) — удаляем без изменения cash_registers.balance
    # Транзакции, привязанные к ОСТАЮЩИМСЯ открытым продажам/закупкам, не трогаем!
    closable_pp_ids: list[int] = []
    closable_pr_ids: list[int] = []
    for chunk in _chunked(closable_pur_ids):
        closable_pp_ids.extend(
            session.scalars(select(PurchasePayment.id).where(PurchasePayment.purchase_id.in_(chunk))).all()
        )
        closable_pr_ids.extend(
            session.scalars(select(PurchaseRefund.id).where(PurchaseRefund.purchase_id.in_(chunk))).all()
        )

    cash_tx_deleted = 0
    for chunk in _chunked(closable_sale_ids):
        res = session.execute(delete(CashTransaction).where(CashTransaction.sale_id.in_(chunk)))
        cash_tx_deleted += res.rowcount or 0
    res = session.execute(
        delete(CashTransaction).where(
            CashTransaction.transaction_date.between(start_dt, end_dt),
            CashTransaction.sale_id.is_(None),
        )
    )
    cash_tx_deleted += res.rowcount or 0

    cash_mv_deleted = 0
    for chunk in _chunked(closable_sale_ids):
        res = session.execute(delete(CashMovement).where(CashMovement.sale_id.in_(chunk)))
        cash_mv_deleted += res.rowcount or 0
    for chunk in _chunked(closable_pp_ids):
        res = session.execute(delete(CashMovement).where(CashMovement.purchase_payment_id.in_(chunk)))
        cash_mv_deleted += res.rowcount or 0
    for chunk in _chunked(closable_pr_ids):
        res = session.execute(delete(CashMovement).where(CashMovement.purchase_refund_id.in_(chunk)))
        cash_mv_deleted += res.rowcount or 0
    res = session.execute(
        delete(CashMovement).where(
            CashMovement.movement_date.between(start_dt, end_dt),
            CashMovement.sale_id.is_(None),
            CashMovement.purchase_payment_id.is_(None),
            CashMovement.purchase_refund_id.is_(None),
        )
    )
    cash_mv_deleted += res.rowcount or 0

    # 6. Удаление закрытых продаж (строго по порядку FK)
    for chunk in _chunked(closable_sale_ids):
        session.execute(delete(SalePayment).where(SalePayment.sale_id.in_(chunk)))
        session.execute(delete(SaleItem).where(SaleItem.sale_id.in_(chunk)))
        session.execute(delete(Sale).where(Sale.id.in_(chunk)))

    # 7. Удаление закрытых закупок
    for chunk in _chunked(closable_pur_ids):
        session.execute(delete(PurchaseRefund).where(PurchaseRefund.purchase_id.in_(chunk)))
        session.execute(delete(PurchasePayment).where(PurchasePayment.purchase_id.in_(chunk)))
        session.execute(delete(PurchaseItem).where(PurchaseItem.purchase_id.in_(chunk)))
        session.execute(delete(Purchase).where(Purchase.id.in_(chunk)))

    # 8. Удаление расходов за период
    exp_res = session.execute(delete(Expense).where(Expense.expense_date.between(start_dt, end_dt)))
    expenses_deleted = exp_res.rowcount or 0

    # 9. Подчищаем проданные/отменённые StockItem, на которые больше никто не ссылается
    orphan_stock_deleted = 0
    if candidate_orphan_stock_ids:
        cand_list = sorted(candidate_orphan_stock_ids)
        referenced: set[int] = set()
        for chunk in _chunked(cand_list):
            referenced.update(
                int(x)
                for x in session.scalars(select(SaleItem.stock_item_id).where(SaleItem.stock_item_id.in_(chunk))).all()
                if x is not None
            )
            for old_id, new_id in session.execute(
                select(DeviceExchange.old_stock_item_id, DeviceExchange.new_stock_item_id).where(
                    or_(
                        DeviceExchange.old_stock_item_id.in_(chunk),
                        DeviceExchange.new_stock_item_id.in_(chunk),
                    )
                )
            ).all():
                if old_id is not None:
                    referenced.add(int(old_id))
                if new_id is not None:
                    referenced.add(int(new_id))
        to_remove = [sid for sid in cand_list if sid not in referenced]
        for chunk in _chunked(to_remove):
            res = session.execute(
                delete(StockItem).where(StockItem.id.in_(chunk), StockItem.status != "in_stock")
            )
            orphan_stock_deleted += res.rowcount or 0

    session.flush()
    return {
        "sales_deleted": len(closable_sale_ids),
        "sales_kept_open": len(sales) - len(closable_sale_ids),
        "purchases_deleted": len(closable_pur_ids),
        "purchases_kept_open": len(purchases) - len(closable_pur_ids),
        "expenses_deleted": expenses_deleted,
        "exchanges_deleted": exchanges_deleted,
        "cash_tx_deleted": cash_tx_deleted,
        "cash_mv_deleted": cash_mv_deleted,
        "orphan_stock_deleted": orphan_stock_deleted,
        "frozen_product_costs": frozen_product_costs,
        "detached_stock_items": detached_stock_items,
    }


# ---------------------------------------------------------------------------
# Интерактивный CLI
# ---------------------------------------------------------------------------


def _prompt_new_password(prompt_title: str = "Новый пароль (мин. 4 символа): ") -> str:
    while True:
        pwd1 = getpass.getpass(prompt_title)
        if len(pwd1) < 4:
            print("Пароль слишком короткий (минимум 4 символа).")
            continue
        pwd2 = getpass.getpass("Повторите пароль: ")
        if pwd1 != pwd2:
            print("Пароли не совпадают. Попробуйте снова.")
            continue
        return pwd1


def _authenticate(session: Session) -> bool:
    if not has_password(session):
        print("Первый запуск: задайте пароль для утилиты закрытия месяца.")
        pwd = _prompt_new_password("Задайте пароль (мин. 4 символа): ")
        set_password(session, pwd)
        session.commit()
        print("✔ Пароль сохранён.\n")
        return True

    for attempt in range(1, 6):
        pwd = getpass.getpass("Введите пароль: ")
        if verify_password(session, pwd):
            return True
        left = 5 - attempt
        print(f"Неверный пароль. Осталось попыток: {left}" if left else "Слишком много неверных попыток.")
    return False


def _handle_change_password(session: Session) -> int:
    new_pwd = _prompt_new_password("Новый пароль (мин. 4 символа): ")
    set_password(session, new_pwd)
    session.commit()
    print("✔ Пароль успешно изменён.")
    return 0


def _run_close_flow(
    session: Session,
    year: int,
    month: int,
    output_path: Path | None,
    export_only: bool,
) -> int:
    ym = f"{year:04d}-{month:02d}"
    pdf_path = output_path or (DATA_DIR / "reports" / f"monthly_{ym}.pdf")

    report = collect_monthly_report(session, year, month)
    kpi = report["kpi"]
    print(f"\n=== Сводка за {ym} ===")
    print(f"Выручка:       {_fmt(kpi['revenue_eq_tmt'])} TMT ({kpi['active_sales_count']} чеков)")
    print(f"Валовая приб.: {_fmt(kpi['gross_profit_tmt'])} TMT (маржа {kpi['margin_pct']}%)")
    print(f"Расходы:       {_fmt(kpi['expenses_eq_tmt'])} TMT ({kpi['expenses_count']} записей)")
    print(f"Чистая приб.:  {_fmt(kpi['net_profit_tmt'])} TMT")
    print(f"Поступления:   {_fmt(kpi['purchases_eq_tmt'])} TMT ({kpi['active_purchases_count']} документов)")
    print(
        f"Касса (НЕ обнуляется): {_fmt(report['cash']['tmt_balance'])} TMT / "
        f"${_fmt(report['cash']['usd_balance'])}"
    )
    print(
        f"К очистке: закрытых продаж {report['closable_sales_count']} "
        f"(открытых/Simurg сохранится: {len(report['open_sales'])}), "
        f"закрытых закупок {report['closable_purchases_count']} "
        f"(открытых сохранится: {len(report['open_purchases'])}), "
        f"расходов {kpi['expenses_count']}."
    )

    render_monthly_pdf(report, pdf_path)
    print(f"\n✔ PDF-отчёт сохранён: {pdf_path}")

    if export_only:
        return 0

    print("\nВНИМАНИЕ: Перед очисткой закройте окно MobileStore, чтобы не было блокировки БД.")
    confirm = input(f"Обнулить закрытые операции за {ym} (касса и долги сохранятся)? [y/N]: ").strip().lower()
    if confirm not in ("y", "yes", "д", "да"):
        print("Очистка отменена. PDF-отчёт сохранён.")
        return 0

    if DATABASE_PATH.exists():
        backup_path = BackupService.create_backup(
            target_dir=BACKUP_DIR,
            prefix=f"pre_close_{ym}",
            apply_retention=False,
        )
        print(f"✔ Автобэкап создан: {backup_path}")

    stats = purge_closed_month(session, year, month)
    session.commit()

    # Сжимаем файл SQLite вне транзакции
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text("VACUUM"))
    except SQLAlchemyError:
        pass

    print(
        f"\n✔ Месяц {ym} закрыт!\n"
        f"  Удалено продаж: {stats['sales_deleted']} (открытых сохранено: {stats['sales_kept_open']})\n"
        f"  Удалено поступлений: {stats['purchases_deleted']} (открытых сохранено: {stats['purchases_kept_open']})\n"
        f"  Удалено расходов: {stats['expenses_deleted']}, обменов: {stats['exchanges_deleted']}, "
        f"записей журнала кассы: {stats['cash_tx_deleted'] + stats['cash_mv_deleted']}\n"
        f"  Заморожено себестоимостей товаров: {stats['frozen_product_costs']}, "
        f"отвязано IMEI от закупок: {stats['detached_stock_items']}\n"
        f"  Касса осталась без изменений."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="MobileStore: экспорт месячной сводки в PDF и безопасное обнуление периода (кроме кассы)."
    )
    parser.add_argument("--month", help="Период в формате ГГГГ-ММ (например, 2026-11).")
    parser.add_argument("--output", help="Путь для сохранения PDF-файла.")
    parser.add_argument("--export-only", action="store_true", help="Только экспорт в PDF без очистки базы.")
    parser.add_argument("--change-password", action="store_true", help="Сменить пароль утилиты.")
    args = parser.parse_args(argv)

    ensure_app_directories()
    initialize_database()

    print("=== MobileStore: Закрытие месяца (PDF + очистка) ===")
    print(f"База данных: {DATABASE_PATH}\n")

    with SessionLocal() as session:
        if not _authenticate(session):
            return 1

        if args.change_password:
            return _handle_change_password(session)

        out_path = Path(args.output).resolve() if args.output else None
        if args.month:
            try:
                year, month = parse_year_month(args.month)
            except ValueError as exc:
                print(f"Ошибка: {exc}")
                return 2
            return _run_close_flow(session, year, month, out_path, args.export_only)

        # Интерактивное меню
        default_y, default_m = previous_year_month()
        default_ym = f"{default_y:04d}-{default_m:02d}"
        print("Выберите действие:")
        print("  1. Экспортировать месяц в PDF и обнулить закрытые операции (кроме кассы)")
        print("  2. Только экспортировать месяц в PDF (без обнуления)")
        print("  3. Сменить пароль")
        print("  0. Выход")
        choice = input("\nВаш выбор [1]: ").strip() or "1"

        if choice == "0":
            return 0
        if choice == "3":
            return _handle_change_password(session)
        if choice not in ("1", "2"):
            print("Неизвестный пункт меню.")
            return 2

        raw_month = input(f"Введите месяц (ГГГГ-ММ) [{default_ym}]: ").strip() or default_ym
        try:
            year, month = parse_year_month(raw_month)
        except ValueError as exc:
            print(f"Ошибка: {exc}")
            return 2
        return _run_close_flow(session, year, month, out_path, export_only=(choice == "2"))


if __name__ == "__main__":
    sys.exit(main())
