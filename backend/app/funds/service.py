"""Multi-user isolated orchestration service, persistent sessions, and shared-quote scheduler."""
from __future__ import annotations

from collections import deque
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
    FundItem,
    FundPool,
    FundQuote,
    FundReport,
    FundSession,
    FundTransaction,
    FundUser,
    fund_timestamp,
)
from .engine import (
    PoolConfig,
    compute_fifo_remainings,
    estimate_confirm_date,
    evaluate_pool,
    is_cn_trading_day,
    normalize_rules,
)
from .notifications import (
    FUND_SITE,
    deliver_fund_message,
    format_daily_report,
    fund_notification_quota,
    send_fund_message,
    valid_sendkey,
)
from .quotes import fetch_etf_snapshots, normalize_etf_code

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
SESSION_TTL_DAYS = 30
SHARED_QUOTE_TTL_SECONDS = 45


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
        self._auth_lock = Lock()
        self._auth_attempts: deque[tuple[float, str]] = deque()
        self._hasher = PasswordHasher()

    def start(self) -> None:
        self.db.initialize(seed=True, now=self.clock())
        if self.scheduler_enabled:
            self.scheduler = BackgroundScheduler(timezone=SHANGHAI)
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
        if template not in ("77", "grid", "conservative", "blank"):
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

    def _refresh_codes(self, codes: list[str], now: datetime, *, force: bool = False) -> None:
        unique = list(dict.fromkeys(c for c in codes if c))
        if not unique:
            return
        with self._lock:
            to_fetch = list(unique)
            if not force:
                with self.db.sessions() as session:
                    cached = self._load_quotes_map(session)
                fresh = []
                for code in unique:
                    q = cached.get(code)
                    if q and q.get("error") is None and q.get("fetched_at"):
                        try:
                            age = (now - datetime.fromisoformat(q["fetched_at"])).total_seconds()
                        except ValueError:
                            age = 9999
                        if 0 <= age < SHARED_QUOTE_TTL_SECONDS:
                            continue
                    fresh.append(code)
                to_fetch = fresh
            if not to_fetch:
                return
            snapshots = self.quote_fetcher(to_fetch, now)
            with self.db.sessions.begin() as session:
                self._save_quotes(session, snapshots)
                for item in session.scalars(select(FundItem).where(FundItem.proxy_etf_code.in_(to_fetch))).all():
                    q = snapshots.get(item.proxy_etf_code)
                    if q and q.get("name") and not item.proxy_etf_name:
                        item.proxy_etf_name = q["name"]

    def scheduled_tick(self) -> dict | None:
        """Multi-user shared-quote scheduler: one shared ETF fetch, independent per-user reports."""
        now = self.clock().astimezone(SHANGHAI)
        is_trading, _covered = is_cn_trading_day(now.date())
        if not is_trading:
            return None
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
                # Must have at least one enabled pool
                has_pool = session.scalar(
                    select(FundPool.id).where(FundPool.user_id == user.id, FundPool.enabled.is_(True)).limit(1)
                )
                if has_pool:
                    due_users.append((int(user.id), slot_key))

        if not due_users:
            return None

        # Fetch all ETFs across all due users in ONE shared batch!
        due_ids = [uid for uid, _ in due_users]
        with self.db.sessions() as session:
            codes = [
                row.proxy_etf_code
                for row in session.scalars(
                    select(FundItem)
                    .join(FundPool, FundItem.pool_id == FundPool.id)
                    .where(FundPool.user_id.in_(due_ids), FundPool.enabled.is_(True), FundItem.enabled.is_(True))
                ).all()
                if row.proxy_etf_code
            ]
        self._refresh_codes(codes, now, force=True)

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
                # Isolate one user's error so other users still receive their reports.
                continue
        return first_result

    def scheduled_close_refresh(self) -> dict | None:
        """Refresh closing ETF prices right after 15:00 across ALL users (shared batch, no push)."""
        now = self.clock().astimezone(SHANGHAI)
        is_trading, _covered = is_cn_trading_day(now.date())
        if not is_trading:
            return None
        with self.db.sessions() as session:
            codes = [
                row.proxy_etf_code
                for row in session.scalars(select(FundItem).where(FundItem.enabled.is_(True))).all()
                if row.proxy_etf_code
            ]
        self._refresh_codes(codes, now, force=True)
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

    def _evaluate_user(self, session, user_id: int, as_of: date, quotes: dict[str, dict]) -> list[dict]:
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
            evaluated.append(evaluate_pool(cfg, items_by_pool.get(pool.id, []), quotes, as_of))
        return evaluated

    def refresh_quotes(self, user_id: int | None = None, *, force: bool = True) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI)
        with self.db.sessions() as session:
            codes = [
                row.proxy_etf_code
                for row in session.scalars(
                    select(FundItem)
                    .join(FundPool, FundItem.pool_id == FundPool.id)
                    .where(FundPool.user_id == uid, FundItem.enabled.is_(True))
                ).all()
                if row.proxy_etf_code
            ]
        self._refresh_codes(codes, now, force=force)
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
            codes = [
                row.proxy_etf_code
                for row in session.scalars(
                    select(FundItem)
                    .join(FundPool, FundItem.pool_id == FundPool.id)
                    .where(FundPool.user_id == uid, FundItem.enabled.is_(True))
                ).all()
                if row.proxy_etf_code
            ]

        if refresh_first:
            self._refresh_codes(codes, now, force=True)

        with self.db.sessions.begin() as session:
            user = session.get(FundUser, uid)
            quotes = self._load_quotes_map(session)
            evaluated = self._evaluate_user(session, uid, now.date(), quotes)
            title, body, has_action = format_daily_report(evaluated, now)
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

    def dashboard(self, user_id: int | None = None) -> dict:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI)
        with self.db.sessions() as session:
            user = session.get(FundUser, uid)
            if user is None:
                raise FundAuthError(404, "账号不存在")
            quotes = self._load_quotes_map(session)
            pools = self._evaluate_user(session, uid, now.date(), quotes)
            latest_report = session.scalar(
                select(FundReport).where(FundReport.user_id == uid).order_by(FundReport.id.desc()).limit(1)
            )
            latest_delivery = session.scalar(
                select(FundDelivery).where(FundDelivery.user_id == uid).order_by(FundDelivery.id.desc()).limit(1)
            )
            quota = fund_notification_quota(session, now, user_id=uid)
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
            profile = self._user_profile_dict(user)
            return {
                "as_of": now.isoformat(timespec="seconds"),
                "trade_date": now.date().isoformat(),
                "is_trading_day": is_open,
                "market_phase": market_phase,
                "calendar_covered": calendar_covered,
                "user": profile,
                "summary": summary,
                "pools": pools,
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
            session.delete(pool)
            return True

    def create_item(self, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        etf_code = normalize_etf_code(data["proxy_etf_code"])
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

    def _get_owned_item(self, session, item_id: int, user_id: int) -> FundItem | None:
        return session.scalar(
            select(FundItem)
            .join(FundPool, FundItem.pool_id == FundPool.id)
            .where(FundItem.id == item_id, FundPool.user_id == user_id)
        )

    def update_item(self, item_id: int, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        if "proxy_etf_code" in data and data["proxy_etf_code"] is not None:
            data = {**data, "proxy_etf_code": normalize_etf_code(data["proxy_etf_code"])}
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
            for key, value in data.items():
                if isinstance(value, str):
                    value = value.strip()
                    if key in ("fund_code", "share_class"):
                        value = value.upper()
                setattr(item, key, value)
            item.updated_at = now
            return self._row_dict(item)

    def delete_item(self, item_id: int, *, user_id: int | None = None) -> bool:
        uid = user_id if user_id is not None else self.get_owner_id()
        with self.db.sessions.begin() as session:
            item = self._get_owned_item(session, item_id, uid)
            if item is None:
                return False
            session.delete(item)
            return True

    def sync_item_position(
        self, item_id: int, current_value: float, cumulative_profit: float, *, user_id: int | None = None
    ) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
        now = self.clock().astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.db.sessions.begin() as session:
            item = self._get_owned_item(session, item_id, uid)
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

    def add_transaction(self, item_id: int, data: dict, *, user_id: int | None = None) -> dict | None:
        uid = user_id if user_id is not None else self.get_owner_id()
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
            item = self._get_owned_item(session, item_id, uid)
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
