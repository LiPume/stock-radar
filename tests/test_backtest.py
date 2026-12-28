"""Unit tests for the quantitative 77-discipline backtest engine & public backtest API."""
from __future__ import annotations

from datetime import date, timedelta
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.funds.backtest import (
    BacktestOptions,
    BacktestPoolSpec,
    run_portfolio_backtest,
    simulate_pool,
)
from backend.app.funds.history import NavBar, _build_adj_bars_from_raw
from backend.app.main import create_app


def _make_bars(start: date, daily_pcts: list[float], base_nav: float = 1.0) -> list[NavBar]:
    """Generate consecutive weekday NavBars from a list of percentage changes."""
    bars: list[NavBar] = []
    cur = start
    nav = base_nav
    for i, pct in enumerate(daily_pcts):
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        if i > 0:
            nav = nav * (1.0 + pct / 100.0)
        bars.append(NavBar(day=cur, unit_nav=round(nav, 6), adj_nav=round(nav, 6), pct_chg=pct))
        cur += timedelta(days=1)
    return bars


class BacktestEngineUnitTest(unittest.TestCase):
    def test_dividend_adjusted_nav_chaining(self):
        # Day 2 drops unit_nav from 1.20 -> 1.00 due to 0.20 dividend, while equityReturn is +1.0%
        bars = _build_adj_bars_from_raw(
            [
                (date(2025, 1, 2), 1.20, 0.0),
                (date(2025, 1, 3), 1.00, 1.0),
                (date(2025, 1, 6), 1.02, 2.0),
            ]
        )
        self.assertEqual(len(bars), 3)
        self.assertAlmostEqual(bars[1].adj_nav, 1.212, places=4)
        self.assertAlmostEqual(bars[2].adj_nav, 1.212 * 1.02, places=4)

    def test_7day_lock_blocks_early_sell_and_allows_after_7_days(self):
        # Day 0: buy 5 layers on 2025-01-02 (confirm 2025-01-03).
        # Day 1 (2025-01-03): +5.0% rally -> MUST be blocked by 7-day lock!
        # Days 2..6: flat -> by 2025-01-10 (redeem confirm 2025-01-13, held 10d >= 7d) +5.0% rally MUST sell!
        pcts = [0.0, 5.0, 0.0, 0.0, 0.0, 0.0, 5.0]
        bars = _make_bars(date(2025, 1, 2), pcts)
        spec = BacktestPoolSpec(name="测试基", code="020973", budget=4000.0, share_class="C")
        opts = BacktestOptions(start_date=bars[0].day, end_date=bars[-1].day, initial_layers=5.0)
        res = simulate_pool(spec, bars, opts)
        self.assertGreaterEqual(res["metrics"]["stats"]["blocked_7d_count"], 1)
        sells = [t for t in res["trades"] if t["action"] == "SELL_RALLY"]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["date"], bars[-1].day.isoformat())
        self.assertEqual(sells[0]["fee"], 0.0)

    def test_8_layer_cap_and_2_layer_safe_guard(self):
        # 1) Start at 2 layers (safe floor): big rally after 10 days MUST NOT sell due to <=2 safe guard.
        pcts_safe = [0.0] + [0.0] * 8 + [6.0]
        bars_safe = _make_bars(date(2025, 2, 3), pcts_safe)
        spec = BacktestPoolSpec(name="防线测试", code="012620", budget=2000.0, share_class="C")
        res_safe = simulate_pool(
            spec, bars_safe, BacktestOptions(start_date=bars_safe[0].day, end_date=bars_safe[-1].day, initial_layers=2.0)
        )
        self.assertGreaterEqual(res_safe["metrics"]["stats"]["blocked_safe_count"], 1)
        self.assertEqual(res_safe["metrics"]["stats"]["sell_count"], 0)

        # 2) Start at 8 layers (max buy cap): big dip MUST be blocked by 8-layer cap (no buy).
        pcts_cap = [0.0, -6.0]
        bars_cap = _make_bars(date(2025, 2, 3), pcts_cap)
        res_cap = simulate_pool(
            spec, bars_cap, BacktestOptions(start_date=bars_cap[0].day, end_date=bars_cap[-1].day, initial_layers=8.0)
        )
        self.assertEqual(res_cap["metrics"]["stats"]["blocked_max_layers_count"], 1)
        self.assertEqual(res_cap["metrics"]["stats"]["buy_count"], 1)  # only INIT_BUY
        self.assertLessEqual(res_cap["metrics"]["max_layers"], 8.05)

    def test_25_percent_profit_lock_clears_to_base_layer_and_resets_cycle(self):
        # Start at 5 layers (2000 out of 4000). Hold 10 days with mild +1.5% drift (< +2% sell tier),
        # then a rally pushes cycle profit over +1000 (25% of 4000) -> triggers TAKE_PROFIT_25 once,
        # clears to 1 layer (400), and does NOT re-trigger on subsequent flat days.
        pcts = [0.0] * 10 + [1.8] * 25 + [0.3, 0.3]
        bars = _make_bars(date(2025, 3, 3), pcts)
        spec = BacktestPoolSpec(name="止盈测试", code="020973", budget=4000.0, share_class="C")
        opts = BacktestOptions(start_date=bars[0].day, end_date=bars[-1].day, initial_layers=5.0)
        res = simulate_pool(spec, bars, opts)
        self.assertEqual(res["metrics"]["stats"]["take_profit_25_count"], 1)
        self.assertLessEqual(res["metrics"]["end_layers"], 1.2)
        self.assertGreater(res["metrics"]["profit"], 950.0)

    def test_api_backtest_run_isolated_from_stock_auth(self):
        with tempfile.TemporaryDirectory() as td:
            app = create_app(
                database_url=f"sqlite:///{td}/stock.db",
                fund_database_url=f"sqlite:///{td}/fund.db",
            )
            client = TestClient(app)
            # Dad's stock endpoints remain strictly 401
            self.assertEqual(client.get("/api/v1/holdings").status_code, 401)

            fake_bars = _make_bars(date(2025, 1, 2), [0.0] * 10 + [-4.5, 0.2, 4.8, -3.5, 2.5, 0.1])
            fake_series = {
                ("020973", "OFF_FUND"): {
                    "code": "020973",
                    "asset_type": "OFF_FUND",
                    "name": "易方达机器人ETF联接C",
                    "market": "CN",
                    "confirm_days": 1,
                    "source": "mock",
                    "bars": fake_bars,
                }
            }
            with patch("backend.app.funds.router.fetch_many_series", return_value=fake_series):
                resp = client.post(
                    "/api/v1/funds/backtest/run",
                    json={
                        "start_date": "2025-01-02",
                        "end_date": "2025-02-01",
                        "initial_layers": 3.0,
                        "pools": [{"name": "机器人", "code": "020973", "budget": 4000}],
                    },
                )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()["data"]
            self.assertEqual(body["portfolio"]["total_budget"], 4000.0)
            self.assertEqual(len(body["pools"]), 1)
            self.assertTrue(len(body["insights"]) >= 2)


if __name__ == "__main__":
    unittest.main()
