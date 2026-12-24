"""Isolated orchestration service and 14:35 trading-day scheduler for personal funds."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import os
import re
from threading import Lock

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import delete, select

from scripts.market_probe import SHANGHAI, current_time
from .db import (
    DEFAULT_DISCIPLINE_NOTICE,
    FundDB,
    FundDelivery,
    FundItem,
    FundPool,
    FundQuote,
    FundReport,
    FundSetting,
    FundTransaction,
    fund_timestamp,
)
from .engine import (
    PoolConfig,
    compute_fifo_remainings,
    estimate_confirm_date,
    evaluate_pool,
    is_cn_trading_day,
)
from .notifications import (
    FUND_SITE,
    deliver_fund_message,
    format_daily_report,
    fund_notification_quota,
    fund_sendkey_configured,
    send_fund_message,
)
from .quotes import fetch_etf_snapshots, normalize_etf_code


def _minute_of(clock_str: str) -> int:
    parsed = time.fromisoformat(clock_str)
    return parsed.hour * 60 + parsed.minute


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-")
    return cleaned or "pool"


class FundService:
    def __init__(
        self,
        db: FundDB,
        *,
        quote_fetcher=fetch_etf_snapshots,
        sender=send_fund_message,
        clock=current_time,
        scheduler_enabled: bool | None = None,
    ):
        self.db = db
        self.quote_fetcher = quote_fetcher
        self.sender = sender
        self.clock = clock
        if scheduler_enabled is None:
            raw = os.getenv("FUND_SCHEDULER_ENABLED", os.getenv("SCHEDULER_ENABLED", "true"))
            self.scheduler_enabled = raw.lower() in ("1", "true", "yes", "on")
        else:
            self.scheduler_enabled = scheduler_enabled
        self.scheduler: BackgroundScheduler | None = None
        self._lock = Lock()

    def start(self) -> None:
        self.db.initialize(seed=True, now=self.clock())
        if self.scheduler_enabled:
            self.scheduler = BackgroundScheduler(timezone=SHANGHAI)
            self.scheduler.add_job(
                self.scheduled_tick,
                "cron",
                id="fund_daily_clock",
                day_of_week="mon-fri",
                hour="14",
                minute="*",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=600,
            )
            self.scheduler.add_job(
                self.scheduled_close_refresh,
                "cron",
                id="fund_close_snapshot",
                day_of_week="mon-fri",
                hour="15",
                minute="5",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=900,
            )
            self.scheduler.start()
            # Catch up if the service starts right after 14:35 on a trading day (before 14:58).
            self.scheduled_tick()

    def scheduled_close_refresh(self) -> dict | None:
        """Refresh closing ETF prices right after 15:00 (no extra WeChat push)."""
        now = self.clock().astimezone(SHANGHAI)
        is_trading, _covered = is_cn_trading_day(now.date())
        if not is_trading:
            return None
        return self.refresh_quotes()

    def stop(self) -> None:
        if self.scheduler and self.scheduler.running:
            self.scheduler.shutdown(wait=True)
            self.scheduler = None
        self.db.engine.dispose()

    def scheduled_tick(self) -> dict | None:
        now = self.clock().astimezone(SHANGHAI)
        is_trading, _covered = is_cn_trading_day(now.date())
        if not is_trading:
            return None
        with self.db.sessions() as session:
            cfg = session.get(FundSetting, 1)
            report_time = cfg.report_time if cfg else "14:35"
        target_minute = _minute_of(report_time)
        now_minute = now.hour * 60 + now.minute
        # Only run within [report_time, min(14:58, report_time + 20)] so a restart after 15:00 won't send late.
        if now_minute < target_minute or now_minute > min(14 * 60 + 58, target_minute + 20):
            return None
        slot_key = f"fund-daily {now.date().isoformat()}"
        with self.db.sessions() as session:
            if session.scalar(select(FundReport.id).where(FundReport.slot_key == slot_key)):
                return None
        return self.run_check(trigger_type="scheduled", notify=True, slot_key=slot_key)

    def _next_report_at(self, now: datetime, report_time: str) -> str | None:
        local = now.astimezone(SHANGHAI)
        hour, minute = (int(p) for p in report_time.split(":"))
        for offset in range(30):
            day = local.date() + timedelta(days=offset)
            is_open, _ = is_cn_trading_day(day)
            if not is_open:
                continue
            dt = datetime(day.year, day.month, day.day, hour, minute, tzinfo=SHANGHAI)
            if dt > local:
                return dt.isoformat(timespec="seconds")
        return None

    def _load_quotes_map(self, session) -> dict[str, dict]:
        rows = session.scalars(select(FundQuote)).all()
        return {
            row.etf_code: {
                "etf_code": row.etf_code,
                "name": row.name,
                "price": row.price,
                "prev_close": row.prev_close,
                "open_price": row.open_price,
                "high_price": row.high_price,
                "low_price": row.low_price,
                "change_pct": row.change_pct,
                "quote_time": row.quote_time,
                "provider": row.provider,
                "fetched_at": row.fetched_at,
                "error": row.error,
            }
            for row in rows
        }

    def _save_quotes(self, session, snapshots: dict[str, dict]) -> None:
        for code, q in snapshots.items():
            row = session.get(FundQuote, code)
            if row is None:
                row = FundQuote(etf_code=code)
                session.add(row)
            if q.get("name"):
                row.name = q["name"]
            row.price = q.get("price")
            row.prev_close = q.get("prev_close")
            row.open_price = q.get("open_price")
            row.high_price = q.get("high_price")
            row.low_price = q.get("low_price")
            row.change_pct = q.get("change_pct")
            row.quote_time = q.get("quote_time")
            row.provider = q.get("provider") or ""
            row.fetched_at = q.get("fetched_at") or fund_timestamp()
            row.error = q.get("error")

    def _evaluate_all(self, session, as_of: date, quotes: dict[str, dict]) -> list[dict]:
        pools = session.scalars(select(FundPool).order_by(FundPool.sort_order, FundPool.id)).all()
        items = session.scalars(select(FundItem).order_by(FundItem.sort_order, FundItem.id)).all()
        txs = session.scalars(select(FundTransaction).order_by(FundTransaction.trade_date, FundTransaction.id)).all()

        txs_by_item: dict[int, list[FundTransaction]] = {}
        for tx in txs:
            txs_by_item.setdefault(tx.fund_item_id, []).append(tx)

        items_by_pool: dict[int, list[tuple[FundItem, list[FundTransaction]]]] = {}
        for item in items:
            items_by_pool.setdefault(item.pool_id, []).append((item, txs_by_item.get(item.id, [])))

        evaluated = []
        for pool in pools:
            cfg = PoolConfig(
                id=pool.id,
                slug=pool.slug,
                name=pool.name,
                total_budget=pool.total_budget,
                total_layers=pool.total_layers,
                max_buy_layers=pool.max_buy_layers,
                safe_min_layers=pool.safe_min_layers,
                safe_max_layers=pool.safe_max_layers,
                daily_target_layers=pool.daily_target_layers,
                profit_take_ratio=pool.profit_take_ratio,
                profit_warn_ratio=pool.profit_warn_ratio,
                base_layers=pool.base_layers,
                notes=pool.notes,
                enabled=pool.enabled,
            )
            evaluated.append(evaluate_pool(cfg, items_by_pool.get(pool.id, []), quotes, as_of))
        return evaluated

    def refresh_quotes(self) -> dict:
        now = self.clock().astimezone(SHANGHAI)
        with self._lock:
            with self.db.sessions() as session:
                codes = [
                    row.proxy_etf_code
                    for row in session.scalars(select(FundItem).where(FundItem.enabled.is_(True))).all()
                    if row.proxy_etf_code
                ]
            snapshots = self.quote_fetcher(codes, now) if codes else {}
            with self.db.sessions.begin() as session:
                self._save_quotes(session, snapshots)
                # Backfill proxy_etf_name if empty and quote returned an official name
                for item in session.scalars(select(FundItem)).all():
                    q = snapshots.get(item.proxy_etf_code)
                    if q and q.get("name") and not item.proxy_etf_name:
                        item.proxy_etf_name = q["name"]
        return self.dashboard()

    def run_check(
        self,
        *,
        trigger_type: str = "manual",
        notify: bool = False,
        slot_key: str | None = None,
        force_notify: bool = False,
    ) -> dict:
        now = self.clock().astimezone(SHANGHAI)
        with self._lock:
            with self.db.sessions() as session:
                if slot_key and session.scalar(select(FundReport.id).where(FundReport.slot_key == slot_key)):
                    existing = session.scalar(select(FundReport).where(FundReport.slot_key == slot_key))
                    return {"report": self._row_dict(existing), "delivery": None, "duplicate": True}
                codes = [
                    row.proxy_etf_code
                    for row in session.scalars(select(FundItem).where(FundItem.enabled.is_(True))).all()
                    if row.proxy_etf_code
                ]
            snapshots = self.quote_fetcher(codes, now) if codes else {}
            with self.db.sessions.begin() as session:
                self._save_quotes(session, snapshots)
                quotes = self._load_quotes_map(session)
                evaluated = self._evaluate_all(session, now.date(), quotes)
                title, body, has_action = format_daily_report(evaluated, now)
                report = FundReport(
                    trade_date=now.date().isoformat(),
                    trigger_type=trigger_type,
                    slot_key=slot_key,
                    evaluated_at=now.isoformat(timespec="seconds"),
                    title=title,
                    body=body,
                    payload={"pools": evaluated},
                    has_action=has_action,
                )
                session.add(report)
                session.flush()
                report_dict = self._row_dict(report)

            delivery_dict = None
            if notify:
                delivery_dict = deliver_fund_message(
                    self.db,
                    report_id=report_dict["id"],
                    trigger_type=trigger_type,
                    title=report_dict["title"],
                    body=report_dict["body"],
                    now=now,
                    sender=self.sender,
                    force=force_notify,
                )
            return {"report": report_dict, "delivery": delivery_dict, "duplicate": False}

    def send_test_notification(self) -> dict:
        now = self.clock().astimezone(SHANGHAI)
        title = "77基金雷达 · 微信通道测试"
        body = (
            f"测试时间：{now:%Y-%m-%d %H:%M}（北京时间）\n\n"
            "这是你的个人基金独立通道测试消息（仅走 FUND_SERVERCHAN_SENDKEY，与爸爸的股票提醒完全分离）。\n\n"
            f"[打开我的基金页]({FUND_SITE})"
        )
        return deliver_fund_message(
            self.db,
            report_id=None,
            trigger_type="test",
            title=title,
            body=body,
            now=now,
            sender=self.sender,
            force=True,
        )

    def dashboard(self) -> dict:
        now = self.clock().astimezone(SHANGHAI)
        with self.db.sessions() as session:
            quotes = self._load_quotes_map(session)
            pools = self._evaluate_all(session, now.date(), quotes)
            cfg = session.get(FundSetting, 1)
            if cfg is None:
                cfg = FundSetting(id=1, discipline_notice=DEFAULT_DISCIPLINE_NOTICE)
            latest_report = session.scalar(select(FundReport).order_by(FundReport.id.desc()).limit(1))
            latest_delivery = session.scalar(select(FundDelivery).order_by(FundDelivery.id.desc()).limit(1))
            quota = fund_notification_quota(session, now)
            is_open, calendar_covered = is_cn_trading_day(now.date())
            now_min = now.hour * 60 + now.minute
            if not is_open:
                market_phase = "HOLIDAY"
            elif now_min < 9 * 60 + 30:
                market_phase = "PRE_OPEN"
            elif now_min < 15 * 60:
                market_phase = "TRADING"
            else:
                market_phase = "CLOSED"

            enabled = [p for p in pools if p["pool"]["enabled"]]
            summary = {
                "total_budget": round(sum(p["pool"]["total_budget"] for p in enabled), 2),
                "total_value": round(sum(p["metrics"]["current_value"] for p in enabled), 2),
                "total_eligible_sell": round(sum(p["metrics"]["eligible_sell_amount"] for p in enabled), 2),
                "total_locked": round(sum(p["metrics"]["locked_amount"] for p in enabled), 2),
                "total_cumulative_profit": round(sum(p["metrics"]["cumulative_profit"] for p in enabled), 2),
                "total_est_today_profit": round(sum(p["metrics"]["est_today_profit"] for p in enabled), 2),
                "total_est_cumulative_profit": round(sum(p["metrics"]["est_cumulative_profit"] for p in enabled), 2),
                "action_count": sum(1 for p in enabled if p["decision"]["has_action"]),
                "error_count": sum(1 for p in enabled if p["decision"]["action"] == "DATA_UNAVAILABLE"),
            }
            return {
                "as_of": now.isoformat(timespec="seconds"),
                "trade_date": now.date().isoformat(),
                "is_trading_day": is_open,
                "market_phase": market_phase,
                "calendar_covered": calendar_covered,
                "summary": summary,
                "pools": pools,
                "settings": {
                    "notifications_enabled": bool(cfg.notifications_enabled),
                    "report_time": cfg.report_time,
                    "daily_limit": cfg.daily_limit,
                    "discipline_notice": cfg.discipline_notice,
                    "updated_at": cfg.updated_at,
                },
                "status": {
                    "sendkey_configured": fund_sendkey_configured(),
                    "hithink_configured": bool(os.getenv("HITHINK_FINANCE_API_KEY", "").strip()),
                    "scheduler_enabled": self.scheduler_enabled,
                    "next_report_at": self._next_report_at(now, cfg.report_time) if self.scheduler_enabled else None,
                    "quota": quota,
                },
                "latest_report": self._row_dict(latest_report) if latest_report else None,
                "latest_delivery": self._row_dict(latest_delivery) if latest_delivery else None,
            }

    def history(self, limit: int = 30) -> dict:
        with self.db.sessions() as session:
            reports = session.scalars(select(FundReport).order_by(FundReport.id.desc()).limit(limit)).all()
            deliveries = session.scalars(select(FundDelivery).order_by(FundDelivery.id.desc()).limit(limit)).all()
            return {
                "reports": [
                    {
                        "id": r.id,
                        "trade_date": r.trade_date,
                        "trigger_type": r.trigger_type,
                        "evaluated_at": r.evaluated_at,
                        "title": r.title,
                        "body": r.body,
                        "has_action": r.has_action,
                    }
                    for r in reports
                ],
                "deliveries": [self._row_dict(d) for d in deliveries],
            }

    def create_pool(self, data: dict) -> dict:
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            base_slug = _slugify(data.get("slug") or data["name"])
            slug = base_slug
            suffix = 2
            while session.scalar(select(FundPool.id).where(FundPool.slug == slug)):
                slug = f"{base_slug}-{suffix}"
                suffix += 1
            order = (session.scalar(select(FundPool.sort_order).order_by(FundPool.sort_order.desc()).limit(1)) or 0) + 1
            pool = FundPool(
                slug=slug,
                name=data["name"].strip(),
                total_budget=float(data["total_budget"]),
                total_layers=int(data.get("total_layers", 10)),
                max_buy_layers=float(data.get("max_buy_layers", 8.0)),
                safe_min_layers=float(data.get("safe_min_layers", 2.0)),
                safe_max_layers=float(data.get("safe_max_layers", 3.0)),
                daily_target_layers=float(data.get("daily_target_layers", 5.0)),
                profit_take_ratio=float(data.get("profit_take_ratio", 0.25)),
                profit_warn_ratio=float(data.get("profit_warn_ratio", 0.225)),
                base_layers=float(data.get("base_layers", 1.0)),
                notes=(data.get("notes") or "").strip(),
                sort_order=order,
                enabled=bool(data.get("enabled", True)),
                created_at=now,
                updated_at=now,
            )
            session.add(pool)
            session.flush()
            return self._row_dict(pool)

    def update_pool(self, pool_id: int, data: dict) -> dict | None:
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            pool = session.get(FundPool, pool_id)
            if pool is None:
                return None
            for key, value in data.items():
                if isinstance(value, str):
                    value = value.strip()
                setattr(pool, key, value)
            pool.updated_at = now
            return self._row_dict(pool)

    def delete_pool(self, pool_id: int) -> bool:
        with self.db.sessions.begin() as session:
            pool = session.get(FundPool, pool_id)
            if pool is None:
                return False
            session.delete(pool)
            return True

    def create_item(self, data: dict) -> dict | None:
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        etf_code = normalize_etf_code(data["proxy_etf_code"])
        with self.db.sessions.begin() as session:
            if session.get(FundPool, data["pool_id"]) is None:
                return None
            order = (
                session.scalar(
                    select(FundItem.sort_order)
                    .where(FundItem.pool_id == data["pool_id"])
                    .order_by(FundItem.sort_order.desc())
                    .limit(1)
                )
                or 0
            ) + 1
            item = FundItem(
                pool_id=data["pool_id"],
                name=data["name"].strip(),
                fund_code=(data.get("fund_code") or "").strip().upper(),
                share_class=(data.get("share_class") or "C").strip().upper(),
                proxy_etf_code=etf_code,
                proxy_etf_name=(data.get("proxy_etf_name") or "").strip(),
                default_hold_days=int(data.get("default_hold_days", 7)),
                current_value=round(max(0.0, float(data.get("current_value", 0.0))), 2),
                cumulative_profit=round(float(data.get("cumulative_profit", 0.0)), 2),
                notes=(data.get("notes") or "").strip(),
                sort_order=order,
                enabled=bool(data.get("enabled", True)),
                created_at=now,
                updated_at=now,
            )
            session.add(item)
            session.flush()
            return self._row_dict(item)

    def update_item(self, item_id: int, data: dict) -> dict | None:
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        if "proxy_etf_code" in data and data["proxy_etf_code"] is not None:
            data = {**data, "proxy_etf_code": normalize_etf_code(data["proxy_etf_code"])}
        with self.db.sessions.begin() as session:
            item = session.get(FundItem, item_id)
            if item is None:
                return None
            if "pool_id" in data and session.get(FundPool, data["pool_id"]) is None:
                raise ValueError("目标方向池不存在")
            for key, value in data.items():
                if isinstance(value, str):
                    value = value.strip()
                    if key in ("fund_code", "share_class"):
                        value = value.upper()
                setattr(item, key, value)
            item.updated_at = now
            return self._row_dict(item)

    def delete_item(self, item_id: int) -> bool:
        with self.db.sessions.begin() as session:
            item = session.get(FundItem, item_id)
            if item is None:
                return False
            session.delete(item)
            return True

    def sync_item_position(self, item_id: int, current_value: float, cumulative_profit: float) -> dict | None:
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            item = session.get(FundItem, item_id)
            if item is None:
                return None
            item.current_value = round(max(0.0, float(current_value)), 2)
            item.cumulative_profit = round(float(cumulative_profit), 2)
            item.synced_at = now
            item.updated_at = now
            return self._row_dict(item)

    def _recompute_item_lots(self, session, item_id: int) -> None:
        txs = session.scalars(
            select(FundTransaction).where(FundTransaction.fund_item_id == item_id).order_by(FundTransaction.id)
        ).all()
        remainings = compute_fifo_remainings(txs)
        for tx in txs:
            tx.remaining_amount = remainings.get(tx.id, 0.0)

    def add_transaction(self, item_id: int, data: dict) -> dict | None:
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        trade_dt = date.fromisoformat(data["trade_date"])
        before_cutoff = bool(data.get("before_cutoff", True))
        if data.get("confirm_date"):
            confirm_str = date.fromisoformat(data["confirm_date"]).isoformat()
        else:
            confirm_str = estimate_confirm_date(trade_dt, before_cutoff).isoformat()
        direction = data["direction"].upper()
        amount = round(float(data["amount"]), 2)
        update_value = bool(data.get("update_value", True))

        with self.db.sessions.begin() as session:
            item = session.get(FundItem, item_id)
            if item is None:
                return None
            min_hold_days = int(data.get("min_hold_days") or item.default_hold_days or 7)
            tx = FundTransaction(
                fund_item_id=item.id,
                direction=direction,
                trade_date=trade_dt.isoformat(),
                before_cutoff=before_cutoff,
                confirm_date=confirm_str,
                amount=amount,
                remaining_amount=amount if direction == "BUY" else 0.0,
                min_hold_days=min_hold_days,
                note=(data.get("note") or "").strip(),
                created_at=now,
            )
            session.add(tx)
            session.flush()
            self._recompute_item_lots(session, item.id)
            if update_value:
                if direction == "BUY":
                    item.current_value = round(item.current_value + amount, 2)
                else:
                    item.current_value = round(max(0.0, item.current_value - amount), 2)
                item.updated_at = now
            return self._row_dict(tx)

    def update_transaction(self, tx_id: int, data: dict) -> dict | None:
        with self.db.sessions.begin() as session:
            tx = session.get(FundTransaction, tx_id)
            if tx is None:
                return None
            old_amount = tx.amount
            old_direction = tx.direction
            if "trade_date" in data and data["trade_date"] is not None:
                tx.trade_date = date.fromisoformat(data["trade_date"]).isoformat()
            if "before_cutoff" in data and data["before_cutoff"] is not None:
                tx.before_cutoff = bool(data["before_cutoff"])
            if "confirm_date" in data and data["confirm_date"] is not None:
                tx.confirm_date = date.fromisoformat(data["confirm_date"]).isoformat()
            elif "trade_date" in data or "before_cutoff" in data:
                tx.confirm_date = estimate_confirm_date(date.fromisoformat(tx.trade_date), tx.before_cutoff).isoformat()
            if "amount" in data and data["amount"] is not None:
                tx.amount = round(float(data["amount"]), 2)
            if "min_hold_days" in data and data["min_hold_days"] is not None:
                tx.min_hold_days = int(data["min_hold_days"])
            if "note" in data and data["note"] is not None:
                tx.note = data["note"].strip()
            if data.get("update_value") and "amount" in data and data["amount"] is not None:
                item = session.get(FundItem, tx.fund_item_id)
                if item:
                    delta = tx.amount - old_amount
                    if old_direction == "BUY":
                        item.current_value = round(max(0.0, item.current_value + delta), 2)
                    else:
                        item.current_value = round(max(0.0, item.current_value - delta), 2)
                    item.updated_at = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
            self._recompute_item_lots(session, tx.fund_item_id)
            return self._row_dict(tx)

    def delete_transaction(self, tx_id: int, *, adjust_value: bool = False) -> bool:
        with self.db.sessions.begin() as session:
            tx = session.get(FundTransaction, tx_id)
            if tx is None:
                return False
            item_id = tx.fund_item_id
            direction = tx.direction
            amount = tx.amount
            session.execute(delete(FundTransaction).where(FundTransaction.id == tx_id))
            self._recompute_item_lots(session, item_id)
            if adjust_value:
                item = session.get(FundItem, item_id)
                if item:
                    if direction == "BUY":
                        item.current_value = round(max(0.0, item.current_value - amount), 2)
                    else:
                        item.current_value = round(item.current_value + amount, 2)
                    item.updated_at = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
            return True

    def get_settings(self) -> dict:
        with self.db.sessions() as session:
            cfg = session.get(FundSetting, 1)
            return self._row_dict(cfg)

    def update_settings(self, data: dict) -> dict:
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            cfg = session.get(FundSetting, 1)
            if cfg is None:
                cfg = FundSetting(id=1)
                session.add(cfg)
            for key, value in data.items():
                if isinstance(value, str) and key != "discipline_notice":
                    value = value.strip()
                setattr(cfg, key, value)
            cfg.updated_at = now
            return self._row_dict(cfg)

    @staticmethod
    def _row_dict(row) -> dict:
        return {c.key: getattr(row, c.key) for c in row.__table__.columns}
