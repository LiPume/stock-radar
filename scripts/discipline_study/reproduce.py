"""Reproduce the original backtest, including its same-NAV timing and class-wide fees."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
import json

from backend.app.funds.backtest import BacktestOptions, BacktestPoolSpec, run_portfolio_backtest
from backend.app.funds.db import DEFAULT_77_RULES
from backend.app.funds.history import _build_adj_bars_from_raw
from .sources import ORIGINAL, OUT, CUTOFF, frozen


def replay():
    series = {}
    for code in ORIGINAL:
        data = frozen(code)
        bars = _build_adj_bars_from_raw([(date.fromisoformat(d), v, float(p)) for d, v, p, _ in data["rows"]])
        series[(code, "OFF_FUND")] = dict(code=code, name=data["name"], asset_type="OFF_FUND",
                                           source="eastmoney-pingzhong", bars=bars)
    rows = {}
    for layers in (3, 5):
        for sell, buy, rate, locked in [(2, 3, 0, True), (4, 3, 0, True), (2, 3, 1.5, True),
                                        (4, 3, 1.5, True), (2, 2, 0, True), (2, 3, 0, False)]:
            rules = deepcopy(DEFAULT_77_RULES)
            rules["only_sell_eligible"] = locked
            if sell == 4:
                rules["sell_tiers"].pop()
            if buy == 2:
                rules["buy_tiers"].append(dict(drop_gte=2.0, add_min=0.5, add_max=0.5))
            specs = [BacktestPoolSpec(series[c, "OFF_FUND"]["name"], c, budget=a, rules=rules,
                                      market="HK" if c == "013403" else "CN",
                                      confirm_days=2 if c == "013403" else 1) for c, a in ORIGINAL.items()]
            config = BacktestOptions(date(2025, 1, 2), CUTOFF, initial_layers=layers, cash_yield_annual_pct=rate)
            result = run_portfolio_backtest(specs, series, config)
            port = result["portfolio"]
            name = f"{layers}-{sell}-{buy}-{rate}-{int(locked)}"
            rows[name] = dict(metrics=port["metrics"], benchmarks=port["benchmarks"],
                              years=[port["daily"][-1]["equity"], [x for x in port["daily"] if x["date"][:4] == "2025"][-1]],
                              pools=[(p["pool"]["code"], p["metrics"]["profit"]) for p in result["pools"]],
                              events=[t for t in result["trades"] if t["action"] == "TAKE_PROFIT_25"])
    (OUT / "legacy.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return rows


if __name__ == "__main__":
    for name, row in replay().items():
        m = row["metrics"]
        print(name, m["profit"], m["max_drawdown_pct"], m["avg_utilization_pct"], m["total_fees"],
              [(t["code"], t["date"], t["amount"], t["layers_after"]) for t in row["events"]])
