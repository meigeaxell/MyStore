"""Dataclass-модели данных для новой главной панели MobileStore."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class Money:
    usd: Decimal = ZERO
    tmt: Decimal = ZERO
    eq_tmt: Decimal = ZERO

    def add(self, other: Money) -> Money:
        return Money(
            usd=(self.usd + other.usd).quantize(Decimal("0.01")),
            tmt=(self.tmt + other.tmt).quantize(Decimal("0.01")),
            eq_tmt=(self.eq_tmt + other.eq_tmt).quantize(Decimal("0.01")),
        )


@dataclass
class SliceMetrics:
    sales: Money = field(default_factory=Money)
    profit: Money = field(default_factory=Money)
    purchases: Money = field(default_factory=Money)
    receipts_count: int = 0


@dataclass
class Bucket:
    title: str
    focus_date: date | None
    by_filter: dict[str, SliceMetrics] = field(
        default_factory=lambda: {
            "all": SliceMetrics(),
            "imei": SliceMetrics(),
            "piece": SliceMetrics(),
        }
    )

    def slice(self, item_filter: str) -> SliceMetrics:
        return self.by_filter.get(item_filter) or self.by_filter["all"]


@dataclass(frozen=True)
class TimeScale:
    level: str
    start: datetime
    end: datetime
    labels: list[str]
    titles: list[str]
    focus_dates: list[date | None]
    chart_title: str
    index_of: Callable[[datetime], int | None]


@dataclass(frozen=True)
class KpiValue:
    key: str
    current: Money
    previous_eq_tmt: Decimal | None = None
    delta_pct: int | None = None
    is_new: bool = False
    sparkline: list[Decimal] = field(default_factory=list)


@dataclass(frozen=True)
class TopRow:
    item_id: int | None
    name: str
    subtitle: str
    profit_eq_tmt: Decimal
    share_pct: Decimal
    units_sold: int


@dataclass(frozen=True)
class RunwayRow:
    product_id: int
    name: str
    subtitle: str
    stock_qty: int
    min_stock_qty: int
    avg_daily: Decimal
    days_left: int | None
    status: str  # "out" | "critical" | "warn" | "ok" | "no_sales"


@dataclass(frozen=True)
class SlowStockRow:
    product_id: int
    name: str
    subtitle: str
    qty: int
    age_days: int
    frozen_tmt: Decimal


@dataclass(frozen=True)
class SlowStock:
    total_frozen_tmt: Decimal
    rows: list[SlowStockRow]
    total_count: int
    threshold_days: int


@dataclass(frozen=True)
class PlanProgress:
    plan_tmt: Decimal
    fact_tmt: Decimal
    expected_tmt: Decimal
    progress_pct: int
    expected_pct: int
    behind_tmt: Decimal
    is_on_track: bool


@dataclass(frozen=True)
class GoalProgress:
    goal_id: str
    label: str
    metric: str      # "sales" | "profit"
    segment: str     # "all" | "piece" | "imei" | "new_phone" | "used_phone" | "simurg" | "service"
    currency: str    # "TMT" | "USD"
    target: Decimal
    fact: Decimal
    expected: Decimal
    progress_pct: int
    expected_pct: int
    behind: Decimal
    is_on_track: bool


@dataclass
class DashboardData:
    scale: TimeScale
    exchange_rate: Decimal
    buckets: list[Bucket]
    kpi: dict[str, KpiValue]  # "sales", "profit", "purchases", "expenses", "cash"
    top_products_by_filter: dict[str, list[TopRow]]
    top_brands_by_filter: dict[str, list[TopRow]]
    period_profit_by_filter: dict[str, Decimal]
    runway: list[RunwayRow]
    runway_total_count: int
    slow_stock: SlowStock
    plan: PlanProgress | None
    critical_stock: list[dict]
    low_stock_all: list[dict]
    simurg: dict
    debts: dict
    stock_val: dict
    today_receipts_count: int
    today_sales_tmt: Decimal
    today_sales_usd: Decimal
    new_phones: int
    used_phones: int
    accessories: int
    generated_at: datetime
    goals: list[GoalProgress] = field(default_factory=list)
    profit_by_filter: dict[str, Money] = field(default_factory=dict)
    sales_cash_tmt: Decimal = ZERO
    sales_simurg_tmt: Decimal = ZERO
