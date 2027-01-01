"""Multi-user authenticated & public auth FastAPI routers for the isolated fund module."""
from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .backtest import BacktestOptions, BacktestPoolSpec, run_portfolio_backtest
from .db import RULE_PRESETS
from .history import fetch_many_series
from .quotes import lookup_assets
from .service import FundAuthError


class FundPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FundRegisterInput(FundPayload):
    phone: str = Field(pattern=r"^1[3-9]\d{9}$")
    password: str = Field(min_length=4, max_length=128)
    nickname: str = Field(default="", max_length=64)
    template: Literal["77", "77_let_run", "deep_swing_25", "grid", "conservative", "blank"] = "77"


class FundLoginInput(FundPayload):
    phone: str = Field(pattern=r"^1[3-9]\d{9}$")
    password: str = Field(min_length=1, max_length=128)


class FundChangePasswordInput(FundPayload):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=4, max_length=128)


class FundDeleteAccountInput(FundPayload):
    password: str = Field(min_length=1, max_length=128)


class FundSendkeyInput(FundPayload):
    sendkey: str = Field(default="", max_length=128)


class PoolCreate(FundPayload):
    name: str = Field(min_length=1, max_length=80)
    slug: str | None = Field(default=None, max_length=64)
    total_budget: float = Field(gt=0, le=10_000_000)
    total_layers: int = Field(default=10, ge=1, le=100)
    max_buy_layers: float = Field(default=8.0, gt=0, le=100)
    safe_min_layers: float = Field(default=2.0, ge=0, le=100)
    safe_max_layers: float = Field(default=3.0, ge=0, le=100)
    daily_target_layers: float = Field(default=5.0, ge=0, le=100)
    profit_take_ratio: float = Field(default=0.25, gt=0, le=10)
    profit_warn_ratio: float = Field(default=0.225, gt=0, le=10)
    base_layers: float = Field(default=1.0, ge=0, le=100)
    rules: dict | None = None
    notes: str = Field(default="", max_length=500)
    enabled: bool = True


class ApplyPresetInput(FundPayload):
    preset: Literal["77", "77_let_run", "deep_swing_25", "grid", "conservative"]
    pool_ids: list[int] | None = None


class PoolPatch(FundPayload):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    total_budget: float | None = Field(default=None, gt=0, le=10_000_000)
    total_layers: int | None = Field(default=None, ge=1, le=100)
    max_buy_layers: float | None = Field(default=None, gt=0, le=100)
    safe_min_layers: float | None = Field(default=None, ge=0, le=100)
    safe_max_layers: float | None = Field(default=None, ge=0, le=100)
    daily_target_layers: float | None = Field(default=None, ge=0, le=100)
    profit_take_ratio: float | None = Field(default=None, gt=0, le=10)
    profit_warn_ratio: float | None = Field(default=None, gt=0, le=10)
    base_layers: float | None = Field(default=None, ge=0, le=100)
    rules: dict | None = None
    notes: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class FundItemCreate(FundPayload):
    pool_id: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=120)
    asset_type: Literal["OFF_FUND", "ETF", "A_STOCK", "HK_STOCK"] = "OFF_FUND"
    market: Literal["CN", "HK", "US"] | None = None
    confirm_days: int | None = Field(default=None, ge=0, le=5)
    position_ratio: float | None = Field(default=None, gt=0.05, le=1.2)
    fund_code: str = Field(default="", max_length=32)
    share_class: Literal["A", "C", "ETF", "OTHER"] = "C"
    proxy_etf_code: str = Field(default="", max_length=16)
    proxy_etf_name: str = Field(default="", max_length=120)
    default_hold_days: int | None = Field(default=None, ge=0, le=365)
    current_value: float = Field(default=0.0, ge=0, le=10_000_000)
    cumulative_profit: float = Field(default=0.0, ge=-10_000_000, le=10_000_000)
    notes: str = Field(default="", max_length=500)
    enabled: bool = True


class FundItemPatch(FundPayload):
    pool_id: int | None = Field(default=None, ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    asset_type: Literal["OFF_FUND", "ETF", "A_STOCK", "HK_STOCK"] | None = None
    market: Literal["CN", "HK", "US"] | None = None
    confirm_days: int | None = Field(default=None, ge=0, le=5)
    position_ratio: float | None = Field(default=None, gt=0.05, le=1.2)
    fund_code: str | None = Field(default=None, max_length=32)
    share_class: Literal["A", "C", "ETF", "OTHER"] | None = None
    proxy_etf_code: str | None = Field(default=None, max_length=16)
    proxy_etf_name: str | None = Field(default=None, max_length=120)
    default_hold_days: int | None = Field(default=None, ge=0, le=365)
    current_value: float | None = Field(default=None, ge=0, le=10_000_000)
    cumulative_profit: float | None = Field(default=None, ge=-10_000_000, le=10_000_000)
    notes: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class FundPositionSync(FundPayload):
    current_value: float = Field(ge=0, le=10_000_000)
    cumulative_profit: float = Field(ge=-10_000_000, le=10_000_000)
    today_profit: float | None = Field(default=None, ge=-10_000_000, le=10_000_000)
    aligned_to_today: bool | None = None
    settled_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class BatchCalibrateItem(FundPayload):
    item_id: int = Field(ge=1)
    current_value: float = Field(ge=0, le=10_000_000)
    cumulative_profit: float = Field(ge=-10_000_000, le=10_000_000)
    today_profit: float | None = Field(default=None, ge=-10_000_000, le=10_000_000)


class BatchCalibrateInput(FundPayload):
    aligned_to_today: bool = True
    settled_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    items: list[BatchCalibrateItem] = Field(min_length=1, max_length=100)


class TransactionCreate(FundPayload):
    direction: Literal["BUY", "SELL"]
    trade_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    before_cutoff: bool = True
    confirm_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    amount: float = Field(gt=0, le=10_000_000)
    min_hold_days: int | None = Field(default=None, ge=0, le=365)
    note: str = Field(default="", max_length=300)
    update_value: bool = True


class TransactionPatch(FundPayload):
    trade_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    before_cutoff: bool | None = None
    confirm_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    amount: float | None = Field(default=None, gt=0, le=10_000_000)
    min_hold_days: int | None = Field(default=None, ge=0, le=365)
    note: str | None = Field(default=None, max_length=300)
    update_value: bool = False


class SipPlanCreate(FundPayload):
    fund_item_id: int = Field(ge=1)
    amount: float = Field(gt=0, le=10_000_000)
    frequency: Literal["DAILY", "WEEKLY", "BIWEEKLY", "MONTHLY"] = "WEEKLY"
    weekday: int = Field(default=1, ge=1, le=5)
    day_of_month: int = Field(default=1, ge=1, le=31)
    start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    min_hold_days: int | None = Field(default=None, ge=0, le=365)
    note: str = Field(default="", max_length=200)
    enabled: bool = True


class SipPlanPatch(FundPayload):
    fund_item_id: int | None = Field(default=None, ge=1)
    amount: float | None = Field(default=None, gt=0, le=10_000_000)
    frequency: Literal["DAILY", "WEEKLY", "BIWEEKLY", "MONTHLY"] | None = None
    weekday: int | None = Field(default=None, ge=1, le=5)
    day_of_month: int | None = Field(default=None, ge=1, le=31)
    start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    min_hold_days: int | None = Field(default=None, ge=0, le=365)
    note: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None


class FundSettingsInput(FundPayload):
    notifications_enabled: bool = True
    report_time: str = Field(default="14:35", pattern=r"^[0-2][0-9]:[0-5][0-9]$")
    daily_limit: int = Field(default=5, ge=1, le=100)
    discipline_notice: str = Field(min_length=1, max_length=10000)
    nickname: str | None = Field(default=None, max_length=64)

    @field_validator("report_time")
    @classmethod
    def check_time(cls, value: str) -> str:
        if not ("09:30" <= value <= "11:30" or "13:00" <= value <= "14:58"):
            raise ValueError("提醒时间需在交易时段 09:30~11:30 或 13:00~14:58（建议 14:35）")
        return value


class BacktestPoolInput(FundPayload):
    name: str = Field(default="", max_length=100)
    code: str = Field(min_length=4, max_length=20)
    asset_type: Literal["OFF_FUND", "ETF", "A_STOCK", "HK_STOCK"] = "OFF_FUND"
    share_class: Literal["A", "C", "ETF", "OTHER"] = "C"
    budget: float = Field(gt=0, le=10_000_000)
    total_layers: int = Field(default=10, ge=2, le=50)
    max_buy_layers: float = Field(default=8.0, gt=0, le=50)
    safe_min_layers: float = Field(default=2.0, ge=0, le=50)
    safe_max_layers: float = Field(default=3.0, ge=0, le=50)
    daily_target_layers: float = Field(default=5.0, ge=0, le=50)
    profit_take_ratio: float = Field(default=0.25, gt=0, le=5.0)
    base_layers: float = Field(default=1.0, ge=0, le=50)
    min_hold_days: int | None = Field(default=None, ge=0, le=730)
    confirm_days: int | None = Field(default=None, ge=0, le=5)
    market: Literal["CN", "HK", "US"] | None = None
    rules: dict | None = None


class BacktestRunInput(FundPayload):
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    initial_layers: float = Field(default=3.0, ge=0.0, le=50.0)
    buy_sizing: Literal["min", "mid", "max"] = "mid"
    mild_dip_buy: bool = False
    rebound_recycle: bool = False
    cash_yield_annual_pct: float = Field(default=0.0, ge=0.0, le=10.0)
    include_fees: bool = True
    trailing_stop_pct: float = Field(default=0.0, ge=0.0, le=40.0)
    preset: Literal["77", "77_let_run", "deep_swing_25", "grid", "conservative", "custom"] = "77"
    shared_rules: dict | None = None
    pools: list[BacktestPoolInput] = Field(min_length=1, max_length=8)


def create_fund_router(require_fund_user, envelope) -> APIRouter:
    root = APIRouter(prefix="/api/v1/funds")

    def svc(request: Request):
        return request.app.state.fund_service

    # --- Public auth routes (phone + password registration / login) ---

    @root.post("/auth/register", status_code=201)
    def register(request: Request, payload: FundRegisterInput):
        client = request.client.host if request.client else "local"
        try:
            session_info = svc(request).register_user(
                phone=payload.phone,
                password=payload.password,
                nickname=payload.nickname,
                template=payload.template,
                client=client,
            )
        except FundAuthError as ex:
            raise HTTPException(ex.status, str(ex)) from None
        return envelope(request, session_info)

    @root.post("/auth/login")
    def login(request: Request, payload: FundLoginInput):
        client = request.client.host if request.client else "local"
        try:
            session_info = svc(request).login_user(
                phone=payload.phone,
                password=payload.password,
                client=client,
            )
        except FundAuthError as ex:
            raise HTTPException(ex.status, str(ex)) from None
        return envelope(request, session_info)

    # --- Public quantitative backtest lab routes (pure public market NAV, zero user PII) ---

    @root.get("/backtest/lookup")
    def backtest_lookup(request: Request, q: str = Query(min_length=1, max_length=60)):
        try:
            items = lookup_assets(q, limit=10)
        except Exception as exc:
            raise HTTPException(502, f"标的搜索失败：{exc}") from None
        return envelope(request, {"items": items})

    @root.get("/backtest/presets")
    def backtest_presets(request: Request):
        return envelope(request, {"presets": RULE_PRESETS})

    @root.post("/backtest/run")
    def backtest_run(request: Request, payload: BacktestRunInput):
        try:
            s_date = date.fromisoformat(payload.start_date)
            e_date = date.fromisoformat(payload.end_date)
        except ValueError:
            raise HTTPException(422, "日期格式无效，应为 YYYY-MM-DD") from None
        if e_date <= s_date:
            raise HTTPException(422, "结束日期必须晚于开始日期")
        if (e_date - s_date).days > 365 * 6:
            raise HTTPException(422, "单次回测时间跨度最长支持 6 年")

        preset_rules = None
        if payload.preset != "custom" and payload.preset in RULE_PRESETS:
            preset_rules = RULE_PRESETS[payload.preset]
        base_rules = payload.shared_rules if payload.shared_rules is not None else preset_rules

        specs: list[BacktestPoolSpec] = []
        fetch_keys: list[tuple[str, str]] = []
        for p in payload.pools:
            c_clean = p.code.strip().upper()
            specs.append(
                BacktestPoolSpec(
                    name=p.name.strip() or c_clean,
                    code=c_clean,
                    asset_type=p.asset_type,
                    share_class=p.share_class,
                    budget=p.budget,
                    total_layers=p.total_layers,
                    max_buy_layers=p.max_buy_layers,
                    safe_min_layers=p.safe_min_layers,
                    safe_max_layers=p.safe_max_layers,
                    daily_target_layers=p.daily_target_layers,
                    profit_take_ratio=p.profit_take_ratio,
                    base_layers=p.base_layers,
                    min_hold_days=p.min_hold_days,
                    confirm_days=p.confirm_days,
                    market=p.market or "",
                    rules=p.rules if p.rules is not None else base_rules,
                )
            )
            fetch_keys.append((c_clean, p.asset_type))

        try:
            series_map = fetch_many_series(fetch_keys, start_date=s_date, end_date=e_date)
            opts = BacktestOptions(
                start_date=s_date,
                end_date=e_date,
                initial_layers=payload.initial_layers,
                buy_sizing=payload.buy_sizing,
                mild_dip_buy=payload.mild_dip_buy,
                rebound_recycle=payload.rebound_recycle,
                cash_yield_annual_pct=payload.cash_yield_annual_pct,
                include_fees=payload.include_fees,
                trailing_stop_pct=payload.trailing_stop_pct,
            )
            result = run_portfolio_backtest(specs, series_map, opts)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except RuntimeError as exc:
            raise HTTPException(502, str(exc)) from None
        return envelope(request, result)

    # --- Authenticated tenant-scoped routes ---
    authed = APIRouter(dependencies=[Depends(require_fund_user)])

    @authed.get("/auth/me")
    def me(request: Request, user_id: int = Depends(require_fund_user)):
        profile = svc(request).get_user_profile(user_id)
        if profile is None:
            raise HTTPException(401, "请重新登录")
        return envelope(request, {"role": "fund", "user": profile})

    @authed.post("/auth/logout")
    def logout(request: Request, _user_id: int = Depends(require_fund_user)):
        _, _, token = request.headers.get("authorization", "").partition(" ")
        svc(request).revoke_session(token)
        request.app.state.auth.revoke(token)
        return envelope(request, {"logged_out": True})

    @authed.post("/auth/change-password")
    def change_password(
        request: Request,
        payload: FundChangePasswordInput,
        user_id: int = Depends(require_fund_user),
    ):
        _, _, token = request.headers.get("authorization", "").partition(" ")
        try:
            svc(request).change_password(user_id, payload.old_password, payload.new_password, token)
        except FundAuthError as ex:
            raise HTTPException(ex.status, str(ex)) from None
        return envelope(request, {"updated": True})

    @authed.put("/sendkey")
    def update_sendkey(
        request: Request,
        payload: FundSendkeyInput,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            profile = svc(request).update_user_sendkey(user_id, payload.sendkey)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if profile is None:
            raise HTTPException(404, "账号不存在")
        return envelope(request, profile)

    @authed.get("/presets")
    def presets(request: Request):
        return envelope(request, RULE_PRESETS)

    @authed.post("/pools/apply-preset")
    def apply_preset(
        request: Request,
        payload: ApplyPresetInput,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            res = svc(request).apply_preset_to_pools(
                payload.preset,
                pool_ids=payload.pool_ids,
                user_id=user_id,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return envelope(request, res)

    @authed.get("/lookup")
    def lookup(request: Request, q: str = Query(min_length=1, max_length=40)):
        return envelope(request, svc(request).lookup_assets(q))

    @authed.get("/account/export")
    def export_data(request: Request, user_id: int = Depends(require_fund_user)):
        bundle = svc(request).export_user_data(user_id)
        if bundle is None:
            raise HTTPException(404, "账号不存在")
        return envelope(request, bundle)

    @authed.post("/account/delete")
    def delete_account(
        request: Request,
        payload: FundDeleteAccountInput,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            svc(request).delete_user_account(user_id, payload.password)
        except FundAuthError as ex:
            raise HTTPException(ex.status, str(ex)) from None
        return envelope(request, {"deleted": True})

    @authed.get("/dashboard")
    def dashboard(request: Request, user_id: int = Depends(require_fund_user)):
        return envelope(request, svc(request).dashboard(user_id=user_id))

    @authed.post("/refresh")
    def refresh_quotes(request: Request, user_id: int = Depends(require_fund_user)):
        return envelope(request, svc(request).refresh_quotes(user_id=user_id, force=True))

    @authed.post("/report/send")
    def send_report(request: Request, user_id: int = Depends(require_fund_user)):
        result = svc(request).run_check(user_id=user_id, trigger_type="manual", notify=True, force_notify=True)
        return envelope(request, result)

    @authed.post("/notifications/test")
    def test_notification(request: Request, user_id: int = Depends(require_fund_user)):
        delivery = svc(request).send_test_notification(user_id=user_id)
        return envelope(request, delivery)

    @authed.get("/history")
    def history(
        request: Request,
        limit: int = Query(default=30, ge=1, le=100),
        user_id: int = Depends(require_fund_user),
    ):
        return envelope(request, svc(request).history(user_id=user_id, limit=limit))

    @authed.post("/pools", status_code=201)
    def create_pool(
        request: Request,
        payload: PoolCreate,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).create_pool(payload.model_dump(), user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        row["dashboard"] = svc(request).dashboard(user_id=user_id)
        return envelope(request, row)

    @authed.patch("/pools/{pool_id}")
    def patch_pool(
        request: Request,
        pool_id: int,
        payload: PoolPatch,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).update_pool(pool_id, payload.model_dump(exclude_none=True), user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该方向池")
        row["dashboard"] = svc(request).dashboard(user_id=user_id)
        return envelope(request, row)

    @authed.delete("/pools/{pool_id}")
    def delete_pool(
        request: Request,
        pool_id: int,
        user_id: int = Depends(require_fund_user),
    ):
        if not svc(request).delete_pool(pool_id, user_id=user_id):
            raise HTTPException(404, "未找到该方向池")
        return envelope(request, {"id": pool_id, "dashboard": svc(request).dashboard(user_id=user_id)})

    @authed.post("/items", status_code=201)
    def create_item(
        request: Request,
        payload: FundItemCreate,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).create_item(payload.model_dump(), user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "所属方向池不存在")
        return envelope(request, row)

    @authed.patch("/items/{item_id}")
    def patch_item(
        request: Request,
        item_id: int,
        payload: FundItemPatch,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).update_item(item_id, payload.model_dump(exclude_none=True), user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, row)

    @authed.delete("/items/{item_id}")
    def delete_item(
        request: Request,
        item_id: int,
        user_id: int = Depends(require_fund_user),
    ):
        if not svc(request).delete_item(item_id, user_id=user_id):
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, {"id": item_id})

    @authed.post("/items/{item_id}/sync")
    def sync_item(
        request: Request,
        item_id: int,
        payload: FundPositionSync,
        user_id: int = Depends(require_fund_user),
    ):
        row = svc(request).sync_item_position(
            item_id,
            payload.current_value,
            payload.cumulative_profit,
            today_profit=payload.today_profit,
            aligned_to_today=payload.aligned_to_today,
            settled_date=payload.settled_date,
            user_id=user_id,
        )
        if row is None:
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, row)

    @authed.post("/positions/calibrate")
    def calibrate_positions(
        request: Request,
        payload: BatchCalibrateInput,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            res = svc(request).calibrate_positions(
                [it.model_dump() for it in payload.items],
                aligned_to_today=payload.aligned_to_today,
                settled_date=payload.settled_date,
                user_id=user_id,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        return envelope(request, res)

    @authed.post("/items/{item_id}/transactions", status_code=201)
    def add_transaction(
        request: Request,
        item_id: int,
        payload: TransactionCreate,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).add_transaction(item_id, payload.model_dump(), user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, row)

    @authed.patch("/transactions/{tx_id}")
    def patch_transaction(
        request: Request,
        tx_id: int,
        payload: TransactionPatch,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).update_transaction(tx_id, payload.model_dump(exclude_none=True), user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该笔交易记录")
        return envelope(request, row)

    @authed.delete("/transactions/{tx_id}")
    def delete_transaction(
        request: Request,
        tx_id: int,
        adjust_value: bool = Query(default=False),
        user_id: int = Depends(require_fund_user),
    ):
        if not svc(request).delete_transaction(tx_id, adjust_value=adjust_value, user_id=user_id):
            raise HTTPException(404, "未找到该笔交易记录")
        return envelope(request, {"id": tx_id})

    @authed.post("/sips", status_code=201)
    def create_sip(
        request: Request,
        payload: SipPlanCreate,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).create_sip_plan(payload.model_dump(), user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, row)

    @authed.patch("/sips/{sip_id}")
    def patch_sip(
        request: Request,
        sip_id: int,
        payload: SipPlanPatch,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).update_sip_plan(sip_id, payload.model_dump(exclude_unset=True), user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该定投计划")
        return envelope(request, row)

    @authed.delete("/sips/{sip_id}")
    def delete_sip(
        request: Request,
        sip_id: int,
        user_id: int = Depends(require_fund_user),
    ):
        if not svc(request).delete_sip_plan(sip_id, user_id=user_id):
            raise HTTPException(404, "未找到该定投计划")
        return envelope(request, {"id": sip_id, "dashboard": svc(request).dashboard(user_id=user_id)})

    @authed.post("/sips/{sip_id}/skip-next")
    def skip_next_sip(
        request: Request,
        sip_id: int,
        user_id: int = Depends(require_fund_user),
    ):
        row = svc(request).skip_next_sip(sip_id, user_id=user_id)
        if row is None:
            raise HTTPException(404, "未找到该定投计划")
        return envelope(request, row)

    @authed.post("/sips/{sip_id}/undo-last")
    def undo_last_sip(
        request: Request,
        sip_id: int,
        user_id: int = Depends(require_fund_user),
    ):
        try:
            row = svc(request).undo_last_sip(sip_id, user_id=user_id)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该定投计划")
        return envelope(request, row)

    @authed.get("/settings")
    def get_settings(request: Request, user_id: int = Depends(require_fund_user)):
        return envelope(request, svc(request).get_settings(user_id=user_id))

    @authed.put("/settings")
    def update_settings(
        request: Request,
        payload: FundSettingsInput,
        user_id: int = Depends(require_fund_user),
    ):
        return envelope(request, svc(request).update_settings(payload.model_dump(), user_id=user_id))

    root.include_router(authed)
    return root
