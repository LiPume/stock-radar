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
from backend.app.funds.history import NavBar, _build_adj_bars_from_raw, _parse_fee_schedule_text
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

    def test_qdii_holiday_zero_equity_return_preserves_nav_jump(self):
        # Eastmoney pingzhongdata sets equityReturn=0 on post-holiday QDII / ramp-up points even when unit_nav jumps
        bars = _build_adj_bars_from_raw(
            [
                (date(2025, 1, 2), 1.00, 0.0, ""),
                (date(2025, 1, 6), 1.05, 0.0, ""),
                (date(2025, 1, 7), 0.95, 2.0, "每份派现金0.12元分红"),
            ]
        )
        self.assertAlmostEqual(bars[1].adj_nav, 1.05, places=4)
        self.assertAlmostEqual(bars[1].pct_chg, 5.0, places=3)
        self.assertAlmostEqual(bars[2].adj_nav, 1.05 * 1.02, places=4)

    def test_parse_fee_schedule_text_7d_and_30d(self):
        tiers7, free7, label7 = _parse_fee_schedule_text("小于等于6天 1.50% 大于等于7天 0.00%")
        self.assertEqual(tiers7, [[7, 0.015]])
        self.assertEqual(free7, 7)
        self.assertEqual(label7, "满7天0费")

        tiers30, free30, label30 = _parse_fee_schedule_text(
            "小于7天 1.50% 大于等于7天，小于30天 0.50% 大于等于30天 0.00%"
        )
        self.assertEqual(tiers30, [[7, 0.015], [30, 0.005]])
        self.assertEqual(free30, 30)
        self.assertIn("满30天0费", label30)

    def test_real_30d_fee_schedule_blocks_until_zero_fee_or_charges_exact_half_pct(self):
        # Day 0: buy 5 layers. Day 10 (~14 cal days): +5% rally. Day 26 (~36 cal days): +5% rally.
        pcts = [0.0] * 10 + [5.0] + [0.0] * 15 + [5.0]
        bars = _make_bars(date(2025, 1, 2), pcts)
        spec_auto = BacktestPoolSpec(
            name="恒科C",
            code="013403",
            budget=2000.0,
            share_class="C",
            fee_tiers=[(7, 0.015), (30, 0.005)],
            free_hold_days=30,
            fee_label="满30天0费(7-29天0.5%)",
        )
        opts = BacktestOptions(start_date=bars[0].day, end_date=bars[-1].day, initial_layers=5.0)
        # Auto mode waits for 30 days -> skips day 10 rally, sells on day 26 with ZERO fee!
        res_auto = simulate_pool(spec_auto, bars, opts)
        sells_auto = [t for t in res_auto["trades"] if t["action"] == "SELL_RALLY"]
        self.assertEqual(len(sells_auto), 1)
        self.assertEqual(sells_auto[0]["date"], bars[-1].day.isoformat())
        self.assertEqual(sells_auto[0]["fee"], 0.0)
        self.assertEqual(res_auto["pool"]["min_hold_days"], 30)

        # Forcing min_hold_days=7 sells on day 10 AND deducts real 0.50% redemption fee!
        spec_7 = BacktestPoolSpec(
            name="恒科C",
            code="013403",
            budget=2000.0,
            share_class="C",
            min_hold_days=7,
            fee_tiers=[(7, 0.015), (30, 0.005)],
            free_hold_days=30,
        )
        res_7 = simulate_pool(spec_7, bars, opts)
        sells_7 = [t for t in res_7["trades"] if t["action"] == "SELL_RALLY"]
        self.assertEqual(sells_7[0]["date"], bars[10].day.isoformat())
        self.assertGreater(sells_7[0]["fee"], 0.0)
        self.assertAlmostEqual(sells_7[0]["fee"], round(sells_7[0]["amount"] * 0.005, 2), places=2)

    def test_trailing_stop_rides_uptrend_and_sells_on_pullback(self):
        # Start 5 layers (2000/4000). Steady +1.8% rally pushes profit way past 25% (+1000) to ~+2000,
        # then a -9% pullback triggers trailing stop (8% threshold), locking far more profit than fixed 25%!
        pcts = [0.0] * 10 + [1.8] * 40 + [-4.5, -5.0, 0.0]
        bars = _make_bars(date(2025, 3, 3), pcts)
        spec = BacktestPoolSpec(name="主升浪", code="018125", budget=4000.0, share_class="C")
        res_fixed = simulate_pool(
            spec, bars, BacktestOptions(start_date=bars[0].day, end_date=bars[-1].day, initial_layers=5.0, trailing_stop_pct=0.0)
        )
        res_trail = simulate_pool(
            spec, bars, BacktestOptions(start_date=bars[0].day, end_date=bars[-1].day, initial_layers=5.0, trailing_stop_pct=8.0)
        )
        self.assertEqual(res_trail["metrics"]["stats"]["take_profit_25_count"], 1)
        self.assertGreater(res_trail["metrics"]["profit"], res_fixed["metrics"]["profit"] + 400.0)
        self.assertIn("money_market", res_trail["benchmarks"])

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
