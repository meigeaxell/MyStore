"""Сервис данных и расчётов для новой главной панели MobileStore.

Особенности:
- Все фильтры по датам выполняются на уровне SQL;
- Пакетное признание прибыли Simurg (1 запрос вместо N+1);
- Чанкование IN (...) по 500 элементов;
- Все 3 среза фильтра (all / imei / piece) считаются за один проход;
- Ноль session.commit() при чтении и ноль захардкоженного курса 19.5.
"""

from __future__ import annotations

import calendar
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.category import Category
from app.models.expense import Expense
from app.models.product import Product
from app.models.purchase import Purchase
from app.models.purchase_item import PurchaseItem
from app.models.purchase_payment import PurchasePayment
from app.models.sale import Sale
from app.models.sale_item import SaleItem
from app.models.sale_payment import SalePayment
from app.models.settings import Setting
from app.models.stock_item import StockItem
from app.repositories.product_repository import get_low_stock_products_detailed
from app.services.finance_service import FinanceService
from app.services.purchase_service import is_personal_source_purchase
from app.services.settings_service import SettingsService
from app.ui.dashboard.models import (
    ZERO,
    Bucket,
    DashboardData,
    GoalProgress,
    KpiValue,
    Money,
    PlanProgress,
    RunwayRow,
    SlowStock,
    SlowStockRow,
    TimeScale,
    TopRow,
)
from app.ui.dashboard.timescale import previous_period_range

CHUNK_SIZE = 500


def _money(val: Decimal | float | str | None) -> Decimal:
    if val is None:
        return ZERO
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _safe_rate(raw_rate: Decimal | float | str | None, fallback: Decimal) -> Decimal:
    if raw_rate is not None:
        try:
            r = Decimal(str(raw_rate))
            if r > ZERO:
                return r
        except (InvalidOperation, ValueError, TypeError):
            return fallback if fallback > ZERO else Decimal("1.0000")
    return fallback if fallback > ZERO else Decimal("1.0000")


def _convert(amount: Decimal, src_cur: str, dst_cur: str, rate: Decimal) -> Decimal:
    s = (src_cur or "TMT").strip().upper()
    d = (dst_cur or "TMT").strip().upper()
    if s == d:
        return _money(amount)
    if s == "USD" and d == "TMT":
        return _money(amount * rate)
    if s == "TMT" and d == "USD":
        return _money(amount / rate) if rate > ZERO else ZERO
    return _money(amount)


def _chunked(seq: list[int], size: int = CHUNK_SIZE) -> Iterable[list[int]]:
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


@dataclass(frozen=True)
class SaleLineResult:
    sale_curr: str
    rev_in_sale_curr: Decimal
    cost_in_sale_curr: Decimal
    profit_in_sale_curr: Decimal
    rev_eq_tmt: Decimal
    profit_eq_tmt: Decimal
    is_imei: bool


def is_imei_sale_item(
    imei: str | None,
    stock_item_id: int | None,
    product_id: int,
    phone_unit_ids: set[int],
) -> bool:
    return bool((imei or "").strip() or stock_item_id is not None or product_id in phone_unit_ids)


def compute_sale_line(
    *,
    quantity: int,
    unit_price: Decimal,
    discount: Decimal,
    item_currency: str | None,
    unit_cost: Decimal,
    cost_currency: str | None,
    cost_exchange_rate: Decimal | None,
    sale_currency: str,
    sale_exchange_rate: Decimal | None,
    default_rate: Decimal,
    prof_ratio: Decimal,
    is_imei: bool,
) -> SaleLineResult:
    """Единая чистая функция расчёта строки продажи (выручка, себестоимость, прибыль, eq_tmt)."""
    s_rate = _safe_rate(sale_exchange_rate, default_rate)
    sale_curr = (sale_currency or "TMT").strip().upper()
    item_curr = (item_currency or sale_curr).strip().upper()

    qty = max(0, int(quantity or 0))
    raw_line = max(ZERO, (_money(unit_price) * qty) - _money(discount))
    rev_in_sale_curr = _convert(raw_line, item_curr, sale_curr, s_rate)

    c_curr = (cost_currency or sale_curr).strip().upper()
    c_rate = _safe_rate(cost_exchange_rate, s_rate)
    raw_cost = _money(unit_cost) * qty
    cost_in_sale_curr = _convert(raw_cost, c_curr, sale_curr, c_rate)

    profit_in_sale_curr = _money((rev_in_sale_curr - cost_in_sale_curr) * prof_ratio)

    rev_eq_tmt = _convert(rev_in_sale_curr, sale_curr, "TMT", s_rate)
    profit_eq_tmt = _convert(profit_in_sale_curr, sale_curr, "TMT", s_rate)

    return SaleLineResult(
        sale_curr=sale_curr,
        rev_in_sale_curr=rev_in_sale_curr,
        cost_in_sale_curr=cost_in_sale_curr,
        profit_in_sale_curr=profit_in_sale_curr,
        rev_eq_tmt=rev_eq_tmt,
        profit_eq_tmt=profit_eq_tmt,
        is_imei=is_imei,
    )


def compute_purchase_line(
    *,
    unit_cost: Decimal,
    eff_qty: int,
    purchase_currency: str,
    purchase_exchange_rate: Decimal | None,
    default_rate: Decimal,
) -> tuple[str, Decimal, Decimal]:
    """Единая чистая функция расчёта строки закупки -> (currency, amount, eq_tmt)."""
    cur = (purchase_currency or "USD").strip().upper()
    p_rate = _safe_rate(purchase_exchange_rate, default_rate)
    amt = _money(_money(unit_cost) * max(0, int(eff_qty)))
    eq_tmt = _convert(amt, cur, "TMT", p_rate)
    return cur, amt, eq_tmt


def calc_delta_pct(cur: Decimal, prev: Decimal) -> tuple[int | None, bool]:
    """Возвращает (delta_pct, is_new).
    - prev == 0 и cur > 0 -> (None, True) («Täze»)
    - оба нуля -> (None, False)
    - иначе округлённый процент ((cur - prev) / prev * 100).
    """
    if prev == ZERO:
        if cur > ZERO:
            return None, True
        return None, False
    pct = ((cur - prev) / abs(prev)) * Decimal(100)
    return int(pct.quantize(Decimal(1), rounding=ROUND_HALF_UP)), False


def heat_levels(values: list[Decimal]) -> list[int]:
    """Уровни 0..4 по квантилям nearest-rank (q25, q50, q75) для ненулевых значений."""
    if not values:
        return []
    non_zero = sorted(v for v in values if v > ZERO)
    if not non_zero:
        return [0] * len(values)

    n = len(non_zero)
    if n < 4:
        # Назначаем уровни по рангу среди уникальных ненулевых значений
        uniq = sorted(set(non_zero))
        u_len = len(uniq)
        rank_map: dict[Decimal, int] = {}
        for idx, val in enumerate(uniq):
            if u_len == 1:
                rank_map[val] = 4
            else:
                lvl = 1 + round((idx / (u_len - 1)) * 3)
                rank_map[val] = max(1, min(4, lvl))
        return [0 if v <= ZERO else rank_map[v] for v in values]

    def _quantile(p: float) -> Decimal:
        pos = max(0, min(n - 1, math.ceil(p * n) - 1))
        return non_zero[pos]

    q25 = _quantile(0.25)
    q50 = _quantile(0.50)
    q75 = _quantile(0.75)

    out: list[int] = []
    for v in values:
        if v <= ZERO:
            out.append(0)
        elif v <= q25:
            out.append(1)
        elif v <= q50:
            out.append(2)
        elif v <= q75:
            out.append(3)
        else:
            out.append(4)
    return out


class DashboardService:
    """Агрегация данных для новой главной панели без блокировки GUI и без N+1."""

    @staticmethod
    def _batch_simurg_recognition(
        session: Session,
        simurg_sales: list[Sale],
        default_rate: Decimal,
    ) -> dict[int, tuple[Decimal, datetime | None]]:
        """Пакетно считает (prof_ratio, recog_dt) для всех Simurg-продаж за 1 SQL-запрос."""
        result: dict[int, tuple[Decimal, datetime | None]] = {}
        if not simurg_sales:
            return result

        sale_ids = [s.id for s in simurg_sales]
        sale_map = {s.id: s for s in simurg_sales}
        paid_by_sale: dict[int, Decimal] = {sid: ZERO for sid in sale_ids}

        for chunk in _chunked(sale_ids):
            pay_rows = session.scalars(
                select(SalePayment).where(
                    SalePayment.sale_id.in_(chunk),
                    SalePayment.payment_type.in_(("payment", "write_off")),
                )
            ).all()
            for p in pay_rows:
                sale = sale_map.get(p.sale_id)
                if sale is None:
                    continue
                p_rate = _safe_rate(p.exchange_rate or sale.exchange_rate, default_rate)
                conv = _convert(_money(p.amount), p.currency, sale.currency, p_rate)
                paid_by_sale[p.sale_id] = _money(paid_by_sale[p.sale_id] + conv)

        for s in simurg_sales:
            total = _money(s.total_amount)
            paid = paid_by_sale.get(s.id, ZERO)
            if paid <= ZERO or total <= ZERO:
                result[s.id] = (Decimal(0), None)
            else:
                ratio = min(Decimal(1), paid / total)
                # Прибыль Simurg после выплаты записывается задним числом на дату продажи
                result[s.id] = (ratio, s.sale_date)

        return result

    @staticmethod
    def load(
        session: Session,
        scale: TimeScale,
        today: date | None = None,
        exchange_rate: Decimal | None = None,
        analytics_cfg: dict | None = None,
    ) -> DashboardData:
        ref = today or date.today()
        rate = _safe_rate(
            exchange_rate if exchange_rate is not None else SettingsService.get_default_exchange_rate(),
            Decimal("18.2000"),
        )
        cfg = analytics_cfg or SettingsService.get_dashboard_analytics_config()
        runway_days = max(1, int(cfg.get("runway_window_days", 30)))
        lead_time_days = max(1, int(cfg.get("lead_time_days", 3)))
        slow_days = max(1, int(cfg.get("slow_stock_days", 30)))
        plan_tmt: Decimal | None = cfg.get("monthly_sales_plan_tmt")

        # Временные окна: основной период, LFL прошлый период, 14-дневный sparkline, окно runway, календарный месяц плана
        focus_ref = ref if scale.start.date() <= ref <= scale.end.date() else scale.end.date()
        cur_lfl_start, cur_lfl_end, prev_start, prev_end = previous_period_range(
            scale.level, focus_ref, ref
        )

        spark_start_d = ref - timedelta(days=13)
        spark_start = datetime.combine(spark_start_d, time.min)
        spark_end = datetime.combine(ref, time.max)
        today_start = datetime.combine(ref, time.min)
        today_end = datetime.combine(ref, time.max)

        runway_start = datetime.combine(ref - timedelta(days=runway_days - 1), time.min)
        slow_cutoff = datetime.combine(ref - timedelta(days=slow_days), time.min)

        plan_month_y = focus_ref.year
        plan_month_m = focus_ref.month
        plan_days = calendar.monthrange(plan_month_y, plan_month_m)[1]
        plan_start = datetime.combine(date(plan_month_y, plan_month_m, 1), time.min)
        plan_end = datetime.combine(date(plan_month_y, plan_month_m, plan_days), time.max)

        min_sale_dt = min(scale.start, prev_start, spark_start, runway_start, slow_cutoff, plan_start, today_start)
        max_sale_dt = max(scale.end, prev_end, spark_end, plan_end, today_end)
        min_pur_dt = min(scale.start, prev_start, spark_start)
        max_pur_dt = max(scale.end, prev_end, spark_end)

        # 1. Загружаем нужные активные продажи и Simurg за охватывающий диапазон
        sales_rows = session.scalars(
            select(Sale).where(
                Sale.status != "cancelled",
                (Sale.sale_date.between(min_sale_dt, max_sale_dt)) | (Sale.is_simurg.is_(True)),
            )
        ).all()
        sale_by_id = {s.id: s for s in sales_rows}

        simurg_sales = [s for s in sales_rows if bool(getattr(s, "is_simurg", False))]
        simurg_recog = DashboardService._batch_simurg_recognition(session, simurg_sales, rate)

        # Оставляем только продажи, попадающие в какое-либо из окон по sale_date или recog_dt
        relevant_sale_ids: list[int] = []
        for s in sales_rows:
            in_sale_win = s.sale_date is not None and min_sale_dt <= s.sale_date <= max_sale_dt
            if bool(getattr(s, "is_simurg", False)):
                ratio, recog_dt = simurg_recog.get(s.id, (Decimal(0), None))
                in_recog_win = (
                    ratio > Decimal(0)
                    and recog_dt is not None
                    and min_sale_dt <= recog_dt <= max_sale_dt
                )
                if in_sale_win or in_recog_win or ratio < Decimal(1):
                    relevant_sale_ids.append(s.id)
            elif in_sale_win:
                relevant_sale_ids.append(s.id)

        # 2. Загружаем SaleItem чанками + метаданные товаров/категорий
        sale_items: list[SaleItem] = []
        for chunk in _chunked(relevant_sale_ids):
            sale_items.extend(
                session.scalars(select(SaleItem).where(SaleItem.sale_id.in_(chunk))).all()
            )

        # Справочник всех активных товаров и категорий (1 запрос)
        prod_cat_rows = session.execute(
            select(Product, Category.name)
            .outerjoin(Category, Product.category_id == Category.id)
        ).all()
        prod_map: dict[int, Product] = {}
        cat_name_by_prod: dict[int, str] = {}
        phone_unit_ids: set[int] = set()
        service_ids: set[int] = set()
        for prod, cname in prod_cat_rows:
            prod_map[prod.id] = prod
            cat_name_by_prod[prod.id] = cname or "Kategoriýasyz"
            if getattr(prod, "is_phone_unit", False):
                phone_unit_ids.add(prod.id)
            if getattr(prod, "is_service", False):
                service_ids.add(prod.id)

        # Состояние проданных IMEI-устройств (для целей Täze / B/U telefon)
        sold_si_ids = sorted({int(si.stock_item_id) for si in sale_items if si.stock_item_id})
        si_cond_map: dict[int, str] = {}
        for chunk in _chunked(sold_si_ids):
            for sid_k, cond_k in session.execute(
                select(StockItem.id, StockItem.condition).where(StockItem.id.in_(chunk))
            ).all():
                si_cond_map[int(sid_k)] = (cond_k or "new").strip().lower()

        # Расходы за охватывающий диапазон (1 SQL-запрос)
        min_exp_dt = min(scale.start, prev_start, spark_start)
        max_exp_dt = max(scale.end, prev_end, spark_end)
        exp_rows = session.scalars(
            select(Expense).where(Expense.expense_date.between(min_exp_dt, max_exp_dt))
        ).all()
        cur_exp_money = Money()
        lfl_cur_exp = ZERO
        lfl_prev_exp = ZERO
        spark_exp = [ZERO] * 14
        for exp in exp_rows:
            if exp.expense_date is None:
                continue
            e_cur = (exp.currency or "TMT").strip().upper()
            e_rate = _safe_rate(exp.exchange_rate, rate)
            e_amt = _money(exp.amount)
            e_eq = _convert(e_amt, e_cur, "TMT", e_rate)
            e_dt = exp.expense_date
            if spark_start <= e_dt <= spark_end:
                ex_idx = (e_dt.date() - spark_start_d).days
                if 0 <= ex_idx < 14:
                    spark_exp[ex_idx] = _money(spark_exp[ex_idx] + e_eq)
            if cur_lfl_start <= e_dt <= cur_lfl_end:
                lfl_cur_exp = _money(lfl_cur_exp + e_eq)
            elif prev_start <= e_dt <= prev_end:
                lfl_prev_exp = _money(lfl_prev_exp + e_eq)
            if scale.start <= e_dt <= scale.end:
                cur_exp_money = cur_exp_money.add(
                    Money(
                        usd=e_amt if e_cur == "USD" else ZERO,
                        tmt=e_amt if e_cur != "USD" else ZERO,
                        eq_tmt=e_eq,
                    )
                )

        # 3. Загружаем закупки за охватывающий диапазон (SQL-фильтр)
        pur_rows = session.scalars(
            select(Purchase).where(
                Purchase.status == "active",
                Purchase.purchase_date.between(min_pur_dt, max_pur_dt),
            )
        ).all()
        pur_by_id = {p.id: p for p in pur_rows}
        pur_ids = list(pur_by_id.keys())

        pur_items: list[PurchaseItem] = []
        pur_stock_counts: dict[tuple[int, int], int] = {}
        for chunk in _chunked(pur_ids):
            pur_items.extend(
                session.scalars(
                    select(PurchaseItem).where(PurchaseItem.purchase_id.in_(chunk))
                ).all()
            )
            for pid_k, prod_k in session.execute(
                select(StockItem.purchase_id, StockItem.product_id).where(
                    StockItem.purchase_id.in_(chunk)
                )
            ).all():
                if pid_k is not None:
                    key = (int(pid_k), int(prod_k))
                    pur_stock_counts[key] = pur_stock_counts.get(key, 0) + 1

        # 4. Инициализируем бакеты и аккумуляторы
        buckets = [
            Bucket(title=scale.titles[i], focus_date=scale.focus_dates[i])
            for i in range(len(scale.labels))
        ]
        bucket_receipts: dict[str, list[set[int]]] = {
            f: [set() for _ in buckets] for f in ("all", "imei", "piece")
        }

        # Аккумуляторы KPI (текущий период, LFL текущий/прошлый, 14-дневный sparkline)
        cur_sales_money = Money()
        cur_sales_cash_tmt = ZERO
        cur_sales_simurg_tmt = ZERO
        cur_profit_money = Money()
        cur_pur_money = Money()

        lfl_cur_sales = ZERO
        lfl_prev_sales = ZERO
        lfl_cur_profit = ZERO
        lfl_prev_profit = ZERO
        lfl_cur_pur = ZERO
        lfl_prev_pur = ZERO

        spark_sales = [ZERO] * 14
        spark_profit = [ZERO] * 14
        spark_pur = [ZERO] * 14

        today_receipt_ids: set[int] = set()
        today_sales_tmt = ZERO
        today_sales_usd = ZERO
        plan_fact_tmt = ZERO
        goal_segments = ("all", "piece", "imei", "new_phone", "used_phone", "simurg", "service")
        month_sales_by_seg: dict[str, Decimal] = {seg: ZERO for seg in goal_segments}
        month_profit_by_seg: dict[str, Decimal] = {seg: ZERO for seg in goal_segments}
        month_sales_lines: list[tuple[frozenset[str], Decimal]] = []
        month_profit_lines: list[tuple[frozenset[str], Decimal]] = []
        cur_profit_by_filter: dict[str, Money] = {f: Money() for f in ("all", "imei", "piece")}

        # Для Топ-5 по прибыли (по товарам и по брендам для каждого фильтра)
        top_prod_acc: dict[str, dict[int, list]] = {f: {} for f in ("all", "imei", "piece")}
        top_brand_acc: dict[str, dict[str, list]] = {f: {} for f in ("all", "imei", "piece")}
        period_profit_by_filter: dict[str, Decimal] = {f: ZERO for f in ("all", "imei", "piece")}

        # Для Runway и SlowStock
        sold_in_runway: dict[int, int] = {}
        sold_in_slow: set[int] = set()

        # 5. Единый проход по SaleItem
        for si in sale_items:
            sale = sale_by_id.get(si.sale_id)
            if sale is None or sale.sale_date is None:
                continue

            is_sim = bool(getattr(sale, "is_simurg", False))
            # Прибыль от всех продаж (включая Simurg) признаётся сразу в момент продажи
            prof_ratio, recog_dt = Decimal(1), sale.sale_date

            imei_flag = is_imei_sale_item(si.imei, si.stock_item_id, si.product_id, phone_unit_ids)
            line = compute_sale_line(
                quantity=int(si.quantity or 0),
                unit_price=_money(si.unit_price),
                discount=_money(si.discount),
                item_currency=si.currency,
                unit_cost=_money(si.unit_cost),
                cost_currency=si.cost_currency,
                cost_exchange_rate=si.cost_exchange_rate,
                sale_currency=sale.currency,
                sale_exchange_rate=sale.exchange_rate,
                default_rate=rate,
                prof_ratio=prof_ratio,
                is_imei=imei_flag,
            )
            qty = max(0, int(si.quantity or 0))
            sale_dt = sale.sale_date

            # Runway / SlowStock окна
            if runway_start <= sale_dt <= today_end:
                sold_in_runway[si.product_id] = sold_in_runway.get(si.product_id, 0) + qty
            if slow_cutoff <= sale_dt <= today_end:
                sold_in_slow.add(si.product_id)

            # Сегодняшние продажи
            if today_start <= sale_dt <= today_end:
                today_receipt_ids.add(sale.id)
                if line.sale_curr == "USD":
                    today_sales_usd = _money(today_sales_usd + line.rev_in_sale_curr)
                else:
                    today_sales_tmt = _money(today_sales_tmt + line.rev_in_sale_curr)

            # План месяца (календарный месяц focus_ref) — по всем сегментам целей
            is_srv_item = si.product_id in service_ids
            line_segs = ["all"]
            if is_srv_item:
                line_segs.append("service")
            elif imei_flag:
                line_segs.append("imei")
                cond_k = si_cond_map.get(int(si.stock_item_id), "new") if si.stock_item_id else "new"
                line_segs.append("used_phone" if cond_k == "used" else "new_phone")
            else:
                line_segs.append("piece")
            if is_sim:
                line_segs.append("simurg")

            line_seg_set = frozenset(line_segs)
            if plan_start <= sale_dt <= plan_end:
                plan_fact_tmt = _money(plan_fact_tmt + line.rev_eq_tmt)
                month_sales_lines.append((line_seg_set, line.rev_eq_tmt))
                for seg in line_segs:
                    month_sales_by_seg[seg] = _money(month_sales_by_seg[seg] + line.rev_eq_tmt)
            if prof_ratio > Decimal(0) and recog_dt is not None and plan_start <= recog_dt <= plan_end:
                month_profit_lines.append((line_seg_set, line.profit_eq_tmt))
                for seg in line_segs:
                    month_profit_by_seg[seg] = _money(month_profit_by_seg[seg] + line.profit_eq_tmt)

            # Sparkline (14 дней)
            if spark_start <= sale_dt <= spark_end:
                s_idx = (sale_dt.date() - spark_start_d).days
                if 0 <= s_idx < 14:
                    spark_sales[s_idx] = _money(spark_sales[s_idx] + line.rev_eq_tmt)
            if prof_ratio > Decimal(0) and recog_dt is not None and spark_start <= recog_dt <= spark_end:
                p_idx = (recog_dt.date() - spark_start_d).days
                if 0 <= p_idx < 14:
                    spark_profit[p_idx] = _money(spark_profit[p_idx] + line.profit_eq_tmt)

            # LFL KPI сравнения
            if cur_lfl_start <= sale_dt <= cur_lfl_end:
                lfl_cur_sales = _money(lfl_cur_sales + line.rev_eq_tmt)
            elif prev_start <= sale_dt <= prev_end:
                lfl_prev_sales = _money(lfl_prev_sales + line.rev_eq_tmt)

            if prof_ratio > Decimal(0) and recog_dt is not None:
                if cur_lfl_start <= recog_dt <= cur_lfl_end:
                    lfl_cur_profit = _money(lfl_cur_profit + line.profit_eq_tmt)
                elif prev_start <= recog_dt <= prev_end:
                    lfl_prev_profit = _money(lfl_prev_profit + line.profit_eq_tmt)

            # Основной период: бакеты + KPI + Топ-5
            b_idx = scale.index_of(sale_dt)
            prof_b_idx = (
                scale.index_of(recog_dt)
                if (prof_ratio > Decimal(0) and recog_dt is not None)
                else None
            )
            matching_filters = ("all", "imei" if imei_flag else "piece")

            if b_idx is not None:
                rev_money = Money(
                    usd=line.rev_in_sale_curr if line.sale_curr == "USD" else ZERO,
                    tmt=line.rev_in_sale_curr if line.sale_curr != "USD" else ZERO,
                    eq_tmt=line.rev_eq_tmt,
                )
                cur_sales_money = cur_sales_money.add(rev_money)
                if is_sim:
                    cur_sales_simurg_tmt = _money(cur_sales_simurg_tmt + line.rev_eq_tmt)
                else:
                    cur_sales_cash_tmt = _money(cur_sales_cash_tmt + line.rev_eq_tmt)
                for fkey in matching_filters:
                    sl = buckets[b_idx].by_filter[fkey]
                    sl.sales = sl.sales.add(rev_money)
                    bucket_receipts[fkey][b_idx].add(sale.id)

            if prof_b_idx is not None and prof_ratio > Decimal(0):
                prof_money = Money(
                    usd=line.profit_in_sale_curr if line.sale_curr == "USD" else ZERO,
                    tmt=line.profit_in_sale_curr if line.sale_curr != "USD" else ZERO,
                    eq_tmt=line.profit_eq_tmt,
                )
                cur_profit_money = cur_profit_money.add(prof_money)
                prod = prod_map.get(si.product_id)
                brand_key = ((prod.brand if prod else "") or "Brendsiz").strip() or "Brendsiz"
                for fkey in matching_filters:
                    sl = buckets[prof_b_idx].by_filter[fkey]
                    sl.profit = sl.profit.add(prof_money)
                    cur_profit_by_filter[fkey] = cur_profit_by_filter[fkey].add(prof_money)
                    period_profit_by_filter[fkey] = _money(
                        period_profit_by_filter[fkey] + line.profit_eq_tmt
                    )
                    # Топ по товарам
                    entry_p = top_prod_acc[fkey].get(si.product_id)
                    if entry_p is None:
                        top_prod_acc[fkey][si.product_id] = [line.profit_eq_tmt, qty]
                    else:
                        entry_p[0] = _money(entry_p[0] + line.profit_eq_tmt)
                        entry_p[1] += qty
                    # Топ по брендам
                    entry_b = top_brand_acc[fkey].get(brand_key)
                    if entry_b is None:
                        top_brand_acc[fkey][brand_key] = [line.profit_eq_tmt, qty]
                    else:
                        entry_b[0] = _money(entry_b[0] + line.profit_eq_tmt)
                        entry_b[1] += qty

        for fkey in ("all", "imei", "piece"):
            for i, rset in enumerate(bucket_receipts[fkey]):
                buckets[i].by_filter[fkey].receipts_count = len(rset)

        # 6. Единый проход по PurchaseItem
        remaining_imei = dict(pur_stock_counts)
        for pi in pur_items:
            pur = pur_by_id.get(pi.purchase_id)
            if pur is None or pur.purchase_date is None:
                continue
            qty_total = max(0, int(pi.quantity or 0))
            if qty_total <= 0:
                continue

            if pi.product_id in phone_unit_ids:
                imei_qty = qty_total
            else:
                key = (int(pi.purchase_id), int(pi.product_id))
                avail = remaining_imei.get(key, 0)
                imei_qty = min(qty_total, avail)
                if imei_qty > 0:
                    remaining_imei[key] = avail - imei_qty
            piece_qty = max(0, qty_total - imei_qty)

            p_dt = pur.purchase_date
            p_cur, total_amt, total_eq = compute_purchase_line(
                unit_cost=_money(pi.unit_cost),
                eff_qty=qty_total,
                purchase_currency=pur.currency,
                purchase_exchange_rate=pur.exchange_rate,
                default_rate=rate,
            )

            # Sparkline & LFL для закупок
            if spark_start <= p_dt <= spark_end:
                sp_idx = (p_dt.date() - spark_start_d).days
                if 0 <= sp_idx < 14:
                    spark_pur[sp_idx] = _money(spark_pur[sp_idx] + total_eq)
            if cur_lfl_start <= p_dt <= cur_lfl_end:
                lfl_cur_pur = _money(lfl_cur_pur + total_eq)
            elif prev_start <= p_dt <= prev_end:
                lfl_prev_pur = _money(lfl_prev_pur + total_eq)

            b_idx = scale.index_of(p_dt)
            if b_idx is not None:
                all_money = Money(
                    usd=total_amt if p_cur == "USD" else ZERO,
                    tmt=total_amt if p_cur != "USD" else ZERO,
                    eq_tmt=total_eq,
                )
                cur_pur_money = cur_pur_money.add(all_money)
                buckets[b_idx].by_filter["all"].purchases = (
                    buckets[b_idx].by_filter["all"].purchases.add(all_money)
                )
                if imei_qty > 0:
                    _, i_amt, i_eq = compute_purchase_line(
                        unit_cost=_money(pi.unit_cost),
                        eff_qty=imei_qty,
                        purchase_currency=pur.currency,
                        purchase_exchange_rate=pur.exchange_rate,
                        default_rate=rate,
                    )
                    im_money = Money(
                        usd=i_amt if p_cur == "USD" else ZERO,
                        tmt=i_amt if p_cur != "USD" else ZERO,
                        eq_tmt=i_eq,
                    )
                    buckets[b_idx].by_filter["imei"].purchases = (
                        buckets[b_idx].by_filter["imei"].purchases.add(im_money)
                    )
                if piece_qty > 0:
                    _, pc_amt, pc_eq = compute_purchase_line(
                        unit_cost=_money(pi.unit_cost),
                        eff_qty=piece_qty,
                        purchase_currency=pur.currency,
                        purchase_exchange_rate=pur.exchange_rate,
                        default_rate=rate,
                    )
                    pc_money = Money(
                        usd=pc_amt if p_cur == "USD" else ZERO,
                        tmt=pc_amt if p_cur != "USD" else ZERO,
                        eq_tmt=pc_eq,
                    )
                    buckets[b_idx].by_filter["piece"].purchases = (
                        buckets[b_idx].by_filter["piece"].purchases.add(pc_money)
                    )

        # 7. Топ-5 по прибыли (товары и бренды)
        top_products_by_filter: dict[str, list[TopRow]] = {}
        top_brands_by_filter: dict[str, list[TopRow]] = {}
        for fkey in ("all", "imei", "piece"):
            tot_p = period_profit_by_filter[fkey]
            # Товары (только прибыльные > 0)
            p_candidates = [
                (pid, vals[0], vals[1])
                for pid, vals in top_prod_acc[fkey].items()
                if vals[0] > ZERO
            ]
            p_candidates.sort(key=lambda x: x[1], reverse=True)
            p_rows: list[TopRow] = []
            for pid, prof_val, qty_val in p_candidates[:5]:
                prod = prod_map.get(pid)
                pname = prod.name if prod else f"#{pid}"
                brand_str = (prod.brand or "").strip() if prod else ""
                cat_str = cat_name_by_prod.get(pid, "")
                sub = " • ".join(x for x in (brand_str, cat_str) if x)
                share = (
                    _money((prof_val / tot_p) * Decimal(100)) if tot_p > ZERO else ZERO
                )
                p_rows.append(
                    TopRow(
                        item_id=pid,
                        name=pname,
                        subtitle=sub,
                        profit_eq_tmt=prof_val,
                        share_pct=share,
                        units_sold=qty_val,
                    )
                )
            top_products_by_filter[fkey] = p_rows

            # Бренды (только прибыльные > 0)
            b_candidates = [
                (bname, vals[0], vals[1])
                for bname, vals in top_brand_acc[fkey].items()
                if vals[0] > ZERO
            ]
            b_candidates.sort(key=lambda x: x[1], reverse=True)
            b_rows: list[TopRow] = []
            for bname, prof_val, qty_val in b_candidates[:5]:
                share = (
                    _money((prof_val / tot_p) * Decimal(100)) if tot_p > ZERO else ZERO
                )
                b_rows.append(
                    TopRow(
                        item_id=None,
                        name=bname,
                        subtitle=f"{qty_val} sany satyldy",
                        profit_eq_tmt=prof_val,
                        share_pct=share,
                        units_sold=qty_val,
                    )
                )
            top_brands_by_filter[fkey] = b_rows

        # 8. Касса, Simurg, долги поставщикам, оценка склада (строго O(1) SQL без N+1!)
        balances = FinanceService.get_register_balances(session)
        cash_usd = _money(balances["usd_balance"])
        cash_tmt = _money(balances["tmt_balance"])
        cash_eq_tmt = _money(cash_tmt + (cash_usd * rate))

        # 8a. Simurg summary из уже загруженных simurg_sales + simurg_recog + sale_items (0 лишних SQL)
        sim_total_debt = {"USD": ZERO, "TMT": ZERO}
        sim_ready_amt = {"USD": ZERO, "TMT": ZERO}
        sim_pending_amt = {"USD": ZERO, "TMT": ZERO}
        sim_open_sales = 0
        sim_ready_sales = 0
        sim_total_items = 0
        sim_ready_items = 0
        sim_pending_items = 0
        items_cnt_by_sale: dict[int, int] = {}
        for si in sale_items:
            items_cnt_by_sale[si.sale_id] = items_cnt_by_sale.get(si.sale_id, 0) + max(0, int(si.quantity or 0))
        for s in simurg_sales:
            cur_s = (s.currency or "TMT").strip().upper()
            if cur_s not in ("USD", "TMT"):
                continue
            tot_s = _money(s.total_amount)
            ratio_s, _ = simurg_recog.get(s.id, (Decimal(0), None))
            paid_s = _money(tot_s * ratio_s)
            rem_s = max(ZERO, _money(tot_s - paid_s))
            if rem_s <= ZERO:
                continue
            sim_open_sales += 1
            ic = items_cnt_by_sale.get(s.id, 0)
            sim_total_items += ic
            sim_total_debt[cur_s] = _money(sim_total_debt[cur_s] + rem_s)
            payout_d = s.simurg_payout_date.date() if s.simurg_payout_date else (
                (s.sale_date.date() + timedelta(days=5)) if s.sale_date else ref
            )
            if ref >= payout_d:
                sim_ready_sales += 1
                sim_ready_items += ic
                sim_ready_amt[cur_s] = _money(sim_ready_amt[cur_s] + rem_s)
            else:
                sim_pending_items += ic
                sim_pending_amt[cur_s] = _money(sim_pending_amt[cur_s] + rem_s)

        simurg = {
            "total_debt": sim_total_debt,
            "ready_amount": sim_ready_amt,
            "pending_amount": sim_pending_amt,
            "total_items_count": sim_total_items,
            "ready_items_count": sim_ready_items,
            "pending_items_count": sim_pending_items,
            "open_sales_count": sim_open_sales,
            "ready_sales_count": sim_ready_sales,
            "rows": [],
        }

        # 8b. Долги поставщикам (только активные закупки с поставщиком: <= 2 SQL-запроса)
        sup_payables = {"USD": ZERO, "TMT": ZERO}
        sup_purchases = session.scalars(
            select(Purchase).where(
                Purchase.status == "active",
                Purchase.supplier_name.is_not(None),
                Purchase.supplier_name != "",
            )
        ).all()
        sup_purchases = [p for p in sup_purchases if not is_personal_source_purchase(p)]
        if sup_purchases:
            sp_ids = [p.id for p in sup_purchases]
            sp_map = {p.id: p for p in sup_purchases}
            paid_by_pur: dict[int, Decimal] = {pid: ZERO for pid in sp_ids}
            for chunk in _chunked(sp_ids):
                for pp in session.scalars(
                    select(PurchasePayment).where(PurchasePayment.purchase_id.in_(chunk))
                ).all():
                    pur = sp_map.get(pp.purchase_id)
                    if pur is None:
                        continue
                    pp_rate = _safe_rate(pp.exchange_rate or pur.exchange_rate, rate)
                    paid_by_pur[pp.purchase_id] = _money(
                        paid_by_pur[pp.purchase_id]
                        + _convert(_money(pp.amount), pp.currency, pur.currency, pp_rate)
                    )
            for pur in sup_purchases:
                cur_p = (pur.currency or "USD").strip().upper()
                if cur_p in sup_payables:
                    rem_p = max(ZERO, _money(_money(pur.total_amount) - paid_by_pur.get(pur.id, ZERO)))
                    sup_payables[cur_p] = _money(sup_payables[cur_p] + rem_p)

        debts = {
            "customer_debts": {"USD": ZERO, "TMT": ZERO},
            "simurg_debts": dict(sim_total_debt),
            "supplier_payables": sup_payables,
            "store_debts_to_customers": {"USD": ZERO, "TMT": ZERO},
            "supplier_debts_to_store": {"USD": ZERO, "TMT": ZERO},
        }

        cash_money = Money(
            usd=cash_usd,
            tmt=cash_tmt,
            eq_tmt=cash_eq_tmt,
        )

        # KPI словарь
        s_delta, s_new = calc_delta_pct(lfl_cur_sales, lfl_prev_sales)
        p_delta, p_new = calc_delta_pct(lfl_cur_profit, lfl_prev_profit)
        pur_delta, pur_new = calc_delta_pct(lfl_cur_pur, lfl_prev_pur)
        e_delta, e_new = calc_delta_pct(lfl_cur_exp, lfl_prev_exp)
        kpi = {
            "sales": KpiValue("sales", cur_sales_money, lfl_prev_sales, s_delta, s_new, spark_sales),
            "profit": KpiValue("profit", cur_profit_money, lfl_prev_profit, p_delta, p_new, spark_profit),
            "purchases": KpiValue("purchases", cur_pur_money, lfl_prev_pur, pur_delta, pur_new, spark_pur),
            "expenses": KpiValue("expenses", cur_exp_money, lfl_prev_exp, e_delta, e_new, spark_exp),
            "cash": KpiValue("cash", cash_money, None, None, False, []),
        }

        # 9. Предзагрузка себестоимости и целей (1 запрос settings + 1 запрос последних закупок)
        setting_rows = session.scalars(
            select(Setting).where(
                Setting.key.in_(("product_default_costs", "dashboard_monthly_goals"))
            )
        ).all()
        settings_fast = {r.key: r.value for r in setting_rows}
        raw_dc_val = settings_fast.get("product_default_costs")
        raw_goals_val = settings_fast.get("dashboard_monthly_goals")
        default_costs_map: dict[int, tuple[Decimal, str]] = {}
        if raw_dc_val:
            try:
                parsed_dc = json.loads(raw_dc_val)
                if isinstance(parsed_dc, dict):
                    for k_str, entry in parsed_dc.items():
                        if isinstance(entry, dict) and "unit_cost" in entry:
                            c_val = _money(entry["unit_cost"])
                            c_cur = str(entry.get("currency", "USD")).strip().upper()
                            if c_val > ZERO and c_cur in ("USD", "TMT"):
                                default_costs_map[int(k_str)] = (c_val, c_cur)
            except (ValueError, TypeError, InvalidOperation):
                pass

        last_pur_date_map: dict[int, datetime] = {}
        last_pur_cost_map: dict[int, tuple[Decimal, str]] = {}
        for prod_id_r, p_cost, p_curr, p_dt in session.execute(
            select(PurchaseItem.product_id, PurchaseItem.unit_cost, Purchase.currency, Purchase.purchase_date)
            .join(Purchase, PurchaseItem.purchase_id == Purchase.id)
            .where(Purchase.status == "active")
            .order_by(Purchase.purchase_date.desc(), PurchaseItem.id.desc())
        ).all():
            pid_i = int(prod_id_r)
            if pid_i not in last_pur_cost_map:
                last_pur_cost_map[pid_i] = (_money(p_cost), (p_curr or "USD").strip().upper())
            if p_dt is not None and pid_i not in last_pur_date_map:
                last_pur_date_map[pid_i] = p_dt

        def _fast_unit_cost(pid: int, st: StockItem | None = None) -> tuple[Decimal, str]:
            if st is not None and st.unit_cost is not None:
                return _money(st.unit_cost), (st.cost_currency or "USD").strip().upper()
            if st is None and pid in default_costs_map:
                return default_costs_map[pid]
            if pid in last_pur_cost_map:
                return last_pur_cost_map[pid]
            if pid in default_costs_map:
                return default_costs_map[pid]
            return ZERO, "USD"

        # 9b. Оценка склада + IMEI остатки + SlowStock (1 запрос stock_items)
        in_stock_rows = session.execute(
            select(StockItem, Purchase.purchase_date)
            .outerjoin(Purchase, StockItem.purchase_id == Purchase.id)
            .where(StockItem.status == "in_stock")
        ).all()
        new_phones = 0
        used_phones = 0
        imei_items_by_prod: dict[int, list[StockItem]] = {}
        slow_rows: list[SlowStockRow] = []

        for st, p_date in in_stock_rows:
            prod = prod_map.get(st.product_id)
            if prod is None or not prod.is_active or getattr(prod, "is_service", False):
                continue
            if st.condition == "new":
                new_phones += 1
            else:
                used_phones += 1
            imei_items_by_prod.setdefault(st.product_id, []).append(st)

            recv_dt = p_date or st.created_at
            if recv_dt is not None:
                age_d = (ref - recv_dt.date()).days
                if age_d >= slow_days:
                    u_cost, u_curr = _fast_unit_cost(st.product_id, st)
                    frozen_tmt = _convert(u_cost, u_curr, "TMT", rate)
                    pname = prod.name
                    sub = f"IMEI {st.imei1}" if st.imei1 else cat_name_by_prod.get(st.product_id, "")
                    slow_rows.append(
                        SlowStockRow(
                            product_id=st.product_id,
                            name=pname,
                            subtitle=sub,
                            qty=1,
                            age_days=age_d,
                            frozen_tmt=frozen_tmt,
                        )
                    )

        # Оценка склада (1:1 с ReportService.get_stock_valuation) + Runway + SlowStock
        val_usd_native = ZERO
        val_tmt_native = ZERO
        val_total_units = 0
        val_devices_count = 0
        val_acc_count = 0
        by_cat_map: dict[int, dict] = {}
        runway_all: list[RunwayRow] = []
        imei_sold_prod_ids = {si.product_id for si in sale_items if si.imei or si.stock_item_id}

        for pid, prod in prod_map.items():
            if not prod.is_active or getattr(prod, "is_service", False):
                continue
            is_phone = bool(getattr(prod, "is_phone_unit", False))
            imei_list = imei_items_by_prod.get(pid, [])
            imei_cnt = len(imei_list)
            raw_qty = max(0, int(prod.stock_quantity or 0))
            stock_qty = imei_cnt if is_phone else raw_qty
            min_qty = max(0, int(prod.min_stock_quantity or 0))
            sold_n = sold_in_runway.get(pid, 0)
            avg_daily = (Decimal(sold_n) / Decimal(runway_days)) if sold_n > 0 else ZERO

            brand_str = (prod.brand or "").strip()
            cat_str = cat_name_by_prod.get(pid, "Kategoriýasyz")
            sub = " • ".join(x for x in (brand_str, cat_str) if x)

            # Оценка склада для активного товара с остатком > 0
            if raw_qty > 0:
                val_total_units += raw_qty
                val_devices_count += imei_cnt
                cat_id = int(prod.category_id or 0)
                c_ent = by_cat_map.get(cat_id)
                if c_ent is None:
                    c_ent = {
                        "category_id": cat_id,
                        "category_name": cat_str,
                        "products_count": 0,
                        "devices_count": 0,
                        "accessories_count": 0,
                        "total_units": 0,
                        "usd_native": ZERO,
                        "tmt_native": ZERO,
                    }
                    by_cat_map[cat_id] = c_ent
                c_ent["products_count"] += 1
                c_ent["devices_count"] += imei_cnt
                c_ent["total_units"] += raw_qty

                for st in imei_list:
                    u_c, u_cur = _fast_unit_cost(pid, st)
                    if u_cur == "USD":
                        val_usd_native = _money(val_usd_native + u_c)
                        c_ent["usd_native"] = _money(c_ent["usd_native"] + u_c)
                    else:
                        val_tmt_native = _money(val_tmt_native + u_c)
                        c_ent["tmt_native"] = _money(c_ent["tmt_native"] + u_c)

                rem_q = max(0, raw_qty - imei_cnt)
                if rem_q > 0:
                    val_acc_count += rem_q
                    c_ent["accessories_count"] += rem_q
                    u_c, u_cur = _fast_unit_cost(pid, None)
                    lv = _money(u_c * rem_q)
                    if u_cur == "USD":
                        val_usd_native = _money(val_usd_native + lv)
                        c_ent["usd_native"] = _money(c_ent["usd_native"] + lv)
                    else:
                        val_tmt_native = _money(val_tmt_native + lv)
                        c_ent["tmt_native"] = _money(c_ent["tmt_native"] + lv)

            # Runway логика (6.9): ТОЛЬКО штучные товары (телефоны по IMEI и услуги исключены полностью)
            is_imei_only_prod = is_phone or (imei_cnt > 0 and imei_cnt >= raw_qty)
            if not is_imei_only_prod and pid not in phone_unit_ids:
                if stock_qty == 0 and (sold_n > 0 or min_qty > 0):
                    # Дополнительно проверяем, не являлся ли товар исключительно IMEI-позицией в прошлых продажах
                    if not (min_qty == 0 and pid in imei_sold_prod_ids):
                        runway_all.append(
                            RunwayRow(pid, prod.name, sub, 0, min_qty, avg_daily, 0, "out")
                        )
                elif avg_daily > ZERO:
                    d_left = math.ceil(float(Decimal(stock_qty) / avg_daily))
                    if d_left <= lead_time_days:
                        st_code = "critical"
                    elif d_left <= 7:
                        st_code = "warn"
                    else:
                        st_code = "ok"
                    if d_left <= 14 or stock_qty <= min_qty:
                        runway_all.append(
                            RunwayRow(pid, prod.name, sub, stock_qty, min_qty, avg_daily, d_left, st_code)
                        )
                elif stock_qty <= min_qty and min_qty > 0:
                    runway_all.append(
                        RunwayRow(pid, prod.name, sub, stock_qty, min_qty, ZERO, None, "no_sales")
                    )

            # Залежавшийся штучный товар (6.10): только если есть приход старше порога
            if not getattr(prod, "is_phone_unit", False) and stock_qty > 0 and pid not in sold_in_slow:
                lp = last_pur_date_map.get(pid)
                if lp is not None:
                    age_d = (ref - lp.date()).days
                    if age_d >= slow_days:
                        u_cost, u_curr = _fast_unit_cost(pid, None)
                        frozen_tmt = _convert(_money(u_cost * stock_qty), u_curr, "TMT", rate)
                        if frozen_tmt > ZERO:
                            slow_rows.append(
                                SlowStockRow(
                                    product_id=pid,
                                    name=prod.name,
                                    subtitle=f"{stock_qty} sany • {sub}" if sub else f"{stock_qty} sany",
                                    qty=stock_qty,
                                    age_days=age_d,
                                    frozen_tmt=frozen_tmt,
                                )
                            )

        by_cat_list = []
        for c_ent in by_cat_map.values():
            c_ent["total_in_usd"] = _money(c_ent["usd_native"] + (c_ent["tmt_native"] / rate))
            c_ent["total_in_tmt"] = _money(c_ent["tmt_native"] + (c_ent["usd_native"] * rate))
            by_cat_list.append(c_ent)
        by_cat_list.sort(key=lambda x: x["total_in_tmt"], reverse=True)

        stock_val = {
            "usd_native": val_usd_native,
            "tmt_native": val_tmt_native,
            "total_in_usd": _money(val_usd_native + (val_tmt_native / rate)),
            "total_in_tmt": _money(val_tmt_native + (val_usd_native * rate)),
            "exchange_rate": rate,
            "total_units": val_total_units,
            "devices_count": val_devices_count,
            "accessories_count": val_acc_count,
            "by_category": by_cat_list,
        }

        def _runway_sort_key(r: RunwayRow) -> tuple[int, int, str]:
            if r.status == "out":
                return (0, 0, r.name.lower())
            if r.days_left is not None:
                return (1, r.days_left, r.name.lower())
            return (2, 99999, r.name.lower())

        runway_all.sort(key=_runway_sort_key)
        slow_rows.sort(key=lambda r: r.frozen_tmt, reverse=True)
        total_frozen = _money(sum((r.frozen_tmt for r in slow_rows), ZERO))
        slow_stock = SlowStock(
            total_frozen_tmt=total_frozen,
            rows=slow_rows[:3],
            total_count=len(slow_rows),
            threshold_days=slow_days,
        )

        # 10. План месяца (6.11) + настраиваемые цели (Aýlyk meýilnama)
        if (plan_month_y, plan_month_m) < (ref.year, ref.month):
            elapsed_days = plan_days
        elif (plan_month_y, plan_month_m) > (ref.year, ref.month):
            elapsed_days = 0
        else:
            elapsed_days = ref.day
        exp_pct = int(((Decimal(elapsed_days) / Decimal(plan_days)) * Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))

        plan_obj: PlanProgress | None = None
        if plan_tmt is not None and plan_tmt > ZERO:
            expected_tmt = _money(plan_tmt * Decimal(elapsed_days) / Decimal(plan_days))
            prog_pct = int(((plan_fact_tmt / plan_tmt) * Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            behind = max(ZERO, _money(expected_tmt - plan_fact_tmt))
            plan_obj = PlanProgress(
                plan_tmt=plan_tmt,
                fact_tmt=plan_fact_tmt,
                expected_tmt=expected_tmt,
                progress_pct=prog_pct,
                expected_pct=exp_pct,
                behind_tmt=behind,
                is_on_track=(behind <= ZERO),
            )

        # Настраиваемые цели из dashboard_monthly_goals (или fallback на plan_tmt)
        goals_cfg: list[dict] = []
        if raw_goals_val:
            try:
                parsed_g = json.loads(raw_goals_val)
                if isinstance(parsed_g, list):
                    goals_cfg = parsed_g
            except ValueError:
                goals_cfg = []
        if not goals_cfg and plan_tmt is not None and plan_tmt > ZERO:
            goals_cfg = [{
                "id": "goal_legacy_sales",
                "label": "Umumy satyş",
                "metric": "sales",
                "segment": "all",
                "target": f"{plan_tmt:.2f}",
                "currency": "TMT",
                "enabled": True,
            }]

        default_goal_labels = {
            ("sales", "all"): "Umumy satyş",
            ("profit", "all"): "Umumy peýda",
            ("sales", "piece"): "Satyş (Ştuk haryt)",
            ("profit", "piece"): "Peýda (Ştuk haryt)",
            ("sales", "imei"): "Satyş (IMEI telefon)",
            ("profit", "imei"): "Peýda (IMEI telefon)",
            ("sales", "new_phone"): "Satyş (Täze telefon)",
            ("profit", "new_phone"): "Peýda (Täze telefon)",
            ("sales", "used_phone"): "Satyş (B/U telefon)",
            ("profit", "used_phone"): "Peýda (B/U telefon)",
            ("sales", "simurg"): "Satyş (Simurg)",
            ("profit", "simurg"): "Peýda (Simurg)",
            ("sales", "service"): "Satyş (Serwis)",
            ("profit", "service"): "Peýda (Serwis)",
        }

        short_seg_labels = {
            "all": "Ählisi",
            "piece": "Ştuk",
            "imei": "IMEI",
            "new_phone": "Täze tel.",
            "used_phone": "B/U tel.",
            "simurg": "Simurg",
            "service": "Serwis",
        }
        metric_names = {"sales": "Satyş", "profit": "Peýda"}

        goals_progress: list[GoalProgress] = []
        for idx_g, g in enumerate(goals_cfg):
            if not isinstance(g, dict) or not g.get("enabled", True):
                continue
            metric = str(g.get("metric", "sales")).strip().lower()
            if metric not in ("sales", "profit"):
                metric = "sales"
            segs = SettingsService.normalize_goal_segments(
                g.get("segments"),
                str(g.get("segment", "all")),
            )
            seg_key = ",".join(segs)
            g_cur = str(g.get("currency", "TMT")).strip().upper()
            if g_cur not in ("TMT", "USD"):
                g_cur = "TMT"
            try:
                tgt = _money(Decimal(str(g.get("target", "0")).replace(",", ".")))
            except (InvalidOperation, ValueError):
                continue
            if tgt <= ZERO:
                continue

            if len(segs) == 1:
                only_seg = segs[0]
                fact_tmt = (
                    month_sales_by_seg[only_seg]
                    if metric == "sales"
                    else month_profit_by_seg[only_seg]
                )
            else:
                seg_set = frozenset(segs)
                src_lines = month_sales_lines if metric == "sales" else month_profit_lines
                fact_tmt = _money(
                    sum((amt for line_set, amt in src_lines if line_set & seg_set), ZERO)
                )

            fact_val = _convert(fact_tmt, "TMT", g_cur, rate) if g_cur == "USD" else fact_tmt
            exp_val = _money(tgt * Decimal(elapsed_days) / Decimal(plan_days))
            g_pct = int(((fact_val / tgt) * Decimal(100)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            g_behind = max(ZERO, _money(exp_val - fact_val))
            if len(segs) == 1:
                auto_lbl = default_goal_labels.get((metric, segs[0]), "Meýilnama")
            else:
                joined_segs = " + ".join(short_seg_labels.get(s, s) for s in segs)
                auto_lbl = f"{metric_names.get(metric, 'Satyş')} ({joined_segs})"
            lbl = str(g.get("label") or "").strip() or auto_lbl
            goals_progress.append(
                GoalProgress(
                    goal_id=str(g.get("id") or f"goal_{idx_g + 1}"),
                    label=lbl,
                    metric=metric,
                    segment=seg_key,
                    currency=g_cur,
                    target=tgt,
                    fact=fact_val,
                    expected=exp_val,
                    progress_pct=g_pct,
                    expected_pct=exp_pct,
                    behind=g_behind,
                    is_on_track=(g_behind <= ZERO),
                )
            )

        # 11. Баннер критического остатка (только stock == 0) и полный список low_stock
        low_stock_all = get_low_stock_products_detailed(session=session)
        critical_stock = [
            it for it in low_stock_all if int(it.get("stock_quantity") or 0) <= 0
        ]

        return DashboardData(
            scale=scale,
            exchange_rate=rate,
            buckets=buckets,
            kpi=kpi,
            top_products_by_filter=top_products_by_filter,
            top_brands_by_filter=top_brands_by_filter,
            period_profit_by_filter=period_profit_by_filter,
            runway=runway_all[:4],
            runway_total_count=len(runway_all),
            slow_stock=slow_stock,
            plan=plan_obj,
            critical_stock=critical_stock,
            low_stock_all=low_stock_all,
            simurg=simurg,
            debts=debts,
            stock_val=stock_val,
            today_receipts_count=len(today_receipt_ids),
            today_sales_tmt=today_sales_tmt,
            today_sales_usd=today_sales_usd,
            new_phones=new_phones,
            used_phones=used_phones,
            accessories=int(stock_val.get("accessories_count", 0)),
            generated_at=datetime.now(),
            goals=goals_progress,
            profit_by_filter=cur_profit_by_filter,
            sales_cash_tmt=cur_sales_cash_tmt,
            sales_simurg_tmt=cur_sales_simurg_tmt,
        )
