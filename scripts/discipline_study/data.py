"""Audit source dates and build separate fund valuation, order and settlement calendars."""
from __future__ import annotations

from bisect import bisect_right
from datetime import date, timedelta
from functools import lru_cache
import json
from math import isfinite
import re

from .model import Asset, Bar
from .sources import CACHE, FUNDS, STOCKS, CALENDAR, CUTOFF, frozen
from .supplement import CHECK


@lru_cache(None)
def calendar():
    return tuple(date.fromisoformat(x[0]) for x in frozen(CALENDAR)["rows"])


def schedule(text):
    rates = [float(x)/100 for x in re.findall(r"([\d.]+)%", text)]
    cutoffs = [int(x) for x in re.findall(r"大于等于(\d+)天", text) if int(x) > 1]
    if len(rates) != len(cutoffs)+1 or rates[-1] or cutoffs[0] != 7 or sorted(cutoffs) != cutoffs:
        raise ValueError(text)
    return tuple(zip(cutoffs, rates[:-1]))


def advance(days, today, n):
    i = bisect_right(days, today) + n - 1
    if i < len(days):
        return days[i]
    # Only needed for maturity beyond the last observed NAV.
    d = max(today, days[-1])
    for _ in range(i - len(days) + 1):
        d += timedelta(days=1)
        while d.weekday() > 4:
            d += timedelta(days=1)
    return d


@lru_cache(None)
def load(code):
    info = frozen(code)
    market = set(calendar())
    rows = info["rows"]
    if info["code"] != code or info["as_of"] != str(CUTOFF):
        raise ValueError("snapshot mismatch")
    if any(a[0] >= b[0] for a, b in zip(rows, rows[1:])):
        raise ValueError("duplicate/out-of-order data")
    bars = []
    if code in STOCKS:
        # Multiplicative factors avoid historical prices near zero after subtractive adjustments.
        data = frozen(code+"_raw")
        for d, (v, factor) in sorted(data.items()):
            t = date.fromisoformat(d)
            if t not in market:
                continue
            nav = v / factor
            pct = 100*(nav/bars[-1].nav-1) if bars else 0
            bars.append(Bar(t, nav, round(pct, 2), t, t, raw=v))
        asset = Asset(code, info["name"].replace(" ", ""), STOCKS[code], tuple(bars), (), stock=True)
    else:
        statuses = frozen(code+"_status") if code in CHECK else {}
        cross = FUNDS[code] == "跨境"
        if not info["name"].endswith("A" if code == "018344" else "C"):
            raise ValueError("unexpected share class")
        obs = []
        for d, v, change, event in rows:
            t = date.fromisoformat(d)
            if t not in market:
                continue
            if code in CHECK and t.year >= 2021 and (d not in statuses or v != statuses[d][-1]):
                raise ValueError(f"missing status or inconsistent NAV: {code} {d}")
            buy, sell, _ = statuses.get(d, ["开放申购", "开放赎回", v])
            obs.append((t, v, change, event, buy in ("开放申购", "限制大额申购"), sell == "开放赎回"))
        days = [t for t, _, _, _, buy, sell in obs if buy or sell]
        for i, (t, v, chg, event, buy, sell) in enumerate(obs):
            factor = v / obs[i-1][1] if i else 1.
            if event:
                if "分红" not in event or chg is None:
                    raise ValueError("unhandled split or dividend")
                factor = 1 + float(chg)/100
            nav = bars[-1].nav * factor if bars else v
            bars.append(Bar(t, nav, round((factor-1)*100 + 1e-11, 2),
                            advance(days, t, 2 if cross else 1), advance(days, t, 4 if cross else 2),
                            buy, sell, v))
        asset = Asset(code, info["name"], FUNDS[code], tuple(bars), schedule(info["fees"]),
                      .0012 if code == "018344" else 0.)
    if any(not isfinite(b.nav) or b.nav <= 0 or abs(b.change) > 35 for b in bars) or bars[-1].day != CUTOFF:
        raise ValueError(f"bad prices or end date {code}")
    return asset


def window(asset, start, end):
    # Require a prior operating history to avoid treating an initial closed period as tradable.
    rows = tuple(b for b in asset.bars if start <= b.day <= end)
    if not rows or (not asset.stock and asset.bars[0].day > start - timedelta(days=45)):
        return ()
    cal = calendar()
    total = bisect_right(cal, end) - bisect_right(cal, start-timedelta(days=1))
    if (len(rows) < .94 * total or (rows[0].day-start).days > 12 or (end-rows[-1].day).days > 12
            or not any(b.buy_ok for b in rows[:6])):
        return ()
    return rows


@lru_cache(None)
def _etf_adj_factors():
    path = CACHE / "etf_adj.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def adjust_intraday_return(current_price: float, prev_close: float, corp_factor: float | None = None) -> float:
    raw_ratio = current_price / prev_close
    if corp_factor:
        raw_ratio /= float(corp_factor)
    return (raw_ratio - 1.0) * 100.0


@lru_cache(None)
def quotes(code, clock):
    scale = {"14:00": 60, "14:30": 30, "14:35": 5, "15:00": 60}[clock]
    data = frozen(f"{code}_{scale}m")
    adj_map = _etf_adj_factors().get(code, {})
    d_prev = {d: x for x, d in zip(calendar(), calendar()[1:])}
    out = {}
    for ts, v in data.items():
        if ts[11:] != clock:
            continue
        day_str = ts[:10]
        t = date.fromisoformat(day_str)
        last = data.get(f"{d_prev[t]} 15:00")
        if last:
            out[t] = adjust_intraday_return(v, last, adj_map.get(day_str))
    return out


def proxy(code, bars, clock, ratio=.95):
    q = quotes(code, clock)
    return [round(ratio*q[b.day], 2) for b in bars]
