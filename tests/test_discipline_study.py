"""Synthetic paths are exclusively for tests, never imported by the study."""
from datetime import date, timedelta
import unittest

from scripts.discipline_study.data import adjust_intraday_return, advance, schedule
from scripts.discipline_study.model import Asset, Bar, Policy, buy_layers, max_drawdown, sell_value, simulate


def series(pcts, *, stock=False, fees=((7, .015), (30, .005)), price=1):
    start = date(2025, 1, 1)
    bars = []
    for i, pct in enumerate(pcts):
        day = start + timedelta(i)
        price *= (1 + pct/100)
        bars.append(Bar(day, price, pct, day + timedelta(1), day + timedelta(3), raw=price))
    return Asset("test", "test", "", tuple(bars), fees, stock=stock)


class StudyTest(unittest.TestCase):
    def test_tiers_and_boundaries(self):
        self.assertEqual([buy_layers(x, 3) for x in (2, 3, 4, 6, 8)], [0, .75, 1, 1.75, 2])
        self.assertEqual(buy_layers(2., 2.), .5)
        self.assertEqual([sell_value(x, 2, 100, 1000) for x in (1, 2, 4, 5, 8)], [0, 100, 250, 333.3, 500])
        self.assertEqual(sell_value(3.99, 4, 100, 500), 0)

    def test_confirmation_and_fee_boundaries(self):
        t = "小于7天 1.50% 大于等于7天，小于30天 0.50% 大于等于30天 0.00%"
        a = series([0]*7 + [4], fees=schedule(t))
        self.assertEqual([a.rate(d) for d in (6, 7, 29, 30)], [.015, .005, .005, 0])
        self.assertEqual(advance([date(2025,1,3), date(2025,1,6)], date(2025,1,3), 1), date(2025,1,6))
        r = simulate(a, a.bars, Policy())
        self.assertEqual(r.sells, 1)
        self.assertAlmostEqual(r.fees, 2400 * 1.04 * .25 * .005)
        self.assertEqual(simulate(a, a.bars, Policy(lock="free")).sells, 0)

    def test_only_touched_once_and_reset_after_completed_order(self):
        a = series([0] * 8 + [50, 0, 0])
        r = simulate(a, a.bars, Policy(start=5))
        self.assertEqual(len(r.events), 1)
        self.assertEqual(r.reaches, 1)
        self.assertAlmostEqual(r.events[0]["after"], 800)
        self.assertTrue(r.events[0]["complete"])
        self.assertAlmostEqual(r.equity[-1], 10000-5200*.005)
        self.assertFalse(simulate(a, a.bars, Policy(start=3)).events)

    def test_touch_blocked_then_partial_fifo_and_completion(self):
        a = series([0]*7 + [-8, 100, 0, 0, 0, 0, 0, 0])
        r = simulate(a, a.bars, Policy())
        self.assertEqual(r.reaches, 1)
        self.assertGreater(r.blocked_target, 0)
        self.assertEqual([e["complete"] for e in r.events], [False, True])
        self.assertAlmostEqual(r.holding[-1], 800)
        self.assertAlmostEqual(r.equity[-1], 8000 + 2400*.84 + 1600 - r.fees)

    def test_estimate_controls_shares_actual_nav_controls_cash(self):
        a = series([0]*8 + [-10])
        r = simulate(a, a.bars, Policy(start=5), signals=[0]*8+[2], ledger=True)
        self.assertAlmostEqual(r.trades[-1]["amount"], 800/1.02*.90)
        self.assertAlmostEqual(r.equity[-1], 7600 - r.fees)
        self.assertAlmostEqual(r.trades[-1]["pending"], r.trades[-1]["amount"]-r.fees)
        self.assertEqual(r.trades[-1]["kind"], "减仓")

    def test_lag_does_not_use_future_close(self):
        a = series([0]*8 + [3,-12])
        p = Policy(start=5, delay=1)
        r = simulate(a, a.bars, p, ledger=True)
        self.assertEqual(r.sells, 1)
        self.assertAlmostEqual(r.trades[-1]["amount"], 800*.88)
        self.assertEqual(r.trades[-1]["day"], "2025-01-10")

    def test_hold_cash_interest_not_a_target_signal(self):
        a = series([0]*30)
        r = simulate(a, a.bars, Policy(interest=.2, target=.005))
        self.assertGreater(r.interest, 40)
        self.assertEqual(len(r.events), 0)
        self.assertAlmostEqual(r.equity[-1], 8000 + r.interest)

    def test_shares_and_drawdown(self):
        a = series([0, 0, 0], stock=True, price=30)
        self.assertEqual(simulate(a, a.bars, Policy(lots=True)).buys, 0)
        r = simulate(a, a.bars, Policy(lots=True, start=5))
        self.assertAlmostEqual(r.holding[-1], 3000)
        self.assertAlmostEqual(r.fees, 5.03)
        self.assertAlmostEqual(max_drawdown([80, 110, 77], 100), 30)

    def test_no_lookahead_on_target_and_no_trade_when_closed(self):
        from dataclasses import replace
        a = series([0]*8 + [51, 0])
        bars = list(a.bars)
        bars[8] = replace(bars[8], sell_ok=False)
        r = simulate(a, bars, Policy(start=5))
        self.assertEqual(r.blocked_target, 1)
        self.assertEqual(r.events[0]["day"], str(bars[9].day))
        self.assertEqual(r.reaches, 1)
        self.assertFalse(simulate(a, a.bars[:-1], Policy(start=5), signals=[0]*9).events)

    def test_lagged_previous_uses_known_prior_day_nav_after_trade(self):
        # Day 0: buy 3 layers (2400). Day 1: drop 4% -> Day 2 executes buy 1 layer at nav 0.96*0.90.
        # Day 2: +2% -> Day 3 should value current units at Day 2's KNOWN nav (not Day 1's nav).
        a = series([0]*8 + [-4, 10, 0])
        r = simulate(a, a.bars, Policy(start=2, delay=1), ledger=True)
        # Day 8 drops 4% -> Day 9 (nav 1.056) buys 1 layer (+800) so holding becomes ~2912 (>2 layers at Day 9 nav).
        # Day 9 rises +10% -> Day 10 evaluates previous at Day 9 known nav (~2912 > 1600) and sells 50%.
        self.assertEqual([t["kind"] for t in r.trades], ["建仓", "加仓", "减仓"])

    def test_qdii_unconfirmed_multi_day_lot_uses_exact_subscription_cost(self):
        # Create a QDII asset where Day 1's buy has confirm_date > Day 3 (simulating HK holiday overlap).
        start = date(2025, 1, 1)
        bars = [
            Bar(start + timedelta(0), 1.0, 0.0, start + timedelta(2), start + timedelta(4), raw=1.0),
            Bar(start + timedelta(1), 0.96, -4.0, start + timedelta(4), start + timedelta(6), raw=0.96),
            Bar(start + timedelta(2), 1.50, 56.25, start + timedelta(4), start + timedelta(6), raw=1.50),
            Bar(start + timedelta(3), 1.50, 0.0, start + timedelta(5), start + timedelta(7), raw=1.50),
        ]
        a = Asset("qdii", "qdii", "跨境", tuple(bars), ((7, .015),))
        # Day 1 drops -4% -> adds 1 layer (cost = 800, units = 800/0.96).
        # On Day 3, Day 1's lot is STILL unconfirmed (confirm=Day 4 > Day 3).
        # Exact subscription cost is 800 (NOT 800/0.96 * 1.50 = 1250!).
        # With signals=[0, -4, 0, 0], Day 3 ref = bars[1].nav*(1+0) = 0.96, marked = 2400*0.96 + 800 = 3104 (cycle < 25%).
        # The old bug valued unknown lot at 800/0.96 * 1.50 = 1250 and leaked Day 2's future NAV 1.50!
        r = simulate(a, a.bars, Policy(start=3, target=0.05), signals=[0, -4, 0, 0])
        self.assertEqual(len(r.events), 0)

    def test_intraday_etf_corporate_action_adjustment_prevents_fake_crash(self):
        # 1->2 ETF split: prev_close=2.584, today 14:00=1.296 (actual return ~+0.31%, raw would be -49.85%).
        raw_pct = adjust_intraday_return(1.296, 2.584)
        adj_pct = adjust_intraday_return(1.296, 2.584, corp_factor=0.5)
        self.assertLess(raw_pct, -45.0)
        self.assertAlmostEqual(adj_pct, (1.296 / 2.584 / 0.5 - 1.0) * 100.0, places=6)


