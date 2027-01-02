"""Unit, engine, scheduler, notification isolation and API tests for the personal fund module."""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import inspect

from backend.app.funds.db import FundDB
from backend.app.funds.engine import (
    PoolConfig,
    compute_fifo_remainings,
    estimate_confirm_date,
    evaluate_lot_eligibility,
    evaluate_pool,
)
from backend.app.funds.notifications import deliver_fund_message, format_daily_report
from backend.app.funds.quotes import (
    compute_off_fund_snapshot,
    fetch_etf_snapshots,
    normalize_etf_code,
    normalize_fund_code,
    normalize_market_code,
)
from backend.app.funds.service import FundService
from backend.app.main import create_app
from scripts.market_probe import SHANGHAI


class IdleScanner:
    def __init__(self, db):
        self.db = db

    def start(self):
        pass

    def stop(self):
        pass


def _make_item(
    item_id: int,
    pool_id: int,
    name: str,
    etf_code: str,
    current_value: float,
    cumulative_profit: float = 0.0,
    fund_code: str = "",
    share_class: str = "C",
    default_hold_days: int = 7,
    enabled: bool = True,
):
    return SimpleNamespace(
        id=item_id,
        pool_id=pool_id,
        name=name,
        fund_code=fund_code,
        share_class=share_class,
        proxy_etf_code=etf_code,
        proxy_etf_name=name,
        default_hold_days=default_hold_days,
        current_value=current_value,
        cumulative_profit=cumulative_profit,
        notes="",
        enabled=enabled,
        synced_at=None,
    )


def _make_tx(
    tx_id: int,
    item_id: int,
    direction: str,
    trade_date: str,
    confirm_date: str,
    amount: float,
    min_hold_days: int = 7,
    before_cutoff: bool = True,
):
    return SimpleNamespace(
        id=tx_id,
        fund_item_id=item_id,
        direction=direction,
        trade_date=trade_date,
        before_cutoff=before_cutoff,
        confirm_date=confirm_date,
        amount=amount,
        remaining_amount=amount if direction == "BUY" else 0.0,
        min_hold_days=min_hold_days,
        note="",
    )


def _quote(code: str, price: float, change_pct: float, name: str = ""):
    return {
        "etf_code": code,
        "name": name or code,
        "price": price,
        "prev_close": round(price / (1 + change_pct / 100.0), 4),
        "change_pct": change_pct,
        "quote_time": "2026-12-24T14:35:00+08:00",
        "provider": "hithink-fund",
        "fetched_at": "2026-12-24T14:35:02+08:00",
        "error": None,
    }


class FundDisciplineEngineTest(unittest.TestCase):
    def test_etf_code_normalization(self):
        self.assertEqual(normalize_etf_code("562500.sh"), "562500.SH")
        self.assertEqual(normalize_etf_code("562500"), "562500.SH")
        self.assertEqual(normalize_etf_code("159530"), "159530.SZ")
        self.assertEqual(normalize_etf_code("sz159852"), "159852.SZ")
        with self.assertRaises(ValueError):
            normalize_etf_code("BADCODE")

    def test_confirm_date_and_7day_eligibility_rules(self):
        # 2026-12-14 is Monday; buy before 15:00 -> confirms Tuesday 2026-12-15
        self.assertEqual(estimate_confirm_date(date(2026, 12, 14), True), date(2026, 12, 15))
        # After 15:00 -> applies Tuesday 12-15 -> confirms Wednesday 12-16
        self.assertEqual(estimate_confirm_date(date(2026, 12, 14), False), date(2026, 12, 16))

        # Confirmed 12-15: on next Monday 12-21, selling confirms 12-22 -> 7 days -> eligible!
        elig_mon = evaluate_lot_eligibility(date(2026, 12, 15), 7, date(2026, 12, 21))
        self.assertTrue(elig_mon["eligible"])
        self.assertEqual(elig_mon["held_days"], 7)

        # Confirmed 12-16: on Monday 12-21, selling confirms 12-22 -> 6 days -> NOT eligible!
        elig_short = evaluate_lot_eligibility(date(2026, 12, 16), 7, date(2026, 12, 21))
        self.assertFalse(elig_short["eligible"])
        self.assertEqual(elig_short["eligible_sell_date"], "2026-12-22")

        # Yesterday's buy (confirmed today) MUST be excluded even if min_hold_days=1
        elig_yesterday = evaluate_lot_eligibility(date(2026, 12, 24), 1, date(2026, 12, 24))
        self.assertFalse(elig_yesterday["eligible"])

        # 30-day A-class lot
        elig_a_locked = evaluate_lot_eligibility(date(2026, 12, 1), 30, date(2026, 12, 24))
        self.assertFalse(elig_a_locked["eligible"])
        elig_a_ready = evaluate_lot_eligibility(date(2026, 11, 20), 30, date(2026, 12, 24))
        self.assertTrue(elig_a_ready["eligible"])

    def test_fifo_deduction_prioritizes_confirmed_older_lots(self):
        txs = [
            _make_tx(1, 1, "BUY", "2026-12-01", "2026-12-02", 800.0),
            _make_tx(2, 1, "BUY", "2026-12-23", "2026-12-24", 400.0),
            _make_tx(3, 1, "SELL", "2026-12-24", "2026-12-25", 500.0),
        ]
        rem = compute_fifo_remainings(txs)
        self.assertEqual(rem[1], 300.0)
        self.assertEqual(rem[2], 400.0)

    def test_robot_merged_pool_dip_tiers_and_8_layer_cap(self):
        pool = PoolConfig(id=1, slug="robot", name="机器人方向", total_budget=4000.0)
        hx = _make_item(1, 1, "华夏机器人联接", "562500.SH", 800.0, fund_code="018344")
        ef = _make_item(2, 1, "易方达机器人联接C", "159530.SZ", 1200.0)
        tx_hx = [_make_tx(1, 1, "BUY", "2026-12-01", "2026-12-02", 800.0)]
        tx_ef = [_make_tx(2, 2, "BUY", "2026-12-10", "2026-12-11", 1200.0)]
        as_of = date(2026, 12, 24)

        # Mild dip -2.5%: watch dip (not strong action)
        res = evaluate_pool(
            pool, [(hx, tx_hx), (ef, tx_ef)],
            {"562500.SH": _quote("562500.SH", 0.90, -2.1), "159530.SZ": _quote("159530.SZ", 1.40, -2.5)},
            as_of,
        )
        self.assertEqual(res["metrics"]["current_layers"], 5.0)
        self.assertEqual(res["decision"]["action"], "WATCH_DIP")
        self.assertFalse(res["decision"]["has_action"])

        # Deep dip -4.2% on 159530.SZ (华夏 -3.8%) -> triggers -4% tier: add 1 layer (400元)
        res = evaluate_pool(
            pool, [(hx, tx_hx), (ef, tx_ef)],
            {"562500.SH": _quote("562500.SH", 0.88, -3.8), "159530.SZ": _quote("159530.SZ", 1.35, -4.2)},
            as_of,
        )
        self.assertEqual(res["decision"]["action"], "BUY_DIP")
        self.assertTrue(res["decision"]["has_action"])
        self.assertEqual(res["decision"]["suggested_min_amount"], 400.0)
        self.assertEqual(res["decision"]["suggested_max_amount"], 400.0)

        # -6.5% -> 1.5~2 layers (600~800元)
        res = evaluate_pool(
            pool, [(hx, tx_hx), (ef, tx_ef)],
            {"562500.SH": _quote("562500.SH", 0.85, -6.5), "159530.SZ": _quote("159530.SZ", 1.30, -6.1)},
            as_of,
        )
        self.assertEqual(res["decision"]["suggested_min_amount"], 600.0)
        self.assertEqual(res["decision"]["suggested_max_amount"], 800.0)

        # -8.5% when at 7.5 layers (3000元) -> capped at 8 layers (only 0.5 layer = 200元 left)
        ef_heavy = _make_item(2, 1, "易方达机器人联接C", "159530.SZ", 2200.0)
        res = evaluate_pool(
            pool, [(hx, tx_hx), (ef_heavy, tx_ef)],
            {"562500.SH": _quote("562500.SH", 0.82, -8.5), "159530.SZ": _quote("159530.SZ", 1.25, -8.2)},
            as_of,
        )
        self.assertEqual(res["decision"]["action"], "BUY_DIP")
        self.assertEqual(res["decision"]["suggested_max_amount"], 200.0)

        # Already at 8 layers (3200元) -> HOLD_MAX_LAYERS
        ef_full = _make_item(2, 1, "易方达机器人联接C", "159530.SZ", 2400.0)
        res = evaluate_pool(
            pool, [(hx, tx_hx), (ef_full, tx_ef)],
            {"562500.SH": _quote("562500.SH", 0.80, -9.0), "159530.SZ": _quote("159530.SZ", 1.20, -9.0)},
            as_of,
        )
        self.assertEqual(res["decision"]["action"], "HOLD_MAX_LAYERS")
        self.assertFalse(res["decision"]["has_action"])

    def test_rally_tiers_safe_position_guard_and_7day_guard(self):
        pool = PoolConfig(id=2, slug="hstech", name="恒生科技方向", total_budget=2000.0)
        as_of = date(2026, 12, 24)

        # 1) Mild rally +1.99% -> SLEEP
        item_5 = _make_item(1, 2, "恒生科技联接", "513180.SH", 1000.0)
        tx_old = [_make_tx(1, 1, "BUY", "2026-12-01", "2026-12-02", 1000.0)]
        res = evaluate_pool(pool, [(item_5, tx_old)], {"513180.SH": _quote("513180.SH", 0.46, 1.99)}, as_of)
        self.assertEqual(res["decision"]["action"], "SLEEP")
        self.assertFalse(res["decision"]["has_action"])

        # 2) Safe position hard guard: current_layers == 2.0 (400元), even at +9% -> NEVER sell
        item_2 = _make_item(1, 2, "恒生科技联接", "513180.SH", 400.0)
        res = evaluate_pool(pool, [(item_2, tx_old)], {"513180.SH": _quote("513180.SH", 0.50, 9.0)}, as_of)
        self.assertEqual(res["decision"]["action"], "HOLD_SAFE")
        self.assertFalse(res["decision"]["has_action"])

        # 3) Locked shares guard: 5 layers but all bought yesterday -> HOLD_LOCKED
        tx_new = [_make_tx(2, 1, "BUY", "2026-12-23", "2026-12-24", 1000.0)]
        res = evaluate_pool(pool, [(item_5, tx_new)], {"513180.SH": _quote("513180.SH", 0.49, 6.0)}, as_of)
        self.assertEqual(res["decision"]["action"], "HOLD_LOCKED")
        self.assertFalse(res["decision"]["has_action"])

        # 4) Mixed lots (600 old + 400 bought yesterday): only 600 eligible!
        tx_mix = [
            _make_tx(1, 1, "BUY", "2026-12-01", "2026-12-02", 600.0),
            _make_tx(2, 1, "BUY", "2026-12-23", "2026-12-24", 400.0),
        ]
        # +2.5% -> MANUAL_1_LAYER (1 layer = 200元)
        res2 = evaluate_pool(pool, [(item_5, tx_mix)], {"513180.SH": _quote("513180.SH", 0.46, 2.5)}, as_of)
        self.assertEqual(res2["decision"]["action"], "SELL_RALLY")
        self.assertEqual(res2["decision"]["sell_fraction"], "MANUAL_1_LAYER")
        self.assertEqual(res2["decision"]["suggested_min_amount"], 200.0)

        # +4.2% -> 1/4 of eligible 600 = 150元
        res4 = evaluate_pool(pool, [(item_5, tx_mix)], {"513180.SH": _quote("513180.SH", 0.47, 4.2)}, as_of)
        self.assertEqual(res4["decision"]["sell_fraction"], "1/4")
        self.assertEqual(res4["decision"]["suggested_min_amount"], 150.0)

        # +5.5% -> 1/3 of eligible 600 = 200元
        res5 = evaluate_pool(pool, [(item_5, tx_mix)], {"513180.SH": _quote("513180.SH", 0.48, 5.5)}, as_of)
        self.assertEqual(res5["decision"]["sell_fraction"], "1/3")
        self.assertEqual(res5["decision"]["suggested_min_amount"], 200.0)

        # +8.5% -> 1/2 of eligible 600 = 300元
        res8 = evaluate_pool(pool, [(item_5, tx_mix)], {"513180.SH": _quote("513180.SH", 0.49, 8.5)}, as_of)
        self.assertEqual(res8["decision"]["sell_fraction"], "1/2")
        self.assertEqual(res8["decision"]["suggested_min_amount"], 300.0)

    def test_25_percent_profit_protection_takes_highest_priority(self):
        pool = PoolConfig(id=1, slug="robot", name="机器人方向", total_budget=4000.0)
        hx = _make_item(1, 1, "华夏机器人联接", "562500.SH", 1600.0, cumulative_profit=600.0)
        ef = _make_item(2, 1, "易方达机器人联接C", "159530.SZ", 800.0, cumulative_profit=420.0)
        tx1 = [_make_tx(1, 1, "BUY", "2026-12-01", "2026-12-02", 1600.0)]
        tx2 = [_make_tx(2, 2, "BUY", "2026-12-01", "2026-12-02", 800.0)]
        # Total profit = 1020 >= 1000 (25% of 4000) -> clears to base 1 layer (400元), even if today is flat
        res = evaluate_pool(
            pool, [(hx, tx1), (ef, tx2)],
            {"562500.SH": _quote("562500.SH", 0.92, 0.0), "159530.SZ": _quote("159530.SZ", 1.42, 0.0)},
            date(2026, 12, 24),
        )
        self.assertEqual(res["decision"]["action"], "TAKE_PROFIT_25")
        self.assertTrue(res["decision"]["has_action"])
        self.assertEqual(res["decision"]["suggested_max_amount"], 2000.0)  # 2400 - 400 base

        # Near warning at 920元 (between 900 warn and 1000 target)
        ef_near = _make_item(2, 1, "易方达机器人联接C", "159530.SZ", 800.0, cumulative_profit=320.0)
        res_near = evaluate_pool(
            pool, [(hx, tx1), (ef_near, tx2)],
            {"562500.SH": _quote("562500.SH", 0.92, 0.0), "159530.SZ": _quote("159530.SZ", 1.42, 0.0)},
            date(2026, 12, 24),
        )
        self.assertTrue(res_near["metrics"]["near_profit_warning"])
        self.assertEqual(res_near["decision"]["action"], "SLEEP")


class FundQuotesAndIsolationTest(unittest.TestCase):
    def test_quote_fallback_chain_without_network(self):
        now = datetime(2026, 12, 24, 14, 35, tzinfo=SHANGHAI)

        def fail_primary(symbols, _now):
            return {}, "API_ERROR code=2003"

        def ok_fallback(symbols, _now):
            return {s: _quote(s, 1.234, -3.5) for s in symbols}, None

        out = fetch_etf_snapshots(
            ["562500.SH", "159530.SZ"],
            now,
            sources=[("hithink-fund", fail_primary), ("tencent-etf", ok_fallback)],
        )
        self.assertEqual(out["562500.SH"]["price"], 1.234)
        self.assertIsNone(out["159530.SZ"]["error"])

    def test_notifications_strictly_isolated_from_dad_sendkey(self):
        db = FundDB("sqlite:///:memory:")
        db.initialize(seed=True)
        now = datetime(2026, 12, 24, 14, 35, tzinfo=SHANGHAI)
        # Even when Dad's SERVERCHAN_SENDKEY is set, fund module MUST skip when FUND_SERVERCHAN_SENDKEY is unset!
        with patch.dict("os.environ", {"SERVERCHAN_SENDKEY": "SCTdadsecret123", "FUND_SERVERCHAN_SENDKEY": ""}, clear=False):
            delivery = deliver_fund_message(
                db,
                report_id=None,
                trigger_type="scheduled",
                title="test",
                body="body",
                now=now,
            )
            self.assertEqual(delivery["status"], "SKIPPED")
            self.assertIn("FUND_SERVERCHAN_SENDKEY", delivery["reason"])

    def test_1435_scheduler_idempotency_and_report_formatting(self):
        db = FundDB("sqlite:///:memory:")
        sent: list[tuple[str, str]] = []

        def fake_fetch(codes, now):
            return {
                "562500.SH": _quote("562500.SH", 0.922, 5.25, "机器人ETF华夏"),
                "159530.SZ": _quote("159530.SZ", 1.424, 6.35, "机器人ETF易方达"),
                "513180.SH": _quote("513180.SH", 0.450, 0.22, "恒生科技ETF华夏"),
                "159852.SZ": _quote("159852.SZ", 0.626, 2.45, "软件ETF嘉实"),
            }

        def fake_sender(title, body):
            sent.append((title, body))
            return "SENT", "0", None

        clock_time = datetime(2026, 12, 24, 14, 35, tzinfo=SHANGHAI)
        svc = FundService(db, quote_fetcher=fake_fetch, sender=fake_sender, clock=lambda: clock_time, scheduler_enabled=False)
        svc.start()
        try:
            first = svc.scheduled_tick()
            self.assertIsNotNone(first)
            self.assertEqual(first["delivery"]["status"], "SENT")
            # Second tick at same day must be idempotent (no duplicate push)
            second = svc.scheduled_tick()
            self.assertIsNone(second)
            self.assertEqual(len(sent), 1)
            # All 4 funds must appear cleanly in the mobile formatted daily report
            title, body = sent[0]
            self.assertIn("华夏机器人", body)
            self.assertIn("易方达机器人C", body)
            self.assertIn("华夏恒生科技", body)
            self.assertIn("嘉实软件C", body)
            # Default positions are all <= 2 layers (robot=2.0, hstech=0.25, software=0.5), so safe-position guard applies!
            self.assertIn("安心睡觉", title)
            self.assertEqual(svc.dashboard()["market_phase"], "TRADING")

            # After 15:00 close refresh updates quotes cleanly without sending an extra WeChat push
            clock_time = datetime(2026, 12, 24, 15, 5, tzinfo=SHANGHAI)
            closed_dash = svc.scheduled_close_refresh()
            self.assertIsNotNone(closed_dash)
            self.assertEqual(closed_dash["market_phase"], "CLOSED")
            self.assertEqual(len(sent), 1)
        finally:
            svc.stop()


class FundApiIsolationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hash = PasswordHasher(time_cost=1, memory_cost=8192).hash("fixture-password")

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.stock_db_path = Path(folder.name) / "stock.db"
        self.fund_db_path = Path(folder.name) / "fund.db"

        def fake_fetch(codes, now):
            return {c: _quote(c, 1.0, -4.5, f"ETF-{c}") for c in codes}

        self.sent: list[tuple[str, str]] = []

        def fake_sender(title, body):
            self.sent.append((title, body))
            return "SENT", "0", None

        def make_fund_service():
            return FundService(
                FundDB(f"sqlite:///{self.fund_db_path}"),
                quote_fetcher=fake_fetch,
                sender=fake_sender,
                clock=lambda: datetime(2026, 12, 24, 14, 35, tzinfo=SHANGHAI),
                scheduler_enabled=False,
            )

        self.app = create_app(
            f"sqlite:///{self.stock_db_path}",
            self.hash,
            IdleScanner,
            fund_service_factory=make_fund_service,
        )
        self.client = self.enterContext(TestClient(self.app))

    def login(self):
        res = self.client.post("/api/v1/auth/login", json={"password": "fixture-password"})
        self.assertEqual(res.status_code, 200)
        self.client.headers["Authorization"] = "Bearer " + res.json()["data"]["access_token"]

    def test_auth_physical_isolation_and_full_crud(self):
        # Unauthenticated must be 401
        self.assertEqual(self.client.get("/api/v1/funds/dashboard").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/funds/refresh").status_code, 401)

        self.login()
        # Stock DB must NOT contain any fund_* tables
        stock_tables = set(inspect(self.app.state.db.engine).get_table_names())
        self.assertFalse(any(t.startswith("fund_") for t in stock_tables))
        self.assertTrue(self.fund_db_path.is_file())

        dash = self.client.get("/api/v1/funds/dashboard").json()["data"]
        self.assertEqual(dash["summary"]["total_budget"], 8000.0)
        self.assertEqual(len(dash["pools"]), 3)

        # Refresh quotes -> -4.5% across all 3 pools -> triggers BUY_DIP (1 layer) in all 3 pools!
        refreshed = self.client.post("/api/v1/funds/refresh").json()["data"]
        self.assertEqual(refreshed["summary"]["action_count"], 3)

        robot = refreshed["pools"][0]
        self.assertEqual(robot["pool"]["slug"], "robot")
        self.assertEqual(len(robot["items"]), 2)
        ef_id = robot["items"][1]["id"]

        # Record a buy on EFund robot C (+400元 today) and update its Alipay code freely
        patch_res = self.client.patch(
            f"/api/v1/funds/items/{ef_id}",
            json={"fund_code": "020973", "proxy_etf_code": "159530.SZ"},
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.json()["data"]["fund_code"], "020973")

        tx_res = self.client.post(
            f"/api/v1/funds/items/{ef_id}/transactions",
            json={
                "direction": "BUY",
                "trade_date": "2026-12-24",
                "before_cutoff": True,
                "amount": 400.0,
                "note": "大跌 4.5% 补 1 层",
            },
        )
        self.assertEqual(tx_res.status_code, 201)

        # Sync Alipay actual holding & profit
        sync_res = self.client.post(
            f"/api/v1/funds/items/{ef_id}/sync",
            json={"current_value": 412.5, "cumulative_profit": 12.5},
        )
        self.assertEqual(sync_res.status_code, 200)

        # Verify robot pool merged layers increased from 2.0 to ~3.03 and today's buy is locked (not eligible)
        after = self.client.get("/api/v1/funds/dashboard").json()["data"]
        robot_after = after["pools"][0]
        self.assertAlmostEqual(robot_after["metrics"]["current_value"], 1212.5, places=2)
        self.assertEqual(robot_after["items"][1]["eligible_sell_amount"], 0.0)
        self.assertEqual(robot_after["items"][1]["locked_amount"], 412.5)

        # Manual report send uses isolated fund sender
        send_res = self.client.post("/api/v1/funds/report/send")
        self.assertEqual(send_res.status_code, 200)
        self.assertEqual(send_res.json()["data"]["delivery"]["status"], "SENT")
        self.assertEqual(len(self.sent), 1)

        # Update discipline notice
        cfg = self.client.get("/api/v1/funds/settings").json()["data"]
        put_res = self.client.put(
            "/api/v1/funds/settings",
            json={
                "notifications_enabled": True,
                "report_time": "14:35",
                "daily_limit": 5,
                "discipline_notice": cfg["discipline_notice"] + "\n补充一条个人备注",
            },
        )
        self.assertEqual(put_res.status_code, 200)
        self.assertIn("补充一条个人备注", put_res.json()["data"]["discipline_notice"])

        # Confirm Dad's holdings table is completely untouched
        self.assertEqual(self.client.get("/api/v1/holdings").json()["data"], [])

    def test_dual_password_role_routing_and_strict_isolation(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        hasher = PasswordHasher(time_cost=1, memory_cost=8192)
        stock_hash = hasher.hash("dad-pass")
        fund_hash = hasher.hash("fund-pass")
        dual_app = create_app(
            f"sqlite:///{Path(folder.name) / 'stock.db'}",
            stock_hash,
            IdleScanner,
            fund_password_hash=fund_hash,
        )
        with TestClient(dual_app) as client:
            # Wrong password -> 401
            self.assertEqual(client.post("/api/v1/auth/login", json={"password": "wrong"}).status_code, 401)

            # Dad logs in -> role="stock", can access holdings, blocked (403) from funds
            dad_login = client.post("/api/v1/auth/login", json={"password": "dad-pass"})
            self.assertEqual(dad_login.status_code, 200)
            self.assertEqual(dad_login.json()["data"]["role"], "stock")
            dad_headers = {"Authorization": "Bearer " + dad_login.json()["data"]["access_token"]}
            self.assertEqual(client.get("/api/v1/holdings", headers=dad_headers).status_code, 200)
            self.assertEqual(client.get("/api/v1/funds/dashboard", headers=dad_headers).status_code, 403)
            self.assertEqual(client.post("/api/v1/auth/logout", headers=dad_headers).status_code, 200)

            # Fund user logs in -> role="fund", can access funds, blocked (403) from Dad's stocks
            me_login = client.post("/api/v1/auth/login", json={"password": "fund-pass"})
            self.assertEqual(me_login.status_code, 200)
            self.assertEqual(me_login.json()["data"]["role"], "fund")
            me_headers = {"Authorization": "Bearer " + me_login.json()["data"]["access_token"]}
            self.assertEqual(client.get("/api/v1/funds/dashboard", headers=me_headers).status_code, 200)
            self.assertEqual(client.get("/api/v1/holdings", headers=me_headers).status_code, 403)
            self.assertEqual(client.get("/api/v1/settings", headers=me_headers).status_code, 403)
            self.assertEqual(client.post("/api/v1/auth/logout", headers=me_headers).status_code, 200)
            self.assertEqual(client.get("/api/v1/funds/dashboard", headers=me_headers).status_code, 401)

    def test_custom_declarative_rules_and_crypto(self):
        from backend.app.funds.crypto import decrypt_secret, encrypt_secret, mask_secret

        key = b"k" * 32
        secret = "SCTdemo1234567890"
        enc = encrypt_secret(secret, key)
        self.assertTrue(enc.startswith("enc:v1:"))
        self.assertNotIn(secret, enc)
        self.assertEqual(decrypt_secret(enc, key), secret)
        self.assertEqual(decrypt_secret(enc[:-2] + "AA", key), "")
        self.assertEqual(mask_secret(secret), "SCTd***7890")

        custom_rules = {
            "preset": "custom",
            "only_sell_eligible": False,
            "safe_guard_enabled": False,
            "profit_take_enabled": False,
            "mild_dip_layers": 0.0,
            "buy_tiers": [{"drop_gte": 2.0, "add_min": 0.5, "add_max": 0.5}],
            "sell_tiers": [{"rise_gte": 3.0, "mode": "FRACTION", "value": 0.2, "label": "自定义减 20%"}],
        }
        pool = PoolConfig(id=9, slug="custom", name="自定义池", total_budget=2000.0, rules=custom_rules)
        item = _make_item(1, 9, "自定义基金", "510300.SH", 1000.0, cumulative_profit=900.0)
        tx_new = [_make_tx(1, 1, "BUY", "2026-12-23", "2026-12-24", 1000.0)]

        # profit_take_enabled=False so 900 profit does NOT force 25% clear; -2.2% hits custom -2% tier (+0.5 layer = 100)
        res_buy = evaluate_pool(pool, [(item, tx_new)], {"510300.SH": _quote("510300.SH", 4.0, -2.2)}, date(2026, 12, 24))
        self.assertEqual(res_buy["decision"]["action"], "BUY_DIP")
        self.assertEqual(res_buy["decision"]["suggested_max_amount"], 100.0)

        # +3.5% hits custom 20% fraction even with locked lot because only_sell_eligible=False
        res_sell = evaluate_pool(pool, [(item, tx_new)], {"510300.SH": _quote("510300.SH", 4.2, 3.5)}, date(2026, 12, 24))
        self.assertEqual(res_sell["decision"]["action"], "SELL_RALLY")
        self.assertEqual(res_sell["decision"]["suggested_min_amount"], 200.0)

    def test_lossless_v1_migration_to_owner_account(self):
        import sqlite3

        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db_file = Path(folder.name) / "legacy_fund.db"
        # Build exact v1 schema (no fund_users, no user_id, no rules_json)
        conn = sqlite3.connect(db_file)
        conn.executescript(
            """
            CREATE TABLE fund_pools (
                id INTEGER PRIMARY KEY, slug VARCHAR(64) UNIQUE, name VARCHAR(80),
                total_budget FLOAT, total_layers INTEGER, max_buy_layers FLOAT,
                safe_min_layers FLOAT, safe_max_layers FLOAT, daily_target_layers FLOAT,
                profit_take_ratio FLOAT, profit_warn_ratio FLOAT, base_layers FLOAT,
                notes TEXT, sort_order INTEGER, enabled BOOLEAN, created_at VARCHAR(40), updated_at VARCHAR(40)
            );
            CREATE TABLE fund_items (
                id INTEGER PRIMARY KEY, pool_id INTEGER REFERENCES fund_pools(id) ON DELETE CASCADE,
                name VARCHAR(120), fund_code VARCHAR(32), share_class VARCHAR(16),
                proxy_etf_code VARCHAR(24), proxy_etf_name VARCHAR(120), default_hold_days INTEGER,
                current_value FLOAT, cumulative_profit FLOAT, notes TEXT, sort_order INTEGER,
                enabled BOOLEAN, synced_at VARCHAR(40), created_at VARCHAR(40), updated_at VARCHAR(40)
            );
            CREATE TABLE fund_transactions (
                id INTEGER PRIMARY KEY, fund_item_id INTEGER REFERENCES fund_items(id) ON DELETE CASCADE,
                direction VARCHAR(8), trade_date VARCHAR(16), before_cutoff BOOLEAN,
                confirm_date VARCHAR(16), amount FLOAT, remaining_amount FLOAT,
                min_hold_days INTEGER, note TEXT, created_at VARCHAR(40)
            );
            CREATE TABLE fund_quotes (
                etf_code VARCHAR(24) PRIMARY KEY, name VARCHAR(120), price FLOAT, prev_close FLOAT,
                open_price FLOAT, high_price FLOAT, low_price FLOAT, change_pct FLOAT,
                quote_time VARCHAR(40), provider VARCHAR(32), fetched_at VARCHAR(40), error TEXT
            );
            CREATE TABLE fund_reports (
                id INTEGER PRIMARY KEY, trade_date VARCHAR(16), trigger_type VARCHAR(24),
                slot_key VARCHAR(64) UNIQUE, evaluated_at VARCHAR(40), title VARCHAR(200),
                body TEXT, payload JSON, has_action BOOLEAN
            );
            CREATE TABLE fund_deliveries (
                id INTEGER PRIMARY KEY, report_id INTEGER, trade_date VARCHAR(16),
                trigger_type VARCHAR(24), title VARCHAR(200), body TEXT, status VARCHAR(24),
                response_code VARCHAR(32), reason TEXT, attempts INTEGER, created_at VARCHAR(40)
            );
            CREATE TABLE fund_settings (
                id INTEGER PRIMARY KEY, notifications_enabled BOOLEAN, report_time VARCHAR(8),
                daily_limit INTEGER, discipline_notice TEXT, updated_at VARCHAR(40)
            );
            INSERT INTO fund_settings VALUES (1, 1, '14:35', 5, 'legacy notice', '2026-12-24T14:00:00+08:00');
            INSERT INTO fund_pools VALUES (1, 'robot', '机器人方向', 4000, 10, 8, 2, 3, 5, 0.25, 0.225, 1, '', 1, 1, '2026-12-24', '2026-12-24');
            INSERT INTO fund_items VALUES (1, 1, '华夏机器人', '018344', 'C', '562500.SH', '机器人ETF', 7, 850, 12, '', 1, 1, NULL, '2026-12-24', '2026-12-24');
            INSERT INTO fund_transactions VALUES (1, 1, 'BUY', '2026-12-10', 1, '2026-12-11', 850, 850, 7, '实盘保留', '2026-12-10');
            """
        )
        conn.commit()
        conn.close()

        svc = FundService(FundDB(f"sqlite:///{db_file}"), scheduler_enabled=False)
        svc.start()
        try:
            svc.configure_owner_account("13800138000", "owner-secret")
            login = svc.login_user(phone="13800138000", password="owner-secret")
            uid = svc.resolve_session_user(login["access_token"])
            self.assertEqual(uid, 1)
            dash = svc.dashboard(user_id=uid)
            self.assertEqual(len(dash["pools"]), 1)
            self.assertEqual(len(dash["pools"][0]["items"]), 1)
            self.assertEqual(dash["pools"][0]["items"][0]["current_value"], 850.0)
            self.assertEqual(len(dash["pools"][0]["items"][0]["transactions"]), 1)
            self.assertEqual(dash["pools"][0]["items"][0]["transactions"][0]["note"], "实盘保留")
            self.assertEqual(dash["settings"]["discipline_notice"], "legacy notice")
        finally:
            svc.stop()

    def test_multi_user_isolation_persistent_sessions_and_shared_quotes(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        stock_db = Path(folder.name) / "stock.db"
        fund_db = Path(folder.name) / "fund.db"
        fetch_calls: list[list[str]] = []

        def counting_fetch(codes, _now):
            fetch_calls.append(sorted(codes))
            return {c: _quote(c, 1.0, -4.5, f"ETF-{c}") for c in codes}

        def make_service():
            return FundService(
                FundDB(f"sqlite:///{fund_db}"),
                quote_fetcher=counting_fetch,
                sender=lambda t, b: ("SENT", "0", None),
                clock=lambda: datetime(2026, 12, 24, 14, 35, tzinfo=SHANGHAI),
                scheduler_enabled=False,
            )

        app1 = create_app(f"sqlite:///{stock_db}", self.hash, IdleScanner, fund_service_factory=make_service)
        with TestClient(app1) as c1:
            # Register User A and User B
            reg_a = c1.post(
                "/api/v1/funds/auth/register",
                json={"phone": "13900001111", "password": "pass-a", "nickname": "用户A", "template": "77"},
            )
            self.assertEqual(reg_a.status_code, 201)
            tok_a = reg_a.json()["data"]["access_token"]
            hdr_a = {"Authorization": f"Bearer {tok_a}"}

            reg_b = c1.post(
                "/api/v1/funds/auth/register",
                json={"phone": "13900002222", "password": "pass-b", "nickname": "用户B", "template": "grid"},
            )
            self.assertEqual(reg_b.status_code, 201)
            tok_b = reg_b.json()["data"]["access_token"]
            hdr_b = {"Authorization": f"Bearer {tok_b}"}

            # Duplicate phone rejected
            self.assertEqual(
                c1.post("/api/v1/funds/auth/register", json={"phone": "13900001111", "password": "pass-a"}).status_code,
                409,
            )

            # Both add same ETF 562500.SH under their own pool
            pool_a_id = c1.get("/api/v1/funds/dashboard", headers=hdr_a).json()["data"]["pools"][0]["pool"]["id"]
            pool_b_id = c1.get("/api/v1/funds/dashboard", headers=hdr_b).json()["data"]["pools"][0]["pool"]["id"]
            c1.post("/api/v1/funds/items", headers=hdr_a, json={"pool_id": pool_a_id, "name": "A基金", "proxy_etf_code": "562500.SH"})
            c1.post("/api/v1/funds/items", headers=hdr_b, json={"pool_id": pool_b_id, "name": "B基金", "proxy_etf_code": "562500.SH"})

            # Strict tenant isolation: User B cannot touch User A's pool or Dad's stocks
            self.assertEqual(c1.patch(f"/api/v1/funds/pools/{pool_a_id}", headers=hdr_b, json={"name": "hack"}).status_code, 404)
            self.assertEqual(c1.get("/api/v1/holdings", headers=hdr_b).status_code, 403)

            # Encrypted per-user SendKey stored ciphertext only
            sk_res = c1.put("/api/v1/funds/sendkey", headers=hdr_a, json={"sendkey": "SCTuserAsecret999"})
            self.assertEqual(sk_res.status_code, 200)
            self.assertTrue(sk_res.json()["data"]["sendkey_configured"])
            self.assertNotIn("SCTuserAsecret999", sk_res.text)

            # Scheduled tick shares ONE ETF fetch across all due users!
            fetch_calls.clear()
            app1.state.fund_service.scheduled_tick()
            self.assertEqual(len(fetch_calls), 1)
            self.assertIn("562500.SH", fetch_calls[0])

            # Export JSON contains no secrets, and User B can permanently delete account
            exp = c1.get("/api/v1/funds/account/export", headers=hdr_a)
            self.assertEqual(exp.status_code, 200)
            self.assertNotIn("SCTuserAsecret999", exp.text)
            self.assertEqual(c1.post("/api/v1/funds/account/delete", headers=hdr_b, json={"password": "pass-b"}).status_code, 200)
            self.assertEqual(c1.get("/api/v1/funds/auth/me", headers=hdr_b).status_code, 401)

        # Persistent session survives complete backend restart!
        app2 = create_app(f"sqlite:///{stock_db}", self.hash, IdleScanner, fund_service_factory=make_service)
        with TestClient(app2) as c2:
            me = c2.get("/api/v1/funds/auth/me", headers=hdr_a)
            self.assertEqual(me.status_code, 200)
            self.assertEqual(me.json()["data"]["user"]["nickname"], "用户A")

    def test_multi_asset_codes_t2_settlement_holdings_penetration_and_hk_1600_close(self):
        # 1) Multi-asset code normalization
        self.assertEqual(normalize_fund_code("018344.OF"), "018344")
        self.assertEqual(normalize_market_code("018344", "OFF_FUND"), "018344.OF")
        self.assertEqual(normalize_market_code("600519", "A_STOCK"), "600519.SH")
        self.assertEqual(normalize_market_code("300750", "A_STOCK"), "300750.SZ")
        self.assertEqual(normalize_market_code("430047", "A_STOCK"), "430047.BJ")
        self.assertEqual(normalize_market_code("700", "HK_STOCK"), "00700.HK")
        self.assertEqual(normalize_market_code("HSTECH", "HK_STOCK"), "HSTECH.HK")

        # 2) T+1 vs T+2 vs T+0 confirmation rules for 2026-12-21 (Monday)
        mon = date(2026, 12, 21)
        self.assertEqual(estimate_confirm_date(mon, True, confirm_days=1), date(2026, 12, 22))
        self.assertEqual(estimate_confirm_date(mon, False, confirm_days=1), date(2026, 12, 23))
        self.assertEqual(estimate_confirm_date(mon, True, confirm_days=2), date(2026, 12, 23))
        self.assertEqual(estimate_confirm_date(mon, False, confirm_days=2), date(2026, 12, 24))
        self.assertEqual(estimate_confirm_date(mon, True, confirm_days=0), date(2026, 12, 21))

        # On-exchange T+0 (min_hold_days=0) is immediately eligible without 7-day lock
        elig_etf = evaluate_lot_eligibility(date(2026, 12, 24), 0, date(2026, 12, 24), confirm_days=0)
        self.assertTrue(elig_etf["eligible"])
        # T+2 QDII confirmed 12-23: on 12-28 (Mon), redeem confirms 12-30 (Wed) -> 7 days -> eligible!
        elig_qdii = evaluate_lot_eligibility(date(2026, 12, 23), 7, date(2026, 12, 28), confirm_days=2)
        self.assertTrue(elig_qdii["eligible"])
        self.assertEqual(elig_qdii["held_days"], 7)

        # 3) Off-exchange fund valuation: intraday holdings penetration -> evening Official NAV
        holdings_018344 = {
            "fund_code": "018344",
            "total_fund_ratio_pct": 90.95,
            "total_stock_ratio_pct": 1.48,
            "stock_ratio_pct": 2.53,
            "holdings": [
                {"code": "562500.SH", "name": "华夏中证机器人ETF", "ratio": 90.95, "kind": "fund"},
                {"code": "300124.SZ", "name": "汇川技术", "ratio": 1.48, "kind": "stock"},
            ],
        }
        market_quotes = {
            "562500.SH": _quote("562500.SH", 0.922, 5.25),
            "300124.SZ": _quote("300124.SZ", 60.0, 2.00),
            "HSTECH.HK": _quote("HSTECH.HK", 3621.78, 0.81),
        }
        # Intraday 14:35 (today's NAV not out yet -> latest nav is yesterday 12-23)
        intraday_snap = compute_off_fund_snapshot(
            fund_code="018344",
            name="华夏中证机器人联接",
            market="CN",
            proxy_etf_code="562500.SH",
            position_ratio=None,
            official_nav={"nav_date": "2026-12-23", "unit_nav": 1.0752, "prev_nav": 1.1054, "change_pct": -2.73},
            holdings=holdings_018344,
            underlying_quotes=market_quotes,
            now=datetime(2026, 12, 24, 14, 35, tzinfo=SHANGHAI),
            is_trading_day=True,
        )
        self.assertEqual(intraday_snap["quote_kind"], "HOLDINGS_EST")
        # 5.25 * 0.9095 + 2.0 * (2.53/100) = ~4.825%, strictly lower than naive ETF +5.25%
        self.assertGreater(intraday_snap["change_pct"], 4.7)
        self.assertLess(intraday_snap["change_pct"], 4.95)

        # Evening 21:35 (today's official NAV 12-24 published -> switches to exact OFFICIAL_NAV!)
        evening_snap = compute_off_fund_snapshot(
            fund_code="018344",
            name="华夏中证机器人联接",
            market="CN",
            proxy_etf_code="562500.SH",
            position_ratio=None,
            official_nav={"nav_date": "2026-12-24", "unit_nav": 1.1248, "prev_nav": 1.0752, "change_pct": 4.61},
            holdings=holdings_018344,
            underlying_quotes=market_quotes,
            now=datetime(2026, 12, 24, 21, 35, tzinfo=SHANGHAI),
            is_trading_day=True,
        )
        self.assertEqual(evening_snap["quote_kind"], "OFFICIAL_NAV")
        self.assertEqual(evening_snap["price"], 1.1248)
        self.assertEqual(evening_snap["change_pct"], 4.61)

        # HK QDII fund tracks HK index HSTECH.HK through 16:00 close
        hk_snap = compute_off_fund_snapshot(
            fund_code="013403",
            name="华夏恒生科技联接C",
            market="HK",
            proxy_etf_code="513180.SH",
            position_ratio=0.9439,
            official_nav={"nav_date": "2026-12-23", "unit_nav": 0.5847, "prev_nav": 0.5775, "change_pct": 1.25},
            holdings=None,
            underlying_quotes=market_quotes,
            now=datetime(2026, 12, 24, 15, 30, tzinfo=SHANGHAI),
            is_trading_day=True,
        )
        self.assertEqual(hk_snap["quote_kind"], "HOLDINGS_EST")
        self.assertAlmostEqual(hk_snap["change_pct"], round(0.81 * 0.9439, 4), places=3)

        # 4) Service multi-session phases (15:20 CN closed / HK trading -> 16:10 HK close -> 21:35 official NAV)
        clock_now = datetime(2026, 12, 24, 15, 20, tzinfo=SHANGHAI)
        nav_ready = {"flag": False}

        def fake_nav(code, _now):
            if nav_ready["flag"]:
                return {"fund_code": code, "nav_date": "2026-12-24", "unit_nav": 1.1248, "prev_nav": 1.0752, "change_pct": 4.61, "provider": "eastmoney-nav"}
            return {"fund_code": code, "nav_date": "2026-12-23", "unit_nav": 1.0752, "prev_nav": 1.1054, "change_pct": -2.73, "provider": "eastmoney-nav"}

        def fake_holdings(code, _now):
            return holdings_018344 if code == "018344" else None

        svc = FundService(
            FundDB("sqlite:///:memory:"),
            nav_fetcher=fake_nav,
            holdings_fetcher=fake_holdings,
            asset_lookup=lambda q: [{"asset_type": "HK_STOCK", "name": "腾讯控股", "fund_code": "", "proxy_etf_code": "00700.HK", "proxy_etf_name": "腾讯控股", "share_class": "OTHER", "market": "HK", "confirm_days": 0, "default_hold_days": 0, "position_ratio": None, "badge": "港股 · 16:00收"}],
            clock=lambda: clock_now,
            scheduler_enabled=False,
        )
        # Patch default market fetcher in quotes module so multi-asset pipeline runs offline
        with patch.object(
            svc,
            "quote_fetcher",
            side_effect=lambda syms, _now: {s: market_quotes.get(s, _quote(s, 1.0, 1.0)) for s in syms},
        ):
            svc._uses_custom_quote_fetcher = False
            svc.start()
            try:
                # Can create OFF_FUND with ONLY 6-digit fund_code (no proxy_etf_code required!), A_STOCK & HK_STOCK
                p_id = svc.dashboard()["pools"][2]["pool"]["id"]
                created_off = svc.create_item({"pool_id": p_id, "name": "主动基金", "asset_type": "OFF_FUND", "fund_code": "005827"})
                self.assertEqual(created_off["proxy_etf_code"], "")
                self.assertEqual(created_off["confirm_days"], 1)

                created_hk = svc.create_item({"pool_id": p_id, "name": "腾讯控股", "asset_type": "HK_STOCK", "proxy_etf_code": "00700"})
                self.assertEqual(created_hk["proxy_etf_code"], "00700.HK")
                self.assertEqual(created_hk["market"], "HK")
                self.assertEqual(created_hk["confirm_days"], 0)
                self.assertEqual(created_hk["default_hold_days"], 0)

                tx_hk = svc.add_transaction(created_hk["id"], {"direction": "BUY", "trade_date": "2026-12-24", "amount": 500.0})
                self.assertEqual(tx_hk["confirm_date"], "2026-12-24")
                self.assertEqual(tx_hk["min_hold_days"], 0)

                # At 15:20: CN is CLOSED, HK is TRADING!
                dash_1520 = svc.refresh_quotes()
                self.assertEqual(dash_1520["market_phase"], "CLOSED")
                self.assertEqual(dash_1520["hk_market_phase"], "TRADING")
                self.assertEqual(dash_1520["pools"][0]["pool_phase"], "CLOSED")
                self.assertEqual(dash_1520["pools"][1]["pool_market"], "HK")
                self.assertEqual(dash_1520["pools"][1]["pool_phase"], "TRADING")
                self.assertEqual(dash_1520["pools"][0]["items"][0]["quote"]["quote_kind"], "HOLDINGS_EST")

                # At 16:10: HK closes & scheduled_hk_close_refresh updates HK items cleanly
                clock_now = datetime(2026, 12, 24, 16, 10, tzinfo=SHANGHAI)
                dash_1610 = svc.scheduled_hk_close_refresh()
                self.assertEqual(dash_1610["hk_market_phase"], "CLOSED")
                self.assertEqual(dash_1610["pools"][1]["pool_phase"], "CLOSED")

                # At 21:35: Official NAV published -> scheduled_official_nav_refresh locks in OFFICIAL_NAV (+4.61%)!
                nav_ready["flag"] = True
                clock_now = datetime(2026, 12, 24, 21, 35, tzinfo=SHANGHAI)
                dash_2135 = svc.scheduled_official_nav_refresh()
                hx_item = dash_2135["pools"][0]["items"][0]
                self.assertEqual(hx_item["quote"]["quote_kind"], "OFFICIAL_NAV")
                self.assertEqual(hx_item["quote"]["change_pct"], 4.61)
                self.assertEqual(hx_item["quote"]["price"], 1.1248)
            finally:
                svc.stop()

    def test_calibration_alignment_zero_double_count_and_daily_compounding(self):
        # Reproduce exact 018344 Alipay numbers: 2026-12-24 official NAV 1.0752 -> 1.1248 (+4.6131%)
        day_state = {
            "now": datetime(2026, 12, 24, 23, 15, tzinfo=SHANGHAI),
            "nav": {"fund_code": "018344", "nav_date": "2026-12-24", "unit_nav": 1.1248, "prev_nav": 1.0752, "change_pct": 4.6131, "provider": "eastmoney-nav"},
            "mkt": {"562500.SH": _quote("562500.SH", 0.922, 5.25)},
        }
        holdings_018344 = {
            "fund_code": "018344",
            "total_fund_ratio_pct": 90.95,
            "holdings": [{"code": "562500.SH", "name": "华夏机器人ETF", "ratio": 90.95, "kind": "fund"}],
        }
        svc = FundService(
            FundDB("sqlite:///:memory:"),
            nav_fetcher=lambda code, _now: day_state["nav"] if code == "018344" else None,
            holdings_fetcher=lambda code, _now: holdings_018344 if code == "018344" else None,
            clock=lambda: day_state["now"],
            scheduler_enabled=False,
        )
        with patch.object(
            svc,
            "quote_fetcher",
            side_effect=lambda syms, _now: {s: day_state["mkt"].get(s, _quote(s, 1.0, 0.0)) for s in syms},
        ):
            svc._uses_custom_quote_fetcher = False
            svc.start()
            try:
                hx_id = svc.dashboard()["pools"][0]["items"][0]["id"]
                svc.refresh_quotes(force=True)

                # Step 1: Tonight (2026-12-24 23:15), user calibrates to Alipay (808.38 / +8.38, aligned_to_today=True)
                cal = svc.calibrate_positions(
                    [{"item_id": hx_id, "current_value": 808.38, "cumulative_profit": 8.38}],
                    aligned_to_today=True,
                )
                self.assertEqual(cal["settled_date"], "2026-12-24")
                hx_tonight = cal["dashboard"]["pools"][0]["items"][0]
                self.assertTrue(hx_tonight["settled_today"])
                # Back-calculated today profit matches Alipay exact penny (+35.65) and cumulative does NOT double-count!
                self.assertEqual(hx_tonight["est_today_profit"], 35.65)
                self.assertEqual(hx_tonight["est_cumulative_profit"], 8.38)
                # Pool-level AND dashboard summary-level cumulative profit MUST ALSO NOT double-count!
                self.assertEqual(cal["dashboard"]["pools"][0]["metrics"]["est_cumulative_profit"], 8.38)
                self.assertEqual(cal["dashboard"]["summary"]["total_est_cumulative_profit"], 8.38)
                # Verify explicit today_profit calibration (e.g. A-class day-1 fee) closes item -> pool -> summary 100%
                ef_id = svc.dashboard()["pools"][0]["items"][1]["id"]
                cal2 = svc.calibrate_positions(
                    [
                        {"item_id": hx_id, "current_value": 808.38, "cumulative_profit": 8.38},
                        {"item_id": ef_id, "current_value": 52.86, "cumulative_profit": 2.86, "today_profit": 2.86},
                    ],
                    aligned_to_today=True,
                )
                robot_m = cal2["dashboard"]["pools"][0]["metrics"]
                self.assertEqual(robot_m["current_value"], 861.24)
                self.assertEqual(robot_m["est_today_profit"], 38.51)  # 35.65 + 2.86
                self.assertEqual(robot_m["est_cumulative_profit"], 11.24)  # 8.38 + 2.86
                # Weighted pool_change_pct = 38.51 / (861.24 - 38.51) * 100 = 4.68% (not tiny item's 6.35%!)
                self.assertEqual(robot_m["pool_change_pct"], 4.68)
                # Strict accounting closure across all pools == summary
                s = cal2["dashboard"]["summary"]
                self.assertEqual(s["total_value"], round(sum(p["metrics"]["current_value"] for p in cal2["dashboard"]["pools"]), 2))
                self.assertEqual(s["total_est_today_profit"], round(sum(p["metrics"]["est_today_profit"] for p in cal2["dashboard"]["pools"]), 2))
                self.assertEqual(s["total_est_cumulative_profit"], round(sum(p["metrics"]["est_cumulative_profit"] for p in cal2["dashboard"]["pools"]), 2))
                self.assertEqual(round(s["total_eligible_sell"] + s["total_locked"], 2), s["total_value"])
                # Restore ef_id to 0 before continuing multi-day compounding test on hx_id
                svc.sync_item_position(ef_id, 0.0, 0.0, aligned_to_today=True)

                # Step 2: Tomorrow intraday (2026-12-25 14:35), ETF rises +2.199% -> holdings est = +2.00%
                day_state["now"] = datetime(2026, 12, 25, 14, 35, tzinfo=SHANGHAI)
                day_state["mkt"] = {
                    "562500.SH": {**_quote("562500.SH", 0.942, 2.199), "quote_date": "2026-12-25"}
                }
                # User also buys +400 on 2026-12-25 (confirms 12-28): must NOT earn 12-25's return!
                svc.add_transaction(hx_id, {"direction": "BUY", "trade_date": "2026-12-25", "amount": 400.0})
                dash_d2_intraday = svc.refresh_quotes(force=True)
                hx_d2_mid = dash_d2_intraday["pools"][0]["items"][0]
                self.assertFalse(hx_d2_mid["settled_today"])
                self.assertEqual(hx_d2_mid["current_value"], 1208.38)  # 808.38 + 400 buy
                # Earning base is 808.38 (excludes today's 400 buy): 808.38 * 2.00% = +16.17
                self.assertAlmostEqual(hx_d2_mid["est_today_profit"], 16.17, delta=0.05)
                self.assertAlmostEqual(hx_d2_mid["est_cumulative_profit"], 8.38 + hx_d2_mid["est_today_profit"], places=2)

                # Step 3: Tomorrow evening (2026-12-25 21:35), Official NAV publishes (+2.00%) -> auto-compounds!
                day_state["now"] = datetime(2026, 12, 25, 21, 35, tzinfo=SHANGHAI)
                day_state["nav"] = {
                    "fund_code": "018344",
                    "nav_date": "2026-12-25",
                    "unit_nav": 1.1473,
                    "prev_nav": 1.1248,
                    "change_pct": 2.0,
                    "provider": "eastmoney-nav",
                }
                dash_d2_night = svc.scheduled_official_nav_refresh()
                hx_d2_end = dash_d2_night["pools"][0]["items"][0]
                self.assertEqual(hx_d2_end["settled_date"], "2026-12-25")
                self.assertTrue(hx_d2_end["settled_today"])
                # 808.38 * 2% = +16.17 -> current_value = 1208.38 + 16.17 = 1224.55; cumulative = 8.38 + 16.17 = 24.55
                self.assertEqual(hx_d2_end["current_value"], 1224.55)
                self.assertEqual(hx_d2_end["cumulative_profit"], 24.55)
                self.assertEqual(hx_d2_end["est_cumulative_profit"], 24.55)

                # Idempotency: running 22:35 refresh a second time MUST NOT compound twice!
                day_state["now"] = datetime(2026, 12, 25, 22, 35, tzinfo=SHANGHAI)
                dash_d2_again = svc.scheduled_official_nav_refresh()
                self.assertEqual(dash_d2_again["pools"][0]["items"][0]["current_value"], 1224.55)
                self.assertEqual(dash_d2_again["pools"][0]["items"][0]["cumulative_profit"], 24.55)

                # Step 4: Next trading day Monday 2026-12-28 (+1.00% official NAV):
                # Now BOTH previous 824.55 AND 12-25's 400 buy (confirmed 12-28) earn +1.00% on 1224.55!
                day_state["now"] = datetime(2026, 12, 28, 21, 35, tzinfo=SHANGHAI)
                day_state["nav"] = {
                    "fund_code": "018344",
                    "nav_date": "2026-12-28",
                    "unit_nav": 1.1588,
                    "prev_nav": 1.1473,
                    "change_pct": 1.0,
                    "provider": "eastmoney-nav",
                }
                dash_d3 = svc.scheduled_official_nav_refresh()
                hx_d3 = dash_d3["pools"][0]["items"][0]
                self.assertEqual(hx_d3["settled_date"], "2026-12-28")
                # 1224.55 * 1% = +12.25 -> 1236.80, cumulative = 24.55 + 12.25 = 36.80!
                self.assertEqual(hx_d3["current_value"], 1236.80)
                self.assertEqual(hx_d3["cumulative_profit"], 36.80)
            finally:
                svc.stop()

    def test_parallel_refresh_empty_holdings_cache_and_pool_crud_dashboard(self) -> None:
        """Parallel off-fund refresh avoids SQLite lock issues, caches empty QDII holdings for 1 day,
        and pool rename/delete & single-item sync return fresh dashboards in a single round-trip."""
        now_dt = datetime(2026, 12, 25, 14, 0, tzinfo=SHANGHAI)
        holdings_calls: dict[str, int] = {}

        def fake_nav(code: str, _now: datetime) -> dict:
            return {
                "fund_code": code,
                "nav_date": "2026-12-24",
                "unit_nav": 1.5,
                "prev_nav": 1.48,
                "change_pct": 1.35,
                "provider": "eastmoney-nav",
            }

        def fake_holdings(code: str, _now: datetime) -> dict | None:
            holdings_calls[code] = holdings_calls.get(code, 0) + 1
            if code == "017436":
                return None  # QDII US equity fund with no domestic holdings
            return {
                "fund_code": code,
                "total_fund_ratio_pct": 92.0,
                "holdings": [{"code": "562500.SH", "name": "机器人ETF", "ratio": 92.0, "kind": "fund"}],
                "fetched_at": now_dt.isoformat(timespec="seconds"),
            }

        with TemporaryDirectory() as tmp:
            stock_path = Path(tmp) / "stock.db"
            fund_path = Path(tmp) / "fund.db"

            def make_svc() -> FundService:
                s = FundService(
                    FundDB(f"sqlite:///{fund_path}"),
                    nav_fetcher=fake_nav,
                    holdings_fetcher=fake_holdings,
                    clock=lambda: now_dt,
                    scheduler_enabled=False,
                )
                s._uses_custom_quote_fetcher = False
                return s

            app = create_app(
                f"sqlite:///{stock_path}",
                self.hash,
                IdleScanner,
                fund_service_factory=make_svc,
            )
            with TestClient(app) as client:
                svc = app.state.fund_service
                with patch.object(
                    svc,
                    "quote_fetcher",
                    side_effect=lambda syms, _now: {s: _quote(s, 1.0, 2.0) for s in syms},
                ):
                    reg = client.post(
                        "/api/v1/funds/auth/register",
                        json={"phone": "13900001234", "password": "pass", "nickname": "测试", "template": "blank"},
                    )
                    self.assertEqual(reg.status_code, 201)
                    hdr = {"Authorization": f"Bearer {reg.json()['data']['access_token']}"}

                    # Create two pools and verify response returns fresh dashboard directly
                    p1 = client.post("/api/v1/funds/pools", headers=hdr, json={"name": "黄金", "total_budget": 2000})
                    self.assertEqual(p1.status_code, 201)
                    p1_id = p1.json()["data"]["id"]
                    self.assertEqual(len(p1.json()["data"]["dashboard"]["pools"]), 1)

                    p2 = client.post("/api/v1/funds/pools", headers=hdr, json={"name": "美股", "total_budget": 1250})
                    self.assertEqual(p2.status_code, 201)
                    p2_id = p2.json()["data"]["id"]
                    self.assertEqual(len(p2.json()["data"]["dashboard"]["pools"]), 2)

                    # Add 2 off-exchange funds (one normal + one empty-holdings QDII) + 1 transaction
                    it1 = client.post(
                        "/api/v1/funds/items",
                        headers=hdr,
                        json={"pool_id": p1_id, "name": "机器人联接", "asset_type": "OFF_FUND", "fund_code": "018345"},
                    )
                    self.assertEqual(it1.status_code, 201)
                    it1_id = it1.json()["data"]["id"]
                    it2 = client.post(
                        "/api/v1/funds/items",
                        headers=hdr,
                        json={"pool_id": p2_id, "name": "纳斯达克联接", "asset_type": "OFF_FUND", "fund_code": "017436", "market": "HK"},
                    )
                    self.assertEqual(it2.status_code, 201)
                    tx = client.post(
                        f"/api/v1/funds/items/{it1_id}/transactions",
                        headers=hdr,
                        json={"direction": "BUY", "trade_date": "2026-12-20", "amount": 500},
                    )
                    self.assertEqual(tx.status_code, 201)

                    # Refresh TWICE with force=True -> parallel fetch runs cleanly & empty holdings 017436 is cached!
                    r1 = client.post("/api/v1/funds/refresh", headers=hdr)
                    self.assertEqual(r1.status_code, 200)
                    r2 = client.post("/api/v1/funds/refresh", headers=hdr)
                    self.assertEqual(r2.status_code, 200)
                    self.assertEqual(holdings_calls.get("018345"), 1)
                    self.assertEqual(holdings_calls.get("017436"), 1)

                    # Single-item sync returns fresh dashboard in 1 round-trip
                    sy = client.post(
                        f"/api/v1/funds/items/{it1_id}/sync",
                        headers=hdr,
                        json={"current_value": 1234.56, "cumulative_profit": -304.07, "aligned_to_today": True},
                    )
                    self.assertEqual(sy.status_code, 200)
                    self.assertIn("dashboard", sy.json()["data"])
                    self.assertEqual(sy.json()["data"]["dashboard"]["summary"]["total_value"], 1234.56)

                    # Rename pool with non-100 budget -> returns updated dashboard directly
                    ren = client.patch(
                        f"/api/v1/funds/pools/{p2_id}",
                        headers=hdr,
                        json={"name": "美股科技", "total_budget": 1250.5},
                    )
                    self.assertEqual(ren.status_code, 200)
                    names = [p["pool"]["name"] for p in ren.json()["data"]["dashboard"]["pools"]]
                    self.assertIn("美股科技", names)

                    # Delete pool WITH child items & transactions -> cascades cleanly & returns updated dashboard
                    dl = client.delete(f"/api/v1/funds/pools/{p1_id}", headers=hdr)
                    self.assertEqual(dl.status_code, 200)
                    rem_ids = [p["pool"]["id"] for p in dl.json()["data"]["dashboard"]["pools"]]
                    self.assertEqual(rem_ids, [p2_id])

    def test_sip_auto_bookkeeping_overseas_holidays_and_pause_resume(self) -> None:
        """Recurring SIP honors CN + US/HK overseas holidays (Christmas, Thanksgiving, Good Friday,
        observed July 4), keeps today's new SIP out of today's return, is strictly idempotent,
        never back-fills paused weeks on resume, and enforces multi-tenant isolation."""
        from backend.app.funds.engine import (
            compute_next_sip_date,
            is_market_sip_day,
            market_holiday_reason,
        )

        # 1. Overseas holiday calendar checks (2026-12-25 Christmas Day!)
        xmas = date(2026, 12, 25)
        self.assertTrue(is_market_sip_day(xmas, "CN"))
        self.assertFalse(is_market_sip_day(xmas, "HK"))
        self.assertFalse(is_market_sip_day(xmas, "US"))
        self.assertEqual(market_holiday_reason(xmas, "HK"), "港股休市（圣诞节）")
        self.assertEqual(market_holiday_reason(xmas, "US"), "美股休市（圣诞节）")
        # Weekly Friday SIP starting on Christmas Day -> CN runs 12-25, US/HK defer to Monday 12-28
        self.assertEqual(compute_next_sip_date("WEEKLY", xmas, weekday=5, market="CN"), date(2026, 12, 25))
        self.assertEqual(compute_next_sip_date("WEEKLY", xmas, weekday=5, market="HK"), date(2026, 12, 28))
        self.assertEqual(compute_next_sip_date("WEEKLY", xmas, weekday=5, market="US"), date(2026, 12, 28))
        # US Thanksgiving (2026-11-26 Thu) & observed Independence Day (2026-07-03 Fri) & Good Friday (2026-04-03)
        self.assertEqual(market_holiday_reason(date(2026, 11, 26), "US"), "美股休市（感恩节）")
        self.assertEqual(compute_next_sip_date("WEEKLY", date(2026, 11, 26), weekday=4, market="US"), date(2026, 11, 27))
        self.assertEqual(market_holiday_reason(date(2026, 7, 3), "US"), "美股休市（独立日）")
        self.assertEqual(market_holiday_reason(date(2026, 4, 3), "HK"), "港股休市（耶稣受难日）")
        self.assertEqual(market_holiday_reason(date(2026, 4, 3), "US"), "美股休市（耶稣受难日）")
        # Monthly day_of_month=31 in Feb 2026 clamps to Feb 28 (Sat) -> defers to Mon 2026-03-02
        self.assertEqual(compute_next_sip_date("MONTHLY", date(2026, 2, 1), day_of_month=31, market="CN"), date(2026, 3, 2))

        # 2. Full API + scheduler E2E on Christmas Day (2026-12-25 10:00)
        clock_box = {"now": datetime(2026, 12, 25, 10, 0, tzinfo=SHANGHAI)}

        with TemporaryDirectory() as tmp:
            stock_path = Path(tmp) / "stock.db"
            fund_path = Path(tmp) / "fund.db"

            def make_svc() -> FundService:
                return FundService(
                    FundDB(f"sqlite:///{fund_path}"),
                    quote_fetcher=lambda syms, _now: {s: _quote(s, 1.0, 2.0) for s in syms},
                    clock=lambda: clock_box["now"],
                    scheduler_enabled=False,
                )

            app = create_app(
                f"sqlite:///{stock_path}",
                self.hash,
                IdleScanner,
                fund_service_factory=make_svc,
            )
            with TestClient(app) as client:
                reg_a = client.post(
                    "/api/v1/funds/auth/register",
                    json={"phone": "13911112222", "password": "pass", "nickname": "A", "template": "blank"},
                )
                hdr_a = {"Authorization": f"Bearer {reg_a.json()['data']['access_token']}"}
                reg_b = client.post(
                    "/api/v1/funds/auth/register",
                    json={"phone": "13911113333", "password": "pass", "nickname": "B", "template": "blank"},
                )
                hdr_b = {"Authorization": f"Bearer {reg_b.json()['data']['access_token']}"}

                pool_res = client.post("/api/v1/funds/pools", headers=hdr_a, json={"name": "定投池", "total_budget": 10000})
                pool_id = pool_res.json()["data"]["id"]

                # CN fund + US Nasdaq QDII fund (auto-inferred market='US', confirm_days=2)
                cn_item = client.post(
                    "/api/v1/funds/items",
                    headers=hdr_a,
                    json={"pool_id": pool_id, "name": "易方达黄金联接C", "asset_type": "OFF_FUND", "fund_code": "002611", "current_value": 1000},
                ).json()["data"]
                us_item = client.post(
                    "/api/v1/funds/items",
                    headers=hdr_a,
                    json={"pool_id": pool_id, "name": "广发纳斯达克100ETF联接(QDII)A", "asset_type": "OFF_FUND", "fund_code": "270042", "current_value": 2000},
                ).json()["data"]
                self.assertEqual(cn_item["market"], "CN")
                self.assertEqual(us_item["market"], "US")
                self.assertEqual(us_item["confirm_days"], 2)

                # Create DAILY SIP ¥100 on CN fund starting 2026-12-25 -> runs IMMEDIATELY on 12-25!
                sip_cn = client.post(
                    "/api/v1/funds/sips",
                    headers=hdr_a,
                    json={"fund_item_id": cn_item["id"], "amount": 100, "frequency": "DAILY", "start_date": "2026-12-25"},
                )
                self.assertEqual(sip_cn.status_code, 201)
                scn_data = sip_cn.json()["data"]
                self.assertEqual(scn_data["total_runs"], 1)
                self.assertEqual(scn_data["last_run_date"], "2026-12-25")
                self.assertEqual(scn_data["next_run_date"], "2026-12-28")
                cn_view = scn_data["dashboard"]["pools"][0]["items"][0]
                self.assertEqual(cn_view["current_value"], 1100.0)
                self.assertEqual(len(cn_view["transactions"]), 1)
                self.assertEqual(cn_view["transactions"][0]["trade_date"], "2026-12-25")
                self.assertEqual(cn_view["transactions"][0]["confirm_date"], "2026-12-28")

                # Create DAILY SIP ¥200 on US QDII fund starting 2026-12-25 (Christmas!) -> MUST DEFER to 12-28!
                sip_us = client.post(
                    "/api/v1/funds/sips",
                    headers=hdr_a,
                    json={"fund_item_id": us_item["id"], "amount": 200, "frequency": "DAILY", "start_date": "2026-12-25"},
                )
                self.assertEqual(sip_us.status_code, 201)
                sus_data = sip_us.json()["data"]
                self.assertEqual(sus_data["total_runs"], 0)
                self.assertEqual(sus_data["next_run_date"], "2026-12-28")
                us_view = sus_data["dashboard"]["pools"][0]["items"][1]
                self.assertEqual(us_view["current_value"], 2000.0)
                self.assertEqual(us_view["market_holiday"], "美股休市（圣诞节）")

                # Tenant isolation: User B cannot patch or delete User A's SIP plan
                self.assertEqual(
                    client.patch(f"/api/v1/funds/sips/{scn_data['id']}", headers=hdr_b, json={"amount": 999}).status_code,
                    404,
                )
                self.assertEqual(
                    client.delete(f"/api/v1/funds/sips/{scn_data['id']}", headers=hdr_b).status_code,
                    404,
                )

                # Advance clock to Monday 2026-12-28 09:35 -> BOTH CN (+100) and US (+200) run ONCE (idempotent)!
                clock_box["now"] = datetime(2026, 12, 28, 9, 35, tzinfo=SHANGHAI)
                d1 = client.get("/api/v1/funds/dashboard", headers=hdr_a).json()["data"]
                d2 = client.get("/api/v1/funds/dashboard", headers=hdr_a).json()["data"]
                self.assertEqual(d1["pools"][0]["items"][0]["current_value"], 1200.0)  # 1000 + 100 + 100
                self.assertEqual(d1["pools"][0]["items"][1]["current_value"], 2200.0)  # 2000 + 200
                self.assertEqual(d2["pools"][0]["items"][0]["current_value"], 1200.0)  # idempotent!
                self.assertEqual(d2["pools"][0]["items"][1]["current_value"], 2200.0)

                # Pause CN SIP, fast-forward 2 weeks to 2027-01-12, then resume -> must NOT back-fill paused days!
                p_off = client.patch(f"/api/v1/funds/sips/{scn_data['id']}", headers=hdr_a, json={"enabled": False})
                self.assertEqual(p_off.status_code, 200)
                clock_box["now"] = datetime(2027, 1, 12, 15, 10, tzinfo=SHANGHAI)
                p_on = client.patch(f"/api/v1/funds/sips/{scn_data['id']}", headers=hdr_a, json={"enabled": True})
                self.assertEqual(p_on.status_code, 200)
                self.assertEqual(p_on.json()["data"]["total_runs"], 2)  # still 2, zero back-fill!
                self.assertEqual(p_on.json()["data"]["next_run_date"], "2027-01-13")

                # Deleting SIP plan removes the plan but preserves historical BUY transactions
                del_res = client.delete(f"/api/v1/funds/sips/{scn_data['id']}", headers=hdr_a)
                self.assertEqual(del_res.status_code, 200)
                self.assertEqual(len(del_res.json()["data"]["dashboard"]["sip_plans"]), 1)
                self.assertEqual(len(del_res.json()["data"]["dashboard"]["pools"][0]["items"][0]["transactions"]), 2)

    def test_report_rounding_boundary_overseas_holiday_and_compact_color_format(self) -> None:
        """-2.996% rounds to -3.00% and triggers BUY_DIP consistently; HK/US Christmas holiday
        reports HOLIDAY with 0.00 today profit; compact color report includes today P&L & SIP line."""
        # 1. Rounding consistency: -2.996% displays as -3.00% and cleanly triggers >= 3% dip buy
        pool_cn = PoolConfig(id=1, slug="robot", name="机器人方向", total_budget=4000.0)
        item_cn = _make_item(1, 1, "易方达机器人C", "159530.SZ", 800.0, 10.0)
        item_cn.fund_code = "020973"
        q_cn = {
            "020973.OF": {
                "etf_code": "020973.OF",
                "name": "易方达机器人C",
                "price": 1.341,
                "prev_close": 1.382,
                "change_pct": -2.996,
                "quote_date": "2026-12-25",
                "quote_kind": "HOLDINGS_EST",
                "detail": "持仓穿透 95%",
                "provider": "holdings-etf",
                "fetched_at": "2026-12-25T14:35:00+08:00",
                "error": None,
            }
        }
        ev_cn = evaluate_pool(pool_cn, [(item_cn, [])], q_cn, date(2026, 12, 25))
        self.assertEqual(ev_cn["decision"]["action"], "BUY_DIP")
        self.assertTrue(ev_cn["decision"]["has_action"])

        # 2. Overseas Christmas Day (2026-12-25) on HK pool -> HOLIDAY, 0.00 today P&L (not stale +0.76%)
        pool_hk = PoolConfig(id=2, slug="hstech", name="恒生科技方向", total_budget=2000.0)
        item_hk = _make_item(2, 2, "华夏恒生科技联接", "513180.SH", 500.0, 20.0)
        item_hk.market = "HK"
        item_hk.fund_code = "013402"
        q_hk = {
            "013402.OF": {
                "etf_code": "013402.OF",
                "name": "华夏恒生科技联接",
                "price": 0.603,
                "prev_close": 0.598,
                "change_pct": 0.76,
                "quote_date": "2026-12-24",
                "quote_kind": "OFFICIAL_NAV",
                "detail": "港股休市（圣诞节） · 上日净值 12-24",
                "provider": "eastmoney-nav",
                "fetched_at": "2026-12-25T14:35:00+08:00",
                "error": None,
            }
        }
        ev_hk = evaluate_pool(pool_hk, [(item_hk, [])], q_hk, date(2026, 12, 25))
        self.assertEqual(ev_hk["decision"]["action"], "HOLIDAY")
        self.assertFalse(ev_hk["decision"]["has_action"])
        self.assertEqual(ev_hk["metrics"]["est_today_profit"], 0.0)
        self.assertIsNone(ev_hk["metrics"]["pool_change_pct"])

        # 3. Mobile-rich report: 3-col table, zero fullwidth pipes/backtick pills/double bullets,
        # hard line breaks ("  \n"), A/C sibling disambiguation, unlock countdown, holiday, SIP
        item_cn_a = _make_item(10, 1, "华夏中证机器人联接", "562500.SH", 400.0, 5.0)
        item_cn_a.share_class = "A"
        item_cn_c = _make_item(11, 1, "华夏中证机器人联接", "562500.SH", 400.0, 5.0)
        item_cn_c.share_class = "C"
        q_sib = {
            "562500.SH": {
                "etf_code": "562500.SH",
                "name": "机器人ETF",
                "price": 1.0,
                "prev_close": 1.03,
                "change_pct": -3.0,
                "quote_date": "2026-12-25",
                "quote_kind": "HOLDINGS_EST",
                "detail": "持仓穿透 95%",
                "provider": "holdings-etf",
                "fetched_at": "2026-12-25T14:35:00+08:00",
                "error": None,
            }
        }
        tx_locked = _make_tx(99, 10, "BUY", "2026-12-24", "2026-12-25", 400.0, min_hold_days=7)
        ev_sib = evaluate_pool(pool_cn, [(item_cn_a, [tx_locked]), (item_cn_c, [])], q_sib, date(2026, 12, 25))
        title, body, has_action = format_daily_report(
            [ev_sib, ev_hk],
            datetime(2026, 12, 25, 14, 35, tzinfo=SHANGHAI),
            today_sips=[{"item_name": "广发纳斯达克100ETF联接人民币(QDII)A", "amount": 100.0}],
        )
        self.assertTrue(has_action)
        self.assertIn("机器人", title)
        self.assertIn("今日", title)
        self.assertIn("| 方向 | 涨跌 | 结论 |", body)
        self.assertIn("-3.00%", body)
        self.assertIn("华夏机器人A", body)
        self.assertIn("华夏机器人C", body)
        self.assertIn("今日定投", body)
        self.assertIn("广发纳指100A", body)
        self.assertIn("港股休市（圣诞节）", body)
        self.assertIn("最快剩", body)
        self.assertIn("  \n", body)  # genuine ServerChan Markdown hard line breaks
        self.assertNotIn("｜", body)  # zero noisy fullwidth pipes
        self.assertNotIn("`", body)  # zero gray inline-code boxes
        self.assertNotIn("- 🟢", body)  # zero double-bullet collision
        self.assertNotIn("穿透", body)
        self.assertNotIn("昨收", body)


class FundGlobalPresetTest(unittest.TestCase):
    def test_77_let_run_preset_and_apply_to_all_pools_endpoint(self):
        import tempfile
        from fastapi.testclient import TestClient
        from backend.app.main import create_app

        with tempfile.TemporaryDirectory() as td:
            app = create_app(
                database_url=f"sqlite:///{td}/stock.db",
                fund_database_url=f"sqlite:///{td}/fund.db",
            )
            with TestClient(app) as client:
                reg = client.post(
                    "/api/v1/funds/auth/register",
                    json={"phone": "13911112222", "password": "pass1234", "nickname": "测试", "template": "77"},
                )
                self.assertEqual(reg.status_code, 201)
                token = reg.json()["data"]["access_token"]
                hdrs = {"Authorization": f"Bearer {token}"}

                # Presets include 77_let_run with min sell tier >= 4%
                p_resp = client.get("/api/v1/funds/presets", headers=hdrs)
                self.assertEqual(p_resp.status_code, 200)
                presets = p_resp.json()["data"]
                self.assertIn("77_let_run", presets)
                min_sell = min(t["rise_gte"] for t in presets["77_let_run"]["sell_tiers"])
                self.assertEqual(min_sell, 4.0)

                # Create a second pool with custom budget to confirm budget is preserved
                c_resp = client.post(
                    "/api/v1/funds/pools",
                    headers=hdrs,
                    json={"name": "机器人测试", "total_budget": 4000.0},
                )
                self.assertEqual(c_resp.status_code, 201)

                # Apply 77_let_run across all pools owned by this user
                ap = client.post(
                    "/api/v1/funds/pools/apply-preset",
                    headers=hdrs,
                    json={"preset": "77_let_run"},
                )
                self.assertEqual(ap.status_code, 200)
                self.assertGreaterEqual(ap.json()["data"]["updated_count"], 2)

                # Verify dashboard reflects 77_let_run rules while preserving custom 4000 budget
                dash = client.get("/api/v1/funds/dashboard", headers=hdrs).json()["data"]
                for p in dash["pools"]:
                    self.assertEqual(p["pool"]["rules"]["preset"], "77_let_run")
                    self.assertEqual(min(t["rise_gte"] for t in p["pool"]["rules"]["sell_tiers"]), 4.0)
                robot = next(p for p in dash["pools"] if p["pool"]["name"] == "机器人测试")
                self.assertEqual(robot["pool"]["total_budget"], 4000.0)

                # Switch to deep_swing_25 (buy >= 4%, zero daily small sells, 25% clear)
                ap2 = client.post(
                    "/api/v1/funds/pools/apply-preset",
                    headers=hdrs,
                    json={"preset": "deep_swing_25"},
                )
                self.assertEqual(ap2.status_code, 200)
                dash2 = client.get("/api/v1/funds/dashboard", headers=hdrs).json()["data"]
                for p in dash2["pools"]:
                    self.assertEqual(p["pool"]["rules"]["preset"], "deep_swing_25")
                    self.assertEqual(p["pool"]["rules"]["sell_tiers"], [])
                    self.assertEqual(min(t["drop_gte"] for t in p["pool"]["rules"]["buy_tiers"]), 4.0)

                # Register directly with deep_swing_25 template
                reg2 = client.post(
                    "/api/v1/funds/auth/register",
                    json={"phone": "13911113333", "password": "pass1234", "nickname": "波段", "template": "deep_swing_25"},
                )
                self.assertEqual(reg2.status_code, 201)

    def test_deep_swing_25_live_evaluation_no_999_copy(self):
        from backend.app.funds.db import RULE_PRESETS

        pool = PoolConfig(
            id=1,
            slug="robot",
            name="机器人",
            total_budget=4000.0,
            rules=RULE_PRESETS["deep_swing_25"],
        )
        item = _make_item(1, 1, "易方达机器人C", "159530.SZ", 2000.0, 100.0)
        tx = _make_tx(1, 1, "BUY", "2026-12-01", "2026-12-02", 2000.0, min_hold_days=7)

        # -3.2%: does NOT trigger buy (threshold is -4%)
        q_m32 = {"159530.SZ": _quote("159530.SZ", 1.0, -3.2)}
        ev_m32 = evaluate_pool(pool, [(item, [tx])], q_m32, date(2026, 12, 25))
        self.assertEqual(ev_m32["decision"]["action"], "WATCH_DIP")
        self.assertFalse(ev_m32["decision"]["has_action"])
        self.assertIn("-4%", ev_m32["decision"]["headline"])

        # -4.2%: triggers BUY_DIP +1 layer (400 RMB)
        q_m42 = {"159530.SZ": _quote("159530.SZ", 1.0, -4.2)}
        ev_m42 = evaluate_pool(pool, [(item, [tx])], q_m42, date(2026, 12, 25))
        self.assertEqual(ev_m42["decision"]["action"], "BUY_DIP")
        self.assertEqual(ev_m42["decision"]["suggested_min_amount"], 400.0)

        # +5.5%: zero daily small sells -> SLEEP with clean copy (never "< +999%")
        q_p55 = {"159530.SZ": _quote("159530.SZ", 1.0, 5.5)}
        ev_p55 = evaluate_pool(pool, [(item, [tx])], q_p55, date(2026, 12, 25))
        self.assertEqual(ev_p55["decision"]["action"], "SLEEP")
        self.assertFalse(ev_p55["decision"]["has_action"])
        self.assertNotIn("999", ev_p55["decision"]["headline"])
        self.assertNotIn("999", ev_p55["decision"]["detail"])
        self.assertIn("不小卖", ev_p55["decision"]["headline"])

        # Cumulative profit reaches 25% of 4000 (1000 RMB) -> TAKE_PROFIT_25 clears to 1 base layer
        item_rich = _make_item(1, 1, "易方达机器人C", "159530.SZ", 3000.0, 1020.0)
        ev_tp = evaluate_pool(pool, [(item_rich, [tx])], q_p55, date(2026, 12, 25))
        self.assertEqual(ev_tp["decision"]["action"], "TAKE_PROFIT_25")
        self.assertTrue(ev_tp["decision"]["has_action"])


class FundSipPurchaseGateTest(unittest.TestCase):
    def test_qdii_suspension_and_limit_auto_skip_plus_manual_skip_undo_and_report(self):
        import tempfile
        from fastapi.testclient import TestClient
        from backend.app.main import create_app

        # 2026-12-28 Monday 10:00 (both CN & US markets open)
        clock_box = {"now": datetime(2026, 12, 28, 10, 0, tzinfo=SHANGHAI)}
        status_book = {
            "161130": {"fund_code": "161130", "ok": True, "sgzt": "暂停申购", "sip_open": False, "daily_limit": 10.0},
            "270042": {"fund_code": "270042", "ok": True, "sgzt": "限大额", "sip_open": True, "daily_limit": 5.0},
            "017436": {"fund_code": "017436", "ok": True, "sgzt": "限大额", "sip_open": True, "daily_limit": 200.0},
            "012620": {"fund_code": "012620", "ok": False, "sgzt": "", "sip_open": True, "daily_limit": None},
        }
        fetch_calls: list[list[str]] = []

        def fake_status_fetcher(codes):
            fetch_calls.append(sorted(codes))
            return {c: status_book[c] for c in codes if c in status_book}

        with tempfile.TemporaryDirectory() as td:
            stock_path = Path(td) / "stock.db"
            fund_path = Path(td) / "fund.db"

            def make_svc() -> FundService:
                return FundService(
                    FundDB(f"sqlite:///{fund_path}"),
                    quote_fetcher=lambda syms, _now: {s: _quote(s, 1.0, 1.0) for s in syms},
                    purchase_status_fetcher=fake_status_fetcher,
                    clock=lambda: clock_box["now"],
                    scheduler_enabled=False,
                )

            app = create_app(
                f"sqlite:///{stock_path}",
                PasswordHasher().hash("adminpass"),
                IdleScanner,
                fund_service_factory=make_svc,
            )
            with TestClient(app) as client:
                reg_a = client.post(
                    "/api/v1/funds/auth/register",
                    json={"phone": "13922223333", "password": "pass1234", "nickname": "纳指测试", "template": "blank"},
                )
                hdr_a = {"Authorization": f"Bearer {reg_a.json()['data']['access_token']}"}
                reg_b = client.post(
                    "/api/v1/funds/auth/register",
                    json={"phone": "13922224444", "password": "pass1234", "nickname": "租户B", "template": "blank"},
                )
                hdr_b = {"Authorization": f"Bearer {reg_b.json()['data']['access_token']}"}

                pool_id = client.post(
                    "/api/v1/funds/pools", headers=hdr_a, json={"name": "纳指池", "total_budget": 10000}
                ).json()["data"]["id"]

                def add_fund(name, code, val=1000.0):
                    return client.post(
                        "/api/v1/funds/items",
                        headers=hdr_a,
                        json={
                            "pool_id": pool_id,
                            "name": name,
                            "asset_type": "OFF_FUND",
                            "fund_code": code,
                            "current_value": val,
                        },
                    ).json()["data"]["id"]

                id_susp = add_fund("易方达纳斯达克100(QDII-LOF)A", "161130")
                id_lim = add_fund("广发纳指100ETF联接(QDII)A", "270042")
                id_ok = add_fund("华宝纳斯达克精选(QDII)A", "017436")
                id_err = add_fund("嘉实中证软件服务C", "012620")

                # 1. Suspended fund (161130) -> auto-skipped, value unchanged, next_run_date moves to next day
                s_susp = client.post(
                    "/api/v1/funds/sips",
                    headers=hdr_a,
                    json={"fund_item_id": id_susp, "amount": 100, "frequency": "DAILY", "start_date": "2026-12-28"},
                ).json()["data"]
                self.assertEqual(s_susp["total_runs"], 0)
                self.assertEqual(s_susp["last_skip_date"], "2026-12-28")
                self.assertIn("暂停申购", s_susp["last_skip_reason"])
                self.assertEqual(s_susp["next_run_date"], "2026-12-29")
                self.assertFalse(s_susp["can_undo_last"])

                # 2. Daily limit ¥5 < SIP ¥100 (270042) -> auto-skipped with exact limit message
                s_lim = client.post(
                    "/api/v1/funds/sips",
                    headers=hdr_a,
                    json={"fund_item_id": id_lim, "amount": 100, "frequency": "DAILY", "start_date": "2026-12-28"},
                ).json()["data"]
                self.assertEqual(s_lim["total_runs"], 0)
                self.assertEqual(s_lim["last_skip_date"], "2026-12-28")
                self.assertIn("限购 ¥5", s_lim["last_skip_reason"])
                self.assertEqual(s_lim["next_run_date"], "2026-12-29")

                # 3. Daily limit ¥200 >= SIP ¥100 (017436) -> executes cleanly!
                s_ok = client.post(
                    "/api/v1/funds/sips",
                    headers=hdr_a,
                    json={"fund_item_id": id_ok, "amount": 100, "frequency": "DAILY", "start_date": "2026-12-28"},
                ).json()["data"]
                self.assertEqual(s_ok["total_runs"], 1)
                self.assertEqual(s_ok["last_run_date"], "2026-12-28")
                self.assertTrue(s_ok["can_undo_last"])
                self.assertEqual(s_ok["next_run_date"], "2026-12-29")

                # 4. Upstream unavailable (012620 ok=False) -> conservative fallback executes normally
                s_err = client.post(
                    "/api/v1/funds/sips",
                    headers=hdr_a,
                    json={"fund_item_id": id_err, "amount": 50, "frequency": "DAILY", "start_date": "2026-12-28"},
                ).json()["data"]
                self.assertEqual(s_err["total_runs"], 1)

                # Verify holding values on dashboard + idempotency (second call does not re-fetch or double-book)
                calls_before = len(fetch_calls)
                dash = client.get("/api/v1/funds/dashboard", headers=hdr_a).json()["data"]
                self.assertEqual(len(fetch_calls), calls_before)
                by_id = {it["id"]: it for it in dash["pools"][0]["items"]}
                self.assertEqual(by_id[id_susp]["current_value"], 1000.0)
                self.assertEqual(by_id[id_lim]["current_value"], 1000.0)
                self.assertEqual(by_id[id_ok]["current_value"], 1100.0)
                self.assertEqual(by_id[id_err]["current_value"], 1050.0)

                # Verify daily report includes both executed SIP and skipped QDII SIP lines
                rep = client.post("/api/v1/funds/report/send", headers=hdr_a).json()["data"]["report"]
                self.assertIn("今日定投", rep["body"])
                self.assertIn("定投跳过", rep["body"])
                self.assertIn("暂停申购", rep["body"])
                self.assertIn("限购 ¥5", rep["body"])

                # 5. Tenant isolation on manual skip-next & undo-last
                self.assertEqual(client.post(f"/api/v1/funds/sips/{s_ok['id']}/skip-next", headers=hdr_b).status_code, 404)
                self.assertEqual(client.post(f"/api/v1/funds/sips/{s_ok['id']}/undo-last", headers=hdr_b).status_code, 404)

                # 6. Manual undo-last on 017436 -> deducts ¥100, removes tx, does NOT re-book on next dashboard load
                undo_res = client.post(f"/api/v1/funds/sips/{s_ok['id']}/undo-last", headers=hdr_a)
                self.assertEqual(undo_res.status_code, 200)
                ud = undo_res.json()["data"]
                self.assertEqual(ud["undone_date"], "2026-12-28")
                self.assertEqual(ud["undone_amount"], 100.0)
                self.assertEqual(ud["total_runs"], 0)
                self.assertFalse(ud["can_undo_last"])
                self.assertIn("已手动撤销", ud["last_skip_reason"])
                by_id_after = {it["id"]: it for it in ud["dashboard"]["pools"][0]["items"]}
                self.assertEqual(by_id_after[id_ok]["current_value"], 1000.0)
                self.assertEqual(len(by_id_after[id_ok]["transactions"]), 0)

                # 7. Manual skip-next on 017436 -> advances next_run_date from 12-29 to 12-30
                skip_res = client.post(f"/api/v1/funds/sips/{s_ok['id']}/skip-next", headers=hdr_a)
                self.assertEqual(skip_res.status_code, 200)
                sd = skip_res.json()["data"]
                self.assertEqual(sd["skipped_date"], "2026-12-29")
                self.assertEqual(sd["next_run_date"], "2026-12-30")
                self.assertEqual(sd["last_skip_reason"], "手动跳过本期")

    def test_2027_cn_exchange_holidays_block_reports_and_sips_plus_2028_guard(self):
        import tempfile
        from backend.app.funds.engine import is_cn_trading_day, next_trading_day

        # All 7 official 2027 SSE holidays are closed & calendar-covered
        closed_2027 = [
            date(2027, 1, 1),   # 元旦 (周五)
            date(2027, 2, 5),   # 除夕 (周五)
            date(2027, 2, 12),  # 春节 (周五)
            date(2027, 4, 5),   # 清明 (周一)
            date(2027, 5, 3),   # 劳动节 (周一)
            date(2027, 5, 5),   # 劳动节 (周三)
            date(2027, 6, 9),   # 端午 (周三)
            date(2027, 9, 15),  # 中秋 (周三)
            date(2027, 10, 1),  # 国庆 (周五)
            date(2027, 10, 7),  # 国庆 (周四)
        ]
        for d in closed_2027:
            self.assertEqual(is_cn_trading_day(d), (False, True), f"2027 holiday {d} must be closed")

        open_2027 = [
            date(2027, 1, 4),   # 元旦后开市
            date(2027, 2, 15),  # 春节后开市
            date(2027, 4, 6),   # 清明后开市
            date(2027, 5, 6),   # 劳动节后开市
            date(2027, 6, 10),  # 端午后开市
            date(2027, 9, 16),  # 中秋后开市
            date(2027, 10, 8),  # 国庆后开市
        ]
        for d in open_2027:
            self.assertEqual(is_cn_trading_day(d), (True, True), f"2027 trading day {d} must be open")
        self.assertEqual(next_trading_day(date(2027, 1, 1)), date(2027, 1, 4))

        # Uncovered future year 2028 still blocks fixed CN statutory holidays (元旦/五一/国庆)
        self.assertEqual(is_cn_trading_day(date(2028, 1, 1)), (False, False))
        self.assertEqual(is_cn_trading_day(date(2028, 5, 1)), (False, False))
        self.assertEqual(is_cn_trading_day(date(2028, 10, 2)), (False, False))
        self.assertEqual(is_cn_trading_day(date(2028, 1, 4)), (True, False))

        # On 2027-01-01 14:35 (New Year's Day), scheduled_tick MUST return None and send ZERO pushes!
        pushed: list[tuple[str, str]] = []
        with tempfile.TemporaryDirectory() as td:
            db = FundDB(f"sqlite:///{td}/fund.db")
            svc = FundService(
                db,
                quote_fetcher=lambda syms, _now: {s: _quote(s, 1.0, 2.0) for s in syms},
                sender=lambda key, title, body: pushed.append((title, body)) or {"ok": True, "http_status": 200, "body": "{}"},
                clock=lambda: datetime(2027, 1, 1, 14, 35, tzinfo=SHANGHAI),
                scheduler_enabled=False,
            )
            svc.start()
            res = svc.scheduled_tick()
            self.assertIsNone(res)
            self.assertEqual(pushed, [])

    def test_mobapi_mismatched_fcode_from_cdn_is_rejected(self):
        import io
        from backend.app.funds import quotes as qmod

        fake_body = b'{"ErrCode":0,"Datas":{"FCODE":"161226","SGZT":"\xe6\x9a\x82\xe5\x81\x9c\xe7\x94\xb3\xe8\xb4\xad","DTZT":"0","BUY":false,"MAXSG":"100"}}'

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def open(self, req, timeout=5):
                return _FakeResp(fake_body)

        with patch.object(qmod, "build_opener", return_value=_FakeOpener()):
            # Requesting 012620 but CDN returned 161226 -> MUST reject (return None)!
            self.assertIsNone(qmod._fetch_purchase_status_mobapi("012620"))
            # Requesting 161226 matches FCODE -> accepted!
            matched = qmod._fetch_purchase_status_mobapi("161226")
            self.assertIsNotNone(matched)
            self.assertFalse(matched["sip_open"])

    def test_delete_transaction_with_adjust_value_rolls_back_holding(self):
        import tempfile
        from fastapi.testclient import TestClient
        from backend.app.main import create_app

        with tempfile.TemporaryDirectory() as td:
            app = create_app(
                f"sqlite:///{td}/stock.db",
                PasswordHasher().hash("adminpass"),
                IdleScanner,
                fund_service_factory=lambda: FundService(
                    FundDB(f"sqlite:///{td}/fund.db"),
                    quote_fetcher=lambda syms, _now: {s: _quote(s, 1.0, 0.0) for s in syms},
                    clock=lambda: datetime(2026, 12, 30, 18, 50, tzinfo=SHANGHAI),
                    scheduler_enabled=False,
                ),
            )
            with TestClient(app) as client:
                reg = client.post(
                    "/api/v1/funds/auth/register",
                    json={"phone": "13933334444", "password": "pass1234", "nickname": "回滚测试", "template": "blank"},
                )
                hdr = {"Authorization": f"Bearer {reg.json()['data']['access_token']}"}
                pid = client.post("/api/v1/funds/pools", headers=hdr, json={"name": "恒科", "total_budget": 2000}).json()["data"]["id"]
                iid = client.post(
                    "/api/v1/funds/items",
                    headers=hdr,
                    json={"pool_id": pid, "name": "恒生科技A", "asset_type": "OFF_FUND", "fund_code": "013402", "current_value": 50.0},
                ).json()["data"]["id"]

                # Accidental ¥200 buy bumps current_value from 50 -> 250
                tx_id = client.post(
                    f"/api/v1/funds/items/{iid}/transactions",
                    headers=hdr,
                    json={"direction": "BUY", "trade_date": "2026-12-30", "amount": 200.0, "update_value": True},
                ).json()["data"]["id"]
                dash_mid = client.get("/api/v1/funds/dashboard", headers=hdr).json()["data"]
                self.assertEqual(dash_mid["pools"][0]["items"][0]["current_value"], 250.0)

                # Deleting with adjust_value=true rolls current_value cleanly back to 50.0!
                del_resp = client.delete(f"/api/v1/funds/transactions/{tx_id}?adjust_value=true", headers=hdr)
                self.assertEqual(del_resp.status_code, 200)
                dash_after = client.get("/api/v1/funds/dashboard", headers=hdr).json()["data"]
                self.assertEqual(dash_after["pools"][0]["items"][0]["current_value"], 50.0)
                self.assertEqual(len(dash_after["pools"][0]["items"][0]["transactions"]), 0)


if __name__ == "__main__":
    unittest.main()
