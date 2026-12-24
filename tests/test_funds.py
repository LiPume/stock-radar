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
from backend.app.funds.quotes import fetch_etf_snapshots, normalize_etf_code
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
            # Both robot ETFs must appear in the formatted daily report
            title, body = sent[0]
            self.assertIn("562500.SH", body)
            self.assertIn("159530.SZ", body)
            self.assertIn("513180.SH", body)
            self.assertIn("159852.SZ", body)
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


if __name__ == "__main__":
    unittest.main()
