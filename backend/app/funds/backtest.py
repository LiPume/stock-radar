"""Quantitative backtesting engine for the 77 trading discipline & custom tiered rules.

Models realistic execution on historical official NAV / adjusted close series:
- Strict cash ledger (total_budget = holding_value + cash, zero fabricated leverage)
- FIFO lot tracking with exact T+1 / T+2 confirmation & 7-day / 30-day fee-free lock checks
- Same declarative buy_tiers / sell_tiers / safe_guard / 8-layer cap / 25% profit-lock engine
- Optional Rule #6 rebound bullet-recycling & mild-dip buying toggles for scientific ablation
- Apples-to-apples benchmarks: Full Buy & Hold, Same-Initial Buy & Hold, and Weekly Mechanical DCA
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math
from typing import Any

from .engine import (
    DEFAULT_77_RULES,
    estimate_confirm_date,
    evaluate_lot_eligibility,
    normalize_rules,
)
from .history import NavBar


def _r2(v: float) -> float:
    return round(float(v), 2)


def _r4(v: float) -> float:
    return round(float(v), 4)


@dataclass
class _Lot:
    buy_date: date
    confirm_date: date
    units: float
    cost_per_unit: float
    min_hold_days: int
    confirm_days: int


@dataclass
class BacktestPoolSpec:
    name: str
    code: str
    asset_type: str = "OFF_FUND"
    share_class: str = "C"  # C (7d free) | A (30d free) | ETF (0d)
    budget: float = 2000.0
    total_layers: int = 10
    max_buy_layers: float = 8.0
    safe_min_layers: float = 2.0
    safe_max_layers: float = 3.0
    daily_target_layers: float = 5.0
    profit_take_ratio: float = 0.25
    base_layers: float = 1.0
    min_hold_days: int | None = None
    confirm_days: int = 1
    market: str = "CN"
    rules: dict | None = None
    fee_tiers: list[tuple[int, float]] | None = None
    free_hold_days: int | None = None
    fee_label: str = ""


@dataclass
class BacktestOptions:
    start_date: date
    end_date: date
    initial_layers: float = 3.0        # Initial position in layers on day 1 (e.g., 0, 2, 3, 5)
    buy_sizing: str = "mid"            # "min" | "mid" | "max" within tier range (e.g. 0.5~1 -> 0.75)
    mild_dip_buy: bool = False         # Whether to buy mild_dip_layers (0.25) on -1.5%~-2.99% dips
    rebound_recycle: bool = False      # Rule #6: after hitting >= max_buy_layers-0.5, recycle back to daily_target on rebound
    cash_yield_annual_pct: float = 0.0 # Optional idle cash money-market yield (e.g. 1.5% 余额宝)
    include_fees: bool = True          # Realistic redemption/purchase fees
    trailing_stop_pct: float = 0.0     # >0 enables trailing profit-lock: arm at profit_take_ratio, sell on pullback >= X%


def _default_min_hold_days(spec: BacktestPoolSpec) -> int:
    if spec.min_hold_days is not None:
        return max(0, int(spec.min_hold_days))
    if spec.asset_type.upper() != "OFF_FUND":
        return 0
    if spec.free_hold_days is not None and spec.free_hold_days > 0:
        return int(spec.free_hold_days)
    return 30 if spec.share_class.upper() == "A" else 7


def _buy_fee_rate(spec: BacktestPoolSpec, include_fees: bool) -> float:
    if not include_fees:
        return 0.0
    atype = spec.asset_type.upper()
    if atype == "OFF_FUND":
        # C-class has 0% purchase fee (service fee already inside daily NAV); A-class ~0.15% (1折)
        return 0.0015 if spec.share_class.upper() == "A" else 0.0
    # ETF / Stock broker commission
    return 0.0003


def _sell_fee_rate(spec: BacktestPoolSpec, held_days: int, include_fees: bool) -> float:
    if not include_fees:
        return 0.0
    atype = spec.asset_type.upper()
    if atype != "OFF_FUND":
        return 0.0003 + (0.0005 if atype == "A_STOCK" else 0.001 if atype == "HK_STOCK" else 0.0)
    if spec.fee_tiers:
        for upper_days, rate in spec.fee_tiers:
            if held_days < int(upper_days):
                return float(rate)
        return 0.0
    if held_days < 7:
        return 0.015
    if spec.share_class.upper() == "A" and held_days < 30:
        return 0.005
    return 0.0


def _compute_drawdown(equities: list[float], dates: list[str]) -> dict:
    if not equities:
        return {"max_dd_pct": 0.0, "max_dd_amount": 0.0, "peak_date": None, "trough_date": None}
    peak = equities[0]
    peak_d = dates[0]
    max_dd_pct = 0.0
    max_dd_amt = 0.0
    best_peak_d = dates[0]
    best_trough_d = dates[0]
    for eq, d in zip(equities, dates):
        if eq > peak:
            peak = eq
            peak_d = d
        dd_amt = peak - eq
        dd_pct = (dd_amt / peak * 100.0) if peak > 0 else 0.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
            max_dd_amt = dd_amt
            best_peak_d = peak_d
            best_trough_d = d
    return {
        "max_dd_pct": _r2(max_dd_pct),
        "max_dd_amount": _r2(max_dd_amt),
        "peak_date": best_peak_d,
        "trough_date": best_trough_d,
    }


def _compute_annualized_pct(total_return_pct: float, days: int) -> float:
    if days <= 10:
        return _r2(total_return_pct)
    factor = 1.0 + total_return_pct / 100.0
    if factor <= 0:
        return -100.0
    ann = (factor ** (365.0 / days) - 1.0) * 100.0
    return _r2(ann)


def _compute_sharpe(daily_equities: list[float], rf_annual: float = 0.015) -> float:
    if len(daily_equities) < 10:
        return 0.0
    rets = []
    for i in range(1, len(daily_equities)):
        prev = daily_equities[i - 1]
        if prev > 0:
            rets.append((daily_equities[i] - prev) / prev)
    if len(rets) < 5:
        return 0.0
    rf_daily = rf_annual / 242.0
    excess = [r - rf_daily for r in rets]
    mean_ex = sum(excess) / len(excess)
    var = sum((r - mean_ex) ** 2 for r in excess) / max(1, len(excess) - 1)
    std = math.sqrt(var)
    if std < 1e-12:
        return 0.0
    return _r2((mean_ex / std) * math.sqrt(242.0))


def simulate_pool(
    spec: BacktestPoolSpec,
    bars: list[NavBar],
    options: BacktestOptions,
) -> dict:
    """Simulate one direction pool over [start_date, end_date] with strict accounting."""
    window = [b for b in bars if options.start_date <= b.day <= options.end_date]
    if len(window) < 2:
        raise ValueError(
            f"标的 {spec.name}({spec.code}) 在 {options.start_date}~{options.end_date} 内有效交易日不足 2 天"
        )

    rules = normalize_rules(spec.rules or DEFAULT_77_RULES)
    min_hold = _default_min_hold_days(spec)
    layer_amt = spec.budget / max(1, spec.total_layers)
    safe_floor_amt = spec.safe_min_layers * layer_amt
    base_amt = spec.base_layers * layer_amt
    profit_target = spec.budget * spec.profit_take_ratio
    daily_cash_rate = (options.cash_yield_annual_pct / 100.0) / 365.0

    lots: list[_Lot] = []
    cash = float(spec.budget)
    total_fees = 0.0
    # Cycle profit tracks cumulative realized + unrealized P&L since last 25% take-profit clearance
    cycle_realized = 0.0
    total_realized = 0.0
    hit_rebound_high_water = False
    trailing_armed = False
    trailing_peak_nav = 0.0
    trailing_pct = max(0.0, float(options.trailing_stop_pct or 0.0))

    stats = {
        "buy_count": 0,
        "sell_count": 0,
        "take_profit_25_count": 0,
        "recycle_count": 0,
        "blocked_7d_count": 0,
        "blocked_safe_count": 0,
        "blocked_max_layers_count": 0,
        "blocked_no_cash_count": 0,
        "total_buy_amount": 0.0,
        "total_sell_amount": 0.0,
        "cash_interest": 0.0,
    }
    trades: list[dict] = []
    daily_series: list[dict] = []

    def _buy(day: date, nav: float, gross_amount: float, action: str, pct_chg: float, note: str, *, before_layers: float) -> float:
        nonlocal cash, total_fees
        amt = min(gross_amount, cash)
        if amt < 1.0:
            if gross_amount >= 1.0:
                stats["blocked_no_cash_count"] += 1
            return 0.0
        fee_r = _buy_fee_rate(spec, options.include_fees)
        fee = amt * fee_r
        net_amt = amt - fee
        units = net_amt / nav
        conf = estimate_confirm_date(day, before_cutoff=True, confirm_days=spec.confirm_days)
        lots.append(
            _Lot(
                buy_date=day,
                confirm_date=conf,
                units=units,
                cost_per_unit=amt / units if units > 0 else nav,
                min_hold_days=min_hold,
                confirm_days=spec.confirm_days,
            )
        )
        cash -= amt
        total_fees += fee
        stats["buy_count"] += 1
        stats["total_buy_amount"] += amt
        after_layers = (sum(l.units for l in lots) * nav) / layer_amt if layer_amt > 0 else 0.0
        trades.append(
            {
                "date": day.isoformat(),
                "pool": spec.name,
                "code": spec.code,
                "action": action,
                "side": "BUY",
                "pct_chg": _r2(pct_chg),
                "amount": _r2(amt),
                "nav": _r4(nav),
                "fee": _r2(fee),
                "layers_before": _r2(before_layers),
                "layers_after": _r2(after_layers),
                "note": note,
            }
        )
        return amt

    def _sell_fifo(
        day: date,
        nav: float,
        target_gross: float,
        action: str,
        pct_chg: float,
        note: str,
        *,
        only_eligible: bool,
        before_layers: float,
    ) -> float:
        nonlocal cash, total_fees, cycle_realized, total_realized
        remaining_target = target_gross
        sold_gross = 0.0
        sold_fee = 0.0
        sold_cost = 0.0
        new_lots: list[_Lot] = []

        for lot in lots:
            if remaining_target <= 0.5 or lot.units <= 1e-9:
                if lot.units > 1e-9:
                    new_lots.append(lot)
                continue
            elig = evaluate_lot_eligibility(lot.confirm_date, lot.min_hold_days, day, lot.confirm_days)
            if only_eligible and not elig["eligible"]:
                new_lots.append(lot)
                continue
            lot_val = lot.units * nav
            take_val = min(lot_val, remaining_target)
            take_units = take_val / nav
            fee_r = _sell_fee_rate(spec, int(elig["held_days"]), options.include_fees)
            fee = take_val * fee_r
            cost_part = take_units * lot.cost_per_unit

            sold_gross += take_val
            sold_fee += fee
            sold_cost += cost_part
            remaining_target -= take_val

            left_units = lot.units - take_units
            if left_units > 1e-7:
                new_lots.append(
                    _Lot(
                        buy_date=lot.buy_date,
                        confirm_date=lot.confirm_date,
                        units=left_units,
                        cost_per_unit=lot.cost_per_unit,
                        min_hold_days=lot.min_hold_days,
                        confirm_days=lot.confirm_days,
                    )
                )

        lots[:] = new_lots
        if sold_gross < 1.0:
            return 0.0
        net_proceeds = sold_gross - sold_fee
        cash += net_proceeds
        total_fees += sold_fee
        realized_pnl = net_proceeds - sold_cost
        cycle_realized += realized_pnl
        total_realized += realized_pnl
        stats["sell_count"] += 1
        stats["total_sell_amount"] += sold_gross
        after_layers = (sum(l.units for l in lots) * nav) / layer_amt if layer_amt > 0 else 0.0
        trades.append(
            {
                "date": day.isoformat(),
                "pool": spec.name,
                "code": spec.code,
                "action": action,
                "side": "SELL",
                "pct_chg": _r2(pct_chg),
                "amount": _r2(sold_gross),
                "nav": _r4(nav),
                "fee": _r2(sold_fee),
                "layers_before": _r2(before_layers),
                "layers_after": _r2(after_layers),
                "note": note,
            }
        )
        return sold_gross

    # Initial position on Day 0 (if initial_layers > 0)
    first_bar = window[0]
    init_layers = max(0.0, min(float(spec.max_buy_layers), float(options.initial_layers)))
    if init_layers > 0:
        _buy(
            first_bar.day,
            first_bar.adj_nav,
            init_layers * layer_amt,
            "INIT_BUY",
            first_bar.pct_chg,
            f"期初建底仓 {init_layers:g} 层",
            before_layers=0.0,
        )

    # Benchmarks state (over identical window & budget)
    # 1. Full Buy & Hold (100% invested day 0)
    bh_full_fee = _buy_fee_rate(spec, options.include_fees)
    bh_full_units = (spec.budget * (1.0 - bh_full_fee)) / first_bar.adj_nav
    # 2. Same-initial Buy & Hold
    bh_same_invest = init_layers * layer_amt
    bh_same_cash = spec.budget - bh_same_invest
    bh_same_units = (bh_same_invest * (1.0 - bh_full_fee)) / first_bar.adj_nav
    # 3. Mechanical Weekly DCA (equal installments every ISO week across window)
    weeks_seen: set[tuple[int, int]] = set()
    dca_days: set[date] = set()
    for b in window:
        wk = b.day.isocalendar()[:2]
        if wk not in weeks_seen:
            weeks_seen.add(wk)
            dca_days.add(b.day)
    dca_step_amt = spec.budget / max(1, len(dca_days))
    dca_cash = float(spec.budget)
    dca_units = 0.0
    # 4. 100% Risk-Free Money Market Fund (余额宝 1.5%/yr)
    mmf_cash = float(spec.budget)
    mmf_daily_rate = 0.015 / 365.0

    prev_day = first_bar.day
    prev_nav = first_bar.adj_nav
    sum_layers = 0.0
    max_layers_seen = 0.0

    buy_tiers = rules["buy_tiers"]
    sell_tiers = rules["sell_tiers"]

    for idx, bar in enumerate(window):
        # Idle cash interest (if enabled) & 1.5% risk-free MMF benchmark
        if idx > 0:
            cal_days = max(0, (bar.day - prev_day).days)
            if cal_days > 0:
                mmf_cash += mmf_cash * mmf_daily_rate * cal_days
            if daily_cash_rate > 0 and cal_days > 0:
                if cash > 0:
                    interest = cash * daily_cash_rate * cal_days
                    cash += interest
                    stats["cash_interest"] += interest
                if bh_same_cash > 0:
                    bh_same_cash += bh_same_cash * daily_cash_rate * cal_days
                if dca_cash > 0:
                    dca_cash += dca_cash * daily_cash_rate * cal_days

        # Mechanical Weekly DCA step
        if bar.day in dca_days and dca_cash >= 0.5:
            put = min(dca_step_amt, dca_cash)
            dca_units += (put * (1.0 - bh_full_fee)) / bar.adj_nav
            dca_cash -= put

        nav = bar.adj_nav
        chg = round(bar.pct_chg, 2)

        # Evaluate current state BEFORE today's discipline action (skip action on day 0 after initial buy)
        # Matches live `evaluate_pool`: settled layers (prev NAV) govern safe-floor / 8-layer cap checks,
        # while today's estimated holding & cycle_profit govern 25% profit-lock and actual settlement.
        prev_holding_val = sum(l.units * prev_nav for l in lots)
        settled_layers = prev_holding_val / layer_amt if layer_amt > 0 else 0.0
        holding_val = sum(l.units * nav for l in lots)
        holding_cost = sum(l.units * l.cost_per_unit for l in lots)
        unrealized = holding_val - holding_cost
        cycle_profit = cycle_realized + unrealized
        current_layers = holding_val / layer_amt if layer_amt > 0 else 0.0

        eligible_val = 0.0
        for lot in lots:
            elig = evaluate_lot_eligibility(lot.confirm_date, lot.min_hold_days, bar.day, lot.confirm_days)
            if elig["eligible"]:
                eligible_val += lot.units * nav

        if settled_layers >= spec.max_buy_layers - 0.5 or current_layers >= spec.max_buy_layers - 0.5:
            hit_rebound_high_water = True

        day_action = "INIT" if (idx == 0 and init_layers > 0) else "HOLD"
        day_trade_amt = 0.0

        if idx > 0:
            # Priority 1: 25% profit protection clearance (fixed immediate OR trailing pullback mode)
            trigger_tp = False
            tp_note = ""
            if rules["profit_take_enabled"] and holding_val > base_amt + 5.0:
                if trailing_pct <= 0.0:
                    if cycle_profit >= profit_target:
                        trigger_tp = True
                        tp_note = f"累计周期收益 +{cycle_profit:.0f} 元达 {round(spec.profit_take_ratio*100):g}% 保收益线，清到底仓 {spec.base_layers:g} 层"
                else:
                    if cycle_profit >= profit_target and not trailing_armed:
                        trailing_armed = True
                        trailing_peak_nav = nav
                    if trailing_armed:
                        if nav > trailing_peak_nav:
                            trailing_peak_nav = nav
                        pullback_pct = ((trailing_peak_nav - nav) / trailing_peak_nav * 100.0) if trailing_peak_nav > 0 else 0.0
                        if pullback_pct >= trailing_pct and cycle_profit > 0:
                            trigger_tp = True
                            tp_note = (
                                f"移动止盈触发：达 {round(spec.profit_take_ratio*100):g}% 线后从高点回撤 {pullback_pct:.1f}% ≥ {trailing_pct:g}%，"
                                f"锁盈 +{cycle_profit:.0f} 元并清到底仓 {spec.base_layers:g} 层"
                            )

            if trigger_tp:
                need_sell = max(0.0, holding_val - base_amt)
                sold = _sell_fifo(
                    bar.day,
                    nav,
                    need_sell,
                    "TAKE_PROFIT_25",
                    chg,
                    tp_note,
                    only_eligible=bool(rules["only_sell_eligible"]),
                    before_layers=current_layers,
                )
                if sold > 0:
                    day_action = "TAKE_PROFIT_25"
                    day_trade_amt = -sold
                    stats["take_profit_25_count"] += 1
                    hit_rebound_high_water = False
                    # Reset cycle baseline when successfully cleared near base layer
                    rem_val = sum(l.units * nav for l in lots)
                    rem_cost = sum(l.units * l.cost_per_unit for l in lots)
                    if rem_val <= base_amt * 1.35:
                        cycle_realized = -(rem_val - rem_cost)
                        trailing_armed = False
                        trailing_peak_nav = 0.0
                elif rules["only_sell_eligible"]:
                    stats["blocked_7d_count"] += 1

            # Priority 2: Dip buying
            elif chg < 0:
                drop_abs = abs(chg)
                if settled_layers >= spec.max_buy_layers - 1e-6:
                    if any(drop_abs >= t["drop_gte"] for t in buy_tiers):
                        stats["blocked_max_layers_count"] += 1
                else:
                    room_layers = max(0.0, spec.max_buy_layers - settled_layers)
                    matched_buy = next((t for t in buy_tiers if drop_abs >= t["drop_gte"]), None)
                    add_layers = 0.0
                    buy_note = ""
                    if matched_buy is not None:
                        if options.buy_sizing == "min":
                            raw_l = float(matched_buy["add_min"])
                        elif options.buy_sizing == "max":
                            raw_l = float(matched_buy["add_max"])
                        else:
                            raw_l = 0.5 * (float(matched_buy["add_min"]) + float(matched_buy["add_max"]))
                        add_layers = min(raw_l, room_layers)
                        buy_note = f"大跌 {chg:+.2f}% 触发 ≥{matched_buy['drop_gte']:g}% 档，补 {add_layers:.2g} 层"
                    elif options.mild_dip_buy and drop_abs >= 1.5 and float(rules.get("mild_dip_layers") or 0) > 0:
                        add_layers = min(float(rules["mild_dip_layers"]), room_layers)
                        buy_note = f"温和下跌 {chg:+.2f}% 轻补 {add_layers:.2g} 层"

                    if add_layers >= 0.05:
                        bought = _buy(
                            bar.day,
                            nav,
                            add_layers * layer_amt,
                            "BUY_DIP",
                            chg,
                            buy_note,
                            before_layers=settled_layers,
                        )
                        if bought > 0:
                            day_action = "BUY_DIP"
                            day_trade_amt = bought

            # Priority 3: Rally selling & optional Rule #6 rebound recycling
            elif chg > 0:
                matched_sell = next((t for t in sell_tiers if chg >= t["rise_gte"]), None)
                if matched_sell is not None:
                    if rules["safe_guard_enabled"] and settled_layers <= spec.safe_min_layers + 1e-6:
                        stats["blocked_safe_count"] += 1
                    else:
                        sell_base = eligible_val if rules["only_sell_eligible"] else holding_val
                        if sell_base <= 5.0:
                            if rules["only_sell_eligible"] and holding_val > safe_floor_amt + 5.0:
                                stats["blocked_7d_count"] += 1
                        else:
                            if matched_sell["mode"] == "LAYER":
                                raw_sell = min(float(matched_sell["value"]) * layer_amt, sell_base)
                            else:
                                raw_sell = sell_base * float(matched_sell["value"])
                            max_above_safe = max(0.0, holding_val - safe_floor_amt) if rules["safe_guard_enabled"] else holding_val
                            actual_target = min(raw_sell, max_above_safe)
                            if actual_target >= 5.0:
                                sold = _sell_fifo(
                                    bar.day,
                                    nav,
                                    actual_target,
                                    "SELL_RALLY",
                                    chg,
                                    f"大涨 {chg:+.2f}% 触发 ≥{matched_sell['rise_gte']:g}% 档，{matched_sell['label']}",
                                    only_eligible=bool(rules["only_sell_eligible"]),
                                    before_layers=settled_layers,
                                )
                                if sold > 0:
                                    day_action = "SELL_RALLY"
                                    day_trade_amt = -sold
                elif (
                    options.rebound_recycle
                    and hit_rebound_high_water
                    and settled_layers > spec.daily_target_layers + 0.4
                    and unrealized > 0
                    and chg >= 1.0
                ):
                    # Rule #6: Recycle excess bullets from 8-layer rebound back to 5-layer daily target
                    need_recycle = max(0.0, holding_val - spec.daily_target_layers * layer_amt)
                    sell_base = eligible_val if rules["only_sell_eligible"] else holding_val
                    target_rec = min(need_recycle, sell_base)
                    if target_rec >= 5.0:
                        sold = _sell_fifo(
                            bar.day,
                            nav,
                            target_rec,
                            "REBOUND_RECYCLE",
                            chg,
                            f"高位反弹盈利回收子弹至 {spec.daily_target_layers:g} 层日常仓",
                            only_eligible=bool(rules["only_sell_eligible"]),
                            before_layers=settled_layers,
                        )
                        if sold > 0:
                            day_action = "REBOUND_RECYCLE"
                            day_trade_amt = -sold
                            stats["recycle_count"] += 1
                            if (sum(l.units * nav for l in lots) / layer_amt) <= spec.daily_target_layers + 0.35:
                                hit_rebound_high_water = False

        # End-of-day mark-to-market snapshot
        end_holding = sum(l.units * nav for l in lots)
        end_equity = end_holding + cash
        end_layers = end_holding / layer_amt if layer_amt > 0 else 0.0
        sum_layers += end_layers
        max_layers_seen = max(max_layers_seen, end_layers)

        daily_series.append(
            {
                "date": bar.day.isoformat(),
                "equity": _r2(end_equity),
                "holding": _r2(end_holding),
                "cash": _r2(cash),
                "layers": _r2(end_layers),
                "nav": _r4(nav),
                "pct_chg": _r2(chg),
                "bh_full": _r2(bh_full_units * nav),
                "bh_same": _r2(bh_same_units * nav + bh_same_cash),
                "dca": _r2(dca_units * nav + dca_cash),
                "mmf": _r2(mmf_cash),
                "action": day_action,
                "trade_amount": _r2(day_trade_amt),
            }
        )
        prev_day = bar.day
        prev_nav = nav

    cal_span = max(1, (window[-1].day - window[0].day).days)
    dates_str = [d["date"] for d in daily_series]
    strat_eqs = [d["equity"] for d in daily_series]
    bh_full_eqs = [d["bh_full"] for d in daily_series]
    bh_same_eqs = [d["bh_same"] for d in daily_series]
    dca_eqs = [d["dca"] for d in daily_series]
    mmf_eqs = [d["mmf"] for d in daily_series]

    final_eq = strat_eqs[-1]
    profit = final_eq - spec.budget
    ret_pct = (profit / spec.budget * 100.0) if spec.budget > 0 else 0.0
    avg_layers = sum_layers / len(daily_series)
    avg_util_pct = (avg_layers / max(1, spec.total_layers)) * 100.0
    avg_capital_used = spec.budget * (avg_util_pct / 100.0)
    roi_on_used_pct = (profit / avg_capital_used * 100.0) if avg_capital_used > 1.0 else 0.0

    bh_full_profit = bh_full_eqs[-1] - spec.budget
    bh_full_ret = bh_full_profit / spec.budget * 100.0
    bh_same_profit = bh_same_eqs[-1] - spec.budget
    bh_same_ret = bh_same_profit / spec.budget * 100.0
    dca_profit = dca_eqs[-1] - spec.budget
    dca_ret = dca_profit / spec.budget * 100.0
    mmf_profit = mmf_eqs[-1] - spec.budget
    mmf_ret = mmf_profit / spec.budget * 100.0

    dd_strat = _compute_drawdown(strat_eqs, dates_str)
    dd_bh_full = _compute_drawdown(bh_full_eqs, dates_str)
    dd_bh_same = _compute_drawdown(bh_same_eqs, dates_str)
    dd_dca = _compute_drawdown(dca_eqs, dates_str)

    return {
        "pool": {
            "name": spec.name,
            "code": spec.code,
            "asset_type": spec.asset_type,
            "share_class": spec.share_class,
            "market": spec.market,
            "confirm_days": spec.confirm_days,
            "min_hold_days": min_hold,
            "free_hold_days": spec.free_hold_days if spec.free_hold_days is not None else min_hold,
            "fee_label": spec.fee_label or (f"满{min_hold}天0费" if spec.asset_type.upper() == "OFF_FUND" and min_hold > 0 else "场内无锁定期"),
            "budget": _r2(spec.budget),
            "layer_amount": _r2(layer_amt),
            "start_date": window[0].day.isoformat(),
            "end_date": window[-1].day.isoformat(),
            "trading_days": len(window),
            "underlying_return_pct": _r2((window[-1].adj_nav / window[0].adj_nav - 1.0) * 100.0),
        },
        "metrics": {
            "final_equity": _r2(final_eq),
            "profit": _r2(profit),
            "return_pct": _r2(ret_pct),
            "annualized_pct": _compute_annualized_pct(ret_pct, cal_span),
            "roi_on_used_capital_pct": _r2(roi_on_used_pct),
            "avg_layers": _r2(avg_layers),
            "max_layers": _r2(max_layers_seen),
            "avg_utilization_pct": _r2(avg_util_pct),
            "end_layers": daily_series[-1]["layers"],
            "end_holding": daily_series[-1]["holding"],
            "end_cash": daily_series[-1]["cash"],
            "max_drawdown_pct": dd_strat["max_dd_pct"],
            "max_drawdown_amount": dd_strat["max_dd_amount"],
            "dd_peak_date": dd_strat["peak_date"],
            "dd_trough_date": dd_strat["trough_date"],
            "calmar": _r2(ret_pct / dd_strat["max_dd_pct"]) if dd_strat["max_dd_pct"] > 0.01 else 0.0,
            "sharpe": _compute_sharpe(strat_eqs),
            "total_fees": _r2(total_fees),
            "stats": {
                **stats,
                "total_buy_amount": _r2(stats["total_buy_amount"]),
                "total_sell_amount": _r2(stats["total_sell_amount"]),
                "cash_interest": _r2(stats["cash_interest"]),
            },
        },
        "benchmarks": {
            "buy_hold_full": {
                "final_equity": _r2(bh_full_eqs[-1]),
                "profit": _r2(bh_full_profit),
                "return_pct": _r2(bh_full_ret),
                "annualized_pct": _compute_annualized_pct(bh_full_ret, cal_span),
                "max_drawdown_pct": dd_bh_full["max_dd_pct"],
                "max_drawdown_amount": dd_bh_full["max_dd_amount"],
                "sharpe": _compute_sharpe(bh_full_eqs),
            },
            "buy_hold_same_init": {
                "final_equity": _r2(bh_same_eqs[-1]),
                "profit": _r2(bh_same_profit),
                "return_pct": _r2(bh_same_ret),
                "annualized_pct": _compute_annualized_pct(bh_same_ret, cal_span),
                "max_drawdown_pct": dd_bh_same["max_dd_pct"],
                "max_drawdown_amount": dd_bh_same["max_dd_amount"],
                "sharpe": _compute_sharpe(bh_same_eqs),
            },
            "weekly_dca": {
                "final_equity": _r2(dca_eqs[-1]),
                "profit": _r2(dca_profit),
                "return_pct": _r2(dca_ret),
                "annualized_pct": _compute_annualized_pct(dca_ret, cal_span),
                "max_drawdown_pct": dd_dca["max_dd_pct"],
                "max_drawdown_amount": dd_dca["max_dd_amount"],
                "sharpe": _compute_sharpe(dca_eqs),
            },
            "money_market": {
                "final_equity": _r2(mmf_eqs[-1]),
                "profit": _r2(mmf_profit),
                "return_pct": _r2(mmf_ret),
                "annualized_pct": _compute_annualized_pct(mmf_ret, cal_span),
                "max_drawdown_pct": 0.0,
                "max_drawdown_amount": 0.0,
                "sharpe": 0.0,
            },
        },
        "daily": daily_series,
        "trades": trades,
    }


def _generate_insights(portfolio: dict, pool_results: list[dict], options: BacktestOptions) -> list[str]:
    """Generate objective, data-bounded insights directly from the backtest numbers."""
    m = portfolio["metrics"]
    bh = portfolio["benchmarks"]["buy_hold_full"]
    bhs = portfolio["benchmarks"]["buy_hold_same_init"]
    dca = portfolio["benchmarks"]["weekly_dca"]
    st = m["stats"]

    insights: list[str] = []
    # 1. Core comparison vs Buy & Hold
    diff_bh = _r2(m["return_pct"] - bh["return_pct"])
    dd_saved = _r2(bh["max_drawdown_pct"] - m["max_drawdown_pct"])
    if m["profit"] > 0:
        insights.append(
            f"铁律 77 策略区间赚 {m['profit']:+.2f} 元（总预算收益率 {m['return_pct']:+.2f}%），"
            f"平均仅动用 {m['avg_utilization_pct']:.1f}% 资金（实际占用资金回报率 {m['roi_on_used_capital_pct']:+.2f}%）。"
        )
    else:
        insights.append(
            f"铁律 77 策略区间收益 {m['profit']:+.2f} 元（{m['return_pct']:+.2f}%），平均仓位利用率 {m['avg_utilization_pct']:.1f}%。"
        )

    if dd_saved > 1.0:
        insights.append(
            f"风控优势显著：最大回撤 {m['max_drawdown_pct']:.2f}%（-¥{m['max_drawdown_amount']:.0f}），"
            f"比期初满仓死拿（-{bh['max_drawdown_pct']:.2f}%）少跌 {dd_saved:.2f} 个百分点；"
            f"总收益较满仓死拿差 {diff_bh:+.2f}%（较每周定投 {m['return_pct'] - dca['return_pct']:+.2f}%）。"
        )
    else:
        insights.append(
            f"最大回撤 {m['max_drawdown_pct']:.2f}%，与满仓死拿（{bh['max_drawdown_pct']:.2f}%）接近，"
            f"收益差 {diff_bh:+.2f}%。"
        )

    # 2. Pure T-trading alpha vs Same-Initial Buy & Hold
    alpha_vs_same = _r2(m["profit"] - bhs["profit"])
    if options.initial_layers > 0:
        verdict = "带来了正向择时/网格超额收益" if alpha_vs_same > 0 else "跑输同初始仓位不动（高波动单边市易卖飞或加早）"
        insights.append(
            f"与「同等 {options.initial_layers:g} 层底仓一直不动」（{bhs['profit']:+.2f} 元）相比，"
            f"机械执行高抛低吸产生 {alpha_vs_same:+.2f} 元差额，说明本区间内纪律操作{verdict}。"
        )

    # 3. Structural bottlenecks & real fee schedule alerts
    long_lock_pools = [
        f"{pr['pool']['name']}({pr['pool']['code']}·{pr['pool'].get('fee_label', '')})"
        for pr in pool_results
        if pr["pool"]["asset_type"] == "OFF_FUND" and int(pr["pool"].get("free_hold_days") or 7) > 7
    ]
    if long_lock_pools:
        insights.append(
            f"实查官方费率提醒：{'、'.join(long_lock_pools)} 并非满 7 天免费，已按真实 0 赎回费天数自动锁定（总手续费 ¥{m['total_fees']:.2f}）。"
        )
    if st["blocked_7d_count"] > 0:
        insights.append(
            f"0 赎回费锁定期共拦截了 {st['blocked_7d_count']} 次大涨止盈（避免赎回费剥皮），"
            f"提示在急跌后立刻 V 反的行情里，场外联接基金做超短 T 天然受免赎回费持有期约束。"
        )
    if options.cash_yield_annual_pct <= 0.0 and m["avg_utilization_pct"] < 55.0:
        mmf = portfolio["benchmarks"].get("money_market")
        mmf_note = f"（同期 100% 余额宝 1.5% 稳赚 {mmf['profit']:+.2f} 元 / {mmf['return_pct']:+.2f}%）" if mmf else ""
        insights.append(
            f"现金拖累提示：当前平均仓位仅 {m['avg_utilization_pct']:.1f}%，超半数资金闲置且未计息{mmf_note}；建议勾选「闲置现金 1.5% 余额宝计息」查看真实落地表现。"
        )
    if st["take_profit_25_count"] > 0:
        mode_txt = f"移动止盈（回撤 ≥{options.trailing_stop_pct:g}%）" if options.trailing_stop_pct > 0 else "25% 保收益线"
        insights.append(
            f"区间内触发 {st['take_profit_25_count']} 次 {mode_txt}清到底仓，有效锁住了波段利润；"
            f"若担心单边主升浪卖飞，可对比开启「移动止盈」的效果。"
        )
    if st["blocked_max_layers_count"] > 0:
        insights.append(
            f"有 {st['blocked_max_layers_count']} 个大跌日因触及 8 层上限而强制停手，防止了在阴跌行情中一次性打光弹药。"
        )
    return insights


def run_portfolio_backtest(
    pool_specs: list[BacktestPoolSpec],
    series_map: dict[tuple[str, str], dict],
    options: BacktestOptions,
) -> dict[str, Any]:
    """Run multi-pool backtest and aggregate portfolio equity curve, benchmarks, and insights."""
    if not pool_specs:
        raise ValueError("请至少添加一个基金/ETF 方向")

    pool_results: list[dict] = []
    for spec in pool_specs:
        key = (spec.code.strip().upper(), spec.asset_type.strip().upper())
        info = series_map.get(key)
        if not info:
            raise ValueError(f"缺少标的 {spec.code} 的历史净值数据")
        # Enrich spec name/market/confirm_days if caller left defaults
        raw_tiers = info.get("fee_tiers") or []
        parsed_tiers = [(int(t[0]), float(t[1])) for t in raw_tiers if isinstance(t, (list, tuple)) and len(t) == 2]
        info_free_days = info.get("free_hold_days")
        enriched = BacktestPoolSpec(
            name=spec.name or info["name"],
            code=info["code"],
            asset_type=info["asset_type"],
            share_class=spec.share_class,
            budget=spec.budget,
            total_layers=spec.total_layers,
            max_buy_layers=spec.max_buy_layers,
            safe_min_layers=spec.safe_min_layers,
            safe_max_layers=spec.safe_max_layers,
            daily_target_layers=spec.daily_target_layers,
            profit_take_ratio=spec.profit_take_ratio,
            base_layers=spec.base_layers,
            min_hold_days=spec.min_hold_days,
            confirm_days=spec.confirm_days if spec.confirm_days is not None else info["confirm_days"],
            market=spec.market or info["market"],
            rules=spec.rules,
            fee_tiers=spec.fee_tiers if spec.fee_tiers is not None else (parsed_tiers or None),
            free_hold_days=spec.free_hold_days if spec.free_hold_days is not None else (int(info_free_days) if info_free_days else None),
            fee_label=spec.fee_label or str(info.get("fee_label") or ""),
        )
        res = simulate_pool(enriched, info["bars"], options)
        res["pool"]["data_source"] = info.get("source", "")
        pool_results.append(res)

    # Align portfolio curve on union of all dates (carry forward last value on single-market holidays)
    all_dates = sorted({pt["date"] for pr in pool_results for pt in pr["daily"]})
    total_budget = sum(pr["pool"]["budget"] for pr in pool_results)
    per_pool_maps = [{pt["date"]: pt for pt in pr["daily"]} for pr in pool_results]
    last_seen: list[dict | None] = [None] * len(pool_results)

    port_daily: list[dict] = []
    for d in all_dates:
        eq = hold = cash_sum = bh_f = bh_s = dca_s = mmf_s = 0.0
        for i, mp in enumerate(per_pool_maps):
            pt = mp.get(d)
            if pt is not None:
                last_seen[i] = pt
            cur = last_seen[i]
            if cur is None:
                # Before this pool's first bar, budget sits in cash
                b = pool_results[i]["pool"]["budget"]
                eq += b
                cash_sum += b
                bh_f += b
                bh_s += b
                dca_s += b
                mmf_s += b
            else:
                eq += cur["equity"]
                hold += cur["holding"]
                cash_sum += cur["cash"]
                bh_f += cur["bh_full"]
                bh_s += cur["bh_same"]
                dca_s += cur["dca"]
                mmf_s += cur["mmf"]
        util = (hold / total_budget * 100.0) if total_budget > 0 else 0.0
        port_daily.append(
            {
                "date": d,
                "equity": _r2(eq),
                "holding": _r2(hold),
                "cash": _r2(cash_sum),
                "utilization_pct": _r2(util),
                "bh_full": _r2(bh_f),
                "bh_same": _r2(bh_s),
                "dca": _r2(dca_s),
                "mmf": _r2(mmf_s),
            }
        )

    dates_str = [p["date"] for p in port_daily]
    cal_span = max(1, (date.fromisoformat(dates_str[-1]) - date.fromisoformat(dates_str[0])).days)
    eqs = [p["equity"] for p in port_daily]
    bh_f_eqs = [p["bh_full"] for p in port_daily]
    bh_s_eqs = [p["bh_same"] for p in port_daily]
    dca_eqs = [p["dca"] for p in port_daily]
    mmf_eqs = [p["mmf"] for p in port_daily]

    profit = eqs[-1] - total_budget
    ret_pct = (profit / total_budget * 100.0) if total_budget > 0 else 0.0
    avg_util = sum(p["utilization_pct"] for p in port_daily) / len(port_daily)
    avg_used = total_budget * (avg_util / 100.0)
    roi_used = (profit / avg_used * 100.0) if avg_used > 1.0 else 0.0

    dd_p = _compute_drawdown(eqs, dates_str)
    dd_bhf = _compute_drawdown(bh_f_eqs, dates_str)
    dd_bhs = _compute_drawdown(bh_s_eqs, dates_str)
    dd_dca = _compute_drawdown(dca_eqs, dates_str)

    agg_stats = {
        "buy_count": sum(pr["metrics"]["stats"]["buy_count"] for pr in pool_results),
        "sell_count": sum(pr["metrics"]["stats"]["sell_count"] for pr in pool_results),
        "take_profit_25_count": sum(pr["metrics"]["stats"]["take_profit_25_count"] for pr in pool_results),
        "recycle_count": sum(pr["metrics"]["stats"]["recycle_count"] for pr in pool_results),
        "blocked_7d_count": sum(pr["metrics"]["stats"]["blocked_7d_count"] for pr in pool_results),
        "blocked_safe_count": sum(pr["metrics"]["stats"]["blocked_safe_count"] for pr in pool_results),
        "blocked_max_layers_count": sum(pr["metrics"]["stats"]["blocked_max_layers_count"] for pr in pool_results),
        "blocked_no_cash_count": sum(pr["metrics"]["stats"]["blocked_no_cash_count"] for pr in pool_results),
        "total_buy_amount": _r2(sum(pr["metrics"]["stats"]["total_buy_amount"] for pr in pool_results)),
        "total_sell_amount": _r2(sum(pr["metrics"]["stats"]["total_sell_amount"] for pr in pool_results)),
        "cash_interest": _r2(sum(pr["metrics"]["stats"]["cash_interest"] for pr in pool_results)),
    }

    bhf_profit = bh_f_eqs[-1] - total_budget
    bhf_ret = bhf_profit / total_budget * 100.0
    bhs_profit = bh_s_eqs[-1] - total_budget
    bhs_ret = bhs_profit / total_budget * 100.0
    dca_profit = dca_eqs[-1] - total_budget
    dca_ret = dca_profit / total_budget * 100.0
    mmf_profit = mmf_eqs[-1] - total_budget
    mmf_ret = mmf_profit / total_budget * 100.0

    all_trades = sorted(
        [t for pr in pool_results for t in pr["trades"]],
        key=lambda t: (t["date"], t["pool"]),
        reverse=True,
    )

    portfolio = {
        "total_budget": _r2(total_budget),
        "start_date": dates_str[0],
        "end_date": dates_str[-1],
        "trading_days": len(dates_str),
        "metrics": {
            "final_equity": _r2(eqs[-1]),
            "profit": _r2(profit),
            "return_pct": _r2(ret_pct),
            "annualized_pct": _compute_annualized_pct(ret_pct, cal_span),
            "roi_on_used_capital_pct": _r2(roi_used),
            "avg_utilization_pct": _r2(avg_util),
            "end_holding": port_daily[-1]["holding"],
            "end_cash": port_daily[-1]["cash"],
            "max_drawdown_pct": dd_p["max_dd_pct"],
            "max_drawdown_amount": dd_p["max_dd_amount"],
            "dd_peak_date": dd_p["peak_date"],
            "dd_trough_date": dd_p["trough_date"],
            "calmar": _r2(ret_pct / dd_p["max_dd_pct"]) if dd_p["max_dd_pct"] > 0.01 else 0.0,
            "sharpe": _compute_sharpe(eqs),
            "total_fees": _r2(sum(pr["metrics"]["total_fees"] for pr in pool_results)),
            "stats": agg_stats,
        },
        "benchmarks": {
            "buy_hold_full": {
                "final_equity": _r2(bh_f_eqs[-1]),
                "profit": _r2(bhf_profit),
                "return_pct": _r2(bhf_ret),
                "annualized_pct": _compute_annualized_pct(bhf_ret, cal_span),
                "max_drawdown_pct": dd_bhf["max_dd_pct"],
                "max_drawdown_amount": dd_bhf["max_dd_amount"],
                "sharpe": _compute_sharpe(bh_f_eqs),
            },
            "buy_hold_same_init": {
                "final_equity": _r2(bh_s_eqs[-1]),
                "profit": _r2(bhs_profit),
                "return_pct": _r2(bhs_ret),
                "annualized_pct": _compute_annualized_pct(bhs_ret, cal_span),
                "max_drawdown_pct": dd_bhs["max_dd_pct"],
                "max_drawdown_amount": dd_bhs["max_dd_amount"],
                "sharpe": _compute_sharpe(bh_s_eqs),
            },
            "weekly_dca": {
                "final_equity": _r2(dca_eqs[-1]),
                "profit": _r2(dca_profit),
                "return_pct": _r2(dca_ret),
                "annualized_pct": _compute_annualized_pct(dca_ret, cal_span),
                "max_drawdown_pct": dd_dca["max_dd_pct"],
                "max_drawdown_amount": dd_dca["max_dd_amount"],
                "sharpe": _compute_sharpe(dca_eqs),
            },
            "money_market": {
                "final_equity": _r2(mmf_eqs[-1]),
                "profit": _r2(mmf_profit),
                "return_pct": _r2(mmf_ret),
                "annualized_pct": _compute_annualized_pct(mmf_ret, cal_span),
                "max_drawdown_pct": 0.0,
                "max_drawdown_amount": 0.0,
                "sharpe": 0.0,
            },
        },
        "daily": port_daily,
    }

    return {
        "options": {
            "start_date": options.start_date.isoformat(),
            "end_date": options.end_date.isoformat(),
            "initial_layers": options.initial_layers,
            "buy_sizing": options.buy_sizing,
            "mild_dip_buy": options.mild_dip_buy,
            "rebound_recycle": options.rebound_recycle,
            "cash_yield_annual_pct": options.cash_yield_annual_pct,
            "include_fees": options.include_fees,
            "trailing_stop_pct": options.trailing_stop_pct,
        },
        "portfolio": portfolio,
        "pools": pool_results,
        "trades": all_trades,
        "insights": _generate_insights(portfolio, pool_results, options),
    }
