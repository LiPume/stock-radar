"""Additional start-date controls, arithmetical audit and independent transcription of report tables."""
from __future__ import annotations

from datetime import date, timedelta
from dataclasses import replace
import hashlib
import numpy as np
import pandas as pd

from .study import A, B, C, D, CUTOFF, PERIOD, PROXY, MORE, read, save
from .data import load, window, proxy
from .sources import FUNDS, CACHE
from .model import max_drawdown, simulate


def check():
    x, ev = read("metrics"), read("events")
    cols = ["code", "category", "mode", "period", "strategy"]
    assert not x.duplicated(cols).any()
    counts = ev[ev.category.isin(["股票","基金"])].groupby(cols).agg(
        fills=("day","size"), complete=("complete","sum"), near=("near","sum"))
    indexed = x.set_index(cols)
    assert set(indexed[indexed.fills>0].index) == set(counts.index)
    assert (indexed.loc[counts.index, list(counts.columns)] == counts).all().all()
    assert np.allclose(ev.before - ev.sold, ev.after, atol=1e-6)
    assert np.allclose(ev.weight, 100*ev.after / ev.budget)
    assert np.allclose(x.ret*80, x.pnl)
    assert (x.dd.between(0,100)).all() and (x.complete<=x.touches).all()
    for entry in read("hashes").itertuples():
        assert entry.sha256 == hashlib.sha256((CACHE/entry.file).read_bytes()).hexdigest()
    curves, port = read("curves"), read("portfolios")
    for (mode,s), grp in curves.groupby(["mode","strategy"]):
        row = port[(port["mode"]==mode)&(port.period==PERIOD)&(port.category=="三基")&(port.strategy==s)].iloc[0]
        assert np.isclose(row.pnl, grp.equity.iloc[-1]-8000)
        assert np.isclose(row.dd, max_drawdown(grp.equity,8000))
    print(f"checked {len(x)} rows, {len(ev)} event legs, {len(curves)} portfolio marks")


def extra():
    extra_rows = []
    for months, base, last, codes, mode in [
        (24,2021,49,FUNDS,"净值"), (12,2025,13,{**PROXY,**MORE},"14:00")
    ]:
        for i in range(last):
            start = date(base+i//12,i%12+1,1)
            end = min(CUTOFF,date(start.year+months//12,start.month,1)-timedelta(days=1))
            for c in codes:
                a = load(c)
                bars = window(a,start,end)
                if not bars:
                    continue
                sig = proxy(c,bars,mode) if mode!="净值" else None
                row = dict(months=months,begin=str(start),end=str(end),code=c,signal=mode)
                for name,p in [("A",A),("S25",replace(A,sell=2.5)),("M",replace(A,sell=3)),
                               ("S35",replace(A,sell=3.5)),("B",B),("C",C),("D",D)]:
                    r = simulate(a,bars,p,signals=sig)
                    row[name] = r.equity[-1]/80-100
                    row[name+"_dd"] = max_drawdown(r.equity,8000)
                extra_rows.append(row)
    df = save("thresholds",extra_rows)
    for period, part in df.groupby("months"):
        for name in ("S25","M","S35","B","C","D"):
            diff=part[name]-part.A
            risk=part[name+"_dd"]-part.A_dd
            print(period, name, len(part), int((diff>0).sum()), round(diff.median(),3),
                  int((diff.groupby(part.begin).median()>0).sum()), round(risk.median(),3), int((risk>0).sum()))
    x = read("rolling").query("category == '基金'").sort_values(["code","begin"])
    y = df[df.months==24].sort_values(["code","begin"])
    for s in ["A","B","D","M"]:
        assert np.allclose(x[s],y[s])
    fixed = x.groupby("code").size()
    save("fixed", [dict(code=c, name=load(c).name) for c in fixed[fixed==49].index])
    flows = []
    for c in FUNDS:
        a = load(c)
        first = max(date(2021,1,1),a.bars[0].day+timedelta(days=45))
        bars = tuple(b for b in a.bars if b.day >= first)
        for label,policy in zip(("A","B","C","D"),(A,B,C,D)):
            r = simulate(a,bars,policy)
            flows.append(dict(code=c, name=a.name, start=str(bars[0].day),end=str(bars[-1].day),
                              strategy=label, ret=r.equity[-1]/80-100, dd=max_drawdown(r.equity,8000),
                              touches=r.reaches,fills=len(r.events),complete=sum(e["complete"] for e in r.events),
                              dates=" / ".join(e["day"]+("" if e["complete"] else " 部分") for e in r.events)))
    save("history",flows)


def lagged():
    """Next-NAV sensitivity on identical rolling windows, with a separate non-QDII cut."""
    rows = []
    for w in read("rolling").itertuples():
        asset = load(w.code)
        bars = window(asset, date.fromisoformat(w.begin), date.fromisoformat(w.end))
        row = dict(category=w.category, group=asset.group, code=w.code, begin=w.begin, end=w.end)
        for key, policy in [("A", A), ("S25", replace(A, sell=2.5)), ("B", B), ("C", C), ("D", D)]:
            r = simulate(asset, bars, replace(policy, delay=1))
            row[key] = r.equity[-1] / 80 - 100
            row[key+"_dd"] = max_drawdown(r.equity, 8000)
            row[key+"_sells"] = r.sells
            row[key+"_complete"] = sum(e["complete"] for e in r.events)
        rows.append(row)
    x = save("lagged", rows)
    m = read("metrics")
    for y in [2021, 2023, 2025]:
        t = str(y)+"-"+str(y+1)
        part = x[x.begin == str(y)+"-01-01"].set_index("code").sort_index()
        for s in ["A","B","C","D"]:
            b = m[(m["mode"]=="净值") & (m.period==t) & (m.strategy==s+"lag")].set_index("code").sort_index()
            assert part.index.equals(b.index)
            assert np.allclose(part[s], b.ret) and np.allclose(part[s+"_dd"], b.dd)
            assert (part[s+"_complete"] == b.complete).all()


if __name__ == "__main__":
    check()
    extra()
    lagged()
