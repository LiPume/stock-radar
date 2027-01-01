"""Deterministic declarative trading discipline engine, FIFO lot accounting, and 7-day hold checks.

Supports both the built-in 77 discipline preset and arbitrary user-defined percentage/layer tiers
without requiring any LLM at runtime.
"""
from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, timedelta

from scripts.market_probe import is_trading_day as sse_is_trading_day
from .db import DEFAULT_77_RULES
from .quotes import infer_hk_index_for_fund, item_primary_quote_key


_CN_FIXED_HOLIDAYS = {(1, 1), (5, 1), (10, 1), (10, 2), (10, 3)}


def is_cn_trading_day(day: date) -> tuple[bool, bool]:
    """Return (is_trading_day, calendar_covered).

    Falls back to weekdays excluding fixed Gregorian CN statutory holidays (元旦/五一/国庆)
    for uncovered future years so Jan 1 / May 1 / Oct 1-3 never trigger false holiday pushes.
    """
    try:
        return sse_is_trading_day(day), True
    except ValueError:
        if day.weekday() >= 5 or (day.month, day.day) in _CN_FIXED_HOLIDAYS:
            return False, False
        return True, False


def next_trading_day(day: date) -> date:
    cursor = day + timedelta(days=1)
    while not is_cn_trading_day(cursor)[0]:
        cursor += timedelta(days=1)
    return cursor


def current_or_next_trading_day(day: date) -> date:
    cursor = day
    while not is_cn_trading_day(cursor)[0]:
        cursor += timedelta(days=1)
    return cursor


def current_or_prev_trading_day(day: date) -> date:
    cursor = day
    while not is_cn_trading_day(cursor)[0]:
        cursor -= timedelta(days=1)
    return cursor


def prev_trading_day(day: date) -> date:
    cursor = day - timedelta(days=1)
    while not is_cn_trading_day(cursor)[0]:
        cursor -= timedelta(days=1)
    return cursor


def advance_trading_days(day: date, count: int) -> date:
    cursor = day
    for _ in range(max(0, int(count))):
        cursor = next_trading_day(cursor)
    return cursor


# ------------------------------------------------------------------
# Overseas exchange holidays (US NYSE/NASDAQ & HK HKEX) for QDII SIP
# ------------------------------------------------------------------

def _easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, iso_weekday: int, n: int) -> date:
    first = date(year, month, 1)
    offset = (iso_weekday - first.isoweekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, iso_weekday: int) -> date:
    last = date(year, month, monthrange(year, month)[1])
    offset = (last.isoweekday() - iso_weekday) % 7
    return last - timedelta(days=offset)


def _nyse_observed(day: date) -> date:
    if day.isoweekday() == 6:
        return day - timedelta(days=1)
    if day.isoweekday() == 7:
        return day + timedelta(days=1)
    return day


def _us_market_holidays(year: int) -> dict[date, str]:
    easter = _easter_sunday(year)
    holidays: dict[date, str] = {}
    # New Year's Day (NYSE closes Monday if Jan 1 is Sunday; stays open Dec 31 if Jan 1 is Saturday)
    nyd = date(year, 1, 1)
    if nyd.isoweekday() == 7:
        holidays[date(year, 1, 2)] = "元旦"
    elif nyd.isoweekday() <= 5:
        holidays[nyd] = "元旦"
    holidays[_nth_weekday(year, 1, 1, 3)] = "马丁路德金日"
    holidays[_nth_weekday(year, 2, 1, 3)] = "总统日"
    holidays[easter - timedelta(days=2)] = "耶稣受难日"
    holidays[_last_weekday(year, 5, 1)] = "阵亡将士纪念日"
    holidays[_nyse_observed(date(year, 6, 19))] = "六月节"
    holidays[_nyse_observed(date(year, 7, 4))] = "独立日"
    holidays[_nth_weekday(year, 9, 1, 1)] = "劳动节"
    holidays[_nth_weekday(year, 11, 4, 4)] = "感恩节"
    holidays[_nyse_observed(date(year, 12, 25))] = "圣诞节"
    return holidays


_HK_HOLIDAYS_EXPLICIT: dict[int, dict[str, str]] = {
    2025: {
        "2025-01-01": "元旦",
        "2025-01-29": "春节",
        "2025-01-30": "春节",
        "2025-01-31": "春节",
        "2025-04-04": "清明节",
        "2025-04-18": "耶稣受难日",
        "2025-04-21": "复活节星期一",
        "2025-05-01": "劳动节",
        "2025-05-05": "佛诞",
        "2025-07-01": "回归纪念日",
        "2025-10-01": "国庆节",
        "2025-10-07": "中秋节次日",
        "2025-10-29": "重阳节",
        "2025-12-25": "圣诞节",
        "2025-12-26": "圣诞节次日",
    },
    2026: {
        "2026-01-01": "元旦",
        "2026-02-17": "春节",
        "2026-02-18": "春节",
        "2026-02-19": "春节",
        "2026-04-03": "耶稣受难日",
        "2026-04-06": "复活节星期一",
        "2026-04-07": "清明节补假",
        "2026-05-01": "劳动节",
        "2026-05-25": "佛诞补假",
        "2026-06-19": "端午节",
        "2026-07-01": "回归纪念日",
        "2026-10-01": "国庆节",
        "2026-10-19": "重阳节补假",
        "2026-12-25": "圣诞节",
    },
    2027: {
        "2027-01-01": "元旦",
        "2027-02-08": "春节",
        "2027-02-09": "春节",
        "2027-03-26": "耶稣受难日",
        "2027-03-29": "复活节星期一",
        "2027-04-05": "清明节",
        "2027-05-03": "劳动节补假",
        "2027-05-13": "佛诞",
        "2027-06-09": "端午节",
        "2027-07-01": "回归纪念日",
        "2027-09-16": "中秋节次日",
        "2027-10-01": "国庆节",
        "2027-10-08": "重阳节",
        "2027-12-27": "圣诞节补假",
    },
}


def us_market_holiday_name(day: date) -> str | None:
    return _us_market_holidays(day.year).get(day)


def hk_market_holiday_name(day: date) -> str | None:
    explicit = _HK_HOLIDAYS_EXPLICIT.get(day.year)
    if explicit is not None:
        return explicit.get(day.isoformat())
    # Algorithmic fallback for 2028+ covering Western + fixed HK statutory holidays
    easter = _easter_sunday(day.year)
    fallback: dict[date, str] = {
        easter - timedelta(days=2): "耶稣受难日",
        easter + timedelta(days=1): "复活节星期一",
    }
    for m, d_num, label in ((1, 1, "元旦"), (5, 1, "劳动节"), (7, 1, "回归纪念日"), (10, 1, "国庆节")):
        dt = date(day.year, m, d_num)
        if dt.isoweekday() == 7:
            fallback[dt + timedelta(days=1)] = f"{label}补假"
        elif dt.isoweekday() <= 5:
            fallback[dt] = label
    xmas = date(day.year, 12, 25)
    boxing = date(day.year, 12, 26)
    if xmas.isoweekday() == 7:
        fallback[boxing] = "圣诞节次日"
        fallback[date(day.year, 12, 27)] = "圣诞节补假"
    elif xmas.isoweekday() == 6:
        fallback[date(day.year, 12, 27)] = "圣诞节补假"
    else:
        fallback[xmas] = "圣诞节"
        if boxing.isoweekday() <= 5:
            fallback[boxing] = "圣诞节次日"
    return fallback.get(day)


def is_us_trading_day(day: date) -> bool:
    return day.weekday() < 5 and us_market_holiday_name(day) is None


def is_hk_trading_day(day: date) -> bool:
    return day.weekday() < 5 and hk_market_holiday_name(day) is None


def market_holiday_reason(day: date, market: str = "CN") -> str | None:
    """Return a concise Chinese holiday reason if `day` is closed for CN or overseas QDII market."""
    mkt = (market or "CN").upper()
    if day.weekday() >= 5:
        return "周末休市"
    if not is_cn_trading_day(day)[0]:
        return "A股休市"
    if mkt == "HK":
        h = hk_market_holiday_name(day)
        if h:
            return f"港股休市（{h}）"
    elif mkt == "US":
        h = us_market_holiday_name(day)
        if h:
            return f"美股休市（{h}）"
    return None


def is_market_sip_day(day: date, market: str = "CN") -> bool:
    """True iff both CN subscription channel and the fund's underlying market (CN/HK/US) are open."""
    return market_holiday_reason(day, market) is None


def current_or_next_market_day(day: date, market: str = "CN") -> date:
    cursor = day
    while not is_market_sip_day(cursor, market):
        cursor += timedelta(days=1)
    return cursor


def next_market_trading_day(day: date, market: str = "CN") -> date:
    return current_or_next_market_day(day + timedelta(days=1), market)


WEEKDAY_CN = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}


def format_sip_schedule(frequency: str, *, weekday: int = 1, day_of_month: int = 1) -> str:
    freq = (frequency or "WEEKLY").upper()
    if freq == "DAILY":
        return "每交易日"
    if freq == "WEEKLY":
        return f"每{WEEKDAY_CN.get(int(weekday), '周一')}"
    if freq == "BIWEEKLY":
        return f"每两{WEEKDAY_CN.get(int(weekday), '周一')}"
    if freq == "MONTHLY":
        return f"每月{max(1, min(31, int(day_of_month)))}日"
    return freq


def compute_next_sip_date(
    frequency: str,
    start_date: date,
    *,
    weekday: int = 1,
    day_of_month: int = 1,
    after_date: date | None = None,
    market: str = "CN",
) -> date:
    """Compute the next effective joint trading day (CN + overseas HK/US if QDII) for a recurring SIP plan.

    Matches Alipay fund SIP rules:
    - DAILY: every open joint trading day >= start_date (and > after_date).
    - WEEKLY / BIWEEKLY: target weekday (1=Mon..5=Fri), stepping 7 or 14 days from the first
      matching weekday >= start_date; defers CN or overseas (HK/US) holidays (e.g. Christmas) to next open day.
    - MONTHLY: target day_of_month (1..31, clamped to month's last day); defers holidays to next open day.
    - Strictly skips past `after_date` so long holidays never double-trigger on the same day.
    """
    freq = (frequency or "WEEKLY").upper()
    mkt = (market or "CN").upper()

    if freq == "DAILY":
        base = max(start_date, after_date + timedelta(days=1)) if after_date is not None else start_date
        return current_or_next_market_day(base, mkt)

    if freq in ("WEEKLY", "BIWEEKLY"):
        target_wd = max(1, min(5, int(weekday)))
        step = 14 if freq == "BIWEEKLY" else 7
        offset = (target_wd - start_date.isoweekday()) % 7
        nominal = start_date + timedelta(days=offset)
        # Fast-forward when after_date is far ahead of start_date
        if after_date is not None and after_date > nominal + timedelta(days=step * 2):
            jumps = ((after_date - nominal).days // step) - 1
            if jumps > 0:
                nominal += timedelta(days=jumps * step)
        for _ in range(400):
            eff = current_or_next_market_day(nominal, mkt)
            if after_date is None:
                if eff >= start_date:
                    return eff
            elif eff > after_date:
                return eff
            nominal += timedelta(days=step)
        return current_or_next_market_day(
            max(start_date, (after_date + timedelta(days=1)) if after_date else start_date), mkt
        )

    if freq == "MONTHLY":
        dom = max(1, min(31, int(day_of_month)))
        year, month = start_date.year, start_date.month
        if after_date is not None and after_date > start_date:
            # Start checking 1 month before after_date to catch deferred month-end dates
            year, month = after_date.year, after_date.month - 1
            if month < 1:
                year -= 1
                month = 12
            if (year, month) < (start_date.year, start_date.month):
                year, month = start_date.year, start_date.month
        for _ in range(240):
            last_day = monthrange(year, month)[1]
            nominal = date(year, month, min(dom, last_day))
            if nominal >= start_date:
                eff = current_or_next_market_day(nominal, mkt)
                if after_date is None or eff > after_date:
                    return eff
            month += 1
            if month > 12:
                month = 1
                year += 1
        return current_or_next_market_day(
            max(start_date, (after_date + timedelta(days=1)) if after_date else start_date), mkt
        )

    raise ValueError(f"不支持的定投周期：{frequency}")


def estimate_confirm_date(trade_date: date, before_cutoff: bool = True, confirm_days: int = 1) -> date:
    """Estimate confirmation date: T+0 (ETF/stock), T+1 (domestic off-fund), or T+2 (QDII/cross-border)."""
    cdays = int(confirm_days)
    if cdays <= 0:
        return current_or_next_trading_day(trade_date)
    is_open, _ = is_cn_trading_day(trade_date)
    if is_open and before_cutoff:
        apply_day = trade_date
    else:
        apply_day = next_trading_day(trade_date)
    return advance_trading_days(apply_day, cdays)


def sell_confirm_date(as_of: date, confirm_days: int = 1) -> date:
    """Redemption confirmation day if selling on `as_of` before 15:00."""
    cdays = int(confirm_days)
    apply_day = current_or_next_trading_day(as_of)
    if cdays <= 0:
        return apply_day
    return advance_trading_days(apply_day, cdays)


def earliest_eligible_sell_date(confirm_date: date, min_hold_days: int, confirm_days: int = 1) -> date:
    """Earliest trading day after `confirm_date` whose redemption confirm satisfies min_hold_days."""
    if min_hold_days <= 0:
        return confirm_date
    cdays = max(1, int(confirm_days))
    cursor = current_or_next_trading_day(confirm_date + timedelta(days=1))
    for _ in range(max(min_hold_days + 30, 45)):
        if is_cn_trading_day(cursor)[0]:
            redeem_confirm = advance_trading_days(cursor, cdays)
            if (redeem_confirm - confirm_date).days >= min_hold_days:
                return cursor
        cursor += timedelta(days=1)
    return confirm_date + timedelta(days=min_hold_days)


def evaluate_lot_eligibility(
    confirm_date: date, min_hold_days: int, as_of: date, confirm_days: int = 1
) -> dict:
    """Check whether a buy lot is free of punitive short-term redemption fee on `as_of`.

    - For on-exchange assets (`min_hold_days == 0`): no 7-day fee lock.
    - For off-exchange funds (`min_hold_days > 0`, T+1 or T+2): excludes unconfirmed/yesterday lots
      and enforces `(redeem_confirm - confirm_date).days >= min_hold_days`.
    """
    if min_hold_days <= 0:
        eligible = confirm_date <= as_of
        held_days = max(0, (as_of - confirm_date).days)
        days_remaining = 0 if eligible else max(1, (confirm_date - as_of).days)
        return {
            "eligible": eligible,
            "held_days": held_days,
            "min_hold_days": 0,
            "eligible_sell_date": confirm_date.isoformat(),
            "days_remaining": days_remaining,
        }
    cdays = max(1, int(confirm_days))
    redeem_confirm = sell_confirm_date(as_of, cdays)
    held_days = (redeem_confirm - confirm_date).days
    eligible = confirm_date < as_of and held_days >= min_hold_days
    eligible_date = earliest_eligible_sell_date(confirm_date, min_hold_days, cdays)
    days_remaining = 0 if eligible else max(1, (eligible_date - as_of).days)
    return {
        "eligible": eligible,
        "held_days": max(0, held_days),
        "min_hold_days": min_hold_days,
        "eligible_sell_date": eligible_date.isoformat(),
        "days_remaining": days_remaining,
    }


def compute_fifo_remainings(transactions: Iterable[object]) -> dict[int, float]:
    """Deterministically recompute remaining_amount for BUY transactions using FIFO.

    Prioritizes older confirmed lots (`confirm_date < sell.trade_date`) just like Alipay.
    """
    ordered = sorted(
        transactions,
        key=lambda t: (t.trade_date, 0 if t.direction == "BUY" else 1, t.confirm_date, t.id),
    )
    buys: list[tuple[object, float]] = []
    remainings: dict[int, float] = {}

    for tx in ordered:
        if tx.direction == "BUY":
            amt = round(max(0.0, float(tx.amount)), 2)
            remainings[tx.id] = amt
            buys.append((tx, amt))
        elif tx.direction == "SELL":
            need = round(max(0.0, float(tx.amount)), 2)
            remainings[tx.id] = 0.0
            for strict_confirmed in (True, False):
                if need <= 1e-6:
                    break
                for buy_tx, _orig in sorted(buys, key=lambda pair: (pair[0].confirm_date, pair[0].id)):
                    if need <= 1e-6:
                        break
                    if strict_confirmed and buy_tx.confirm_date >= tx.trade_date:
                        continue
                    avail = remainings.get(buy_tx.id, 0.0)
                    if avail <= 1e-6:
                        continue
                    deduct = min(avail, need)
                    remainings[buy_tx.id] = round(avail - deduct, 2)
                    need = round(need - deduct, 2)
    return remainings


def _fraction_label(value: float) -> tuple[str, str]:
    known = [
        (0.5, "1/2", "减仓 1/2"),
        (1.0 / 3.0, "1/3", "减仓 1/3"),
        (0.25, "1/4", "减仓 1/4"),
        (0.2, "1/5", "减仓 1/5"),
        (0.75, "3/4", "减仓 3/4"),
        (1.0, "ALL", "全部清仓"),
    ]
    for target, code, text in known:
        if abs(value - target) < 0.015:
            return code, text
    pct = round(value * 100)
    return f"{pct}%", f"减仓 {pct}%"


def normalize_rules(raw: Mapping | None) -> dict:
    """Validate and normalize declarative pool trading rules."""
    base = deepcopy(DEFAULT_77_RULES)
    if not raw or not isinstance(raw, Mapping):
        return base

    preset = str(raw.get("preset") or base["preset"]).strip()[:32] or "custom"
    only_sell_eligible = bool(raw.get("only_sell_eligible", base["only_sell_eligible"]))
    safe_guard_enabled = bool(raw.get("safe_guard_enabled", base["safe_guard_enabled"]))
    profit_take_enabled = bool(raw.get("profit_take_enabled", base["profit_take_enabled"]))
    mild_dip = float(raw.get("mild_dip_layers", base["mild_dip_layers"]))
    if mild_dip < 0 or mild_dip > 10:
        raise ValueError("小跌参考补仓层数须在 0~10 之间")

    buy_tiers = []
    raw_buys = raw.get("buy_tiers") if "buy_tiers" in raw else base["buy_tiers"]
    if not isinstance(raw_buys, list) or len(raw_buys) > 12:
        raise ValueError("补仓档位须为 0~12 条规则列表")
    for tier in raw_buys:
        if not isinstance(tier, Mapping):
            raise ValueError("补仓档位格式无效")
        drop_gte = round(float(tier["drop_gte"]), 2)
        add_min = round(float(tier["add_min"]), 2)
        add_max = round(float(tier.get("add_max", add_min)), 2)
        if not (0.1 <= drop_gte <= 50.0) or not (0.05 <= add_min <= 20.0) or add_max < add_min or add_max > 20.0:
            raise ValueError("补仓档位参数超出合理范围")
        buy_tiers.append({"drop_gte": drop_gte, "add_min": add_min, "add_max": add_max})
    buy_tiers.sort(key=lambda t: t["drop_gte"], reverse=True)

    sell_tiers = []
    raw_sells = raw.get("sell_tiers") if "sell_tiers" in raw else base["sell_tiers"]
    if not isinstance(raw_sells, list) or len(raw_sells) > 12:
        raise ValueError("止盈档位须为 0~12 条规则列表")
    for tier in raw_sells:
        if not isinstance(tier, Mapping):
            raise ValueError("止盈档位格式无效")
        rise_gte = round(float(tier["rise_gte"]), 2)
        mode = str(tier.get("mode", "FRACTION")).upper()
        value = float(tier["value"])
        if not (0.1 <= rise_gte <= 50.0) or mode not in ("LAYER", "FRACTION"):
            raise ValueError("止盈档位参数无效")
        if mode == "LAYER" and not (0.05 <= value <= 20.0):
            raise ValueError("按层减仓层数须在 0.05~20 之间")
        if mode == "FRACTION" and not (0.05 <= value <= 1.0):
            raise ValueError("按比例减仓比例须在 0.05~1.0 之间")
        label = str(tier.get("label") or "").strip()[:40]
        if not label:
            label = f"手动减仓 {value:g} 层" if mode == "LAYER" else _fraction_label(value)[1]
        sell_tiers.append({"rise_gte": rise_gte, "mode": mode, "value": round(value, 4), "label": label})
    sell_tiers.sort(key=lambda t: t["rise_gte"], reverse=True)

    return {
        "preset": preset,
        "only_sell_eligible": only_sell_eligible,
        "safe_guard_enabled": safe_guard_enabled,
        "profit_take_enabled": profit_take_enabled,
        "mild_dip_layers": round(mild_dip, 2),
        "buy_tiers": buy_tiers,
        "sell_tiers": sell_tiers,
    }


@dataclass(frozen=True)
class PoolConfig:
    id: int
    slug: str
    name: str
    total_budget: float
    total_layers: int = 10
    max_buy_layers: float = 8.0
    safe_min_layers: float = 2.0
    safe_max_layers: float = 3.0
    daily_target_layers: float = 5.0
    profit_take_ratio: float = 0.25
    profit_warn_ratio: float = 0.225
    base_layers: float = 1.0
    notes: str = ""
    enabled: bool = True
    rules: dict | None = None


def _round2(value: float) -> float:
    return round(float(value), 2)


def evaluate_item(item: object, transactions: Iterable[object], quote: Mapping | None, as_of: date) -> dict:
    asset_type = str(getattr(item, "asset_type", None) or "OFF_FUND").upper()
    market = str(getattr(item, "market", None) or "CN").upper()
    default_cdays = 0 if asset_type in ("ETF", "A_STOCK", "HK_STOCK") else (2 if market == "HK" else 1)
    raw_cdays = getattr(item, "confirm_days", None)
    confirm_days = default_cdays if raw_cdays is None else int(raw_cdays)
    position_ratio = getattr(item, "position_ratio", None)
    quote_key = item_primary_quote_key(item)

    tx_list = list(transactions)
    remainings = compute_fifo_remainings(tx_list)
    raw_eligible = 0.0
    raw_locked = 0.0
    locked_lots = []
    special_30d_ready = []
    lot_details = []

    for tx in sorted(tx_list, key=lambda t: (t.trade_date, t.id), reverse=True):
        rem = remainings.get(tx.id, 0.0) if tx.direction == "BUY" else 0.0
        elig = None
        mhd = int(tx.min_hold_days) if tx.min_hold_days is not None else (0 if asset_type != "OFF_FUND" else 7)
        if tx.direction == "BUY" and rem > 0.005:
            cdate = date.fromisoformat(tx.confirm_date)
            elig = evaluate_lot_eligibility(cdate, mhd, as_of, confirm_days=confirm_days)
            if elig["eligible"]:
                raw_eligible += rem
                if mhd >= 30:
                    special_30d_ready.append({"tx_id": tx.id, "amount": _round2(rem), "confirm_date": tx.confirm_date})
            else:
                raw_locked += rem
                locked_lots.append(
                    {
                        "tx_id": tx.id,
                        "amount": _round2(rem),
                        "confirm_date": tx.confirm_date,
                        "min_hold_days": mhd,
                        "eligible_sell_date": elig["eligible_sell_date"],
                        "days_remaining": elig["days_remaining"],
                    }
                )
        lot_details.append(
            {
                "id": tx.id,
                "fund_item_id": tx.fund_item_id,
                "direction": tx.direction,
                "trade_date": tx.trade_date,
                "before_cutoff": bool(tx.before_cutoff),
                "confirm_date": tx.confirm_date,
                "amount": _round2(tx.amount),
                "remaining_amount": _round2(rem),
                "min_hold_days": mhd,
                "note": tx.note or "",
                "eligibility": elig,
            }
        )

    current_value = _round2(max(0.0, float(item.current_value or 0.0)))
    cumulative_profit = _round2(float(item.cumulative_profit or 0.0))

    total_lots_remaining = raw_eligible + raw_locked
    if current_value <= 0.0:
        eligible_sell_amount = 0.0
        locked_amount = 0.0
    elif total_lots_remaining <= 0.005:
        if asset_type != "OFF_FUND" and int(getattr(item, "default_hold_days", 0) or 0) == 0:
            eligible_sell_amount = current_value
            locked_amount = 0.0
        else:
            eligible_sell_amount = 0.0
            locked_amount = current_value
    else:
        ratio = raw_eligible / total_lots_remaining
        eligible_sell_amount = _round2(min(current_value, current_value * ratio))
        locked_amount = _round2(max(0.0, current_value - eligible_sell_amount))

    quote_ok = bool(
        quote and quote.get("error") is None and quote.get("change_pct") is not None and quote.get("price") is not None
    )
    change_pct = float(quote["change_pct"]) if quote_ok else None
    settled_date = getattr(item, "settled_date", None) or None
    settled_today_profit = getattr(item, "settled_today_profit", None)
    qdate = (quote.get("quote_date") if quote else None) or as_of.isoformat()
    settled_for_quote = bool(settled_date and qdate and settled_date >= qdate)
    raw_hol = market_holiday_reason(as_of, market)
    overseas_holiday = raw_hol if (market != "CN" and raw_hol not in (None, "周末休市", "A股休市")) else None

    # Off-exchange fund shares bought TODAY haven't priced yet and don't earn today's return.
    today_pending_buy = 0.0
    if asset_type == "OFF_FUND":
        for tx in tx_list:
            if tx.direction == "BUY" and tx.trade_date >= qdate and tx.confirm_date > qdate:
                today_pending_buy += max(0.0, float(tx.amount))

    if overseas_holiday:
        # Overseas exchange closed today (e.g. HK/US Christmas, Thanksgiving, Good Friday):
        # zero today's move so yesterday's quote is never misreported as today's P&L.
        prev_earning_base = _round2(max(0.0, current_value - today_pending_buy))
        est_today_profit = 0.0
        est_cumulative_profit = cumulative_profit
        est_current_value = current_value
        settled_for_quote = True
    elif quote_ok and change_pct is not None:
        if settled_for_quote:
            settled_end = max(0.0, current_value - today_pending_buy)
            if settled_today_profit is not None and settled_date == qdate:
                est_today_profit = _round2(float(settled_today_profit))
                prev_earning_base = _round2(max(0.0, settled_end - est_today_profit))
            else:
                factor = 1.0 + change_pct / 100.0
                prev_earning_base = _round2(settled_end / factor) if factor > 0.01 else settled_end
                est_today_profit = _round2(settled_end - prev_earning_base) if factor > 0.01 else 0.0
            est_cumulative_profit = cumulative_profit
            est_current_value = current_value
        else:
            prev_earning_base = _round2(max(0.0, current_value - today_pending_buy))
            est_today_profit = _round2(prev_earning_base * change_pct / 100.0)
            est_cumulative_profit = _round2(cumulative_profit + est_today_profit)
            est_current_value = _round2(max(0.0, current_value + est_today_profit))
    else:
        prev_earning_base = _round2(max(0.0, current_value - today_pending_buy))
        est_today_profit = (
            _round2(float(settled_today_profit))
            if (settled_for_quote and settled_today_profit is not None and settled_date == qdate)
            else 0.0
        )
        est_cumulative_profit = cumulative_profit
        est_current_value = current_value

    locked_lots.sort(key=lambda x: (x["days_remaining"], x["eligible_sell_date"]))
    next_unlock = locked_lots[0] if locked_lots else None
    resolved_code = (quote.get("etf_code") if quote and quote.get("etf_code") else None) or quote_key or item.proxy_etf_code

    return {
        "id": item.id,
        "pool_id": item.pool_id,
        "name": item.name,
        "asset_type": asset_type,
        "market": market,
        "confirm_days": confirm_days,
        "position_ratio": position_ratio,
        "quote_key": quote_key,
        "fund_code": item.fund_code or "",
        "share_class": item.share_class or "C",
        "proxy_etf_code": item.proxy_etf_code or "",
        "proxy_etf_name": (quote.get("name") if quote_ok and quote.get("name") else None)
        or item.proxy_etf_name
        or item.proxy_etf_code
        or item.name,
        "default_hold_days": int(item.default_hold_days) if item.default_hold_days is not None else 7,
        "current_value": current_value,
        "est_current_value": est_current_value,
        "prev_earning_base": prev_earning_base,
        "cumulative_profit": cumulative_profit,
        "est_today_profit": est_today_profit,
        "est_cumulative_profit": est_cumulative_profit,
        "settled_date": settled_date,
        "settled_today": settled_for_quote,
        "settled_today_profit": _round2(float(settled_today_profit)) if settled_today_profit is not None else None,
        "eligible_sell_amount": eligible_sell_amount,
        "locked_amount": locked_amount,
        "eligible_lots_principal": _round2(raw_eligible),
        "locked_lots_principal": _round2(raw_locked),
        "next_unlock": next_unlock,
        "special_30d_ready": special_30d_ready,
        "notes": item.notes or "",
        "enabled": bool(item.enabled),
        "synced_at": item.synced_at,
        "holiday_reason": overseas_holiday,
        "quote": {
            "etf_code": resolved_code,
            "name": (quote.get("name") if quote and quote.get("name") else None) or item.proxy_etf_name or item.name,
            "price": quote.get("price") if quote else None,
            "prev_close": quote.get("prev_close") if quote else None,
            "change_pct": round(float(quote["change_pct"]), 2) if quote_ok else None,
            "raw_change_pct": change_pct,
            "quote_time": quote.get("quote_time") if quote else None,
            "quote_date": quote.get("quote_date") if quote else None,
            "quote_kind": (quote.get("quote_kind") if quote else None) or "MARKET",
            "detail": (quote.get("detail") if quote else None) or "",
            "provider": quote.get("provider") if quote else "",
            "fetched_at": quote.get("fetched_at") if quote else None,
            "error": quote.get("error") if quote else "尚未拉取行情",
            "ok": quote_ok,
        },
        "transactions": lot_details,
    }


def _select_reference_quote(evaluated_items: list[dict]) -> dict | None:
    valid = [item for item in evaluated_items if item["enabled"] and item["quote"]["ok"]]
    if not valid:
        return None
    changes = [item["quote"]["raw_change_pct"] for item in valid]
    if all(c < 0 for c in changes):
        chosen = min(valid, key=lambda x: x["quote"]["raw_change_pct"])
    elif all(c > 0 for c in changes):
        chosen = max(valid, key=lambda x: x["quote"]["raw_change_pct"])
    else:
        chosen = max(valid, key=lambda x: abs(x["quote"]["raw_change_pct"]))
    return {
        "etf_code": chosen["quote"]["etf_code"],
        "etf_name": chosen["proxy_etf_name"],
        "item_name": chosen["name"],
        "change_pct": chosen["quote"]["raw_change_pct"],
        "price": chosen["quote"]["price"],
        "quote_kind": chosen["quote"]["quote_kind"],
        "detail": chosen["quote"]["detail"],
    }


def _resolve_item_quote(item: object, quotes: Mapping[str, Mapping], *, prefer_hk_index: bool = False) -> Mapping | None:
    atype = str(getattr(item, "asset_type", None) or "OFF_FUND").upper()
    mkt = str(getattr(item, "market", None) or "CN").upper()
    fcode = str(getattr(item, "fund_code", None) or "").strip()
    proxy = getattr(item, "proxy_etf_code", "") or ""
    if prefer_hk_index and atype == "OFF_FUND" and mkt == "HK" and not fcode:
        hk_idx = infer_hk_index_for_fund(getattr(item, "name", ""), proxy)
        if hk_idx:
            hk_q = quotes.get(hk_idx)
            if hk_q and hk_q.get("error") is None and hk_q.get("price") is not None:
                return hk_q
    primary_key = item_primary_quote_key(item)
    primary = quotes.get(primary_key) if primary_key else None
    if primary and primary.get("error") is None and primary.get("price") is not None:
        return primary
    if proxy and proxy != primary_key:
        fallback = quotes.get(proxy)
        if fallback:
            return fallback
    return primary


def evaluate_pool(
    pool: PoolConfig,
    items_with_txs: list[tuple[object, Iterable[object]]],
    quotes: Mapping[str, Mapping],
    as_of: date,
    *,
    prefer_hk_index: bool = False,
) -> dict:
    """Evaluate one strategy direction pool under its declarative discipline rules."""
    rules = normalize_rules(pool.rules)
    evaluated_items = [
        evaluate_item(item, txs, _resolve_item_quote(item, quotes, prefer_hk_index=prefer_hk_index), as_of)
        for item, txs in items_with_txs
    ]
    active_items = [i for i in evaluated_items if i["enabled"]]
    markets = {i["market"] for i in active_items}
    if markets == {"HK"}:
        pool_market = "HK"
    elif markets == {"US"}:
        pool_market = "US"
    elif len(markets) > 1:
        pool_market = "MIXED"
    else:
        pool_market = "CN"
    layer_amount = _round2(pool.total_budget / max(1, pool.total_layers))
    current_value = _round2(sum(i["current_value"] for i in active_items))
    est_current_value = _round2(sum(i["est_current_value"] for i in active_items))
    prev_earning_base = _round2(sum(i["prev_earning_base"] for i in active_items))
    current_layers = round(current_value / layer_amount, 2) if layer_amount > 0 else 0.0
    eligible_sell_amount = _round2(sum(i["eligible_sell_amount"] for i in active_items))
    locked_amount = _round2(sum(i["locked_amount"] for i in active_items))
    cumulative_profit = _round2(sum(i["cumulative_profit"] for i in active_items))
    est_today_profit = _round2(sum(i["est_today_profit"] for i in active_items))
    est_cumulative_profit = _round2(sum(i["est_cumulative_profit"] for i in active_items))
    all_settled_today = bool(active_items) and all(i["settled_today"] for i in active_items)
    all_overseas_holiday = bool(active_items) and all(i.get("holiday_reason") for i in active_items)
    if all_overseas_holiday:
        pool_change_pct: float | None = None
    elif prev_earning_base > 0.01 and any(i["quote"]["ok"] or i["settled_today"] for i in active_items):
        pool_change_pct = round(est_today_profit / prev_earning_base * 100.0, 2)
    else:
        pool_change_pct = None

    profit_target = _round2(pool.total_budget * pool.profit_take_ratio)
    profit_warn = _round2(pool.total_budget * pool.profit_warn_ratio)
    profit_progress_pct = round(est_cumulative_profit / profit_target * 100.0, 1) if profit_target > 0 else 0.0
    safe_floor_amount = _round2(pool.safe_min_layers * layer_amount)
    base_amount = _round2(pool.base_layers * layer_amount)
    take_pct_label = f"{round(pool.profit_take_ratio * 100):g}%"

    ref = _select_reference_quote(evaluated_items)
    missing_etfs = [i["quote_key"] or i["proxy_etf_code"] or i["name"] for i in active_items if not i["quote"]["ok"]]

    extra_notes: list[str] = []
    near_profit_warning = False
    for it in active_items:
        for ready in it["special_30d_ready"]:
            extra_notes.append(f"{it['name']}有 {ready['amount']:.0f} 元 A 类份额已满 30 天，可免赎回费清掉")

    # Priority 0: All items in this direction are closed for an overseas exchange holiday (e.g. Christmas)
    if all_overseas_holiday:
        hol_label = str(active_items[0]["holiday_reason"])
        decision = {
            "action": "HOLIDAY",
            "severity": "MUTED",
            "has_action": False,
            "headline": f"⚪️ {hol_label}，今日暂停申赎",
            "detail": f"今日为{hol_label}，境外标的暂停申购/赎回，定投自动顺延至下一共同交易日。",
            "suggested_min_amount": 0.0,
            "suggested_max_amount": 0.0,
            "suggested_layers_text": "境外休市",
            "sell_fraction": None,
        }
    # Priority 1: Profit protection line
    elif rules["profit_take_enabled"] and est_cumulative_profit >= profit_target and current_value > base_amount + 0.01:
        need_sell = _round2(max(0.0, current_value - base_amount))
        free_sell = _round2(min(need_sell, eligible_sell_amount if rules["only_sell_eligible"] else need_sell))
        locked_part = _round2(max(0.0, need_sell - free_sell))
        detail = (
            f"预估累计收益 {est_cumulative_profit:+.2f} 元已达 {take_pct_label} 保收益线（{profit_target:.0f} 元），"
            f"建议一键清到底仓 {pool.base_layers:g} 层（留 {base_amount:.0f} 元），需卖出约 {need_sell:.0f} 元。"
        )
        if rules["only_sell_eligible"] and locked_part > 0.01:
            detail += f" 其中已满期免手续费可卖 {free_sell:.0f} 元，另有 {locked_part:.0f} 元未满期需留意费率。"
        else:
            detail += f" 可卖份额充足（{eligible_sell_amount:.0f} 元）。"
        decision = {
            "action": "TAKE_PROFIT_25",
            "severity": "ALERT",
            "has_action": True,
            "headline": f"🚨 触发 {take_pct_label} 保收益线，清到底仓 {pool.base_layers:g} 层（留 {base_amount:.0f} 元）",
            "detail": detail,
            "suggested_min_amount": free_sell,
            "suggested_max_amount": need_sell,
            "suggested_layers_text": f"清到底仓 {pool.base_layers:g} 层",
            "sell_fraction": "CLEAR_TO_BASE",
        }
    elif ref is None:
        decision = {
            "action": "DATA_UNAVAILABLE",
            "severity": "ERROR",
            "has_action": False,
            "headline": "⚠️ 行情获取异常，暂无法生成操作建议",
            "detail": f"未能取得监控 ETF（{', '.join(missing_etfs) or '未配置'}）的有效实时快照，请稍后刷新或手动核对。",
            "suggested_min_amount": 0.0,
            "suggested_max_amount": 0.0,
            "suggested_layers_text": "待行情恢复",
            "sell_fraction": None,
        }
    else:
        if rules["profit_take_enabled"] and est_cumulative_profit >= profit_warn:
            near_profit_warning = True
            extra_notes.append(
                f"接近 {take_pct_label} 保收益线：预估累计收益 {est_cumulative_profit:+.2f} 元 / 目标 {profit_target:.0f} 元"
            )

        # Round to 2 decimals before tier comparison so displayed "-3.00%" always matches the >= 3% tier cleanly
        chg = round(float(ref["change_pct"]), 2)
        ref_label = f"{ref['etf_name']}({ref['etf_code']}) {chg:+.2f}%"
        buy_tiers = rules["buy_tiers"]
        sell_tiers = rules["sell_tiers"]
        min_buy_drop = buy_tiers[-1]["drop_gte"] if buy_tiers else 999.0
        min_sell_rise = sell_tiers[-1]["rise_gte"] if sell_tiers else 999.0

        if chg < 0:
            drop_abs = abs(chg)
            if current_layers >= pool.max_buy_layers - 1e-6:
                decision = {
                    "action": "HOLD_MAX_LAYERS",
                    "severity": "MUTED",
                    "has_action": False,
                    "headline": f"🛑 已达 {pool.max_buy_layers:g} 层加仓上限，保持不动",
                    "detail": f"参考 {ref_label}；当前仓位 {current_layers:.2f} 层已触及 {pool.max_buy_layers:g} 层上限，按纪律继续下跌不再补仓。",
                    "suggested_min_amount": 0.0,
                    "suggested_max_amount": 0.0,
                    "suggested_layers_text": f"0 层（已满 {pool.max_buy_layers:g} 层上限）",
                    "sell_fraction": None,
                }
            else:
                room_layers = round(max(0.0, pool.max_buy_layers - current_layers), 2)
                room_amount = _round2(room_layers * layer_amount)
                matched_buy = next((t for t in buy_tiers if drop_abs >= t["drop_gte"]), None)
                if matched_buy is None:
                    mild = float(rules["mild_dip_layers"])
                    opt_amt = _round2(min(mild, room_layers) * layer_amount) if mild > 0 else 0.0
                    opt_text = f"或轻补 {mild:g} 层" if mild > 0 else ""
                    if not buy_tiers:
                        dip_headline = "😴 下跌不补仓，继续观望"
                        dip_detail = f"参考 {ref_label}；当前方案未配置下跌补仓档位，保持观望。"
                    elif mild > 0:
                        dip_headline = f"😴 小跌（{chg:+.2f}%），安心睡觉{opt_text}"
                        dip_detail = (
                            f"参考 {ref_label}（跌幅不足 {min_buy_drop:g}%）；当前 {current_layers:.2f} 层，"
                            f"按纪律可睡觉，或视盘面补 {mild:g} 层（约 {opt_amt:.0f} 元）。"
                        )
                    else:
                        dip_headline = f"😴 跌幅未达 -{min_buy_drop:g}%（{chg:+.2f}%），安心睡觉"
                        dip_detail = (
                            f"参考 {ref_label}（跌幅不足 {min_buy_drop:g}%）；当前 {current_layers:.2f} 层，"
                            "未达补仓阈值，保持观望。"
                        )
                    decision = {
                        "action": "WATCH_DIP",
                        "severity": "OK",
                        "has_action": False,
                        "headline": dip_headline,
                        "detail": dip_detail,
                        "suggested_min_amount": 0.0,
                        "suggested_max_amount": opt_amt,
                        "suggested_layers_text": f"睡觉 / {mild:g} 层" if mild > 0 else "0 层（睡觉）",
                        "sell_fraction": None,
                    }
                else:
                    lo, hi = matched_buy["add_min"], matched_buy["add_max"]
                    eff_lo = round(min(lo, room_layers), 2)
                    eff_hi = round(min(hi, room_layers), 2)
                    amt_lo = _round2(eff_lo * layer_amount)
                    amt_hi = _round2(eff_hi * layer_amount)
                    if abs(eff_lo - eff_hi) < 1e-6:
                        layers_txt = f"加 {eff_hi:g} 层"
                        money_txt = f"{amt_hi:.0f} 元"
                    else:
                        layers_txt = f"加 {eff_lo:g}~{eff_hi:g} 层"
                        money_txt = f"{amt_lo:.0f}~{amt_hi:.0f} 元"
                    cap_note = ""
                    if hi > room_layers + 1e-6:
                        cap_note = f"（距 {pool.max_buy_layers:g} 层上限仅剩 {room_layers:g} 层 / {room_amount:.0f} 元，已按上限截断）"
                    decision = {
                        "action": "BUY_DIP",
                        "severity": "BUY",
                        "has_action": True,
                        "headline": f"🟢 触发补仓纪律：{layers_txt}（{money_txt}）",
                        "detail": f"参考 {ref_label}（大跌 ≥ {matched_buy['drop_gte']:g}%）；当前 {current_layers:.2f} 层，建议{layers_txt}（{money_txt}）{cap_note}。",
                        "suggested_min_amount": amt_lo,
                        "suggested_max_amount": amt_hi,
                        "suggested_layers_text": layers_txt,
                        "sell_fraction": None,
                    }
        else:
            matched_sell = next((t for t in sell_tiers if chg >= t["rise_gte"]), None)
            if matched_sell is None:
                if not sell_tiers:
                    take_pct_label = f"{pool.profit_take_ratio * 100:g}%"
                    decision = {
                        "action": "SLEEP",
                        "severity": "OK",
                        "has_action": False,
                        "headline": f"😴 日常大涨不小卖，静待 {take_pct_label} 清底仓",
                        "detail": (
                            f"参考 {ref_label}；当前方案关闭日常小涨止盈，继续持有等待累计收益达 "
                            f"{take_pct_label}（目标 {profit_target:.0f} 元）后清到底仓。"
                        ),
                        "suggested_min_amount": 0.0,
                        "suggested_max_amount": 0.0,
                        "suggested_layers_text": "0 层（持有不动）",
                        "sell_fraction": None,
                    }
                else:
                    decision = {
                        "action": "SLEEP",
                        "severity": "OK",
                        "has_action": False,
                        "headline": f"😴 平时微涨/震荡（< +{min_sell_rise:g}%），安心睡觉",
                        "detail": f"参考 {ref_label}，未达 +{min_sell_rise:g}% 止盈触发线，今日无操作信号。",
                        "suggested_min_amount": 0.0,
                        "suggested_max_amount": 0.0,
                        "suggested_layers_text": "0 层（睡觉）",
                        "sell_fraction": None,
                    }
            elif rules["safe_guard_enabled"] and current_layers <= pool.safe_min_layers + 1e-6:
                decision = {
                    "action": "HOLD_SAFE",
                    "severity": "OK",
                    "has_action": False,
                    "headline": f"🛡️ 安全仓保护（≤ {pool.safe_min_layers:g} 层），不减仓",
                    "detail": f"参考 {ref_label}；当前仅 {current_layers:.2f} 层（≤ {pool.safe_min_layers:g} 层安全仓底线），按硬规则无论涨多少一律不触发减仓。",
                    "suggested_min_amount": 0.0,
                    "suggested_max_amount": 0.0,
                    "suggested_layers_text": "不减仓（安全仓保护）",
                    "sell_fraction": None,
                }
            else:
                sell_pool_base = eligible_sell_amount if rules["only_sell_eligible"] else current_value
                if sell_pool_base <= 0.01:
                    decision = {
                        "action": "HOLD_LOCKED",
                        "severity": "MUTED",
                        "has_action": False,
                        "headline": "🔒 无满 7 天免手续费份额，今日睡觉",
                        "detail": f"参考 {ref_label}；当前 {current_layers:.2f} 层，但已满 7 天可免手续费卖出份额为 0 元（锁定期 {locked_amount:.0f} 元），按纪律不做未满 7 天 T。",
                        "suggested_min_amount": 0.0,
                        "suggested_max_amount": 0.0,
                        "suggested_layers_text": "0 元（等待满 7 天）",
                        "sell_fraction": None,
                    }
                else:
                    if matched_sell["mode"] == "LAYER":
                        target_amt = _round2(matched_sell["value"] * layer_amount)
                        raw_sell = _round2(min(target_amt, sell_pool_base))
                        frac_code = f"MANUAL_{matched_sell['value']:g}_LAYER" if matched_sell["value"] != 1.0 else "MANUAL_1_LAYER"
                        frac_text = matched_sell["label"]
                        alipay_hint = "（手动输入金额，仅卖满 7 天部分）" if rules["only_sell_eligible"] else "（手动输入金额）"
                    else:
                        frac_code, default_text = _fraction_label(matched_sell["value"])
                        frac_text = matched_sell["label"] or default_text
                        raw_sell = _round2(sell_pool_base * matched_sell["value"])
                        alipay_hint = (
                            f"（支付宝选 {frac_code}，仅针对满 7 天部分）"
                            if rules["only_sell_eligible"]
                            else f"（支付宝选 {frac_code}）"
                        )

                    max_above_safe = (
                        _round2(max(0.0, current_value - safe_floor_amount))
                        if rules["safe_guard_enabled"]
                        else current_value
                    )
                    safe_sell = _round2(min(raw_sell, max_above_safe))
                    safe_note = ""
                    if rules["safe_guard_enabled"] and raw_sell > max_above_safe + 0.01:
                        safe_note = f"；为守住 {pool.safe_min_layers:g} 层安全仓（{safe_floor_amount:.0f} 元），建议实际最多减约 {safe_sell:.0f} 元"
                    decision = {
                        "action": "SELL_RALLY",
                        "severity": "SELL",
                        "has_action": True,
                        "headline": f"🔴 触发止盈纪律：{frac_text}（约 {safe_sell:.0f} 元）",
                        "detail": (
                            f"参考 {ref_label}（大涨 ≥ {matched_sell['rise_gte']:g}%）；当前 {current_layers:.2f} 层，"
                            f"可卖 {sell_pool_base:.0f} 元，建议{frac_text}{alipay_hint}，折合约 {raw_sell:.0f} 元{safe_note}。"
                        ),
                        "suggested_min_amount": safe_sell,
                        "suggested_max_amount": raw_sell,
                        "suggested_layers_text": frac_text,
                        "sell_fraction": frac_code,
                    }

        if current_layers > pool.daily_target_layers + 0.05 and chg >= 1.0:
            extra_notes.append(
                f"当前 {current_layers:.2f} 层高于 {pool.daily_target_layers:g} 层日常仓，博完反弹注意回收子弹退回 {pool.daily_target_layers:g} 层左右"
            )

    if missing_etfs and ref is not None:
        extra_notes.append(f"注意：{', '.join(missing_etfs)} 行情暂缺，其余 ETF 已正常评估")

    return {
        "pool": {
            "id": pool.id,
            "slug": pool.slug,
            "name": pool.name,
            "total_budget": _round2(pool.total_budget),
            "total_layers": pool.total_layers,
            "layer_amount": layer_amount,
            "max_buy_layers": pool.max_buy_layers,
            "safe_min_layers": pool.safe_min_layers,
            "safe_max_layers": pool.safe_max_layers,
            "daily_target_layers": pool.daily_target_layers,
            "profit_take_ratio": pool.profit_take_ratio,
            "profit_warn_ratio": pool.profit_warn_ratio,
            "base_layers": pool.base_layers,
            "rules": rules,
            "notes": pool.notes,
            "enabled": pool.enabled,
            "market": pool_market,
        },
        "pool_market": pool_market,
        "metrics": {
            "current_value": current_value,
            "est_current_value": est_current_value,
            "current_layers": current_layers,
            "eligible_sell_amount": eligible_sell_amount,
            "locked_amount": locked_amount,
            "cumulative_profit": cumulative_profit,
            "est_today_profit": est_today_profit,
            "est_cumulative_profit": est_cumulative_profit,
            "pool_change_pct": (
                None
                if all_overseas_holiday
                else (pool_change_pct if pool_change_pct is not None else (round(float(ref["change_pct"]), 2) if ref else None))
            ),
            "all_settled_today": all_settled_today,
            "profit_target": profit_target,
            "profit_warn": profit_warn,
            "profit_progress_pct": profit_progress_pct,
            "near_profit_warning": near_profit_warning,
            "safe_floor_amount": safe_floor_amount,
            "base_amount": base_amount,
        },
        "reference_quote": ref,
        "decision": decision,
        "extra_notes": extra_notes,
        "items": evaluated_items,
    }
