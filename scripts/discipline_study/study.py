"""Run the cross-section, fixed sample and intraday experiments offline, using the frozen snapshots."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from statistics import fmean
import json

import numpy as np
import pandas as pd

from .data import load, window, proxy, calendar
from .model import Policy, max_drawdown, simulate
from .sources import OUT, FUNDS, STOCKS, CUTOFF, ORIGINAL, CACHE, frozen, fingerprint
from .supplement import MORE, PROXY

A = Policy()
B = Policy(sell=4)
C = Policy(start=5)
D = Policy(start=5, sell=4)
CORE = dict(A=A, B=B, C=C, D=D, M=Policy(sell=3), SYM=Policy(buy=2),
            H3=Policy(start=3, mode="hold"), H5=Policy(start=5, mode="hold"),
            FULL=Policy(start=10, mode="hold"), WEEK=Policy(mode="weekly"))
EXTRAS = dict(Acash=replace(A, interest=.015), Bcash=replace(B, interest=.015),
              Ccash=replace(C, interest=.015), Dcash=replace(D, interest=.015),
              M5=Policy(sell=3, start=5), S25=Policy(sell=2.5), S35=Policy(sell=3.5))
for key, p in (("A", A), ("B", B), ("C", C), ("D", D)):
    for ratio in (.15, .20, .30, .35, None):
        EXTRAS[key + (str(round(ratio*100)) if ratio else "off")] = replace(p, target=ratio)
    EXTRAS[key+"keep2"] = replace(p, keep=.20)
    EXTRAS[key+"free"] = replace(p, lock="free")
    EXTRAS[key+"early"] = replace(p, lock="confirmed")
    EXTRAS[key+"friction"] = replace(p, friction=.001)
    EXTRAS[key+"instant"] = replace(p, settle_now=True)
    EXTRAS[key+"lag"] = replace(p, delay=1)

PERIODS = {f"{i}-{j}": (date(i, 1, 1), min(CUTOFF, date(j, 12, 31))) for i, j in [
    (2017, 2026), (2019, 2020), (2021, 2022), (2023, 2024), (2025, 2026), (2021, 2024),
    (2021, 2025), (2021, 2026), (2023, 2026), (2024, 2026), (2025, 2025), (2026, 2026),
    *((y, y) for y in range(2021, 2025))]}
PERIODS["2024.07-2026"] = (date(2024, 7, 1), CUTOFF)
PERIODS["2026.11-12"] = (date(2026, 11, 2), CUTOFF)
THREE = "三基"
TWO = "双基"
PERIOD = "2025-2026"
LONG = "2021-2026"
FIVE = "2021-2025"


def save(name, records):
    df = pd.DataFrame(records)
    df.to_csv(OUT/f"{name}.csv", index=False, encoding="utf-8-sig", float_format="%.9f")
    return df


def read(name):
    return pd.read_csv(OUT/f"{name}.csv", dtype={"code": str}, keep_default_na=False)


def policy_set(period, mode, stock):
    ps = CORE.copy()
    if period in (LONG, FIVE, PERIOD, "2021-2022", "2023-2024", "2021-2024", "2023-2026", "2024-2026"):
        ps.update({k: v for k, v in EXTRAS.items() if not (mode != "净值" and v.delay)})
    else:
        ps.update({k: EXTRAS[k] for k in ("Aoff", "Doff", "Dcash")})
    if stock:
        ps = {k: v for k, v in ps.items() if not k.endswith(("free", "early", "instant", "cash"))}
        ps.update({k+"lot": replace(CORE[k], lots=True) for k in ("A", "B", "C", "D", "H3", "H5", "FULL")})
    return ps


def run_metrics(bars, run, budget):
    eq = np.asarray(run.equity)
    returns = eq / np.r_[budget, eq[:-1]] - 1
    vol = returns.std(ddof=1) * np.sqrt(242)
    holding = np.asarray(run.holding)
    exposure = (holding/eq).mean()
    index = np.array([b.nav for b in bars])
    matched = np.prod(1 + exposure * (index[1:] / index[:-1] - 1))
    return dict(start=str(bars[0].day), end=str(bars[-1].day), bars=len(bars),
                ret=(eq[-1]/budget - 1)*100, pnl=eq[-1]-budget, dd=max_drawdown(eq, budget),
                cagr=((eq[-1]/budget)**(365/(bars[-1].day-bars[0].day).days)-1)*100,
                vol=vol*100, sharpe=returns.mean()*242/vol if vol > 1e-10 else None,
                util=exposure*100, used=holding.mean()/budget*100, match=(matched-1)*100,
                fees=run.fees, interest=run.interest, buys=run.buys, sells=run.sells,
                turnover=run.turnover/budget, touches=run.reaches, fills=len(run.events),
                complete=sum(e["complete"] for e in run.events), near=sum(e["near"] for e in run.events),
                blocked_target=run.blocked_target, blocked=run.blocked)


def combine(dates, paths, budget):
    # Forward-fill after start only, before start hold cash.
    grid = pd.DataFrame({c: pd.Series(r.equity, index=[b.day for b in bs]) for c, (bs, r) in paths.items()})
    grid = grid.reindex(dates).ffill().fillna(budget)
    return grid.sum(axis=1).values


def portfolio_record(tag, dates, eq, budget, paths):
    runs = [x[1] for x in paths.values()]
    hi = np.maximum.accumulate(np.r_[budget, eq])[1:]
    trough = int(np.argmax(1 - eq/hi))
    peak = int(np.argmax(eq[:trough+1]))
    before = eq[np.array([d.year == 2025 for d in dates])]
    return {**tag, "n": len(paths), "budget": budget, "pnl": eq[-1]-budget,
            "ret": (eq[-1]/budget-1)*100, "dd": max_drawdown(eq, budget),
            "peak": str(dates[peak]), "trough": str(dates[trough]),
            "pnl26": eq[-1]-before[-1] if len(before) and dates[-1].year == 2026 else None,
            "used": sum(fmean(r.holding) for r in runs)/budget*100,
            "sells": sum(r.sells for r in runs), "buys": sum(r.buys for r in runs),
            "fees": sum(r.fees for r in runs), "interest": sum(r.interest for r in runs),
            "fills": sum(len(r.events) for r in runs), "complete": sum(e["complete"] for r in runs for e in r.events)}


def main():
    results, events, trades, portfolios, curves, avail, intraday = [], [], [], [], [], [], []
    matrix = {}
    manifest = []
    for code in [*FUNDS, *STOCKS]:
        a = load(code)
        manifest.append(dict(code=code, name=a.name, category=a.group, start=str(a.bars[0].day),
                             end=str(a.bars[-1].day), bars=len(a.bars), stock=a.stock,
                             buy_closed=sum(not b.buy_ok for b in a.bars), fees=frozen(code)["fees"],
                             load=a.load, proxy={**PROXY, **MORE}.get(code, ""),
                             source="AKShare/Sina" if a.stock else frozen(code)["urls"][0]))
    save("universe", manifest)
    for period, (start, end) in PERIODS.items():
        dates = [d for d in calendar() if start <= d <= end]
        modes = ["净值"]
        if period in (PERIOD, "2025-2025", "2026-2026", "2026.11-12"):
            modes.append("14:00")
        if period in ("2026-2026", "2026.11-12"):
            modes.append("14:30")
        if period == "2026.11-12":
            modes.append("14:35")
        for mode in modes:
            candidates = ([*FUNDS, *STOCKS] if mode == "净值"
                          else [*PROXY, *MORE] if mode == "14:00" else list(PROXY))
            valid = {c: window(load(c), start, end) for c in candidates}
            valid = {c: b for c, b in valid.items() if b}
            print(period, mode, len(valid), flush=True)
            for c in candidates:
                avail.append(dict(period=period, mode=mode, code=c, valid=c in valid))
            books = []
            if all(c in valid for c in ORIGINAL):
                books.append((THREE, ORIGINAL))
            if "012620" in valid and "013403" in valid:
                books.append((TWO, {"012620": 4000, "013403": 4000}))
            for code, bars in valid.items():
                a = load(code)
                group = "股票" if a.stock else "基金"
                signals = proxy(code, bars, mode) if mode != "净值" else None
                if signals:
                    for b, sig in zip(bars, signals):
                        intraday.append(dict(period=period, code=code, mode=mode, day=str(b.day),
                                             estimate=sig, actual=b.change, error=sig-b.change,
                                             buy_ok=b.buy_ok, sell_ok=b.sell_ok))
                for strategy, p in policy_set(period, mode, a.stock).items():
                    r = simulate(a, bars, p, signals=signals)
                    tag = dict(period=period, mode=mode, category=group, group=a.group,
                               code=code, name=a.name, strategy=strategy)
                    results.append({**tag, **run_metrics(bars, r, 8000)})
                    events.extend({**tag, "budget": 8000, **e} for e in r.events)
                    if strategy in ("A", "B", "C", "D", "H3", "H5", "FULL", "WEEK") and (
                        (period == LONG and not a.stock) or (period == PERIOD and mode == "14:00")
                    ):
                        matrix.setdefault((period, mode, strategy), {})[code] = (bars, r)
            for book, sizes in books:
                for strategy, p in policy_set(period, mode, False).items():
                    paths = {}
                    tag = dict(period=period, mode=mode, category=book, strategy=strategy)
                    for c, budget in sizes.items():
                        bars = valid[c]
                        sig = proxy(c, bars, mode) if mode != "净值" else None
                        r = simulate(load(c), bars, p, budget, sig, ledger=True)
                        paths[c] = bars, r
                        events.extend({**tag, "code": c, "name": load(c).name, "budget": budget, **e} for e in r.events)
                        if strategy in ("A","B","C","D","Dcash") and period == PERIOD and book == THREE:
                            trades.extend({**tag, "code": c, **t} for t in r.trades)
                    eq = combine(dates, paths, sizes)
                    portfolios.append(portfolio_record(tag, dates, eq, sum(sizes.values()), paths))
                    if period == PERIOD and book == THREE and strategy in [*CORE, "Dcash", "Aoff", "Doff"]:
                        for day, level in zip(dates, eq):
                            curves.append({**tag, "day": str(day), "equity": level})
    save("metrics", results)
    save("events", events)
    save("trades", trades)
    save("portfolios", portfolios)
    save("curves", curves)
    save("coverage", avail)
    save("intraday", intraday)
    save("hashes", [dict(file=f.name, sha256=fingerprint(f.stem)) for f in sorted(CACHE.glob("*.json"))])
    block_test(matrix)
    rolling()
    stress()


def block_test(matrix):
    # Resample contemporaneous return vectors, not single stocks. Conditional on observed trades.
    rng = np.random.default_rng(771228)
    table = []
    for period, mode in [(LONG,"净值"), (PERIOD,"14:00")]:
        start, end = PERIODS[period]
        cal = [d for d in calendar() if start <= d <= end]
        cols = {}
        for s in ("A","B","C","D","H3","H5","FULL","WEEK"):
            paths = matrix[period,mode,s]
            capital = 8000*len(paths)
            eq = combine(cal, paths, dict.fromkeys(paths,8000))
            cols[s] = np.diff(np.log(np.r_[capital,eq]))
        for width in (21,63,126):
            count = (len(cal)+width-1)//width
            choices = rng.integers(0,len(cal), size=(4000,count))
            for l,r in (("B","A"),("D","C"),("A","H3"),("D","H5"),("D","A")):
                def resampled(x):
                    cumulative = np.cumsum(np.r_[0.,x,x])
                    lengths = np.full(count,width)
                    lengths[-1] = len(cal) - width*(count-1)
                    return np.expm1((cumulative[choices+lengths] - cumulative[choices]).sum(axis=1))*100
                diff = resampled(cols[l]) - resampled(cols[r])
                table.append(dict(period=period, mode=mode, n=len(paths), block=width, pair=l+"-"+r,
                                  observed=100*(np.exp(cols[l].sum())-np.exp(cols[r].sum())),
                                  low=np.quantile(diff,.025), high=np.quantile(diff,.975),
                                  share_positive=np.mean(diff>0)))
    save("block_test",table)


def rolling():
    out = []
    for i in range(49):
        start = date(2021+i//12, i%12+1, 1)
        end = min(CUTOFF, date(start.year+2, start.month, 1)-timedelta(days=1))
        for c in [*FUNDS, *STOCKS]:
            asset = load(c)
            bars = window(asset, start, end)
            if not bars:
                continue
            record = dict(code=c, category="股票" if asset.stock else "基金", group=asset.group,
                          begin=str(start), end=str(end))
            for s in ("A", "B", "C", "D", "M", "SYM", "H3", "H5", "FULL", "WEEK"):
                r = simulate(asset, bars, CORE[s])
                record[s] = (r.equity[-1]/8000 - 1)*100
                record[s+"_dd"] = max_drawdown(r.equity,8000)
            out.append(record)
    save("rolling",out)


def stress():
    rng = np.random.default_rng(771228)
    obs = {c:window(load(c),*PERIODS[PERIOD]) for c in ORIGINAL}
    dates = [b.day for b in obs["020973"]]
    assert all([b.day for b in v] == dates for v in obs.values())
    signals = {c:np.array(proxy(c,obs[c],"14:00")) for c in ORIGINAL}
    actual = {c:np.array([b.change for b in bars]) for c,bars in obs.items()}
    residual = np.stack([signals[c]-actual[c] for c in ORIGINAL],axis=1)
    table = []
    # Linked perturbations use same date blocks and same random draws across strategy variants.
    for test in ("估值误差重排","独立扰动","估值比例"):
        for k in range(250 if test != "估值比例" else 5):
            where = rng.integers(len(dates),size=(len(dates)+4)//5)
            where = (where[:,None]+np.arange(5)).flatten()[:len(dates)] % len(dates)
            noise = rng.standard_normal(residual.shape)
            for level in ((.8,.9,.95,1,1.05)[k:k+1] if test=="估值比例" else (.25,.5,1.0)):
                sig = {}
                for i,c in enumerate(ORIGINAL):
                    if test == "估值比例":
                        sig[c] = proxy(c,obs[c],"14:00",level)
                    else:
                        perturb = residual[where,i] if test=="估值误差重排" else noise[:,i]
                        basis = actual[c] if test=="估值误差重排" else signals[c]
                        sig[c] = np.round(basis+level*perturb,2).tolist()
                row = dict(test=test, rep=k, level=level)
                for s in ("A","B","C","D"):
                    runs = [simulate(load(c), obs[c], CORE[s], amt, sig[c]) for c,amt in ORIGINAL.items()]
                    curve = np.sum([r.equity for r in runs],axis=0)
                    row[s] = (curve[-1]/8000-1)*100
                    row[s+"_dd"] = max_drawdown(curve,8000)
                    row[s+"_n"] = sum(e["complete"] for r in runs for e in r.events)
                table.append(row)
    save("stress",table)


if __name__ == "__main__":
    main()
