"""Independent multi-user SQLite database for the personal fund discipline module.

Physical isolation: never touches Dad's stock_radar.db schema or Alembic history.
Supports lossless in-place migration from v1 single-user `fund_radar.db` to multi-user.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    select,
)
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from .crypto import encrypt_secret, resolve_master_key

SHANGHAI = ZoneInfo("Asia/Shanghai")

DEFAULT_77_RULES: dict = {
    "preset": "77",
    "only_sell_eligible": True,
    "safe_guard_enabled": True,
    "profit_take_enabled": True,
    "mild_dip_layers": 0.25,
    "buy_tiers": [
        {"drop_gte": 8.0, "add_min": 2.0, "add_max": 2.0},
        {"drop_gte": 6.0, "add_min": 1.5, "add_max": 2.0},
        {"drop_gte": 4.0, "add_min": 1.0, "add_max": 1.0},
        {"drop_gte": 3.0, "add_min": 0.5, "add_max": 1.0},
    ],
    "sell_tiers": [
        {"rise_gte": 8.0, "mode": "FRACTION", "value": 0.5, "label": "减仓 1/2"},
        {"rise_gte": 5.0, "mode": "FRACTION", "value": 1.0 / 3.0, "label": "减仓 1/3"},
        {"rise_gte": 4.0, "mode": "FRACTION", "value": 0.25, "label": "减仓 1/4"},
        {"rise_gte": 2.0, "mode": "LAYER", "value": 1.0, "label": "手动减仓 1 层"},
    ],
}

RULE_PRESETS: dict[str, dict] = {
    "77": DEFAULT_77_RULES,
    "77_let_run": {
        "preset": "77_let_run",
        "only_sell_eligible": True,
        "safe_guard_enabled": True,
        "profit_take_enabled": True,
        "mild_dip_layers": 0.25,
        "buy_tiers": [
            {"drop_gte": 8.0, "add_min": 2.0, "add_max": 2.0},
            {"drop_gte": 6.0, "add_min": 1.5, "add_max": 2.0},
            {"drop_gte": 4.0, "add_min": 1.0, "add_max": 1.0},
            {"drop_gte": 3.0, "add_min": 0.5, "add_max": 1.0},
        ],
        "sell_tiers": [
            {"rise_gte": 8.0, "mode": "FRACTION", "value": 0.5, "label": "减仓 1/2"},
            {"rise_gte": 5.0, "mode": "FRACTION", "value": 1.0 / 3.0, "label": "减仓 1/3"},
            {"rise_gte": 4.0, "mode": "FRACTION", "value": 0.25, "label": "减仓 1/4"},
        ],
    },
    "deep_swing_25": {
        "preset": "deep_swing_25",
        "only_sell_eligible": True,
        "safe_guard_enabled": True,
        "profit_take_enabled": True,
        "mild_dip_layers": 0.0,
        "buy_tiers": [
            {"drop_gte": 8.0, "add_min": 2.0, "add_max": 2.0},
            {"drop_gte": 6.0, "add_min": 1.5, "add_max": 2.0},
            {"drop_gte": 4.0, "add_min": 1.0, "add_max": 1.0},
        ],
        "sell_tiers": [],
    },
    "grid": {
        "preset": "grid",
        "only_sell_eligible": True,
        "safe_guard_enabled": True,
        "profit_take_enabled": True,
        "mild_dip_layers": 0.0,
        "buy_tiers": [
            {"drop_gte": 5.0, "add_min": 2.0, "add_max": 2.0},
            {"drop_gte": 3.0, "add_min": 1.0, "add_max": 1.0},
            {"drop_gte": 1.5, "add_min": 0.5, "add_max": 0.5},
        ],
        "sell_tiers": [
            {"rise_gte": 5.0, "mode": "LAYER", "value": 2.0, "label": "手动减仓 2 层"},
            {"rise_gte": 3.0, "mode": "LAYER", "value": 1.0, "label": "手动减仓 1 层"},
            {"rise_gte": 1.5, "mode": "LAYER", "value": 0.5, "label": "手动减仓 0.5 层"},
        ],
    },
    "conservative": {
        "preset": "conservative",
        "only_sell_eligible": True,
        "safe_guard_enabled": True,
        "profit_take_enabled": True,
        "mild_dip_layers": 0.0,
        "buy_tiers": [
            {"drop_gte": 6.0, "add_min": 1.5, "add_max": 1.5},
            {"drop_gte": 4.0, "add_min": 1.0, "add_max": 1.0},
            {"drop_gte": 2.5, "add_min": 0.5, "add_max": 0.5},
        ],
        "sell_tiers": [
            {"rise_gte": 6.0, "mode": "FRACTION", "value": 0.5, "label": "减仓 1/2"},
            {"rise_gte": 3.5, "mode": "FRACTION", "value": 0.3333, "label": "减仓 1/3"},
            {"rise_gte": 1.5, "mode": "FRACTION", "value": 0.25, "label": "减仓 1/4"},
        ],
    },
}

DEFAULT_DISCIPLINE_NOTICE = """77 交易纪律（个人基金监控 · 总预算 8,000 元，债基与黄金不纳入本系统）

一、三大方向与仓位分层（每方向平均 10 层）
• 机器人方向（合并池）：总预算 4,000 元，1 层 = 400 元，安全仓 2~3 层（800~1,200 元），日常仓 5 层（2,000 元），加仓上限 8 层（3,200 元），25% 保收益线 = 1,000 元（900 元预警）。监控华夏 562500.SH + 易方达 159530.SZ，合并计算总层数与总累计收益。
• 恒生科技方向：总预算 2,000 元，1 层 = 200 元，安全仓 2~3 层（400~600 元），25% 保收益线 = 500 元（450 元预警）。监控 513180.SH（现有约 50 元 A 类满 30 天免赎回费清掉，后续大跌改买 C 类）。
• 软件服务方向：总预算 2,000 元，1 层 = 200 元，安全仓 2~3 层（400~600 元），25% 保收益线 = 500 元（450 元预警）。监控 159852.SZ（嘉实中证软件服务联接 C）。

二、大跌补仓纪律（仓位达 8 层后停止加仓）
• 跌幅 < 3%：安心睡觉，或看情况轻补 0.25 层。
• 大跌 3% ~ 3.99%：加 0.5 ~ 1 层。
• 大跌 4% ~ 5.99%：加 1 层。
• 大跌 6% ~ 7.99%：加 1.5 ~ 2 层。
• 大跌 ≥ 8%：直接加 2 层。
• 当仓位加到 8 层时，如果继续下跌，保持不动。

三、大涨止盈纪律（仅针对满 7 天份额，安全仓 ≤ 2 层硬保护）
• 平时微涨（< +2.0%）：不提醒，安心睡觉。
• 涨 +2.0% ~ +3.99%：手动减仓 1 层。
• 大涨 +4.0% ~ +4.99%：减仓 1/4（支付宝选 1/4）。
• 大涨 +5.0% ~ +7.99%：减仓 1/3（支付宝选 1/3）。
• 大涨 ≥ +8.0%：直接减仓 1/2（支付宝选 1/2）。
• 硬规则：当前仓位 ≤ 2 层时，无论当天涨多少，一律不触发减仓提醒；做 T 只做满 7 天部分（当天减仓自动排除昨天及未满 7 天加仓部分），没有满 7 天默认睡觉。

四、25% 保收益线（最高优先级）
• 某方向累计收益达到该方向总预算 × 25% 时，一键清到底仓 1 层（机器人 1,000 元 → 留底仓 400 元；恒科/软件 500 元 → 留底仓 200 元），之后等回调看情况再进。

五、日常仓位节奏
• 2~3 层是安全仓，平时保持 5 层左右玩；遇到大跌加到 8 层博完反弹，要立刻回收子弹退回 5 层左右日常仓。
• 只有设定交易纪律约束自己，大跌才不恐慌，大涨才不贪心，稳稳把收益落袋。"""

GENERIC_DISCIPLINE_NOTICE = """我的个人基金交易纪律

• 为每个投资方向设置固定总预算并平均分成 10 层，按纪律分批加减仓。
• 可以在每个方向名片的「调参数」里自定义大跌补仓档位、大涨止盈档位、安全仓保护与保收益线。
• 建议开启「仅卖满 7 天」避免 1.5% 短期高额赎回费，并绑定个人微信每天 14:35 提醒。"""


def fund_timestamp() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


class FundBase(DeclarativeBase):
    pass


class FundUser(FundBase):
    __tablename__ = "fund_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phone: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    nickname: Mapped[str] = mapped_column(String(64), default="")
    password_hash: Mapped[str] = mapped_column(Text, default="")
    is_owner: Mapped[bool] = mapped_column(Boolean, default=False)
    sendkey_encrypted: Mapped[str] = mapped_column(Text, default="")
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    report_time: Mapped[str] = mapped_column(String(8), default="14:35")
    daily_limit: Mapped[int] = mapped_column(Integer, default=5)
    discipline_notice: Mapped[str] = mapped_column(Text, default=GENERIC_DISCIPLINE_NOTICE)
    created_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)
    updated_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)


class FundSession(FundBase):
    __tablename__ = "fund_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("fund_users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)
    last_used_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)
    expires_at: Mapped[str] = mapped_column(String(40))


class FundPool(FundBase):
    __tablename__ = "fund_pools"
    __table_args__ = (UniqueConstraint("user_id", "slug", name="uq_fund_pools_user_slug"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("fund_users.id", ondelete="CASCADE"), index=True, default=1)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(80))
    total_budget: Mapped[float] = mapped_column(Float)
    total_layers: Mapped[int] = mapped_column(Integer, default=10)
    max_buy_layers: Mapped[float] = mapped_column(Float, default=8.0)
    safe_min_layers: Mapped[float] = mapped_column(Float, default=2.0)
    safe_max_layers: Mapped[float] = mapped_column(Float, default=3.0)
    daily_target_layers: Mapped[float] = mapped_column(Float, default=5.0)
    profit_take_ratio: Mapped[float] = mapped_column(Float, default=0.25)
    profit_warn_ratio: Mapped[float] = mapped_column(Float, default=0.225)
    base_layers: Mapped[float] = mapped_column(Float, default=1.0)
    rules_json: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)
    notes: Mapped[str] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)
    updated_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)


class FundItem(FundBase):
    __tablename__ = "fund_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pool_id: Mapped[int] = mapped_column(ForeignKey("fund_pools.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    asset_type: Mapped[str] = mapped_column(String(16), default="OFF_FUND")  # OFF_FUND | ETF | A_STOCK | HK_STOCK
    market: Mapped[str] = mapped_column(String(8), default="CN")  # CN (15:00) | HK (16:00)
    confirm_days: Mapped[int] = mapped_column(Integer, default=1)  # 1=T+1 | 2=T+2(QDII) | 0=T+0(场内)
    position_ratio: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    fund_code: Mapped[str] = mapped_column(String(32), default="")
    share_class: Mapped[str] = mapped_column(String(16), default="C")
    proxy_etf_code: Mapped[str] = mapped_column(String(24), default="")
    proxy_etf_name: Mapped[str] = mapped_column(String(120), default="")
    default_hold_days: Mapped[int] = mapped_column(Integer, default=7)
    current_value: Mapped[float] = mapped_column(Float, default=0.0)
    cumulative_profit: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[str] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    synced_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    settled_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    settled_today_profit: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)
    updated_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)


class FundTransaction(FundBase):
    __tablename__ = "fund_transactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fund_item_id: Mapped[int] = mapped_column(ForeignKey("fund_items.id", ondelete="CASCADE"), index=True)
    direction: Mapped[str] = mapped_column(String(8))  # BUY | SELL
    trade_date: Mapped[str] = mapped_column(String(16))  # YYYY-MM-DD
    before_cutoff: Mapped[bool] = mapped_column(Boolean, default=True)
    confirm_date: Mapped[str] = mapped_column(String(16))  # YYYY-MM-DD
    amount: Mapped[float] = mapped_column(Float)
    remaining_amount: Mapped[float] = mapped_column(Float, default=0.0)
    min_hold_days: Mapped[int] = mapped_column(Integer, default=7)
    note: Mapped[str] = mapped_column(Text, default="")
    sip_key: Mapped[str | None] = mapped_column(String(80), nullable=True, unique=True)
    created_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)


class FundSipPlan(FundBase):
    """Recurring auto-bookkeeping SIP plan (daily / weekly / biweekly / monthly, CN holiday-deferred)."""

    __tablename__ = "fund_sip_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("fund_users.id", ondelete="CASCADE"), index=True)
    fund_item_id: Mapped[int] = mapped_column(ForeignKey("fund_items.id", ondelete="CASCADE"), index=True)
    amount: Mapped[float] = mapped_column(Float)
    frequency: Mapped[str] = mapped_column(String(16), default="WEEKLY")  # DAILY | WEEKLY | BIWEEKLY | MONTHLY
    weekday: Mapped[int] = mapped_column(Integer, default=1)  # 1=Mon .. 5=Fri
    day_of_month: Mapped[int] = mapped_column(Integer, default=1)  # 1..31
    start_date: Mapped[str] = mapped_column(String(16))  # YYYY-MM-DD
    next_run_date: Mapped[str] = mapped_column(String(16), index=True)  # YYYY-MM-DD
    last_run_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_skip_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_skip_reason: Mapped[str] = mapped_column(String(200), default="")
    min_hold_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_runs: Mapped[int] = mapped_column(Integer, default=0)
    total_invested: Mapped[float] = mapped_column(Float, default=0.0)
    note: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)
    updated_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)


class FundQuote(FundBase):
    """Global shared quote/NAV cache across all users (keyed by symbol like 018344.OF, 562500.SH, 00700.HK)."""

    __tablename__ = "fund_quotes"

    etf_code: Mapped[str] = mapped_column(String(24), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    price: Mapped[float | None] = mapped_column(Float, nullable=True)
    prev_close: Mapped[float | None] = mapped_column(Float, nullable=True)
    open_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    high_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    low_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    change_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    quote_time: Mapped[str | None] = mapped_column(String(40), nullable=True)
    quote_date: Mapped[str | None] = mapped_column(String(16), nullable=True)
    quote_kind: Mapped[str] = mapped_column(String(24), default="MARKET")  # OFFICIAL_NAV | HOLDINGS_EST | PROXY_EST | MARKET
    detail: Mapped[str] = mapped_column(String(200), default="")
    provider: Mapped[str] = mapped_column(String(32), default="")
    fetched_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class FundHoldingsCache(FundBase):
    """Cached quarterly portfolio holdings for off-exchange funds (used for intraday penetration valuation)."""

    __tablename__ = "fund_holdings_cache"

    fund_code: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    total_fund_ratio_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_stock_ratio_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    stock_ratio_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    holdings_json: Mapped[list] = mapped_column(JSON, default=list)
    fetched_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)


class FundReport(FundBase):
    __tablename__ = "fund_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("fund_users.id", ondelete="CASCADE"), index=True, default=1)
    trade_date: Mapped[str] = mapped_column(String(16), index=True)
    trigger_type: Mapped[str] = mapped_column(String(24))  # scheduled | manual | test
    slot_key: Mapped[str | None] = mapped_column(String(80), unique=True, nullable=True)
    evaluated_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    has_action: Mapped[bool] = mapped_column(Boolean, default=False)


class FundDelivery(FundBase):
    __tablename__ = "fund_deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("fund_users.id", ondelete="CASCADE"), index=True, default=1)
    report_id: Mapped[int | None] = mapped_column(ForeignKey("fund_reports.id", ondelete="SET NULL"), nullable=True)
    trade_date: Mapped[str] = mapped_column(String(16), index=True)
    trigger_type: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24))  # SENT | FAILED | SKIPPED | UNKNOWN | SENDING
    response_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)


class FundSetting(FundBase):
    """Legacy v1 single-row settings table retained for backwards-compatible upgrade."""

    __tablename__ = "fund_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    report_time: Mapped[str] = mapped_column(String(8), default="14:35")
    daily_limit: Mapped[int] = mapped_column(Integer, default=5)
    discipline_notice: Mapped[str] = mapped_column(Text, default=DEFAULT_DISCIPLINE_NOTICE)
    updated_at: Mapped[str] = mapped_column(String(40), default=fund_timestamp)


def resolve_fund_database_url(stock_database_url: str | None = None, explicit_fund_url: str | None = None) -> str:
    """Resolve an isolated SQLite path next to the stock DB without touching stock_radar.db."""
    if explicit_fund_url:
        return explicit_fund_url
    env_url = os.getenv("FUND_DATABASE_URL", "").strip()
    if env_url and stock_database_url is None:
        return env_url
    base_url = stock_database_url or os.getenv("DATABASE_URL", "sqlite:///./data/stock_radar.db")
    parsed = make_url(base_url)
    if parsed.database in (None, "", ":memory:"):
        return "sqlite:///:memory:"
    target = Path(parsed.database).parent / "fund_radar.db"
    return f"sqlite:///{target}"


class FundDB:
    def __init__(self, url: str):
        parsed = make_url(url)
        if parsed.get_backend_name() != "sqlite":
            raise ValueError("FUND_DATABASE_URL must identify a SQLite database")
        options = {}
        self.db_file = parsed.database or ":memory:"
        if parsed.database in (None, "", ":memory:"):
            options["poolclass"] = StaticPool
        else:
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15}, **options)
        event.listen(self.engine, "connect", self._configure_sqlite)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.master_key = resolve_master_key(self.db_file)

    @staticmethod
    def _configure_sqlite(connection, _record) -> None:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=15000")

    def initialize(self, *, seed: bool = True, now: datetime | None = None) -> None:
        with self.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA journal_mode=WAL")
        FundBase.metadata.create_all(self.engine)
        self._migrate_legacy_schema(now=now)
        self._migrate_v3_multi_asset()
        if seed:
            self.seed_defaults(now=now)

    def _migrate_v3_multi_asset(self) -> None:
        """Losslessly add multi-asset, market session (CN/HK), T+1/T+2 and official NAV columns."""
        hk_etfs = {
            "513180.SH", "513130.SH", "513330.SH", "513010.SH", "159740.SZ",
            "513060.SH", "513050.SH", "513120.SH", "513090.SH", "159792.SZ",
            "513660.SH", "159920.SZ", "513190.SH", "513230.SH",
        }
        hk_keywords = ("恒生", "恒科", "港股", "H股", "香港", "QDII")

        with self.engine.begin() as conn:
            item_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(fund_items)").fetchall()}
            quote_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(fund_quotes)").fetchall()}
            tx_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(fund_transactions)").fetchall()}

            added_item_meta = False
            if "asset_type" not in item_cols:
                conn.exec_driver_sql("ALTER TABLE fund_items ADD COLUMN asset_type VARCHAR(16) NOT NULL DEFAULT 'OFF_FUND'")
                added_item_meta = True
            if "market" not in item_cols:
                conn.exec_driver_sql("ALTER TABLE fund_items ADD COLUMN market VARCHAR(8) NOT NULL DEFAULT 'CN'")
                added_item_meta = True
            if "confirm_days" not in item_cols:
                conn.exec_driver_sql("ALTER TABLE fund_items ADD COLUMN confirm_days INTEGER NOT NULL DEFAULT 1")
                added_item_meta = True
            if "position_ratio" not in item_cols:
                conn.exec_driver_sql("ALTER TABLE fund_items ADD COLUMN position_ratio FLOAT")
            if "settled_date" not in item_cols:
                conn.exec_driver_sql("ALTER TABLE fund_items ADD COLUMN settled_date VARCHAR(16)")
            if "settled_today_profit" not in item_cols:
                conn.exec_driver_sql("ALTER TABLE fund_items ADD COLUMN settled_today_profit FLOAT")

            if "quote_date" not in quote_cols:
                conn.exec_driver_sql("ALTER TABLE fund_quotes ADD COLUMN quote_date VARCHAR(16)")
            if "quote_kind" not in quote_cols:
                conn.exec_driver_sql("ALTER TABLE fund_quotes ADD COLUMN quote_kind VARCHAR(24) NOT NULL DEFAULT 'MARKET'")
            if "detail" not in quote_cols:
                conn.exec_driver_sql("ALTER TABLE fund_quotes ADD COLUMN detail VARCHAR(200) NOT NULL DEFAULT ''")

            if "sip_key" not in tx_cols:
                conn.exec_driver_sql("ALTER TABLE fund_transactions ADD COLUMN sip_key VARCHAR(80)")
            conn.exec_driver_sql(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_fund_tx_sip_key ON fund_transactions (sip_key) WHERE sip_key IS NOT NULL"
            )

            sip_cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(fund_sip_plans)").fetchall()}
            if "last_skip_date" not in sip_cols:
                conn.exec_driver_sql("ALTER TABLE fund_sip_plans ADD COLUMN last_skip_date VARCHAR(16)")
            if "last_skip_reason" not in sip_cols:
                conn.exec_driver_sql("ALTER TABLE fund_sip_plans ADD COLUMN last_skip_reason VARCHAR(200) NOT NULL DEFAULT ''")

            # Classify existing US/global QDII off-exchange funds (e.g. Nasdaq/S&P 500) as market='US'
            # so US exchange holidays (Christmas, Thanksgiving, July 4, etc.) defer SIP cleanly.
            us_etfs = {
                "159941.SZ", "513100.SH", "513500.SH", "159655.SZ", "513300.SH",
                "513110.SH", "159632.SZ", "159509.SZ", "513870.SH", "513650.SH",
                "159612.SZ", "513400.SH",
            }
            us_keywords = ("纳斯达克", "纳指", "标普", "美股", "道琼斯", "美国", "S&P", "NASDAQ", "NDX", "费城半导体", "全球科技")
            existing_items = conn.exec_driver_sql(
                "SELECT id, name, asset_type, market, proxy_etf_code FROM fund_items"
            ).fetchall()
            for row_id, name, asset_type, mkt, proxy_code in existing_items:
                if (asset_type or "OFF_FUND").upper() != "OFF_FUND":
                    continue
                if (mkt or "CN").upper() == "US":
                    continue
                nm_u = (name or "").upper()
                pc_u = (proxy_code or "").upper()
                if pc_u in us_etfs or any(k in nm_u for k in us_keywords):
                    conn.exec_driver_sql(
                        "UPDATE fund_items SET market='US', confirm_days=2 WHERE id=?",
                        (row_id,),
                    )

            if added_item_meta:
                rows = conn.exec_driver_sql(
                    "SELECT id, name, share_class, proxy_etf_code FROM fund_items"
                ).fetchall()
                for row_id, name, share_class, proxy_code in rows:
                    sc = (share_class or "C").upper()
                    pc = (proxy_code or "").upper()
                    nm = name or ""
                    if sc == "ETF":
                        atype = "ETF"
                        market = "CN"
                        cdays = 0
                    elif pc.endswith(".HK"):
                        atype = "HK_STOCK"
                        market = "HK"
                        cdays = 0
                    else:
                        atype = "OFF_FUND"
                        is_hk = pc in hk_etfs or any(k in nm for k in hk_keywords)
                        market = "HK" if is_hk else "CN"
                        cdays = 2 if is_hk else 1
                    conn.exec_driver_sql(
                        "UPDATE fund_items SET asset_type=?, market=?, confirm_days=? WHERE id=?",
                        (atype, market, cdays, row_id),
                    )

    def _migrate_legacy_schema(self, *, now: datetime | None = None) -> None:
        """Losslessly upgrade v1 single-user `fund_radar.db` to multi-user + custom rules.

        SQLite ignores `PRAGMA foreign_keys=OFF` inside an open transaction, so table swaps
        must toggle foreign_keys in AUTOCOMMIT mode before BEGIN IMMEDIATE to prevent
        ON DELETE CASCADE from touching child `fund_items` / `fund_transactions`.
        """
        clock = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI).isoformat(timespec="seconds")
        with self.engine.connect() as probe_conn:
            pool_cols = {row[1] for row in probe_conn.exec_driver_sql("PRAGMA table_info(fund_pools)").fetchall()}
            report_cols = {row[1] for row in probe_conn.exec_driver_sql("PRAGMA table_info(fund_reports)").fetchall()}
            delivery_cols = {row[1] for row in probe_conn.exec_driver_sql("PRAGMA table_info(fund_deliveries)").fetchall()}
        needs_pool_rebuild = "user_id" not in pool_cols or "rules_json" not in pool_cols
        needs_report_col = "user_id" not in report_cols
        needs_delivery_col = "user_id" not in delivery_cols

        if not (needs_pool_rebuild or needs_report_col or needs_delivery_col):
            return

        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
            try:
                conn.exec_driver_sql("BEGIN IMMEDIATE")
                try:
                    owner_row = conn.exec_driver_sql("SELECT id FROM fund_users WHERE id=1").fetchone()
                    if owner_row is None:
                        legacy_cfg = conn.exec_driver_sql(
                            "SELECT notifications_enabled, report_time, daily_limit, discipline_notice FROM fund_settings WHERE id=1"
                        ).fetchone()
                        notif_en = legacy_cfg[0] if legacy_cfg else 1
                        rep_time = legacy_cfg[1] if legacy_cfg else "14:35"
                        day_lim = legacy_cfg[2] if legacy_cfg else 5
                        notice = legacy_cfg[3] if legacy_cfg else DEFAULT_DISCIPLINE_NOTICE
                        env_sendkey = os.getenv("FUND_SERVERCHAN_SENDKEY", "").strip()
                        enc_sendkey = encrypt_secret(env_sendkey, self.master_key) if env_sendkey else ""
                        conn.exec_driver_sql(
                            """INSERT INTO fund_users
                               (id, phone, nickname, password_hash, is_owner, sendkey_encrypted,
                                notifications_enabled, report_time, daily_limit, discipline_notice, created_at, updated_at)
                               VALUES (1, 'owner', '默认主账号', '', 1, ?, ?, ?, ?, ?, ?, ?)""",
                            (enc_sendkey, notif_en, rep_time, day_lim, notice, clock, clock),
                        )

                    if needs_pool_rebuild:
                        conn.exec_driver_sql(
                            """CREATE TABLE fund_pools_v2 (
                                id INTEGER PRIMARY KEY,
                                user_id INTEGER NOT NULL DEFAULT 1 REFERENCES fund_users(id) ON DELETE CASCADE,
                                slug VARCHAR(64) NOT NULL,
                                name VARCHAR(80) NOT NULL,
                                total_budget FLOAT NOT NULL,
                                total_layers INTEGER NOT NULL DEFAULT 10,
                                max_buy_layers FLOAT NOT NULL DEFAULT 8.0,
                                safe_min_layers FLOAT NOT NULL DEFAULT 2.0,
                                safe_max_layers FLOAT NOT NULL DEFAULT 3.0,
                                daily_target_layers FLOAT NOT NULL DEFAULT 5.0,
                                profit_take_ratio FLOAT NOT NULL DEFAULT 0.25,
                                profit_warn_ratio FLOAT NOT NULL DEFAULT 0.225,
                                base_layers FLOAT NOT NULL DEFAULT 1.0,
                                rules_json JSON,
                                notes TEXT NOT NULL DEFAULT '',
                                sort_order INTEGER NOT NULL DEFAULT 0,
                                enabled BOOLEAN NOT NULL DEFAULT 1,
                                created_at VARCHAR(40) NOT NULL,
                                updated_at VARCHAR(40) NOT NULL,
                                CONSTRAINT uq_fund_pools_user_slug UNIQUE (user_id, slug)
                            )"""
                        )
                        default_rules_str = json.dumps(DEFAULT_77_RULES, ensure_ascii=False)
                        conn.exec_driver_sql(
                            """INSERT INTO fund_pools_v2
                               (id, user_id, slug, name, total_budget, total_layers, max_buy_layers,
                                safe_min_layers, safe_max_layers, daily_target_layers, profit_take_ratio,
                                profit_warn_ratio, base_layers, rules_json, notes, sort_order, enabled,
                                created_at, updated_at)
                               SELECT id, 1, slug, name, total_budget, total_layers, max_buy_layers,
                                      safe_min_layers, safe_max_layers, daily_target_layers, profit_take_ratio,
                                      profit_warn_ratio, base_layers, ?, notes, sort_order, enabled,
                                      created_at, updated_at
                               FROM fund_pools""",
                            (default_rules_str,),
                        )
                        conn.exec_driver_sql("DROP TABLE fund_pools")
                        conn.exec_driver_sql("ALTER TABLE fund_pools_v2 RENAME TO fund_pools")
                        conn.exec_driver_sql("CREATE INDEX ix_fund_pools_user_id ON fund_pools (user_id)")

                    if needs_report_col:
                        conn.exec_driver_sql(
                            "ALTER TABLE fund_reports ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1 REFERENCES fund_users(id) ON DELETE CASCADE"
                        )
                        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_fund_reports_user_id ON fund_reports (user_id)")

                    if needs_delivery_col:
                        conn.exec_driver_sql(
                            "ALTER TABLE fund_deliveries ADD COLUMN user_id INTEGER NOT NULL DEFAULT 1 REFERENCES fund_users(id) ON DELETE CASCADE"
                        )
                        conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_fund_deliveries_user_id ON fund_deliveries (user_id)")

                    conn.exec_driver_sql("COMMIT")
                except BaseException:
                    conn.exec_driver_sql("ROLLBACK")
                    raise
            finally:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")

            fk_issues = conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            if fk_issues:
                raise RuntimeError(f"Foreign key violation after fund_pools migration: {fk_issues}")

    def seed_defaults(self, *, now: datetime | None = None) -> None:
        clock = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
        today = clock.date()
        base_confirm = (today - timedelta(days=14)).isoformat()
        recent_day = today.isoformat()
        stamp = clock.isoformat(timespec="seconds")

        with self.sessions.begin() as session:
            if session.get(FundSetting, 1) is None:
                session.add(
                    FundSetting(
                        id=1,
                        notifications_enabled=True,
                        report_time="14:35",
                        daily_limit=5,
                        discipline_notice=DEFAULT_DISCIPLINE_NOTICE,
                        updated_at=stamp,
                    )
                )

            owner = session.scalar(select(FundUser).where(FundUser.is_owner.is_(True)).order_by(FundUser.id).limit(1))
            if owner is None:
                owner = session.scalar(select(FundUser).order_by(FundUser.id).limit(1))
            if owner is None:
                env_sendkey = os.getenv("FUND_SERVERCHAN_SENDKEY", "").strip()
                owner = FundUser(
                    id=1,
                    phone="owner",
                    nickname="主账号",
                    password_hash="",
                    is_owner=True,
                    sendkey_encrypted=encrypt_secret(env_sendkey, self.master_key) if env_sendkey else "",
                    notifications_enabled=True,
                    report_time="14:35",
                    daily_limit=5,
                    discipline_notice=DEFAULT_DISCIPLINE_NOTICE,
                    created_at=stamp,
                    updated_at=stamp,
                )
                session.add(owner)
                session.flush()

            existing_pool = session.scalar(select(FundPool.id).where(FundPool.user_id == owner.id).limit(1))
            if existing_pool is not None:
                return

            robot = FundPool(
                user_id=owner.id,
                slug="robot",
                name="机器人方向",
                total_budget=4000.0,
                total_layers=10,
                max_buy_layers=8.0,
                safe_min_layers=2.0,
                safe_max_layers=3.0,
                daily_target_layers=5.0,
                profit_take_ratio=0.25,
                profit_warn_ratio=0.225,
                base_layers=1.0,
                rules_json=DEFAULT_77_RULES,
                notes="华夏底仓 + 易方达 C 类补仓合并算池：1 层 = 400 元，8 层上限 = 3200 元，25% 保收益线 = 1000 元",
                sort_order=1,
            )
            hstech = FundPool(
                user_id=owner.id,
                slug="hstech",
                name="恒生科技方向",
                total_budget=2000.0,
                total_layers=10,
                max_buy_layers=8.0,
                safe_min_layers=2.0,
                safe_max_layers=3.0,
                daily_target_layers=5.0,
                profit_take_ratio=0.25,
                profit_warn_ratio=0.225,
                base_layers=1.0,
                rules_json=DEFAULT_77_RULES,
                notes="1 层 = 200 元，25% 保收益线 = 500 元；现有约 50 元 A 类满 30 天清掉，后续大跌改买 C 类",
                sort_order=2,
            )
            software = FundPool(
                user_id=owner.id,
                slug="software",
                name="软件服务方向",
                total_budget=2000.0,
                total_layers=10,
                max_buy_layers=8.0,
                safe_min_layers=2.0,
                safe_max_layers=3.0,
                daily_target_layers=5.0,
                profit_take_ratio=0.25,
                profit_warn_ratio=0.225,
                base_layers=1.0,
                rules_json=DEFAULT_77_RULES,
                notes="1 层 = 200 元，25% 保收益线 = 500 元",
                sort_order=3,
            )
            session.add_all([robot, hstech, software])
            session.flush()

            hx_robot = FundItem(
                pool_id=robot.id,
                name="华夏中证机器人联接",
                fund_code="018344",
                share_class="C",
                proxy_etf_code="562500.SH",
                proxy_etf_name="机器人ETF华夏",
                default_hold_days=7,
                current_value=800.0,
                cumulative_profit=0.0,
                notes="目前底仓约 800 元（占 2 层）；可随时核对支付宝精确市值与累计收益",
                sort_order=1,
            )
            ef_robot = FundItem(
                pool_id=robot.id,
                name="易方达国证机器人联接C",
                fund_code="",
                share_class="C",
                proxy_etf_code="159530.SZ",
                proxy_etf_name="机器人ETF易方达",
                default_hold_days=7,
                current_value=0.0,
                cumulative_profit=0.0,
                notes="后续大跌补仓主力标的（可补充支付宝 6 位联接代码）",
                sort_order=2,
            )
            hx_hstech = FundItem(
                pool_id=hstech.id,
                name="华夏恒生科技联接",
                asset_type="OFF_FUND",
                market="HK",
                confirm_days=2,
                fund_code="",
                share_class="A",
                proxy_etf_code="513180.SH",
                proxy_etf_name="恒生科技ETF华夏",
                default_hold_days=7,
                current_value=50.0,
                cumulative_profit=0.0,
                notes="现有约 50 元 A 类（等满 30 天免赎回费清掉），后续大跌改买 C 类；港股 16:00 收盘，QDII T+2 确认",
                sort_order=1,
            )
            js_soft = FundItem(
                pool_id=software.id,
                name="嘉实中证软件服务联接C",
                fund_code="",
                share_class="C",
                proxy_etf_code="159852.SZ",
                proxy_etf_name="软件ETF嘉实",
                default_hold_days=7,
                current_value=100.0,
                cumulative_profit=0.0,
                notes="现有持仓约 100 元（可补充支付宝 6 位联接代码及真实买入日）",
                sort_order=1,
            )
            session.add_all([hx_robot, ef_robot, hx_hstech, js_soft])
            session.flush()

            session.add_all(
                [
                    FundTransaction(
                        fund_item_id=hx_robot.id,
                        direction="BUY",
                        trade_date=(today - timedelta(days=15)).isoformat(),
                        before_cutoff=True,
                        confirm_date=base_confirm,
                        amount=800.0,
                        remaining_amount=800.0,
                        min_hold_days=7,
                        note="初始底仓（默认按已满 7 天记录，可修改实际买入/确认日）",
                    ),
                    FundTransaction(
                        fund_item_id=hx_hstech.id,
                        direction="BUY",
                        trade_date=recent_day,
                        before_cutoff=True,
                        confirm_date=recent_day,
                        amount=50.0,
                        remaining_amount=50.0,
                        min_hold_days=30,
                        note="现有 A 类约 50 元（请改为实际买入日以精确倒计时满 30 天免赎回费）",
                    ),
                    FundTransaction(
                        fund_item_id=js_soft.id,
                        direction="BUY",
                        trade_date=recent_day,
                        before_cutoff=True,
                        confirm_date=recent_day,
                        amount=100.0,
                        remaining_amount=100.0,
                        min_hold_days=7,
                        note="现有 C 类约 100 元（请改为实际买入日以精确倒计时满 7 天）",
                    ),
                ]
            )
