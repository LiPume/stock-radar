"""Isolated, deterministic simulation for the 77 report. All rates are fractions unless labelled pct."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from math import floor


@dataclass(frozen=True)
class Bar:
    day: date
    nav: float                   # total-return index, including reinvested distributions
    change: float                # day's % change, rounded to 2 decimal places
    confirm: date
    available: date              # proceeds become usable
    buy_ok: bool = True
    sell_ok: bool = True
    raw: float = 0.0             # unadjusted share price for stock lots


@dataclass(frozen=True)
class Asset:
    code: str
    name: str
    group: str
    bars: tuple[Bar, ...]
    fees: tuple[tuple[int, float], ...] = ((7, .015),)  # (exclusive upper days, fee)
    load: float = 0.0
    stock: bool = False

    def rate(self, days):
        return next((r for n, r in self.fees if days < n), 0.0)


@dataclass(frozen=True)
class Policy:
    start: float = 3
    sell: float = 2
    buy: float = 3
    target: float | None = .25
    keep: float = .10
    interest: float = 0
    delay: int = 0
    lock: str = "seven"         # seven, free, confirmed
    mode: str = "active"        # active, hold, weekly
    lots: bool = False           # board-lot and minimum commission stress
    friction: float = 0          # additional one-way friction
    settle_now: bool = False


@dataclass
class Run:
    equity: list[float] = field(default_factory=list)
    holding: list[float] = field(default_factory=list)
    trades: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    fees: float = 0
    interest: float = 0
    buys: int = 0
    sells: int = 0
    blocked: int = 0
    reaches: int = 0
    blocked_target: int = 0
    turnover: float = 0


def buy_layers(drop, threshold):
    if drop >= 8:
        return 2
    if drop >= 6:
        return 1.75
    if drop >= 4:
        return 1
    if drop >= 3:
        return .75
    return .5 if drop >= threshold else 0


def sell_value(up, threshold, layer, eligible):
    if up >= 8:
        return eligible * .5
    if up >= 5:
        return eligible * .3333
    if up >= 4:
        return eligible * .25
    return min(layer, eligible) if up >= threshold else 0


def simulate(asset: Asset, bars, p: Policy, budget=8000., signals=None, *, ledger=False):
    """Signals in percentage points determine share orders. Only the actual NAV determines proceeds."""
    if not bars or budget <= 0 or (signals is not None and len(signals) != len(bars)):
        raise ValueError("invalid window or signals")
    if not (2 <= p.sell <= 4 and 2 <= p.buy <= 3 and 0 <= p.start <= 10):
        raise ValueError("invalid tiers")
    out = Run()
    layer = budget / 10
    cash = anchor = float(budget)
    units = pending = 0.
    unsettled = []
    lots = []  # mutable triples [confirmation date, total-return units, net subscription cost], FIFO
    days = 0 if asset.stock or p.lock == "confirmed" else (asset.fees[-1][0] if p.lock == "free" else 7)
    previous_week = None
    if p.mode == "weekly":
        weeks = {x.day.isocalendar()[:2] for x in bars if x.buy_ok}
        step = budget / max(1, len(weeks))
    started = touched = False
    for i, b in enumerate(bars):
        if i and p.interest:
            credit = cash * p.interest * (b.day - bars[i-1].day).days / 365
            cash += credit
            out.interest += credit
        while unsettled and unsettled[0][0] <= b.day:
            _, money = unsettled.pop(0)
            cash += money
            pending -= money

        value = units * b.nav
        cost = qty = 0.
        kind = ""
        # Estimate the signal and the shares to redeem before applying the actual execution price.
        j = i - p.delay
        change = signals[j] if signals is not None and j >= 0 else (bars[j].change if j >= 0 else 0.)
        ref = bars[i-1].nav if i else b.nav
        estimate = ref if p.delay == 1 else (bars[j].nav if p.delay and j >= 0 else b.nav)
        if signals is not None and j >= 0 and not p.delay:
            estimate = ref * (1 + change / 100)
        mark_units = units
        previous = units * (bars[j].nav if p.delay == 1 and j >= 0 else (bars[j-1].nav if j > 0 else ref))
        if signals is not None and asset.group == "跨境" and i >= 1 and not p.delay:
            # Treat yesterday's QDII NAV as unknown before the local cutoff. Mark each
            # unconfirmed lot at its own exact net subscription cost rather than bars[i-1].nav,
            # avoiding distortion when HK/CN holiday overlaps leave an i-2 lot unconfirmed.
            ref = bars[i-2].nav * (1 + signals[i-1]/100) if i > 1 else bars[0].nav
            unknown_units = sum(amt for conf, amt, _ in lots if conf > b.day)
            unknown_cost = sum(sub_cost for conf, _, sub_cost in lots if conf > b.day)
            mark_units = units - unknown_units + unknown_cost / ref
            previous = mark_units * ref
            estimate = ref * (1 + change/100)
        marked = mark_units * estimate
        cycle = cash + pending + marked - anchor - out.interest
        if p.mode == "weekly":
            week = b.day.isocalendar()[:2]
            if b.buy_ok and previous_week != week:
                kind, cost, previous_week = "定投", step, week
        elif not started:
            if b.buy_ok:
                started, kind, cost = True, "建仓", layer * p.start
        elif p.mode == "active" and j > 0:
            target = (p.target is not None and cycle >= budget * p.target - 1e-8
                      and marked > budget * p.keep + 5)
            if target and not touched:
                touched = True
                out.reaches += 1
            if target or (change >= p.sell and previous > 2 * layer + 1e-7):
                eligible = 0.
                if b.sell_ok:
                    for confirmed, amount, _ in lots:
                        if confirmed > b.day or (b.confirm - confirmed).days < days:
                            break
                        eligible += amount
                if target:
                    kind = "达标"
                    needed = mark_units - budget * p.keep / estimate
                    qty = min(eligible, needed)
                    if qty * estimate < 1:
                        out.blocked_target += 1
                        qty = 0
                else:
                    kind = "减仓"
                    want = sell_value(change, p.sell, layer, eligible * estimate)
                    qty = min(want, max(0., marked - 2 * layer)) / estimate
                    if qty * estimate < 5:
                        qty = 0
                if not qty:
                    out.blocked += 1
            elif change <= -p.buy:
                room = max(0., 8 - previous / layer)
                add = min(buy_layers(-change, p.buy), room)
                if add >= .05:
                    kind, cost = "加仓", add * layer
                else:
                    out.blocked += 1

        fee = gross = 0.
        if cost >= 1:
            cost = min(cash, cost) if b.buy_ok else 0
            if asset.stock and p.lots:
                lot_cost = 100 * b.raw
                shares_lots = max(0, floor(min(cost, (cash - 5) / 1.00001, cash / 1.00031) / lot_cost))
                net = shares_lots * lot_cost
                fee = max(5., net * .0003) + net * .00001 if net else 0.
                cost = net + fee
            else:
                load = .00031 if asset.stock else asset.load
                net = cost / (1 + load + p.friction)
                fee = cost - net
            if cost >= 1:
                lots.append([b.confirm, net / b.nav, net])
                units += net / b.nav
                cash -= cost
                gross = cost
                out.buys += 1
            else:
                fee = 0
                out.blocked += 1
        elif qty > 0:
            if asset.stock and p.lots:
                step_units = 100 * b.raw / b.nav
                qty = floor(qty / step_units + 1e-9) * step_units
                if not qty:
                    out.blocked += 1
                    out.blocked_target += int(kind == "达标")
            if qty:
                gross = qty * b.nav
                remaining = qty
                while remaining > 1e-9:
                    lot = lots[0]
                    used = min(remaining, lot[1])
                    if not asset.stock:
                        fee += used * b.nav * asset.rate((b.confirm - lot[0]).days)
                    frac_left = (lot[1] - used) / lot[1] if lot[1] > 1e-12 else 0.0
                    lot[1] -= used
                    lot[2] *= max(0.0, frac_left)
                    remaining -= used
                    if lot[1] < 1e-9:
                        lots.pop(0)
                units -= qty
                if asset.stock:
                    stamp = .001 if b.day < date(2023, 8, 28) else .0005
                    fee = max(5. if p.lots else 0., gross * .0003) + gross * (.00001 + stamp)
                fee += p.friction * gross
                if p.settle_now or b.available <= b.day:
                    cash += gross - fee
                else:
                    pending += gross - fee
                    unsettled.append((b.available, gross - fee))
                out.sells += 1
                if kind == "达标":
                    complete = qty >= needed - 1e-8
                    rest = units * b.nav
                    out.events.append(dict(
                        day=str(b.day), signal_day=str(bars[j].day), cycle=cycle, before=value, sold=gross,
                        fee=fee, after=rest, complete=complete, weight=100 * rest / budget,
                        near=abs(rest / budget - p.keep) <= .005 + 1e-10,
                        forward20=(bars[i+20].nav / b.nav - 1)*100 if i+20 < len(bars) else None,
                        forward60=(bars[i+60].nav / b.nav - 1)*100 if i+60 < len(bars) else None))
                    if complete:
                        anchor = cash + pending + rest - out.interest
                        touched = False

        if gross:
            out.fees += fee
            out.turnover += gross
            if ledger:
                out.trades.append(dict(day=str(b.day), kind=kind, change=change, actual=b.change,
                                       amount=gross, fee=fee, after=units*b.nav, cash=cash, pending=pending))
        equity = cash + pending + units * b.nav
        if cash < -1e-6 or units < -1e-7 or equity <= 0:
            raise ArithmeticError(f"invalid balance {asset.code}, {b.day}")
        out.equity.append(equity)
        out.holding.append(units * b.nav)
    return out


def max_drawdown(values, initial):
    peak, worst = initial, 0.
    for x in values:
        peak = max(peak, x)
        worst = max(worst, 1 - x / peak)
    return worst * 100
