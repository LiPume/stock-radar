"""Generate the portable offline report. No external requests or JavaScript dependencies."""
from pathlib import Path
import json

from .study import read, save, OUT, PERIOD, LONG


def records(df, fields):
    return json.loads(df[fields.split()].to_json(orient="records", force_ascii=False, double_precision=5))


def main():
    metrics, events, curves = read("metrics"), read("events"), read("curves")
    keys = ["A","B","C","D","SYM","M","H3","H5","FULL","WEEK"]
    featured = ["2021-2022","2023-2024",PERIOD,"2021-2025",LONG,"2023-2026","2024-2026",
                "2024.07-2026","2025-2025","2026-2026","2017-2026","2019-2020","2026.11-12"]
    filt = metrics.strategy.isin(keys) & metrics.period.isin(featured)
    stats = metrics[filt].copy()
    log = events[events.strategy.isin(keys[:6]) & events.period.isin(featured)].copy()
    log = log.sort_values(["period","category","mode","strategy","day","code"])
    translations = {
        "period":"起止年份","category":"独立池或组合","mode":"信号时点","code":"代码","name":"名称",
        "strategy":"方案","budget":"预算元","day":"交易日","cycle":"周期估算利润元","before":"卖前市值元",
        "sold":"卖出总额元","fee":"赎回费元","after":"剩余市值元","weight":"剩余占预算百分比","complete":"按计划卖足",
        "near":"剩余在9.5至10.5百分比内","forward20":"标的后20日涨幅百分比","forward60":"标的后60日涨幅百分比"}
    public_log = log[list(translations)].copy()
    public_log["mode"] = public_log.apply(lambda r: ("收盘价" if r.category=="股票" else "日终净值")
                                          if r["mode"]=="净值" else r["mode"]+" ETF代理",axis=1)
    for name in ("complete","near"):
        public_log[name] = public_log[name].map({True:"是",False:"否"})
    save("止盈逐笔明细",public_log.rename(columns=translations))
    history = read("history")
    save("基金连续持有期",history.rename(columns={"code":"代码","name":"名称","start":"起始日期","end":"结束日期",
                "strategy":"方案","ret":"累计收益率百分比","dd":"最大回撤幅度百分比","touches":"达标周期",
                "fills":"卖出笔数","complete":"完成次数","dates":"赎回日期"}))
    grid = {}
    for r in stats.itertuples():
        key = (r.period,r.mode,r.category,r.code)
        row = grid.setdefault(key,[*key, r.name, r.group, {}])[-1]
        row[r.strategy] = [round(r.ret,4), round(r.dd,4), r.touches, r.fills, r.complete, r.buys+r.sells,
                           round(r.fees,2),round(r.util,2)]
    paths = {}
    for mode, part in curves.groupby("mode"):
        frame = part.pivot(index="day",columns="strategy", values="equity")
        paths[mode] = {"days":list(frame.index), **{c:frame[c].round(2).tolist() for c in frame}}
    sweeps = read("thresholds").query("months == 24")
    ribbons = {}
    for key in ["S25","M","S35","B","C","D"]:
        change = sweeps[key] - sweeps.A
        risk = sweeps[key+"_dd"] - sweeps.A_dd
        tmp = sweeps[["begin"]].assign(change=change,risk=risk).groupby("begin").median()
        ribbons[key] = dict(n=len(sweeps), win=int((change>0).sum()), greater=int((risk>0).sum()),
                            mid=change.median(), cost=risk.median(), starts=int((tmp.change>0).sum()),
                            dates=list(tmp.index), ret=tmp.change.round(3).tolist(), risk=tmp.risk.round(3).tolist())
    portfolio = read("portfolios")
    account = portfolio[(portfolio.category=="三基")&(portfolio.period==PERIOD)&portfolio.strategy.isin(keys+["Dcash","Doff"])]
    content = dict(rows=list(grid.values()), featured=featured, paths=paths, ribbons=ribbons,
                   events=records(log,"period category mode code name strategy day cycle before sold fee after weight complete"),
                   account=records(account,"mode strategy ret pnl dd sells fees complete"),
                   history=records(history,"code name start strategy ret dd touches fills complete dates"))
    template = Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8")
    data = json.dumps(content, separators=(",",":"),ensure_ascii=False,allow_nan=False).replace("<",r"\u003c")
    (OUT/"回测对照.html").write_text(template.replace("/*DATA*/null",data),encoding="utf-8")


if __name__ == "__main__":
    main()
