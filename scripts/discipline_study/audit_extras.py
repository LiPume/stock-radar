"""Master-level quantitative finance diagnostics complementing study.py (100% offline from frozen snapshots)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
import json
import math

import numpy as np
import pandas as pd

from .data import calendar, load, proxy, window
from .model import Policy, max_drawdown, simulate
from .sources import CUTOFF, FUNDS, ORIGINAL, OUT
from .study import A, B, C, D, PERIOD, LONG, read, save
from .supplement import MORE, PROXY


def risk_metrics(eq, budget: float, bars, rf: float = 0.015) -> dict:
    arr = np.asarray(eq, dtype=float)
    rets = arr / np.r_[budget, arr[:-1]] - 1.0
    span = max(1, (bars[-1].day - bars[0].day).days)
    tot = (arr[-1] / budget - 1.0) * 100.0
    cagr = ((arr[-1] / budget) ** (365.0 / span) - 1.0) * 100.0 if arr[-1] > 0 else -100.0
    std_d = float(rets.std(ddof=1)) if len(rets) > 1 else 0.0
    vol = std_d * math.sqrt(242.0) * 100.0
    ex = rets - rf / 242.0
    sharpe = (float(ex.mean()) / std_d) * math.sqrt(242.0) if std_d > 1e-12 else 0.0
    down = np.minimum(0.0, ex)
    down_std = math.sqrt(float(np.mean(down ** 2)))
    sortino = (float(ex.mean()) / down_std) * math.sqrt(242.0) if down_std > 1e-12 else 0.0
    dd = max_drawdown(arr, budget)
    calmar = cagr / dd if dd > 0.01 else 0.0
    return dict(ret=tot, cagr=cagr, vol=vol, dd=dd, sharpe=sharpe, sortino=sortino, calmar=calmar)


def equal_exposure_ret(bars, run, interest: float = 0.0) -> tuple[float, float]:
    eq = np.asarray(run.equity, dtype=float)
    w = float(np.mean(np.asarray(run.holding, dtype=float) / eq))
    nav = np.array([b.nav for b in bars], dtype=float)
    days = np.array([(bars[i].day - bars[i - 1].day).days for i in range(1, len(bars))], dtype=float)
    r_fund = nav[1:] / nav[:-1] - 1.0
    r_cash = interest * days / 365.0
    val = float(np.prod(1.0 + w * r_fund + (1.0 - w) * r_cash))
    return (val - 1.0) * 100.0, w * 100.0


def sim_const_mix(bars, target_w: float = 0.25, band: float = 0.05, budget: float = 8000.0, interest: float = 0.015):
    cash = float(budget)
    units = 0.0
    eqs = []
    trades = 0
    for i, b in enumerate(bars):
        if i and interest:
            cash += cash * interest * (b.day - bars[i - 1].day).days / 365.0
        val = units * b.nav
        eq = cash + val
        w = val / eq if eq > 0 else 0.0
        if i == 0:
            buy_amt = eq * target_w
            units += buy_amt / b.nav
            cash -= buy_amt
            trades += 1
        elif abs(w - target_w) >= band:
            diff_amt = eq * target_w - val
            if diff_amt > 10 and b.buy_ok:
                buy_amt = min(cash, diff_amt)
                units += buy_amt / b.nav
                cash -= buy_amt
                trades += 1
            elif diff_amt < -10 and b.sell_ok:
                sell_amt = min(val, -diff_amt)
                units -= sell_amt / b.nav
                cash += sell_amt
                trades += 1
        eqs.append(cash + units * b.nav)
    return np.asarray(eqs, dtype=float), trades


def main():
    summary = {}
    all_etf = {**PROXY, **MORE}
    fixed38 = [c for c in FUNDS if window(load(c), date(2021, 1, 1), CUTOFF)]
    fixed37 = read("fixed")["code"].tolist()

    # 1. Risk-adjusted metrics & cash-drag (2021-2026 38 funds, nav & lag)
    span_6y = (CUTOFF - date(2021, 1, 4)).days
    rf_6y = ((1.015 ** (span_6y / 365.0)) - 1.0) * 100.0
    risk_rows = []
    for mode_label, delay in [("净值", 0), ("延迟1日", 1)]:
        for c in fixed38:
            a = load(c)
            bars = window(a, date(2021, 1, 1), CUTOFF)
            for sname, pol in [
                ("A", replace(A, delay=delay)),
                ("Acash", replace(A, delay=delay, interest=0.015)),
                ("B", replace(B, delay=delay)),
                ("Bcash", replace(B, delay=delay, interest=0.015)),
                ("C", replace(C, delay=delay)),
                ("Ccash", replace(C, delay=delay, interest=0.015)),
                ("D", replace(D, delay=delay)),
                ("Dcash", replace(D, delay=delay, interest=0.015)),
                ("H3", Policy(start=3, mode="hold")),
                ("H3cash", Policy(start=3, mode="hold", interest=0.015)),
                ("FULL", Policy(start=10, mode="hold")),
                ("WEEK", Policy(mode="weekly")),
            ]:
                if delay == 1 and sname in ("H3", "H3cash", "FULL", "WEEK"):
                    continue
                r = simulate(a, bars, pol)
                eq_ret, w = equal_exposure_ret(bars, r, pol.interest)
                rm = risk_metrics(r.equity, 8000.0, bars, rf=0.015)
                risk_rows.append(dict(mode=mode_label, code=c, name=a.name, strategy=sname,
                                      alpha=rm["ret"] - eq_ret, util=w, beat_rf=rm["ret"] > rf_6y, **rm))
    df_risk = save("audit_risk", risk_rows)

    # 2. Pure volatility-harvesting alpha across 26 intraday funds (2025-2026 cleaned 14:00 vs nav vs lag)
    alpha_rows = []
    for mode_label in ("净值", "14:00", "延迟1日"):
        for c in all_etf:
            a = load(c)
            bars = window(a, date(2025, 1, 1), CUTOFF)
            sig = proxy(c, bars, "14:00") if mode_label == "14:00" else None
            delay = 1 if mode_label == "延迟1日" else 0
            for sname, pol in [("A", replace(A, delay=delay)), ("B", replace(B, delay=delay)), ("D", replace(D, delay=delay))]:
                r = simulate(a, bars, pol, signals=sig)
                eq_ret, w = equal_exposure_ret(bars, r, 0.0)
                rm = risk_metrics(r.equity, 8000.0, bars, rf=0.015)
                alpha_rows.append(dict(mode=mode_label, code=c, strategy=sname, alpha=rm["ret"] - eq_ret, util=w, **rm))
    save("audit_alpha", alpha_rows)

    # 3. Fixed-weight constant-mix rebalancing counterfactual (fixed 37 funds)
    rebal_rows = []
    for per, (s_d, e_d) in [
        ("2021-2026", (date(2021, 1, 1), CUTOFF)),
        ("2021-2025", (date(2021, 1, 1), date(2025, 12, 31))),
        ("2025-2026", (date(2025, 1, 1), CUTOFF)),
    ]:
        for c in fixed37:
            a = load(c)
            bars = window(a, s_d, e_d)
            for tag, w, rate in [
                ("CM25_0", 0.25, 0.0), ("CM25_15", 0.25, 0.015),
                ("CM50_0", 0.50, 0.0), ("CM50_15", 0.50, 0.015),
            ]:
                eq, tr = sim_const_mix(bars, w, 0.05, 8000.0, rate)
                rm = risk_metrics(eq, 8000.0, bars, rf=0.015)
                rebal_rows.append(dict(period=per, code=c, strategy=tag, trades=tr, **rm))
    save("audit_rebal", rebal_rows)

    # 4. 30-day fee-free trap across all 22 non-7d C-class funds
    f30 = [c for c in FUNDS if len(load(c).fees) == 2 and load(c).fees[-1][0] == 30]
    fee_rows = []
    for per, (s_d, e_d) in [("2021-2026", (date(2021, 1, 1), CUTOFF)), ("2025-2026", (date(2025, 1, 1), CUTOFF))]:
        for c in f30:
            a = load(c)
            bars = window(a, s_d, e_d)
            if not bars:
                continue
            for sname, pol in [("A", A), ("D", D)]:
                r7 = simulate(a, bars, replace(pol, lock="seven"))
                r30 = simulate(a, bars, replace(pol, lock="free"))
                fee_rows.append(dict(
                    period=per, code=c, name=a.name, strategy=sname,
                    ret7=(r7.equity[-1] / 8000 - 1) * 100, dd7=max_drawdown(r7.equity, 8000), fee7=r7.fees, sells7=r7.sells,
                    ret30=(r30.equity[-1] / 8000 - 1) * 100, dd30=max_drawdown(r30.equity, 8000), sells30=r30.sells,
                ))
    save("audit_fee30", fee_rows)

    # 5. 2,205 rolling 24-month windows 25% take-profit trigger probability
    roll_df = read("rolling")
    roll_funds = roll_df[roll_df.category == "基金"]
    r25_rows = []
    for w in roll_funds.itertuples():
        a = load(w.code)
        bars = window(a, date.fromisoformat(w.begin), date.fromisoformat(w.end))
        rec = dict(code=w.code, begin=w.begin, end=w.end)
        for sname, pol in [("A", A), ("B", B), ("C", C), ("D", D)]:
            res = simulate(a, bars, pol)
            rec[sname] = sum(e["complete"] for e in res.events)
        r25_rows.append(rec)
    df_r25 = save("audit_rolling25", r25_rows)
    summary["rolling25"] = {
        s: dict(
            total=int(df_r25[s].sum()),
            pct_ge1=round(float((df_r25[s] >= 1).mean() * 100), 2),
            cnt_ge1=int((df_r25[s] >= 1).sum()),
            cnt_ge2=int((df_r25[s] >= 2).sum()),
            wait_years=round((len(df_r25) * 2.0) / max(1, int(df_r25[s].sum())), 1),
        )
        for s in ("A", "B", "C", "D")
    }

    # 6. Variance decomposition R^2 + Behavioral finance panic/greed test
    summary["variance_r2"] = {
        s: dict(
            r2_pct=round(float((roll_funds[s].corr(roll_funds["FULL"]) ** 2) * 100), 1),
            beta=round(float(np.cov(roll_funds[s], roll_funds["FULL"])[0, 1] / np.var(roll_funds["FULL"])), 3),
        )
        for s in ("A", "B", "C", "D")
    }

    beh_rows = []
    for scen, b_cap, s_cap in [
        ("铁律执行", 999.0, 999.0),
        ("恐慌_跌5%不敢补", 5.0, 999.0),
        ("恐慌_跌4%不敢补", 4.0, 999.0),
        ("贪婪_涨5%舍不得卖", 999.0, 5.0),
        ("追涨杀跌_双跳过5%", 5.0, 5.0),
        ("追涨杀跌_双跳过4%_5%", 4.0, 5.0),
    ]:
        orig_a = orig_d = 0.0
        for c, bgt in ORIGINAL.items():
            a = load(c)
            bars = window(a, date(2025, 1, 1), CUTOFF)
            sig = [0.0 if (x <= -b_cap or x >= s_cap) else x for x in proxy(c, bars, "14:00")]
            orig_a += simulate(a, bars, replace(A, interest=0.015), bgt, signals=sig).equity[-1] - bgt
            orig_d += simulate(a, bars, replace(D, interest=0.015), bgt, signals=sig).equity[-1] - bgt
        broad_a, broad_d = [], []
        for c in all_etf:
            a = load(c)
            bars = window(a, date(2025, 1, 1), CUTOFF)
            sig = [0.0 if (x <= -b_cap or x >= s_cap) else x for x in proxy(c, bars, "14:00")]
            broad_a.append((simulate(a, bars, replace(A, interest=0.015), 8000.0, signals=sig).equity[-1] / 8000 - 1) * 100)
            broad_d.append((simulate(a, bars, replace(D, interest=0.015), 8000.0, signals=sig).equity[-1] / 8000 - 1) * 100)
        beh_rows.append(dict(
            scenario=scen, orig3_A_pnl=orig_a, orig3_A_ret=orig_a / 80.0,
            orig3_D_pnl=orig_d, orig3_D_ret=orig_d / 80.0,
            broad26_A_med=float(np.median(broad_a)), broad26_D_med=float(np.median(broad_d)),
        ))
    save("audit_behavior", beh_rows)

    # 7. Correlation matrix & portfolio risk-adjusted comparison (Original 3 vs +Gold 4)
    focus_codes = [*ORIGINAL, "000217", "018125"]
    focus_bars = {c: window(load(c), date(2025, 1, 1), CUTOFF) for c in focus_codes}
    df_ret = pd.DataFrame({c: pd.Series([b.change for b in bs], index=[b.day for b in bs]) for c, bs in focus_bars.items()}).dropna()
    corr_df = df_ret.corr().round(3).reset_index().rename(columns={"index": "code"})
    save("audit_corr", corr_df.to_dict(orient="records"))

    dates25 = [b.day for b in focus_bars["020973"]]
    port_rows = []
    for port_name, alloc in [
        ("原三基", ORIGINAL),
        ("三基+黄金2000", {"020973": 3000, "013403": 1500, "012620": 1500, "000217": 2000}),
    ]:
        for sname, pol in [
            ("A", A), ("Acash", replace(A, interest=0.015)),
            ("B", B), ("Bcash", replace(B, interest=0.015)),
            ("Ccash", replace(C, interest=0.015)),
            ("D", D), ("Dcash", replace(D, interest=0.015)),
            ("H3cash", Policy(start=3, mode="hold", interest=0.015)),
            ("FULL", Policy(start=10, mode="hold")),
            ("WEEKcash", Policy(mode="weekly", interest=0.015)),
        ]:
            curves = []
            used = 0.0
            for c, bgt in alloc.items():
                bs = focus_bars[c]
                r = simulate(load(c), bs, pol, bgt, signals=proxy(c, bs, "14:00"))
                s = pd.Series(r.equity, index=[b.day for b in bs]).reindex(dates25).ffill().fillna(bgt)
                curves.append(s.values)
                used += float(np.mean(r.holding))
            eq = np.sum(curves, axis=0)
            rm = risk_metrics(eq, 8000.0, focus_bars["020973"], rf=0.015)
            port_rows.append(dict(portfolio=port_name, strategy=sname, pnl=float(eq[-1] - 8000.0), used_pct=used / 80.0, **rm))
    save("audit_portfolio_ext", port_rows)

    # 8. 38-fund equal-weight portfolio 6-year bootstrap WITH 1.5% idle cash
    cal = [d for d in calendar() if date(2021, 1, 1) <= d <= CUTOFF]
    cap = 8000.0 * len(fixed38)
    eqs = {}
    eq_stats = {}
    for sname, pol in [
        ("Acash", replace(A, interest=0.015)),
        ("Bcash", replace(B, interest=0.015)),
        ("Ccash", replace(C, interest=0.015)),
        ("Dcash", replace(D, interest=0.015)),
        ("H3cash", Policy(start=3, mode="hold", interest=0.015)),
        ("FULL", Policy(start=10, mode="hold")),
        ("MMF", Policy(start=0, mode="hold", interest=0.015)),
    ]:
        grid = pd.DataFrame({
            c: pd.Series(simulate(load(c), window(load(c), date(2021, 1, 1), CUTOFF), pol).equity,
                         index=[b.day for b in window(load(c), date(2021, 1, 1), CUTOFF)])
            for c in fixed38
        }).reindex(cal).ffill().fillna(8000.0)
        eq = grid.sum(axis=1).values
        eqs[sname] = eq
        rets = eq / np.r_[cap, eq[:-1]] - 1.0
        cagr = ((eq[-1] / cap) ** (365.0 / (cal[-1] - cal[0]).days) - 1.0) * 100.0
        vol = float(rets.std(ddof=1)) * math.sqrt(242.0) * 100.0
        sh = ((rets - 0.015 / 242.0).mean() / float(rets.std(ddof=1))) * math.sqrt(242.0) if vol > 1e-6 else 0.0
        eq_stats[sname] = dict(ret=round((eq[-1] / cap - 1.0) * 100.0, 2), cagr=round(cagr, 2),
                               dd=round(max_drawdown(eq, cap), 2), vol=round(vol, 2), sharpe=round(float(sh), 2))
    rng = np.random.default_rng(771228)
    width = 63
    count = (len(cal) + width - 1) // width
    choices = rng.integers(0, len(cal), size=(4000, count))
    lengths = np.full(count, width)
    lengths[-1] = len(cal) - width * (count - 1)
    boot = {}
    for l, r_k in [("Acash", "MMF"), ("Acash", "H3cash"), ("Bcash", "Acash"), ("Dcash", "Acash"), ("Acash", "FULL")]:
        xl = np.diff(np.log(np.r_[cap, eqs[l]]))
        xr = np.diff(np.log(np.r_[cap, eqs[r_k]]))
        cl = np.cumsum(np.r_[0.0, xl, xl])
        cr = np.cumsum(np.r_[0.0, xr, xr])
        diff = np.expm1((cl[choices + lengths] - cl[choices]).sum(axis=1)) * 100 - np.expm1((cr[choices + lengths] - cr[choices]).sum(axis=1)) * 100
        boot[f"{l}-{r_k}"] = dict(
            observed=round((eqs[l][-1] - eqs[r_k][-1]) / cap * 100.0, 2),
            low=round(float(np.quantile(diff, 0.025)), 2),
            high=round(float(np.quantile(diff, 0.975)), 2),
            pos_pct=round(float((diff > 0).mean() * 100.0), 1),
        )
    summary["eq38_cash_stats"] = eq_stats
    summary["eq38_cash_boot"] = boot
    summary["rf_6y_pct"] = round(rf_6y, 2)
    (OUT / "audit_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("audit_extras complete:", json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
