"""Multi-user isolated orchestration service, persistent sessions, and shared-quote scheduler."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, time, timedelta
import hashlib
import os
import re
import secrets
from threading import Lock
from time import monotonic

from apscheduler.schedulers.background import BackgroundScheduler
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, select

from scripts.market_probe import SHANGHAI, current_time
from .crypto import decrypt_secret, encrypt_secret, mask_phone, mask_secret
from .db import (
    DEFAULT_77_RULES,
    DEFAULT_DISCIPLINE_NOTICE,
    GENERIC_DISCIPLINE_NOTICE,
    RULE_PRESETS,
    FundDB,
    FundDelivery,
    FundHoldingsCache,
    FundItem,
    FundPool,
    FundQuote,
    FundReport,
    FundSession,
    FundSipPlan,
    FundTransaction,
    FundUser,
    fund_timestamp,
)
from .engine import (
    PoolConfig,
    _resolve_item_quote,
    compute_fifo_remainings,
    compute_next_sip_date,
    current_or_next_market_day,
    current_or_prev_trading_day,
    estimate_confirm_date,
    evaluate_pool,
    format_sip_schedule,
    is_cn_trading_day,
    is_hk_trading_day,
    is_market_sip_day,
    is_us_trading_day,
    market_holiday_reason,
    next_market_trading_day,
    next_trading_day,
    normalize_rules,
    prev_trading_day,
)
from .notifications import (
    FUND_SITE,
    deliver_fund_message,
    format_daily_report,
    fund_notification_quota,
    send_fund_message,
    valid_sendkey,
)
from .quotes import (
    SIX_DIGIT_RE,
    compute_off_fund_snapshot,
    evaluate_sip_purchase_gate,
    fetch_etf_snapshots,
    fetch_fund_holdings,
    fetch_fund_purchase_statuses,
    fetch_official_fund_nav,
    infer_hk_index_for_fund,
    infer_market_and_confirm,
    item_primary_quote_key,
    lookup_assets,
    normalize_fund_code,
    normalize_market_code,
)

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
SESSION_TTL_DAYS = 30
SHARED_QUOTE_TTL_SECONDS = 45
HOLDINGS_CACHE_TTL_DAYS = 7


class FundAuthError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


def _minute_of(clock_str: str) -> int:
    parsed = time.fromisoformat(clock_str)
    return parsed.hour * 60 + parsed.minute


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-")
    return cleaned or "pool"


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class FundService:
    def __init__(
        self,
        db: FundDB,
        *,
        quote_fetcher=fetch_etf_snapshots,
        nav_fetcher=fetch_official_fund_nav,
        holdings_fetcher=fetch_fund_holdings,
        purchase_status_fetcher=None,
        asset_lookup=lookup_assets,
        sender=send_fund_message,
        clock=current_time,
        scheduler_enabled: bool | None = None,
    ):
        self.db = db
        self.quote_fetcher = quote_fetcher
        self._uses_custom_quote_fetcher = quote_fetcher is not fetch_etf_snapshots
        self.nav_fetcher = nav_fetcher
        self.holdings_fetcher = holdings_fetcher
        if purchase_status_fetcher is not None:
            self.purchase_status_fetcher = purchase_status_fetcher
        elif self._uses_custom_quote_fetcher:
            # Offline test harnesses inject a custom quote_fetcher; keep SIP tests network-free unless overridden.
            self.purchase_status_fetcher = lambda _codes: {}
        else:
            self.purchase_status_fetcher = fetch_fund_purchase_statuses
        self.asset_lookup = asset_lookup
        self.sender = sender
        self.clock = clock
        if scheduler_enabled is None:
            raw = os.getenv("FUND_SCHEDULER_ENABLED", os.getenv("SCHEDULER_ENABLED", "true"))
            self.scheduler_enabled = raw.lower() in ("1", "true", "yes", "on")
        else:
            self.scheduler_enabled = scheduler_enabled
        self.scheduler: BackgroundScheduler | None = None
        self._lock = Lock()
        self._sip_lock = Lock()
        self._auth_lock = Lock()
        self._auth_attempts: deque[tuple[float, str]] = deque()
        self._hasher = PasswordHasher()

    def start(self) -> None:
        self.db.initialize(seed=True, now=self.clock())
        if self.scheduler_enabled:
            self.scheduler = BackgroundScheduler(timezone=SHANGHAI)
            self.scheduler.add_job(
                self.scheduled_sip_tick,
                "cron",
                id="fund_sip_auto_book",
                day_of_week="mon-fri",
                hour="9,14",
                minute="35",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=1200,
            )
            self.scheduler.add_job(
                self.scheduled_tick,
                "cron",
                id="fund_daily_clock",
                day_of_week="mon-fri",
                hour="9-14",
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
            self.scheduler.add_job(
                self.scheduled_hk_close_refresh,
                "cron",
                id="fund_hk_close_snapshot",
                day_of_week="mon-fri",
                hour="16",
                minute="10",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=900,
            )
            self.scheduler.add_job(
                self.scheduled_official_nav_refresh,
                "cron",
                id="fund_official_nav_refresh",
                day_of_week="mon-fri",
                hour="21,22",
                minute="35",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=1200,
            )
            self.scheduler.start()
            self.scheduled_tick()

    def stop(self) -> None:
        if self.scheduler and self.scheduler.running:
            self.scheduler.shutdown(wait=True)
            self.scheduler = None
        self.db.engine.dispose()

    # ------------------------------------------------------------------
    # Multi-user accounts & 30-day persistent sessions
    # ------------------------------------------------------------------

    def _reserve_auth_attempt(self, client: str) -> tuple[float, str]:
        with self._auth_lock:
            now = monotonic()
            while self._auth_attempts and self._auth_attempts[0][0] <= now - 300:
                self._auth_attempts.popleft()
            if len(self._auth_attempts) >= 40 or sum(ip == client for _, ip in self._auth_attempts) >= 10:
                raise FundAuthError(429, "操作过于频繁，请五分钟后再试")
            entry = (now, client)
            self._auth_attempts.append(entry)
            return entry

    def _clear_auth_attempt(self, entry: tuple[float, str]) -> None:
        with self._auth_lock:
            if entry in self._auth_attempts:
                self._auth_attempts.remove(entry)

    def _user_sendkey(self, user: FundUser) -> str:
        stored = decrypt_secret(user.sendkey_encrypted, self.db.master_key)
        if stored:
            return stored
        if user.is_owner:
            return os.getenv("FUND_SERVERCHAN_SENDKEY", "").strip()
        return ""

    def _user_profile_dict(self, user: FundUser) -> dict:
        key = self._user_sendkey(user)
        return {
            "id": user.id,
            "phone": user.phone if user.phone != "owner" else "",
            "masked_phone": mask_phone(user.phone) if user.phone != "owner" else "默认主账号",
            "nickname": user.nickname or (mask_phone(user.phone) if user.phone != "owner" else "主账号"),
            "is_owner": bool(user.is_owner),
            "sendkey_configured": valid_sendkey(key),
            "sendkey_masked": mask_secret(key) if valid_sendkey(key) else "",
        }

    def get_owner_id(self) -> int:
        with self.db.sessions() as session:
            owner = session.scalar(select(FundUser.id).where(FundUser.is_owner.is_(True)).order_by(FundUser.id).limit(1))
            if owner is not None:
                return int(owner)
            first = session.scalar(select(FundUser.id).order_by(FundUser.id).limit(1))
            return int(first or 1)

    def configure_owner_account(
        self, phone: str, password: str, *, nickname: str | None = None, sendkey: str | None = None
    ) -> dict:
        """Bind or update the owner account (id=1) losslessly without losing existing pools/txs."""
        phone = phone.strip()
        if not PHONE_RE.fullmatch(phone):
            raise ValueError("请输入有效的 11 位中国大陆手机号")
        if not 4 <= len(password) <= 128:
            raise ValueError("密码长度须为 4~128 位")
        stamp = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        pw_hash = self._hasher.hash(password)
        with self.db.sessions.begin() as session:
            conflict = session.scalar(select(FundUser).where(FundUser.phone == phone, FundUser.is_owner.is_(False)))
            if conflict is not None:
                raise ValueError("该手机号已被其他普通账号占用")
            owner = session.scalar(select(FundUser).where(FundUser.is_owner.is_(True)).order_by(FundUser.id).limit(1))
            if owner is None:
                owner = session.get(FundUser, 1)
            if owner is None:
                owner = FundUser(id=1, is_owner=True, discipline_notice=DEFAULT_DISCIPLINE_NOTICE, created_at=stamp)
                session.add(owner)
            owner.phone = phone
            owner.password_hash = pw_hash
            owner.is_owner = True
            if nickname:
                owner.nickname = nickname.strip()[:64]
            elif not owner.nickname or owner.nickname in ("主账号", "默认主账号"):
                owner.nickname = mask_phone(phone)
            if sendkey is not None:
                owner.sendkey_encrypted = encrypt_secret(sendkey, self.db.master_key) if sendkey.strip() else ""
            owner.updated_at = stamp
            session.flush()
            return self._user_profile_dict(owner)

    def verify_owner_password(self, password: str) -> int | None:
        """Check whether password matches the owner user stored in fund_users."""
        with self.db.sessions() as session:
            owner = session.scalar(select(FundUser).where(FundUser.is_owner.is_(True)).order_by(FundUser.id).limit(1))
            if owner is None or not owner.password_hash.startswith("$argon2id$"):
                return None
            try:
                self._hasher.verify(owner.password_hash, password)
                return int(owner.id)
            except (InvalidHashError, VerificationError):
                return None

    def create_session(self, user_id: int) -> dict:
        now = self.clock().astimezone(SHANGHAI)
        expires = now + timedelta(days=SESSION_TTL_DAYS)
        token = secrets.token_urlsafe(32)
        with self.db.sessions.begin() as session:
            user = session.get(FundUser, user_id)
            if user is None:
                raise FundAuthError(404, "账号不存在")
            # Prune expired sessions for this user
            session.execute(
                delete(FundSession).where(
                    FundSession.user_id == user_id,
                    FundSession.expires_at <= now.isoformat(timespec="seconds"),
                )
            )
            session.add(
                FundSession(
                    token_hash=_token_digest(token),
                    user_id=user_id,
                    created_at=now.isoformat(timespec="seconds"),
                    last_used_at=now.isoformat(timespec="seconds"),
                    expires_at=expires.isoformat(timespec="seconds"),
                )
            )
            profile = self._user_profile_dict(user)
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": SESSION_TTL_DAYS * 86400,
            "expires_at": expires.isoformat(timespec="seconds"),
            "role": "fund",
            "user": profile,
        }

    def resolve_session_user(self, token: str) -> int | None:
        if not token:
            return None
        now = self.clock().astimezone(SHANGHAI)
        digest = _token_digest(token)
        with self.db.sessions.begin() as session:
            row = session.get(FundSession, digest)
            if row is None:
                return None
            if row.expires_at <= now.isoformat(timespec="seconds"):
                session.delete(row)
                return None
            # Sliding renewal if last_used_at is older than 12 hours
            try:
                last_used = datetime.fromisoformat(row.last_used_at)
            except ValueError:
                last_used = now - timedelta(days=1)
            if now - last_used >= timedelta(hours=12):
                row.last_used_at = now.isoformat(timespec="seconds")
                row.expires_at = (now + timedelta(days=SESSION_TTL_DAYS)).isoformat(timespec="seconds")
            return int(row.user_id)

    def revoke_session(self, token: str) -> bool:
        if not token:
            return False
        with self.db.sessions.begin() as session:
            row = session.get(FundSession, _token_digest(token))
            if row is None:
                return False
            session.delete(row)
            return True

    def register_user(
        self,
        *,
        phone: str,
        password: str,
        nickname: str = "",
        template: str = "77",
        client: str = "local",
    ) -> dict:
        attempt = self._reserve_auth_attempt(client)
        phone = phone.strip()
        if not PHONE_RE.fullmatch(phone):
            raise FundAuthError(422, "请输入 11 位中国大陆手机号")
        if not 4 <= len(password) <= 128:
            raise FundAuthError(422, "密码长度须在 4 至 128 位之间")
        if template not in ("77", "77_let_run", "deep_swing_25", "grid", "conservative", "blank"):
            raise FundAuthError(422, "不支持的起步模板")

        now = self.clock().astimezone(SHANGHAI)
        stamp = now.isoformat(timespec="seconds")
        pw_hash = self._hasher.hash(password)
        with self.db.sessions.begin() as session:
            if session.scalar(select(FundUser.id).where(FundUser.phone == phone)):
                raise FundAuthError(409, "该手机号已注册，请直接登录")
            user = FundUser(
                phone=phone,
                nickname=(nickname or "").strip()[:64] or mask_phone(phone),
                password_hash=pw_hash,
                is_owner=False,
                sendkey_encrypted="",
                notifications_enabled=True,
                report_time="14:35",
                daily_limit=5,
                discipline_notice=GENERIC_DISCIPLINE_NOTICE,
                created_at=stamp,
                updated_at=stamp,
            )
            session.add(user)
            session.flush()
            if template != "blank":
                preset_rules = RULE_PRESETS.get(template, DEFAULT_77_RULES)
                session.add(
                    FundPool(
                        user_id=user.id,
                        slug="starter",
                        name="我的第一个方向",
                        total_budget=2000.0,
                        total_layers=10,
                        max_buy_layers=8.0,
                        safe_min_layers=2.0,
                        safe_max_layers=3.0,
                        daily_target_layers=5.0,
                        profit_take_ratio=0.25,
                        profit_warn_ratio=0.225,
                        base_layers=1.0,
                        rules_json=preset_rules,
                        notes="点击「调参数」可自由修改预算与补仓/止盈规则，点击「+ 加基金」添加你持有的基金和盯盘 ETF",
                        sort_order=1,
                        created_at=stamp,
                        updated_at=stamp,
                    )
                )
            user_id = int(user.id)
        self._clear_auth_attempt(attempt)
        return self.create_session(user_id)

    def login_user(self, *, phone: str, password: str, client: str = "local") -> dict:
        attempt = self._reserve_auth_attempt(client)
        phone = phone.strip()
        if not PHONE_RE.fullmatch(phone):
            raise FundAuthError(401, "手机号或密码错误")
        with self.db.sessions() as session:
            user = session.scalar(select(FundUser).where(FundUser.phone == phone))
        if user is None or not user.password_hash.startswith("$argon2id$"):
            raise FundAuthError(401, "手机号或密码错误")
        try:
            self._hasher.verify(user.password_hash, password)
        except (InvalidHashError, VerificationError):
            raise FundAuthError(401, "手机号或密码错误") from None
        self._clear_auth_attempt(attempt)
        return self.create_session(int(user.id))

    def get_user_profile(self, user_id: int) -> dict | None:
        with self.db.sessions() as session:
            user = session.get(FundUser, user_id)
            return self._user_profile_dict(user) if user else None

    def change_password(self, user_id: int, old_password: str, new_password: str, current_token: str = "") -> None:
        if not 4 <= len(new_password) <= 128:
            raise FundAuthError(422, "新密码长度须在 4 至 128 位之间")
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            user = session.get(FundUser, user_id)
            if user is None:
                raise FundAuthError(404, "账号不存在")
            if user.password_hash.startswith("$argon2id$"):
                try:
                    self._hasher.verify(user.password_hash, old_password)
                except (InvalidHashError, VerificationError):
                    raise FundAuthError(401, "原密码不正确") from None
            user.password_hash = self._hasher.hash(new_password)
            user.updated_at = now
            # Invalidate other sessions for safety while keeping current device logged in
            cur_digest = _token_digest(current_token) if current_token else ""
            if cur_digest:
                session.execute(
                    delete(FundSession).where(FundSession.user_id == user_id, FundSession.token_hash != cur_digest)
                )

    def update_user_sendkey(self, user_id: int, sendkey: str) -> dict | None:
        cleaned = (sendkey or "").strip()
        if cleaned and not valid_sendkey(cleaned):
            raise ValueError("SendKey 格式无效（应以 SCT 开头）")
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            user = session.get(FundUser, user_id)
            if user is None:
                return None
            user.sendkey_encrypted = encrypt_secret(cleaned, self.db.master_key) if cleaned else ""
            user.updated_at = now
            return self._user_profile_dict(user)

    def export_user_data(self, user_id: int) -> dict | None:
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions() as session:
            user = session.get(FundUser, user_id)
            if user is None:
                return None
            pools = session.scalars(
                select(FundPool).where(FundPool.user_id == user_id).order_by(FundPool.sort_order, FundPool.id)
            ).all()
            pool_ids = [p.id for p in pools]
            items = (
                session.scalars(
                    select(FundItem).where(FundItem.pool_id.in_(pool_ids)).order_by(FundItem.sort_order, FundItem.id)
                ).all()
                if pool_ids
                else []
            )
            item_ids = [i.id for i in items]
            txs = (
                session.scalars(
                    select(FundTransaction)
                    .where(FundTransaction.fund_item_id.in_(item_ids))
                    .order_by(FundTransaction.trade_date, FundTransaction.id)
                ).all()
                if item_ids
                else []
            )
            sips = session.scalars(
                select(FundSipPlan).where(FundSipPlan.user_id == user_id).order_by(FundSipPlan.id)
            ).all()
            return {
                "exported_at": now,
                "user": {
                    "masked_phone": mask_phone(user.phone) if user.phone != "owner" else "owner",
                    "nickname": user.nickname,
                    "notifications_enabled": user.notifications_enabled,
                    "report_time": user.report_time,
                    "daily_limit": user.daily_limit,
                    "discipline_notice": user.discipline_notice,
                },
                "pools": [self._row_dict(p) for p in pools],
                "items": [self._row_dict(i) for i in items],
                "transactions": [self._row_dict(t) for t in txs],
                "sip_plans": [self._row_dict(s) for s in sips],
            }

    def delete_user_account(self, user_id: int, password: str) -> None:
        with self.db.sessions.begin() as session:
            user = session.get(FundUser, user_id)
            if user is None:
                raise FundAuthError(404, "账号不存在")
            if user.is_owner:
                raise FundAuthError(403, "默认主账号不可在网页直接注销，防止误删数据")
            try:
                self._hasher.verify(user.password_hash, password)
            except (InvalidHashError, VerificationError):
                raise FundAuthError(401, "密码验证失败，未删除账号") from None
            session.delete(user)

    # ------------------------------------------------------------------
    # Shared global ETF quote cache & multi-user scheduler
    # ------------------------------------------------------------------

    def lookup_assets(self, query: str) -> list[dict]:
        return self.asset_lookup(query)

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
                "quote_date": row.quote_date,
                "quote_kind": row.quote_kind or "MARKET",
                "detail": row.detail or "",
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
            row.quote_date = q.get("quote_date")
            row.quote_kind = q.get("quote_kind") or "MARKET"
            row.detail = q.get("detail") or ""
            row.provider = q.get("provider") or ""
            row.fetched_at = q.get("fetched_at") or fund_timestamp()
            row.error = q.get("error")

    def _get_or_fetch_holdings(self, fund_code: str, now: datetime) -> dict | None:
        with self.db.sessions() as session:
            cached = session.get(FundHoldingsCache, fund_code)
            if cached and cached.fetched_at:
                try:
                    age_days = (now - datetime.fromisoformat(cached.fetched_at)).total_seconds() / 86400.0
                except ValueError:
                    age_days = 999
                # Cache populated holdings for 7 days; cache empty (e.g. QDII US equity) for 1 day to avoid repeat hits
                ttl = HOLDINGS_CACHE_TTL_DAYS if (cached.holdings_json or []) else 1.0
                if 0 <= age_days < ttl:
                    if not (cached.holdings_json or []):
                        return None
                    return {
                        "fund_code": cached.fund_code,
                        "total_fund_ratio_pct": cached.total_fund_ratio_pct,
                        "total_stock_ratio_pct": cached.total_stock_ratio_pct,
                        "stock_ratio_pct": cached.stock_ratio_pct,
                        "holdings": cached.holdings_json or [],
                        "fetched_at": cached.fetched_at,
                    }

        fresh = self.holdings_fetcher(fund_code, now)
        with self.db.sessions.begin() as session:
            row = session.get(FundHoldingsCache, fund_code)
            if row is None:
                row = FundHoldingsCache(fund_code=fund_code)
                session.add(row)
            if fresh and fresh.get("holdings"):
                row.total_fund_ratio_pct = fresh.get("total_fund_ratio_pct")
                row.total_stock_ratio_pct = fresh.get("total_stock_ratio_pct")
                row.stock_ratio_pct = fresh.get("stock_ratio_pct")
                row.holdings_json = fresh.get("holdings") or []
                row.fetched_at = fresh.get("fetched_at") or now.isoformat(timespec="seconds")
            else:
                row.holdings_json = []
                row.fetched_at = now.isoformat(timespec="seconds")
        return fresh if (fresh and fresh.get("holdings")) else None

    def _refresh_items(self, items: list[FundItem], now: datetime, *, force: bool = False) -> None:
        if not items:
            return
        local_now = now.astimezone(SHANGHAI)
        today_str = local_now.date().isoformat()
        is_trading, _ = is_cn_trading_day(local_now.date())
        now_min = local_now.hour * 60 + local_now.minute

        with self._lock:
            with self.db.sessions() as session:
                cached_quotes = self._load_quotes_map(session)

            def is_fresh(key: str) -> bool:
                if force:
                    return False
                q = cached_quotes.get(key)
                if not q or q.get("error") is not None or not q.get("fetched_at"):
                    return False
                try:
                    age = (local_now - datetime.fromisoformat(q["fetched_at"])).total_seconds()
                except ValueError:
                    return False
                return 0 <= age < SHARED_QUOTE_TTL_SECONDS

            # Legacy custom quote_fetcher path (keeps existing tests 100% compatible)
            if self._uses_custom_quote_fetcher:
                codes = list(
                    dict.fromkeys(
                        (it.proxy_etf_code or item_primary_quote_key(it))
                        for it in items
                        if (it.proxy_etf_code or item_primary_quote_key(it))
                    )
                )
                to_fetch = [c for c in codes if not is_fresh(c)]
                if not to_fetch:
                    return
                snapshots = self.quote_fetcher(to_fetch, local_now)
                with self.db.sessions.begin() as session:
                    self._save_quotes(session, snapshots)
                    for item in session.scalars(select(FundItem).where(FundItem.proxy_etf_code.in_(to_fetch))).all():
                        q = snapshots.get(item.proxy_etf_code)
                        if q and q.get("name") and not item.proxy_etf_name:
                            item.proxy_etf_name = q["name"]
                return

            # Full multi-asset path: OFF_FUND (official NAV + holdings penetration) + ETF + A_STOCK + HK_STOCK
            off_fund_meta: dict[str, FundItem] = {}
            exchange_symbols: list[str] = []

            for it in items:
                atype = (it.asset_type or "OFF_FUND").upper()
                fcode = (it.fund_code or "").strip()
                pcode = (it.proxy_etf_code or "").strip().upper()
                if atype == "OFF_FUND" and SIX_DIGIT_RE.fullmatch(fcode):
                    key = f"{fcode}.OF"
                    if not is_fresh(key):
                        off_fund_meta[fcode] = it
                elif pcode and not is_fresh(pcode):
                    if pcode not in exchange_symbols:
                        exchange_symbols.append(pcode)

                # Legacy HK off-fund without 6-digit fund_code: also track HK index after 15:00
                if atype == "OFF_FUND" and (it.market or "CN").upper() == "HK" and not fcode:
                    hk_idx = infer_hk_index_for_fund(it.name, pcode)
                    if hk_idx and not is_fresh(hk_idx) and hk_idx not in exchange_symbols:
                        exchange_symbols.append(hk_idx)

            if not off_fund_meta and not exchange_symbols:
                return

            # Step 1: Read cached holdings on the main thread, then fetch NAV & missing holdings in parallel
            # (strictly no SQLite writes inside ThreadPoolExecutor workers to avoid lock contention).
            nav_by_code: dict[str, dict | None] = {}
            holdings_by_code: dict[str, dict | None] = {}
            fresh_holdings_to_cache: dict[str, dict | None] = {}
            pre_open_or_holiday = (not is_trading) or (now_min < 9 * 60 + 30)

            cached_holdings_valid: dict[str, dict | None] = {}
            if off_fund_meta:
                with self.db.sessions() as session:
                    rows = session.scalars(
                        select(FundHoldingsCache).where(FundHoldingsCache.fund_code.in_(list(off_fund_meta.keys())))
                    ).all()
                    for cached in rows:
                        try:
                            age_days = (local_now - datetime.fromisoformat(cached.fetched_at)).total_seconds() / 86400.0
                        except ValueError:
                            age_days = 999
                        ttl = HOLDINGS_CACHE_TTL_DAYS if (cached.holdings_json or []) else 1.0
                        if 0 <= age_days < ttl:
                            if cached.holdings_json:
                                cached_holdings_valid[cached.fund_code] = {
                                    "fund_code": cached.fund_code,
                                    "total_fund_ratio_pct": cached.total_fund_ratio_pct,
                                    "total_stock_ratio_pct": cached.total_stock_ratio_pct,
                                    "stock_ratio_pct": cached.stock_ratio_pct,
                                    "holdings": cached.holdings_json,
                                    "fetched_at": cached.fetched_at,
                                }
                            else:
                                cached_holdings_valid[cached.fund_code] = None

            def _fetch_one_off_fund(fcode: str) -> tuple[str, dict | None, dict | None, bool]:
                nav = self.nav_fetcher(fcode, local_now)
                has_final_nav = bool(
                    nav
                    and nav.get("unit_nav")
                    and (nav.get("nav_date") == today_str or pre_open_or_holiday)
                )
                if has_final_nav:
                    return fcode, nav, None, False
                if fcode in cached_holdings_valid:
                    return fcode, nav, cached_holdings_valid[fcode], False
                fresh = self.holdings_fetcher(fcode, local_now)
                valid_fresh = fresh if (fresh and fresh.get("holdings")) else None
                return fcode, nav, valid_fresh, True

            if len(off_fund_meta) <= 1:
                for fcode in off_fund_meta:
                    code_k, nav_v, hold_v, fetched_new = _fetch_one_off_fund(fcode)
                    nav_by_code[code_k] = nav_v
                    holdings_by_code[code_k] = hold_v
                    if fetched_new:
                        fresh_holdings_to_cache[code_k] = hold_v
            else:
                with ThreadPoolExecutor(max_workers=min(6, len(off_fund_meta))) as pool:
                    for code_k, nav_v, hold_v, fetched_new in pool.map(_fetch_one_off_fund, list(off_fund_meta.keys())):
                        nav_by_code[code_k] = nav_v
                        holdings_by_code[code_k] = hold_v
                        if fetched_new:
                            fresh_holdings_to_cache[code_k] = hold_v

            if fresh_holdings_to_cache:
                stamp = local_now.isoformat(timespec="seconds")
                with self.db.sessions.begin() as session:
                    for fcode, fresh in fresh_holdings_to_cache.items():
                        row = session.get(FundHoldingsCache, fcode)
                        if row is None:
                            row = FundHoldingsCache(fund_code=fcode)
                            session.add(row)
                        if fresh and fresh.get("holdings"):
                            row.total_fund_ratio_pct = fresh.get("total_fund_ratio_pct")
                            row.total_stock_ratio_pct = fresh.get("total_stock_ratio_pct")
                            row.stock_ratio_pct = fresh.get("stock_ratio_pct")
                            row.holdings_json = fresh.get("holdings") or []
                            row.fetched_at = fresh.get("fetched_at") or stamp
                        else:
                            row.holdings_json = []
                            row.fetched_at = stamp

            for fcode, it in off_fund_meta.items():
                nav = nav_by_code.get(fcode)
                if nav and nav.get("unit_nav") and (nav.get("nav_date") == today_str or pre_open_or_holiday):
                    continue
                h = holdings_by_code.get(fcode)
                mkt = (it.market or "CN").upper()
                if mkt == "HK":
                    hk_idx = infer_hk_index_for_fund(it.name, it.proxy_etf_code)
                    if hk_idx and hk_idx not in exchange_symbols:
                        exchange_symbols.append(hk_idx)
                if h and h.get("holdings"):
                    for part in h["holdings"]:
                        sym = part.get("code")
                        if sym and sym not in exchange_symbols:
                            exchange_symbols.append(sym)
                if it.proxy_etf_code and it.proxy_etf_code not in exchange_symbols:
                    exchange_symbols.append(it.proxy_etf_code)

            # Step 2: Single shared batch fetch for ALL exchange symbols (ETFs, A-shares, HK-shares, holdings)
            market_quotes = self.quote_fetcher(exchange_symbols, local_now) if exchange_symbols else {}
            all_snapshots: dict[str, dict] = dict(market_quotes)

            # Step 3: Compute OFF_FUND quotes (Official NAV > Holdings Penetration > Proxy Fallback)
            for fcode, it in off_fund_meta.items():
                imkt = (it.market or "CN").upper()
                raw_hol = market_holiday_reason(local_now.date(), imkt)
                overseas_hol = raw_hol if (imkt != "CN" and raw_hol not in (None, "周末休市", "A股休市")) else None
                snap = compute_off_fund_snapshot(
                    fund_code=fcode,
                    name=it.name,
                    market=imkt,
                    proxy_etf_code=(it.proxy_etf_code or "").upper(),
                    position_ratio=it.position_ratio,
                    official_nav=nav_by_code.get(fcode),
                    holdings=holdings_by_code.get(fcode),
                    underlying_quotes=market_quotes,
                    now=local_now,
                    is_trading_day=is_trading,
                    overseas_holiday=overseas_hol,
                )
                all_snapshots[f"{fcode}.OF"] = snap

            # Step 4: Persist shared quotes & backfill missing proxy names
            with self.db.sessions.begin() as session:
                self._save_quotes(session, all_snapshots)
                if market_quotes:
                    touched_codes = list(market_quotes.keys())
                    for item in session.scalars(select(FundItem).where(FundItem.proxy_etf_code.in_(touched_codes))).all():
                        q = market_quotes.get(item.proxy_etf_code)
                        if q and q.get("name") and not item.proxy_etf_name:
                            item.proxy_etf_name = q["name"]

            # Step 5: Automatically compound verified final quotes into anchored (calibrated) items
            self._settle_eligible_items(local_now, [it.id for it in items])

    def _settle_eligible_items(self, now: datetime, item_ids: list[int] | None = None) -> int:
        """Idempotently roll verified final daily returns into calibrated items' current_value & cumulative_profit.

        Only settles items that have an explicit `settled_date` anchor (set via calibration or new item creation)
        and strictly skips intraday estimates, ensuring every new trading day compounds on the previous day's
        exact closing value without ever double-counting.
        """
        local_now = now.astimezone(SHANGHAI)
        today_str = local_now.date().isoformat()
        now_min = local_now.hour * 60 + local_now.minute
        prefer_hk = now_min >= 15 * 60
        settled_count = 0

        with self.db.sessions.begin() as session:
            quotes = self._load_quotes_map(session)
            stmt = select(FundItem).where(FundItem.enabled.is_(True), FundItem.settled_date.is_not(None))
            if item_ids is not None:
                if not item_ids:
                    return 0
                stmt = stmt.where(FundItem.id.in_(item_ids))
            candidates = session.scalars(stmt).all()
            if not candidates:
                return 0

            cand_ids = [c.id for c in candidates]
            txs = session.scalars(
                select(FundTransaction).where(
                    FundTransaction.fund_item_id.in_(cand_ids),
                    FundTransaction.direction == "BUY",
                )
            ).all()
            txs_by_item: dict[int, list[FundTransaction]] = {}
            for tx in txs:
                txs_by_item.setdefault(tx.fund_item_id, []).append(tx)

            stamp = local_now.isoformat(timespec="seconds")
            for item in candidates:
                if not item.settled_date:
                    continue
                quote = _resolve_item_quote(item, quotes, prefer_hk_index=prefer_hk)
                if not quote or quote.get("error") is not None or quote.get("change_pct") is None:
                    continue
                qdate = quote.get("quote_date")
                if not qdate or item.settled_date >= qdate:
                    continue

                atype = (item.asset_type or "OFF_FUND").upper()
                qkind = (quote.get("quote_kind") or "MARKET").upper()
                is_final = False
                if atype == "OFF_FUND":
                    is_final = qkind == "OFFICIAL_NAV" and qdate <= today_str
                elif atype == "HK_STOCK":
                    is_final = qkind == "MARKET" and (qdate < today_str or now_min >= 16 * 60)
                else:
                    is_final = qkind == "MARKET" and (qdate < today_str or now_min >= 15 * 60)
                if not is_final:
                    continue

                pending_buy = 0.0
                if atype == "OFF_FUND":
                    for tx in txs_by_item.get(item.id, []):
                        if tx.trade_date >= qdate and tx.confirm_date > qdate:
                            pending_buy += max(0.0, float(tx.amount))

                earning_base = max(0.0, float(item.current_value) - pending_buy)
                gain = round(earning_base * float(quote["change_pct"]) / 100.0, 2)
                item.current_value = round(max(0.0, float(item.current_value) + gain), 2)
                item.cumulative_profit = round(float(item.cumulative_profit) + gain, 2)
                item.settled_date = qdate
                item.settled_today_profit = gain
                item.updated_at = stamp
                settled_count += 1
        return settled_count

    def scheduled_sip_tick(self) -> list[dict]:
        """Scheduled trigger to auto-book due SIP plans for all users on CN trading days."""
        return self.process_due_sips(self.clock())

    def process_due_sips(self, now: datetime | None = None, *, user_id: int | None = None) -> list[dict]:
        """Idempotently execute all due recurring SIP plans into BUY transactions & current_value.

        - Pure bookkeeping mirroring the user's Alipay/brokerage SIP; never places real orders.
        - Runs today's due plans once CN market opens (>= 09:30 on a CN trading day), and catches up
          any earlier missed trading days (capped at 60 runs/plan/tick for safety).
        - Strictly idempotent via unique `sip_key` (`sip-{plan.id}-{YYYY-MM-DD}`).
        """
        local_now = (now or self.clock()).astimezone(SHANGHAI)
        today = local_now.date()
        today_str = today.isoformat()
        is_trading, _ = is_cn_trading_day(today)
        now_min = local_now.hour * 60 + local_now.minute
        cutoff_str = today_str if (is_trading and now_min >= 9 * 60 + 30) else (today - timedelta(days=1)).isoformat()
        stamp = local_now.isoformat(timespec="seconds")
        executed: list[dict] = []

        with self._sip_lock:
            today_off_codes: list[str] = []
            with self.db.sessions() as probe:
                q = select(FundSipPlan.id, FundSipPlan.fund_item_id, FundSipPlan.next_run_date).where(
                    FundSipPlan.enabled.is_(True),
                    FundSipPlan.next_run_date <= cutoff_str,
                )
                if user_id is not None:
                    q = q.where(FundSipPlan.user_id == user_id)
                probe_rows = list(probe.execute(q).all())
                due_ids = [int(r[0]) for r in probe_rows]
                if probe_rows and is_trading:
                    today_item_ids = {int(r[1]) for r in probe_rows if r[2] == today_str}
                    if today_item_ids:
                        off_items = probe.scalars(
                            select(FundItem).where(
                                FundItem.id.in_(today_item_ids),
                                FundItem.enabled.is_(True),
                            )
                        ).all()
                        for it in off_items:
                            if (it.asset_type or "OFF_FUND").upper() == "OFF_FUND" and (it.fund_code or "").strip():
                                today_off_codes.append(it.fund_code.strip())
            if not due_ids:
                return executed

            # Query live subscription / SIP suspension & daily limit OUTSIDE the SQLite write transaction.
            purchase_statuses: dict[str, dict] = {}
            if today_off_codes:
                try:
                    purchase_statuses = dict(self.purchase_status_fetcher(today_off_codes) or {})
                except Exception:
                    purchase_statuses = {}

            with self.db.sessions.begin() as session:
                plans = session.scalars(
                    select(FundSipPlan).where(FundSipPlan.id.in_(due_ids)).order_by(FundSipPlan.id)
                ).all()
                touched_items: set[int] = set()
                for plan in plans:
                    if not plan.enabled:
                        continue
                    item = session.get(FundItem, plan.fund_item_id)
                    if item is None or not item.enabled:
                        continue
                    start_dt = date.fromisoformat(plan.start_date)
                    cdays = int(item.confirm_days) if item.confirm_days is not None else 1
                    mhd = (
                        int(plan.min_hold_days)
                        if plan.min_hold_days is not None
                        else (
                            int(item.default_hold_days)
                            if item.default_hold_days is not None
                            else (0 if (item.asset_type or "OFF_FUND") != "OFF_FUND" else 7)
                        )
                    )
                    sched_label = format_sip_schedule(
                        plan.frequency, weekday=plan.weekday, day_of_month=plan.day_of_month
                    )
                    amount = round(max(0.0, float(plan.amount)), 2)
                    if amount <= 0:
                        continue

                    iterations = 0
                    item_market = (item.market or "CN").upper()
                    item_atype = (item.asset_type or "OFF_FUND").upper()
                    item_fcode = (item.fund_code or "").strip()
                    while plan.next_run_date <= cutoff_str and iterations < 60:
                        iterations += 1
                        run_dt = date.fromisoformat(plan.next_run_date)
                        # Guard against overseas (US/HK Christmas, Thanksgiving, Good Friday, etc.) or CN holidays
                        if not is_market_sip_day(run_dt, item_market):
                            deferred = current_or_next_market_day(run_dt, item_market)
                            plan.next_run_date = deferred.isoformat()
                            plan.updated_at = stamp
                            if plan.next_run_date > cutoff_str:
                                break
                            continue
                        run_str = run_dt.isoformat()
                        skey = f"sip-{plan.id}-{run_str}"
                        existing_tx = session.scalar(
                            select(FundTransaction.id).where(FundTransaction.sip_key == skey)
                        )

                        # Live QDII / off-exchange fund suspension or daily purchase-limit gate (today only).
                        if existing_tx is None and run_str == today_str and item_atype == "OFF_FUND" and item_fcode:
                            allowed, skip_reason = evaluate_sip_purchase_gate(
                                purchase_statuses.get(item_fcode), amount
                            )
                            if not allowed:
                                plan.last_skip_date = run_str
                                plan.last_skip_reason = skip_reason or "今日暂停申购，已自动跳过"
                                next_dt = compute_next_sip_date(
                                    plan.frequency,
                                    start_dt,
                                    weekday=plan.weekday,
                                    day_of_month=plan.day_of_month,
                                    after_date=run_dt,
                                    market=item_market,
                                )
                                plan.next_run_date = next_dt.isoformat()
                                plan.updated_at = stamp
                                executed.append(
                                    {
                                        "plan_id": plan.id,
                                        "fund_item_id": item.id,
                                        "trade_date": run_str,
                                        "amount": amount,
                                        "skipped": True,
                                        "reason": plan.last_skip_reason,
                                    }
                                )
                                continue

                        if existing_tx is None:
                            confirm_str = estimate_confirm_date(run_dt, True, confirm_days=cdays).isoformat()
                            note_text = f"自动定投 · {sched_label}"
                            if plan.note:
                                note_text = f"{note_text}（{plan.note}）"
                            tx = FundTransaction(
                                fund_item_id=item.id,
                                direction="BUY",
                                trade_date=run_str,
                                before_cutoff=True,
                                confirm_date=confirm_str,
                                amount=amount,
                                remaining_amount=amount,
                                min_hold_days=mhd,
                                note=note_text,
                                sip_key=skey,
                                created_at=stamp,
                            )
                            session.add(tx)
                            item.current_value = round(float(item.current_value) + amount, 2)
                            item.updated_at = stamp
                            touched_items.add(item.id)
                            plan.last_run_date = run_str
                            if plan.last_skip_date and plan.last_skip_date < run_str:
                                plan.last_skip_date = None
                                plan.last_skip_reason = ""
                            plan.total_runs = int(plan.total_runs or 0) + 1
                            plan.total_invested = round(float(plan.total_invested or 0.0) + amount, 2)
                            executed.append(
                                {
                                    "plan_id": plan.id,
                                    "fund_item_id": item.id,
                                    "trade_date": run_str,
                                    "amount": amount,
                                }
                            )
                        next_dt = compute_next_sip_date(
                            plan.frequency,
                            start_dt,
                            weekday=plan.weekday,
                            day_of_month=plan.day_of_month,
                            after_date=run_dt,
                            market=item_market,
                        )
                        plan.next_run_date = next_dt.isoformat()
                        plan.updated_at = stamp

                if touched_items:
                    session.flush()
                    for iid in touched_items:
                        self._recompute_item_lots(session, iid)
        return executed

    def scheduled_tick(self) -> dict | None:
        """Multi-user shared-quote scheduler: one shared fetch, independent per-user reports."""
        now = self.clock().astimezone(SHANGHAI)
        is_trading, _covered = is_cn_trading_day(now.date())
        if not is_trading:
            return None
        self.process_due_sips(now)
        today = now.date().isoformat()
        now_minute = now.hour * 60 + now.minute

        due_users: list[tuple[int, str]] = []
        with self.db.sessions() as session:
            users = session.scalars(select(FundUser).order_by(FundUser.id)).all()
            for user in users:
                target_minute = _minute_of(user.report_time or "14:35")
                if now_minute < target_minute or now_minute > min(14 * 60 + 58, target_minute + 20):
                    continue
                slot_key = f"fund-daily u{user.id} {today}"
                if session.scalar(select(FundReport.id).where(FundReport.slot_key == slot_key)):
                    continue
                has_pool = session.scalar(
                    select(FundPool.id).where(FundPool.user_id == user.id, FundPool.enabled.is_(True)).limit(1)
                )
                if has_pool:
                    due_users.append((int(user.id), slot_key))

        if not due_users:
            return None

        due_ids = [uid for uid, _ in due_users]
        with self.db.sessions() as session:
            items = session.scalars(
                select(FundItem)
                .join(FundPool, FundItem.pool_id == FundPool.id)
                .where(FundPool.user_id.in_(due_ids), FundPool.enabled.is_(True), FundItem.enabled.is_(True))
            ).all()
        self._refresh_items(items, now, force=True)

        first_result = None
        for uid, slot_key in due_users:
            try:
                res = self.run_check(
                    user_id=uid,
                    trigger_type="scheduled",
                    notify=True,
                    slot_key=slot_key,
                    refresh_first=False,
                )
                if first_result is None:
                    first_result = res
            except Exception:
                continue
        return first_result

    def scheduled_close_refresh(self) -> dict | None:
        """Refresh CN closing prices right after 15:00 across ALL users (shared batch, no push)."""
        now = self.clock().astimezone(SHANGHAI)
        is_trading, _covered = is_cn_trading_day(now.date())
        if not is_trading:
            return None
        self.process_due_sips(now)
        with self.db.sessions() as session:
            items = session.scalars(select(FundItem).where(FundItem.enabled.is_(True))).all()
        self._refresh_items(items, now, force=True)
        return self.dashboard(user_id=self.get_owner_id())

    def scheduled_hk_close_refresh(self) -> dict | None:
        """Refresh Hong Kong market items right after 16:00 HKEX close (shared batch, no push)."""
        now = self.clock().astimezone(SHANGHAI)
        is_trading, _covered = is_cn_trading_day(now.date())
        if not is_trading:
            return None
        with self.db.sessions() as session:
            items = session.scalars(
                select(FundItem).where(FundItem.enabled.is_(True), FundItem.market == "HK")
            ).all()
        if not items:
            return None
        self._refresh_items(items, now, force=True)
        return self.dashboard(user_id=self.get_owner_id())

    def scheduled_official_nav_refresh(self) -> dict | None:
        """Refresh published evening Official NAVs for off-exchange funds (21:35 / 22:35, no push)."""
        now = self.clock().astimezone(SHANGHAI)
        is_trading, _covered = is_cn_trading_day(now.date())
        if not is_trading:
            return None
        with self.db.sessions() as session:
            items = session.scalars(
                select(FundItem).where(
                    FundItem.enabled.is_(True),
                    FundItem.asset_type == "OFF_FUND",
                    FundItem.fund_code != "",
                )
            ).all()
        if not items:
            return None
        self._refresh_items(items, now, force=True)
        return self.dashboard(user_id=self.get_owner_id())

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

    def _evaluate_user(
        self, session, user_id: int, as_of: date, quotes: dict[str, dict], *, prefer_hk_index: bool = False
    ) -> list[dict]:
        pools = session.scalars(
            select(FundPool).where(FundPool.user_id == user_id).order_by(FundPool.sort_order, FundPool.id)
        ).all()
        pool_ids = [p.id for p in pools]
        items = (
            session.scalars(
                select(FundItem).where(FundItem.pool_id.in_(pool_ids)).order_by(FundItem.sort_order, FundItem.id)
            ).all()
            if pool_ids
            else []
        )
        item_ids = [i.id for i in items]
        txs = (
            session.scalars(
                select(FundTransaction)
                .where(FundTransaction.fund_item_id.in_(item_ids))
                .order_by(FundTransaction.trade_date, FundTransaction.id)
            ).all()
            if item_ids
            else []
        )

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
                rules=pool.rules_json,
            )
            evaluated.append(
                evaluate_pool(cfg, items_by_pool.get(pool.id, []), quotes, as_of, prefer_hk_index=prefer_hk_index)
            )
        return evaluated

    def refresh_quotes(self, user_id: int | None = None, *, force: bool = True) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI)
        with self.db.sessions() as session:
            items = session.scalars(
                select(FundItem)
                .join(FundPool, FundItem.pool_id == FundPool.id)
                .where(FundPool.user_id == uid, FundItem.enabled.is_(True))
            ).all()
        self._refresh_items(items, now, force=force)
        return self.dashboard(user_id=uid)

    def run_check(
        self,
        *,
        user_id: int | None = None,
        trigger_type: str = "manual",
        notify: bool = False,
        slot_key: str | None = None,
        force_notify: bool = False,
        refresh_first: bool = True,
    ) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI)

        with self.db.sessions() as session:
            if slot_key and session.scalar(select(FundReport.id).where(FundReport.slot_key == slot_key)):
                existing = session.scalar(select(FundReport).where(FundReport.slot_key == slot_key))
                return {"report": self._row_dict(existing), "delivery": None, "duplicate": True}
            items = session.scalars(
                select(FundItem)
                .join(FundPool, FundItem.pool_id == FundPool.id)
                .where(FundPool.user_id == uid, FundItem.enabled.is_(True))
            ).all()

        if refresh_first:
            self._refresh_items(items, now, force=True)

        prefer_hk = is_hk_trading_day(now.date()) and now.hour * 60 + now.minute >= 15 * 60
        today_str = now.date().isoformat()
        with self.db.sessions.begin() as session:
            user = session.get(FundUser, uid)
            quotes = self._load_quotes_map(session)
            evaluated = self._evaluate_user(session, uid, now.date(), quotes, prefer_hk_index=prefer_hk)
            sip_rows = session.execute(
                select(FundTransaction.amount, FundItem.name)
                .join(FundItem, FundTransaction.fund_item_id == FundItem.id)
                .join(FundPool, FundItem.pool_id == FundPool.id)
                .where(
                    FundPool.user_id == uid,
                    FundTransaction.trade_date == today_str,
                    FundTransaction.sip_key.is_not(None),
                )
                .order_by(FundTransaction.id)
            ).all()
            today_sips = [{"item_name": r[1], "amount": float(r[0])} for r in sip_rows]
            skip_rows = session.execute(
                select(FundSipPlan.last_skip_reason, FundItem.name)
                .join(FundItem, FundSipPlan.fund_item_id == FundItem.id)
                .where(
                    FundSipPlan.user_id == uid,
                    FundSipPlan.last_skip_date == today_str,
                )
                .order_by(FundSipPlan.id)
            ).all()
            skipped_sips = [
                {"item_name": r[1], "reason": (r[0] or "暂停申购，已跳过")}
                for r in skip_rows
                if r[0]
            ]
            title, body, has_action = format_daily_report(
                evaluated, now, today_sips=today_sips, skipped_sips=skipped_sips
            )
            report = FundReport(
                user_id=uid,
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
            user_key = self._user_sendkey(user) if user else ""

        delivery_dict = None
        if notify:
            delivery_dict = deliver_fund_message(
                self.db,
                user_id=uid,
                report_id=report_dict["id"],
                trigger_type=trigger_type,
                title=report_dict["title"],
                body=report_dict["body"],
                now=now,
                sendkey=user_key,
                sender=self.sender,
                force=force_notify,
            )
        return {"report": report_dict, "delivery": delivery_dict, "duplicate": False}

    def send_test_notification(self, user_id: int | None = None) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI)
        with self.db.sessions() as session:
            user = session.get(FundUser, uid)
            user_key = self._user_sendkey(user) if user else ""
        title = "基金纪律雷达 · 微信通道测试"
        body = (
            f"测试时间：{now:%Y-%m-%d %H:%M}（北京时间）\n\n"
            "你的个人微信推送通道已绑定成功！每个交易日按你的提醒时间发送基金纪律日报。\n\n"
            f"[打开我的基金页]({FUND_SITE})"
        )
        return deliver_fund_message(
            self.db,
            user_id=uid,
            report_id=None,
            trigger_type="test",
            title=title,
            body=body,
            now=now,
            sendkey=user_key,
            sender=self.sender,
            force=True,
        )

    def _sip_view(
        self,
        plan: FundSipPlan,
        item_name: str,
        pool_name: str,
        item_market: str = "CN",
        *,
        can_undo_last: bool = False,
    ) -> dict:
        return {
            "id": plan.id,
            "fund_item_id": plan.fund_item_id,
            "item_name": item_name,
            "pool_name": pool_name,
            "market": item_market,
            "amount": round(float(plan.amount), 2),
            "frequency": plan.frequency,
            "weekday": int(plan.weekday),
            "day_of_month": int(plan.day_of_month),
            "schedule_label": format_sip_schedule(
                plan.frequency, weekday=plan.weekday, day_of_month=plan.day_of_month
            ),
            "start_date": plan.start_date,
            "next_run_date": plan.next_run_date,
            "last_run_date": plan.last_run_date,
            "last_skip_date": plan.last_skip_date,
            "last_skip_reason": plan.last_skip_reason or "",
            "can_undo_last": bool(can_undo_last),
            "min_hold_days": plan.min_hold_days,
            "total_runs": int(plan.total_runs or 0),
            "total_invested": round(float(plan.total_invested or 0.0), 2),
            "note": plan.note or "",
            "enabled": bool(plan.enabled),
        }

    def dashboard(self, user_id: int | None = None) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI)
        self.process_due_sips(now, user_id=uid)
        with self.db.sessions() as session:
            user = session.get(FundUser, uid)
            if user is None:
                raise FundAuthError(404, "账号不存在")
            quotes = self._load_quotes_map(session)
            today_d = now.date()
            is_open, calendar_covered = is_cn_trading_day(today_d)
            hk_open = is_hk_trading_day(today_d)
            us_open = is_us_trading_day(today_d)
            now_min = now.hour * 60 + now.minute
            if not is_open:
                market_phase = "HOLIDAY"
            elif now_min < 9 * 60 + 30:
                market_phase = "PRE_OPEN"
            else:
                market_phase = "TRADING" if now_min < 15 * 60 else "CLOSED"

            if not hk_open:
                hk_market_phase = "HOLIDAY"
            elif now_min < 9 * 60 + 30:
                hk_market_phase = "PRE_OPEN"
            else:
                hk_market_phase = "TRADING" if now_min < 16 * 60 else "CLOSED"

            us_market_phase = "HOLIDAY" if not us_open else market_phase

            prefer_hk = is_open and hk_open and now_min >= 15 * 60
            pools = self._evaluate_user(session, uid, today_d, quotes, prefer_hk_index=prefer_hk)
            item_meta: dict[int, tuple[str, str, str]] = {}
            for p in pools:
                pm = p.get("pool_market") or "CN"
                if pm == "HK":
                    p["pool_phase"] = hk_market_phase
                elif pm == "US":
                    p["pool_phase"] = us_market_phase
                elif pm == "MIXED":
                    p["pool_phase"] = "TRADING" if ("TRADING" in (market_phase, hk_market_phase)) else market_phase
                else:
                    p["pool_phase"] = market_phase
                for it in p["items"]:
                    imkt = (it.get("market") or "CN").upper()
                    item_meta[int(it["id"])] = (it["name"], p["pool"]["name"], imkt)
                    it["sip_plans"] = []
                    it["market_holiday"] = market_holiday_reason(today_d, imkt)
                    it["next_sip_trading_date"] = next_market_trading_day(today_d, imkt).isoformat()

            raw_sips = session.scalars(
                select(FundSipPlan)
                .where(FundSipPlan.user_id == uid)
                .order_by(FundSipPlan.enabled.desc(), FundSipPlan.id.asc())
            ).all()
            candidate_keys = [
                f"sip-{sp.id}-{sp.last_run_date}"
                for sp in raw_sips
                if sp.last_run_date
            ]
            existing_sip_keys = (
                set(
                    session.scalars(
                        select(FundTransaction.sip_key).where(FundTransaction.sip_key.in_(candidate_keys))
                    ).all()
                )
                if candidate_keys
                else set()
            )
            sip_views: list[dict] = []
            sips_by_item: dict[int, list[dict]] = {}
            for sp in raw_sips:
                iname, pname, imkt = item_meta.get(int(sp.fund_item_id), ("未知标的", "", "CN"))
                can_undo = bool(sp.last_run_date and f"sip-{sp.id}-{sp.last_run_date}" in existing_sip_keys)
                sv = self._sip_view(sp, iname, pname, imkt, can_undo_last=can_undo)
                sip_views.append(sv)
                sips_by_item.setdefault(int(sp.fund_item_id), []).append(sv)
            for p in pools:
                for it in p["items"]:
                    it["sip_plans"] = sips_by_item.get(int(it["id"]), [])

            latest_report = session.scalar(
                select(FundReport).where(FundReport.user_id == uid).order_by(FundReport.id.desc()).limit(1)
            )
            latest_delivery = session.scalar(
                select(FundDelivery).where(FundDelivery.user_id == uid).order_by(FundDelivery.id.desc()).limit(1)
            )
            quota = fund_notification_quota(session, now, user_id=uid)

            enabled = [p for p in pools if p["pool"]["enabled"]]
            summary = {
                "total_budget": round(sum(p["pool"]["total_budget"] for p in enabled), 2),
                "total_value": round(sum(p["metrics"]["current_value"] for p in enabled), 2),
                "total_est_value": round(sum(p["metrics"]["est_current_value"] for p in enabled), 2),
                "total_eligible_sell": round(sum(p["metrics"]["eligible_sell_amount"] for p in enabled), 2),
                "total_locked": round(sum(p["metrics"]["locked_amount"] for p in enabled), 2),
                "total_cumulative_profit": round(sum(p["metrics"]["cumulative_profit"] for p in enabled), 2),
                "total_est_today_profit": round(sum(p["metrics"]["est_today_profit"] for p in enabled), 2),
                "total_est_cumulative_profit": round(sum(p["metrics"]["est_cumulative_profit"] for p in enabled), 2),
                "all_settled_today": bool(enabled) and all(p["metrics"]["all_settled_today"] for p in enabled),
                "action_count": sum(1 for p in enabled if p["decision"]["has_action"]),
                "error_count": sum(1 for p in enabled if p["decision"]["action"] == "DATA_UNAVAILABLE"),
                "active_sip_count": sum(1 for s in sip_views if s["enabled"]),
            }
            profile = self._user_profile_dict(user)
            return {
                "as_of": now.isoformat(timespec="seconds"),
                "trade_date": now.date().isoformat(),
                "next_trading_date": next_trading_day(now.date()).isoformat(),
                "is_trading_day": is_open,
                "market_phase": market_phase,
                "hk_market_phase": hk_market_phase,
                "calendar_covered": calendar_covered,
                "user": profile,
                "summary": summary,
                "pools": pools,
                "sip_plans": sip_views,
                "settings": {
                    "notifications_enabled": bool(user.notifications_enabled),
                    "report_time": user.report_time,
                    "daily_limit": user.daily_limit,
                    "discipline_notice": user.discipline_notice,
                    "nickname": user.nickname,
                    "updated_at": user.updated_at,
                },
                "status": {
                    "sendkey_configured": profile["sendkey_configured"],
                    "sendkey_masked": profile["sendkey_masked"],
                    "hithink_configured": bool(os.getenv("HITHINK_FINANCE_API_KEY", "").strip()),
                    "scheduler_enabled": self.scheduler_enabled,
                    "next_report_at": self._next_report_at(now, user.report_time) if self.scheduler_enabled else None,
                    "quota": quota,
                },
                "latest_report": self._row_dict(latest_report) if latest_report else None,
                "latest_delivery": self._row_dict(latest_delivery) if latest_delivery else None,
            }

    def history(self, user_id: int | None = None, limit: int = 30) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        with self.db.sessions() as session:
            reports = session.scalars(
                select(FundReport).where(FundReport.user_id == uid).order_by(FundReport.id.desc()).limit(limit)
            ).all()
            deliveries = session.scalars(
                select(FundDelivery).where(FundDelivery.user_id == uid).order_by(FundDelivery.id.desc()).limit(limit)
            ).all()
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

    # ------------------------------------------------------------------
    # Tenant-scoped CRUD (strictly verifies user_id ownership on every call)
    # ------------------------------------------------------------------

    def create_pool(self, data: dict, *, user_id: int | None = None) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        rules = normalize_rules(data.get("rules"))
        with self.db.sessions.begin() as session:
            base_slug = _slugify(data.get("slug") or data["name"])
            slug = base_slug
            suffix = 2
            while session.scalar(select(FundPool.id).where(FundPool.user_id == uid, FundPool.slug == slug)):
                slug = f"{base_slug}-{suffix}"
                suffix += 1
            order = (
                session.scalar(
                    select(FundPool.sort_order)
                    .where(FundPool.user_id == uid)
                    .order_by(FundPool.sort_order.desc())
                    .limit(1)
                )
                or 0
            ) + 1
            pool = FundPool(
                user_id=uid,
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
                rules_json=rules,
                notes=(data.get("notes") or "").strip(),
                sort_order=order,
                enabled=bool(data.get("enabled", True)),
                created_at=now,
                updated_at=now,
            )
            session.add(pool)
            session.flush()
            return self._row_dict(pool)

    def update_pool(self, pool_id: int, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        updates = dict(data)
        if "rules" in updates:
            updates["rules_json"] = normalize_rules(updates.pop("rules"))
        with self.db.sessions.begin() as session:
            pool = session.scalar(select(FundPool).where(FundPool.id == pool_id, FundPool.user_id == uid))
            if pool is None:
                return None
            for key, value in updates.items():
                if isinstance(value, str):
                    value = value.strip()
                setattr(pool, key, value)
            pool.updated_at = now
            return self._row_dict(pool)

    def delete_pool(self, pool_id: int, *, user_id: int | None = None) -> bool:
        uid = user_id if user_id is not None else self.get_owner_id()
        with self.db.sessions.begin() as session:
            pool = session.scalar(select(FundPool).where(FundPool.id == pool_id, FundPool.user_id == uid))
            if pool is None:
                return False
            # Explicitly clear child transactions & items before deleting pool so deletion
            # always succeeds cleanly even on migrated SQLite schemas.
            item_ids = list(session.scalars(select(FundItem.id).where(FundItem.pool_id == pool.id)).all())
            if item_ids:
                for sp in session.scalars(select(FundSipPlan).where(FundSipPlan.fund_item_id.in_(item_ids))).all():
                    session.delete(sp)
                for tx in session.scalars(select(FundTransaction).where(FundTransaction.fund_item_id.in_(item_ids))).all():
                    session.delete(tx)
                for it in session.scalars(select(FundItem).where(FundItem.id.in_(item_ids))).all():
                    session.delete(it)
            session.delete(pool)
            return True

    def _normalize_item_fields(self, data: dict, existing: FundItem | None = None) -> dict:
        atype = str(data.get("asset_type") or (existing.asset_type if existing else "OFF_FUND")).upper()
        name = str(data.get("name") if "name" in data else (existing.name if existing else "")).strip()
        raw_fund = str(data.get("fund_code") if "fund_code" in data else (existing.fund_code if existing else "")).strip()
        raw_proxy = str(
            data.get("proxy_etf_code") if "proxy_etf_code" in data else (existing.proxy_etf_code if existing else "")
        ).strip()

        if atype == "OFF_FUND":
            fund_code = normalize_fund_code(raw_fund) if raw_fund else ""
            if raw_proxy:
                proxy_type = "HK_STOCK" if (raw_proxy.upper().endswith(".HK") or raw_proxy.upper() in ("HSTECH", "HSI", "HSCEI")) else "ETF"
                proxy_code = normalize_market_code(raw_proxy, proxy_type)
            else:
                proxy_code = ""
            if not fund_code and not proxy_code:
                raise ValueError("场外基金请至少填写 6 位基金代码（如 018344）或兜底 ETF 代码")
        else:
            ticker_raw = raw_proxy or raw_fund
            proxy_code = normalize_market_code(ticker_raw, atype)
            fund_code = ""

        explicit_market = data.get("market") if "market" in data else (existing.market if existing and "asset_type" not in data else None)
        explicit_confirm = (
            data.get("confirm_days")
            if "confirm_days" in data
            else (existing.confirm_days if existing and "asset_type" not in data and "market" not in data else None)
        )
        market, confirm_days = infer_market_and_confirm(
            asset_type=atype,
            name=name,
            proxy_etf_code=proxy_code,
            market=explicit_market,
            confirm_days=explicit_confirm,
        )

        if "default_hold_days" in data and data["default_hold_days"] is not None:
            default_hold_days = int(data["default_hold_days"])
        elif existing is not None and "asset_type" not in data:
            default_hold_days = int(existing.default_hold_days)
        elif atype in ("ETF", "A_STOCK", "HK_STOCK"):
            default_hold_days = 0
        else:
            sc_for_hold = str(data.get("share_class") or (existing.share_class if existing else "C")).upper()
            default_hold_days = 30 if sc_for_hold == "A" else 7

        if "share_class" in data and data["share_class"] is not None:
            share_class = str(data["share_class"]).strip().upper()
        elif existing is not None and "asset_type" not in data:
            share_class = existing.share_class
        elif atype == "ETF":
            share_class = "ETF"
        elif atype in ("A_STOCK", "HK_STOCK"):
            share_class = "OTHER"
        else:
            share_class = "C"

        return {
            "asset_type": atype,
            "market": market,
            "confirm_days": confirm_days,
            "fund_code": fund_code,
            "proxy_etf_code": proxy_code,
            "default_hold_days": default_hold_days,
            "share_class": share_class,
        }

    def create_item(self, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        norm = self._normalize_item_fields(data)
        with self.db.sessions.begin() as session:
            pool = session.scalar(select(FundPool).where(FundPool.id == data["pool_id"], FundPool.user_id == uid))
            if pool is None:
                return None
            order = (
                session.scalar(
                    select(FundItem.sort_order)
                    .where(FundItem.pool_id == pool.id)
                    .order_by(FundItem.sort_order.desc())
                    .limit(1)
                )
                or 0
            ) + 1
            item = FundItem(
                pool_id=pool.id,
                name=data["name"].strip(),
                asset_type=norm["asset_type"],
                market=norm["market"],
                confirm_days=norm["confirm_days"],
                position_ratio=data.get("position_ratio"),
                fund_code=norm["fund_code"],
                share_class=norm["share_class"],
                proxy_etf_code=norm["proxy_etf_code"],
                proxy_etf_name=(data.get("proxy_etf_name") or "").strip(),
                default_hold_days=norm["default_hold_days"],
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

    def _get_owned_item(self, session, item_id: int, user_id: int) -> FundItem | None:
        return session.scalar(
            select(FundItem)
            .join(FundPool, FundItem.pool_id == FundPool.id)
            .where(FundItem.id == item_id, FundPool.user_id == user_id)
        )

    def update_item(self, item_id: int, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            item = self._get_owned_item(session, item_id, uid)
            if item is None:
                return None
            if "pool_id" in data:
                target_pool = session.scalar(
                    select(FundPool).where(FundPool.id == data["pool_id"], FundPool.user_id == uid)
                )
                if target_pool is None:
                    raise ValueError("目标方向池不存在")
            norm = self._normalize_item_fields(data, existing=item)
            merged = {**data, **norm}
            for key, value in merged.items():
                if isinstance(value, str):
                    value = value.strip()
                setattr(item, key, value)
            item.updated_at = now
            return self._row_dict(item)

    def delete_item(self, item_id: int, *, user_id: int | None = None) -> bool:
        uid = user_id if user_id is not None else self.get_owner_id()
        with self.db.sessions.begin() as session:
            item = self._get_owned_item(session, item_id, uid)
            if item is None:
                return False
            for sp in session.scalars(select(FundSipPlan).where(FundSipPlan.fund_item_id == item.id)).all():
                session.delete(sp)
            for tx in session.scalars(select(FundTransaction).where(FundTransaction.fund_item_id == item.id)).all():
                session.delete(tx)
            session.delete(item)
            return True

    # ------------------------------------------------------------------
    # Recurring SIP auto-bookkeeping plans (tenant-scoped CRUD)
    # ------------------------------------------------------------------

    def create_sip_plan(self, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now_dt = self.clock().astimezone(SHANGHAI)
        stamp = now_dt.isoformat(timespec="seconds")
        freq = str(data.get("frequency") or "WEEKLY").upper()
        weekday = max(1, min(5, int(data.get("weekday", 1))))
        day_of_month = max(1, min(31, int(data.get("day_of_month", 1))))
        amount = round(float(data["amount"]), 2)
        if amount <= 0:
            raise ValueError("定投金额必须大于 0")
        start_dt = date.fromisoformat(data["start_date"]) if data.get("start_date") else now_dt.date()
        if start_dt < now_dt.date() - timedelta(days=365):
            raise ValueError("开始日期不能早于一年前")

        with self.db.sessions.begin() as session:
            item = self._get_owned_item(session, int(data["fund_item_id"]), uid)
            if item is None:
                return None
            item_market = (item.market or "CN").upper()
            next_dt = compute_next_sip_date(
                freq, start_dt, weekday=weekday, day_of_month=day_of_month, market=item_market
            )
            plan = FundSipPlan(
                user_id=uid,
                fund_item_id=item.id,
                amount=amount,
                frequency=freq,
                weekday=weekday,
                day_of_month=day_of_month,
                start_date=start_dt.isoformat(),
                next_run_date=next_dt.isoformat(),
                last_run_date=None,
                min_hold_days=int(data["min_hold_days"]) if data.get("min_hold_days") is not None else None,
                total_runs=0,
                total_invested=0.0,
                note=(data.get("note") or "").strip(),
                enabled=bool(data.get("enabled", True)),
                created_at=stamp,
                updated_at=stamp,
            )
            session.add(plan)
            session.flush()
            plan_id = int(plan.id)

        # Immediately execute if enabled and start_date is already due today (after 09:30)
        if bool(data.get("enabled", True)):
            self.process_due_sips(now_dt, user_id=uid)

        dash = self.dashboard(user_id=uid)
        found = next((s for s in dash["sip_plans"] if s["id"] == plan_id), None)
        return {**(found or {"id": plan_id}), "dashboard": dash}

    def update_sip_plan(self, sip_id: int, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now_dt = self.clock().astimezone(SHANGHAI)
        today = now_dt.date()
        now_min = now_dt.hour * 60 + now_dt.minute
        stamp = now_dt.isoformat(timespec="seconds")

        with self.db.sessions.begin() as session:
            plan = session.scalar(
                select(FundSipPlan).where(FundSipPlan.id == sip_id, FundSipPlan.user_id == uid)
            )
            if plan is None:
                return None
            was_enabled = bool(plan.enabled)
            schedule_changed = False

            if "fund_item_id" in data and data["fund_item_id"] is not None:
                item = self._get_owned_item(session, int(data["fund_item_id"]), uid)
                if item is None:
                    raise ValueError("所选标的不存在")
                plan.fund_item_id = item.id
            if "amount" in data and data["amount"] is not None:
                amt = round(float(data["amount"]), 2)
                if amt <= 0:
                    raise ValueError("定投金额必须大于 0")
                plan.amount = amt
            if "frequency" in data and data["frequency"] is not None:
                plan.frequency = str(data["frequency"]).upper()
                schedule_changed = True
            if "weekday" in data and data["weekday"] is not None:
                plan.weekday = max(1, min(5, int(data["weekday"])))
                schedule_changed = True
            if "day_of_month" in data and data["day_of_month"] is not None:
                plan.day_of_month = max(1, min(31, int(data["day_of_month"])))
                schedule_changed = True
            if "start_date" in data and data["start_date"] is not None:
                sd = date.fromisoformat(data["start_date"])
                if sd < today - timedelta(days=365):
                    raise ValueError("开始日期不能早于一年前")
                plan.start_date = sd.isoformat()
                schedule_changed = True
            if "min_hold_days" in data:
                plan.min_hold_days = int(data["min_hold_days"]) if data["min_hold_days"] is not None else None
            if "note" in data and data["note"] is not None:
                plan.note = str(data["note"]).strip()
            if "enabled" in data and data["enabled"] is not None:
                plan.enabled = bool(data["enabled"])

            resumed = (not was_enabled) and bool(plan.enabled)
            start_dt = date.fromisoformat(plan.start_date)
            last_dt = date.fromisoformat(plan.last_run_date) if plan.last_run_date else None
            bound_item = session.get(FundItem, plan.fund_item_id)
            item_market = ((bound_item.market if bound_item else None) or "CN").upper()
            if resumed and not schedule_changed:
                # Resuming after a pause never retroactively dumps skipped days during the pause.
                resume_floor = today if now_min < 14 * 60 + 55 else (today + timedelta(days=1))
                eff_after = max(last_dt, resume_floor - timedelta(days=1)) if last_dt else (resume_floor - timedelta(days=1))
                plan.next_run_date = compute_next_sip_date(
                    plan.frequency,
                    start_dt,
                    weekday=plan.weekday,
                    day_of_month=plan.day_of_month,
                    after_date=eff_after,
                    market=item_market,
                ).isoformat()
            elif schedule_changed:
                after = last_dt if (last_dt is not None and last_dt >= start_dt) else None
                plan.next_run_date = compute_next_sip_date(
                    plan.frequency,
                    start_dt,
                    weekday=plan.weekday,
                    day_of_month=plan.day_of_month,
                    after_date=after,
                    market=item_market,
                ).isoformat()
            plan.updated_at = stamp
            enabled_now = bool(plan.enabled)

        if enabled_now:
            self.process_due_sips(now_dt, user_id=uid)

        dash = self.dashboard(user_id=uid)
        found = next((s for s in dash["sip_plans"] if s["id"] == sip_id), None)
        return {**(found or {"id": sip_id}), "dashboard": dash}

    def delete_sip_plan(self, sip_id: int, *, user_id: int | None = None) -> bool:
        uid = user_id if user_id is not None else self.get_owner_id()
        with self.db.sessions.begin() as session:
            plan = session.scalar(
                select(FundSipPlan).where(FundSipPlan.id == sip_id, FundSipPlan.user_id == uid)
            )
            if plan is None:
                return False
            session.delete(plan)
            return True

    def skip_next_sip(self, sip_id: int, *, user_id: int | None = None) -> dict | None:
        """Manually skip the plan's upcoming installment (e.g. Alipay channel suspension / personal skip)."""
        uid = user_id if user_id is not None else self.get_owner_id()
        now_dt = self.clock().astimezone(SHANGHAI)
        stamp = now_dt.isoformat(timespec="seconds")
        with self._sip_lock:
            with self.db.sessions.begin() as session:
                plan = session.scalar(
                    select(FundSipPlan).where(FundSipPlan.id == sip_id, FundSipPlan.user_id == uid)
                )
                if plan is None:
                    return None
                skipped_date = plan.next_run_date
                bound_item = session.get(FundItem, plan.fund_item_id)
                item_market = ((bound_item.market if bound_item else None) or "CN").upper()
                start_dt = date.fromisoformat(plan.start_date)
                next_dt = compute_next_sip_date(
                    plan.frequency,
                    start_dt,
                    weekday=plan.weekday,
                    day_of_month=plan.day_of_month,
                    after_date=date.fromisoformat(skipped_date),
                    market=item_market,
                )
                plan.last_skip_date = skipped_date
                plan.last_skip_reason = "手动跳过本期"
                plan.next_run_date = next_dt.isoformat()
                plan.updated_at = stamp
                next_str = plan.next_run_date

        dash = self.dashboard(user_id=uid)
        found = next((s for s in dash["sip_plans"] if s["id"] == sip_id), None)
        return {
            **(found or {"id": sip_id}),
            "skipped_date": skipped_date,
            "next_run_date": next_str,
            "dashboard": dash,
        }

    def undo_last_sip(self, sip_id: int, *, user_id: int | None = None) -> dict | None:
        """Undo the most recent auto-booked SIP transaction and deduct its amount from holdings."""
        uid = user_id if user_id is not None else self.get_owner_id()
        now_dt = self.clock().astimezone(SHANGHAI)
        stamp = now_dt.isoformat(timespec="seconds")
        with self._sip_lock:
            with self.db.sessions.begin() as session:
                plan = session.scalar(
                    select(FundSipPlan).where(FundSipPlan.id == sip_id, FundSipPlan.user_id == uid)
                )
                if plan is None:
                    return None
                if not plan.last_run_date:
                    raise ValueError("该定投尚无可撤销的自动记账记录")
                undone_date = plan.last_run_date
                skey = f"sip-{plan.id}-{undone_date}"
                tx = session.scalar(
                    select(FundTransaction).where(FundTransaction.sip_key == skey)
                )
                if tx is None:
                    raise ValueError("最近一次定投记录已不存在，无需重复撤销")
                undone_amt = round(float(tx.amount), 2)
                item_id = int(tx.fund_item_id)
                session.execute(delete(FundTransaction).where(FundTransaction.id == tx.id))
                self._recompute_item_lots(session, item_id)
                item = session.get(FundItem, item_id)
                if item is not None:
                    item.current_value = round(max(0.0, float(item.current_value) - undone_amt), 2)
                    item.updated_at = stamp

                prev_tx_date = session.scalar(
                    select(FundTransaction.trade_date)
                    .where(
                        FundTransaction.fund_item_id == item_id,
                        FundTransaction.sip_key.like(f"sip-{plan.id}-%"),
                    )
                    .order_by(FundTransaction.trade_date.desc(), FundTransaction.id.desc())
                    .limit(1)
                )
                plan.last_run_date = prev_tx_date
                plan.total_runs = max(0, int(plan.total_runs or 0) - 1)
                plan.total_invested = round(max(0.0, float(plan.total_invested or 0.0) - undone_amt), 2)
                plan.last_skip_date = undone_date
                plan.last_skip_reason = f"已手动撤销（¥{undone_amt:g}）"
                plan.updated_at = stamp

        dash = self.dashboard(user_id=uid)
        found = next((s for s in dash["sip_plans"] if s["id"] == sip_id), None)
        return {
            **(found or {"id": sip_id}),
            "undone_date": undone_date,
            "undone_amount": undone_amt,
            "dashboard": dash,
        }

    def sync_item_position(
        self,
        item_id: int,
        current_value: float,
        cumulative_profit: float,
        *,
        today_profit: float | None = None,
        aligned_to_today: bool | None = None,
        settled_date: str | None = None,
        user_id: int | None = None,
    ) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now_dt = self.clock().astimezone(SHANGHAI)
        now = now_dt.isoformat(timespec="seconds")
        target_settled: str | None = None
        if settled_date:
            target_settled = date.fromisoformat(settled_date).isoformat()
        elif aligned_to_today is True:
            target_settled = current_or_prev_trading_day(now_dt.date()).isoformat()
        elif aligned_to_today is False:
            target_settled = prev_trading_day(current_or_prev_trading_day(now_dt.date())).isoformat()

        with self.db.sessions.begin() as session:
            item = self._get_owned_item(session, item_id, uid)
            if item is None:
                return None
            item.current_value = round(max(0.0, float(current_value)), 2)
            item.cumulative_profit = round(float(cumulative_profit), 2)
            if target_settled is not None:
                item.settled_date = target_settled
                item.settled_today_profit = (
                    round(float(today_profit), 2) if (aligned_to_today is not False and today_profit is not None) else None
                )
            item.synced_at = now
            item.updated_at = now
            row_out = self._row_dict(item)
        row_out["dashboard"] = self.dashboard(user_id=uid)
        return row_out

    def calibrate_positions(
        self,
        entries: list[dict],
        *,
        aligned_to_today: bool = True,
        settled_date: str | None = None,
        user_id: int | None = None,
    ) -> dict:
        """Atomically align multiple holdings to the user's broker/Alipay numbers on a specific day."""
        uid = user_id if user_id is not None else self.get_owner_id()
        now_dt = self.clock().astimezone(SHANGHAI)
        now = now_dt.isoformat(timespec="seconds")
        if settled_date:
            anchor = date.fromisoformat(settled_date).isoformat()
        elif aligned_to_today:
            anchor = current_or_prev_trading_day(now_dt.date()).isoformat()
        else:
            anchor = prev_trading_day(current_or_prev_trading_day(now_dt.date())).isoformat()

        updated = 0
        with self.db.sessions.begin() as session:
            for row in entries:
                item = self._get_owned_item(session, int(row["item_id"]), uid)
                if item is None:
                    continue
                item.current_value = round(max(0.0, float(row["current_value"])), 2)
                item.cumulative_profit = round(float(row["cumulative_profit"]), 2)
                item.settled_date = anchor
                raw_tp = row.get("today_profit")
                item.settled_today_profit = (
                    round(float(raw_tp), 2) if (aligned_to_today and raw_tp is not None) else None
                )
                item.synced_at = now
                item.updated_at = now
                updated += 1
        return {"updated": updated, "settled_date": anchor, "dashboard": self.dashboard(user_id=uid)}

    def _recompute_item_lots(self, session, item_id: int) -> None:
        txs = session.scalars(
            select(FundTransaction).where(FundTransaction.fund_item_id == item_id).order_by(FundTransaction.id)
        ).all()
        remainings = compute_fifo_remainings(txs)
        for tx in txs:
            tx.remaining_amount = remainings.get(tx.id, 0.0)

    def add_transaction(self, item_id: int, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        trade_dt = date.fromisoformat(data["trade_date"])
        before_cutoff = bool(data.get("before_cutoff", True))
        direction = data["direction"].upper()
        amount = round(float(data["amount"]), 2)
        update_value = bool(data.get("update_value", True))

        with self.db.sessions.begin() as session:
            item = self._get_owned_item(session, item_id, uid)
            if item is None:
                return None
            cdays = int(item.confirm_days) if item.confirm_days is not None else 1
            if data.get("confirm_date"):
                confirm_str = date.fromisoformat(data["confirm_date"]).isoformat()
            else:
                confirm_str = estimate_confirm_date(trade_dt, before_cutoff, confirm_days=cdays).isoformat()
            if data.get("min_hold_days") is not None:
                min_hold_days = int(data["min_hold_days"])
            elif item.default_hold_days is not None:
                min_hold_days = int(item.default_hold_days)
            else:
                min_hold_days = 0 if (item.asset_type or "OFF_FUND") != "OFF_FUND" else 7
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

    def _get_owned_tx(self, session, tx_id: int, user_id: int) -> FundTransaction | None:
        return session.scalar(
            select(FundTransaction)
            .join(FundItem, FundTransaction.fund_item_id == FundItem.id)
            .join(FundPool, FundItem.pool_id == FundPool.id)
            .where(FundTransaction.id == tx_id, FundPool.user_id == user_id)
        )

    def update_transaction(self, tx_id: int, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        with self.db.sessions.begin() as session:
            tx = self._get_owned_tx(session, tx_id, uid)
            if tx is None:
                return None
            item = session.get(FundItem, tx.fund_item_id)
            cdays = int(item.confirm_days) if (item and item.confirm_days is not None) else 1
            old_amount = tx.amount
            old_direction = tx.direction
            if "trade_date" in data and data["trade_date"] is not None:
                tx.trade_date = date.fromisoformat(data["trade_date"]).isoformat()
            if "before_cutoff" in data and data["before_cutoff"] is not None:
                tx.before_cutoff = bool(data["before_cutoff"])
            if "confirm_date" in data and data["confirm_date"] is not None:
                tx.confirm_date = date.fromisoformat(data["confirm_date"]).isoformat()
            elif "trade_date" in data or "before_cutoff" in data:
                tx.confirm_date = estimate_confirm_date(
                    date.fromisoformat(tx.trade_date), tx.before_cutoff, confirm_days=cdays
                ).isoformat()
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

    def delete_transaction(self, tx_id: int, *, adjust_value: bool = False, user_id: int | None = None) -> bool:
        uid = user_id if user_id is not None else self.get_owner_id()
        with self.db.sessions.begin() as session:
            tx = self._get_owned_tx(session, tx_id, uid)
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

    def apply_preset_to_pools(
        self,
        preset: str,
        *,
        pool_ids: list[int] | None = None,
        user_id: int | None = None,
    ) -> dict:
        if preset not in RULE_PRESETS:
            raise ValueError(f"不支持的纪律方案：{preset}")
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        rules_copy = deepcopy(RULE_PRESETS[preset])
        with self.db.sessions.begin() as session:
            stmt = select(FundPool).where(FundPool.user_id == uid)
            if pool_ids is not None:
                stmt = stmt.where(FundPool.id.in_(pool_ids))
            pools = list(session.scalars(stmt.order_by(FundPool.sort_order, FundPool.id)).all())
            updated_ids: list[int] = []
            for pool in pools:
                pool.rules_json = deepcopy(rules_copy)
                pool.updated_at = now
                updated_ids.append(pool.id)
            return {
                "preset": preset,
                "updated_count": len(updated_ids),
                "pool_ids": updated_ids,
            }

    def get_settings(self, user_id: int | None = None) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        with self.db.sessions() as session:
            user = session.get(FundUser, uid)
            return {
                "notifications_enabled": bool(user.notifications_enabled),
                "report_time": user.report_time,
                "daily_limit": user.daily_limit,
                "discipline_notice": user.discipline_notice,
                "nickname": user.nickname,
                "updated_at": user.updated_at,
            }

    def update_settings(self, data: dict, *, user_id: int | None = None) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            user = session.get(FundUser, uid)
            for key in ("notifications_enabled", "report_time", "daily_limit", "discipline_notice", "nickname"):
                if key in data and data[key] is not None:
                    val = data[key]
                    if isinstance(val, str) and key != "discipline_notice":
                        val = val.strip()
                    setattr(user, key, val)
            user.updated_at = now
            return {
                "notifications_enabled": bool(user.notifications_enabled),
                "report_time": user.report_time,
                "daily_limit": user.daily_limit,
                "discipline_notice": user.discipline_notice,
                "nickname": user.nickname,
                "updated_at": user.updated_at,
            }

    @staticmethod
    def _row_dict(row) -> dict:
        return {c.key: getattr(row, c.key) for c in row.__table__.columns}
