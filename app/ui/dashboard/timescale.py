"""Чистые функции временной шкалы (TimeScale) и навигации для главной панели."""

from __future__ import annotations

import calendar
from datetime import date, datetime, time, timedelta

from app.ui.dashboard.models import TimeScale

MONTH_NAMES_SHORT = (
    "Ýan", "Few", "Mar", "Apr", "Maý", "Iýn",
    "Iýl", "Awg", "Sen", "Okt", "Noý", "Dek",
)
MONTH_NAMES_FULL = (
    "Ýanwar", "Fewral", "Mart", "Aprel", "Maý", "Iýun",
    "Iýul", "Awgust", "Sentýabr", "Oktýabr", "Noýabr", "Dekabr",
)
WEEKDAY_SHORT = ("Du", "Si", "Ça", "Pe", "An", "Şe", "Ýe")

TIMELINE_ORDER = ("year", "month", "week", "day", "hour")
TIMELINE_META = {
    "hour": ("1G", "günlük", "Sagatlar"),
    "day": ("1A", "aýlyk", "Günler"),
    "week": ("12H", "hepdelik", "Hepdeler"),
    "month": ("1Ý", "ýyllyk", "Aýlar"),
    "year": ("5Ý", "5 ýyllyk", "Ýyllar"),
}
CHART_ITEM_FILTERS = (
    ("all", "Ählisi"),
    ("imei", "IMEI"),
    ("piece", "Ştuk"),
)


def shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def zoom_level(level: str, delta: int) -> str:
    """delta > 0 приближает (year -> hour), delta < 0 отдаляет (hour -> year)."""
    idx = TIMELINE_ORDER.index(level) if level in TIMELINE_ORDER else 3
    new_idx = max(0, min(len(TIMELINE_ORDER) - 1, idx + delta))
    return TIMELINE_ORDER[new_idx]


def can_pan_forward(level: str, focus: date, today: date | None = None) -> bool:
    ref = today or date.today()
    if level == "hour":
        return focus < ref
    if level == "day":
        return (focus.year, focus.month) < (ref.year, ref.month)
    if level == "week":
        cur_mon = focus - timedelta(days=focus.weekday())
        ref_mon = ref - timedelta(days=ref.weekday())
        return cur_mon < ref_mon
    return focus.year < ref.year


def shift_focus(level: str, focus: date, delta: int, today: date | None = None) -> date:
    """Сдвигает дату фокуса на delta шагов на текущем уровне, не уходя дальше today."""
    ref = today or date.today()
    if level == "hour":
        new_d = focus + timedelta(days=delta)
    elif level == "day":
        ny, nm = shift_month(focus.year, focus.month, delta)
        last_d = calendar.monthrange(ny, nm)[1]
        new_d = date(ny, nm, min(focus.day, last_d))
    elif level == "week":
        new_d = focus + timedelta(weeks=delta * 4)
    elif level == "month":
        ny = max(2000, focus.year + delta)
        last_d = calendar.monthrange(ny, focus.month)[1]
        new_d = date(ny, focus.month, min(focus.day, last_d))
    else:
        ny = max(2000, focus.year + delta * 5)
        last_d = calendar.monthrange(ny, focus.month)[1]
        new_d = date(ny, focus.month, min(focus.day, last_d))
    return min(new_d, ref)


def build_timescale(
    level: str,
    focus: date,
    today: date | None = None,
) -> TimeScale:
    """Строит объект TimeScale для одного из 5 уровней (hour / day / week / month / year)."""
    ref = today or date.today()
    lvl = level if level in TIMELINE_META else "day"

    if lvl == "hour":
        start_dt = datetime.combine(focus, time.min)
        end_dt = datetime.combine(focus, time.max)
        labels = [f"{h:02d}:00" for h in range(24)]
        day_tag = "Şu gün" if focus == ref else WEEKDAY_SHORT[focus.weekday()]
        titles = [f"{day_tag} ({focus:%d.%m.%Y}), {h:02d}:00–{h + 1:02d}:00" for h in range(24)]
        focus_dates: list[date | None] = [focus for _ in range(24)]

        def _idx_hour(dt: datetime) -> int | None:
            return dt.hour if dt.date() == focus else None

        return TimeScale(
            level="hour",
            start=start_dt,
            end=end_dt,
            labels=labels,
            titles=titles,
            focus_dates=focus_dates,
            chart_title=f"Sagatlar boýunça • {focus:%d.%m.%Y}",
            index_of=_idx_hour,
        )

    if lvl == "day":
        days_in_month = calendar.monthrange(focus.year, focus.month)[1]
        start_day = focus.replace(day=1)
        end_day = focus.replace(day=days_in_month)
        start_dt = datetime.combine(start_day, time.min)
        end_dt = datetime.combine(end_day, time.max)
        labels = [f"{d:02d}" for d in range(1, days_in_month + 1)]
        titles = []
        focus_dates = []
        for d in range(1, days_in_month + 1):
            cur_d = date(focus.year, focus.month, d)
            titles.append(f"{WEEKDAY_SHORT[cur_d.weekday()]}, {cur_d:%d.%m.%Y}")
            focus_dates.append(cur_d)

        yr, mo = focus.year, focus.month

        def _idx_day(dt: datetime) -> int | None:
            if dt.year == yr and dt.month == mo:
                return dt.day - 1
            return None

        return TimeScale(
            level="day",
            start=start_dt,
            end=end_dt,
            labels=labels,
            titles=titles,
            focus_dates=focus_dates,
            chart_title=f"Günler boýunça • {MONTH_NAMES_FULL[mo - 1]} {yr}",
            index_of=_idx_day,
        )

    if lvl == "week":
        end_mon = focus - timedelta(days=focus.weekday())
        week_starts = [end_mon - timedelta(weeks=11 - i) for i in range(12)]
        start_day = week_starts[0]
        end_day = week_starts[-1] + timedelta(days=6)
        start_dt = datetime.combine(start_day, time.min)
        end_dt = datetime.combine(end_day, time.max)
        labels = [f"{ws:%d.%m}" for ws in week_starts]
        titles = []
        focus_dates = []
        for ws in week_starts:
            we = ws + timedelta(days=6)
            titles.append(f"Hepde: {ws:%d.%m.%Y} – {we:%d.%m.%Y}")
            focus_dates.append(min(we, ref))

        def _idx_week(dt: datetime) -> int | None:
            delta_days = (dt.date() - start_day).days
            if 0 <= delta_days < 12 * 7:
                return delta_days // 7
            return None

        return TimeScale(
            level="week",
            start=start_dt,
            end=end_dt,
            labels=labels,
            titles=titles,
            focus_dates=focus_dates,
            chart_title=f"Hepdeler boýunça • {start_day:%d.%m} – {end_day:%d.%m.%Y}",
            index_of=_idx_week,
        )

    if lvl == "month":
        year = focus.year
        start_dt = datetime.combine(date(year, 1, 1), time.min)
        end_dt = datetime.combine(date(year, 12, 31), time.max)
        labels = list(MONTH_NAMES_SHORT)
        titles = []
        focus_dates = []
        for m in range(1, 13):
            last_d = calendar.monthrange(year, m)[1]
            cur_d = min(date(year, m, min(focus.day, last_d)), ref)
            titles.append(f"{MONTH_NAMES_FULL[m - 1]} {year}")
            focus_dates.append(cur_d)

        def _idx_month(dt: datetime) -> int | None:
            return (dt.month - 1) if dt.year == year else None

        return TimeScale(
            level="month",
            start=start_dt,
            end=end_dt,
            labels=labels,
            titles=titles,
            focus_dates=focus_dates,
            chart_title=f"Aýlar boýunça • {year}",
            index_of=_idx_month,
        )

    end_y = focus.year
    years = [end_y - 4 + i for i in range(5)]
    start_dt = datetime.combine(date(years[0], 1, 1), time.min)
    end_dt = datetime.combine(date(years[-1], 12, 31), time.max)
    y_to_idx = {y: i for i, y in enumerate(years)}
    labels = [str(y) for y in years]
    titles = []
    focus_dates = []
    for y in years:
        last_d = calendar.monthrange(y, focus.month)[1]
        cur_d = min(date(y, focus.month, min(focus.day, last_d)), ref)
        titles.append(f"{y} ýyl")
        focus_dates.append(cur_d)

    def _idx_year(dt: datetime) -> int | None:
        return y_to_idx.get(dt.year)

    return TimeScale(
        level="year",
        start=start_dt,
        end=end_dt,
        labels=labels,
        titles=titles,
        focus_dates=focus_dates,
        chart_title=f"Ýyllar boýunça • {years[0]}–{years[-1]}",
        index_of=_idx_year,
    )


def previous_period_range(
    level: str,
    focus: date,
    today: date | None = None,
) -> tuple[datetime, datetime, datetime, datetime]:
    """Возвращает (cur_start, cur_end_lfl, prev_start, prev_end_lfl) для сравнения KPI.

    Для неполного текущего периода сравнение like-for-like:
    например, с 1-го по сегодня vs прошлый месяц с 1-го по тот же день.
    """
    ref = today or date.today()
    cur_scale = build_timescale(level, focus, ref)

    if level == "hour":
        prev_day = focus - timedelta(days=1)
        return (
            cur_scale.start,
            cur_scale.end,
            datetime.combine(prev_day, time.min),
            datetime.combine(prev_day, time.max),
        )

    if level == "day":
        py, pm = shift_month(focus.year, focus.month, -1)
        prev_days = calendar.monthrange(py, pm)[1]
        if focus.year == ref.year and focus.month == ref.month:
            cur_end_d = ref
            prev_end_d = date(py, pm, min(ref.day, prev_days))
        else:
            cur_end_d = cur_scale.end.date()
            prev_end_d = date(py, pm, prev_days)
        return (
            cur_scale.start,
            datetime.combine(cur_end_d, time.max),
            datetime.combine(date(py, pm, 1), time.min),
            datetime.combine(prev_end_d, time.max),
        )

    if level == "week":
        span_days = (cur_scale.end.date() - cur_scale.start.date()).days + 1
        cur_end_d = min(cur_scale.end.date(), ref)
        elapsed = (cur_end_d - cur_scale.start.date()).days
        prev_start_d = cur_scale.start.date() - timedelta(days=span_days)
        prev_end_d = prev_start_d + timedelta(days=elapsed)
        return (
            cur_scale.start,
            datetime.combine(cur_end_d, time.max),
            datetime.combine(prev_start_d, time.min),
            datetime.combine(prev_end_d, time.max),
        )

    if level == "month":
        py = focus.year - 1
        if focus.year == ref.year:
            cur_end_d = ref
            last_pd = calendar.monthrange(py, ref.month)[1]
            prev_end_d = date(py, ref.month, min(ref.day, last_pd))
        else:
            cur_end_d = date(focus.year, 12, 31)
            prev_end_d = date(py, 12, 31)
        return (
            cur_scale.start,
            datetime.combine(cur_end_d, time.max),
            datetime.combine(date(py, 1, 1), time.min),
            datetime.combine(prev_end_d, time.max),
        )

    # year (5-year window)
    span_years = 5
    prev_start_y = cur_scale.start.year - span_years
    prev_end_y = cur_scale.end.year - span_years
    return (
        cur_scale.start,
        cur_scale.end,
        datetime.combine(date(prev_start_y, 1, 1), time.min),
        datetime.combine(date(prev_end_y, 12, 31), time.max),
    )
