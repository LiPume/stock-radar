"""Authenticated FastAPI sub-router for the isolated personal fund discipline module."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator


class FundPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")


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
    notes: str = Field(default="", max_length=500)
    enabled: bool = True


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
    notes: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class FundItemCreate(FundPayload):
    pool_id: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=120)
    fund_code: str = Field(default="", max_length=32)
    share_class: Literal["A", "C", "ETF", "OTHER"] = "C"
    proxy_etf_code: str = Field(min_length=6, max_length=16)
    proxy_etf_name: str = Field(default="", max_length=120)
    default_hold_days: int = Field(default=7, ge=0, le=365)
    current_value: float = Field(default=0.0, ge=0, le=10_000_000)
    cumulative_profit: float = Field(default=0.0, ge=-10_000_000, le=10_000_000)
    notes: str = Field(default="", max_length=500)
    enabled: bool = True


class FundItemPatch(FundPayload):
    pool_id: int | None = Field(default=None, ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    fund_code: str | None = Field(default=None, max_length=32)
    share_class: Literal["A", "C", "ETF", "OTHER"] | None = None
    proxy_etf_code: str | None = Field(default=None, min_length=6, max_length=16)
    proxy_etf_name: str | None = Field(default=None, max_length=120)
    default_hold_days: int | None = Field(default=None, ge=0, le=365)
    current_value: float | None = Field(default=None, ge=0, le=10_000_000)
    cumulative_profit: float | None = Field(default=None, ge=-10_000_000, le=10_000_000)
    notes: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None


class FundPositionSync(FundPayload):
    current_value: float = Field(ge=0, le=10_000_000)
    cumulative_profit: float = Field(ge=-10_000_000, le=10_000_000)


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


class FundSettingsInput(FundPayload):
    notifications_enabled: bool = True
    report_time: str = Field(default="14:35", pattern=r"^[0-2][0-9]:[0-5][0-9]$")
    daily_limit: int = Field(default=5, ge=1, le=100)
    discipline_notice: str = Field(min_length=1, max_length=10000)

    @field_validator("report_time")
    @classmethod
    def check_time(cls, value: str) -> str:
        if not ("09:30" <= value <= "11:30" or "13:00" <= value <= "14:58"):
            raise ValueError("提醒时间需在交易时段 09:30~11:30 或 13:00~14:58（建议 14:35）")
        return value


def create_fund_router(require_token, envelope) -> APIRouter:
    router = APIRouter(prefix="/api/v1/funds", dependencies=[Depends(require_token)])

    def svc(request: Request):
        return request.app.state.fund_service

    @router.get("/dashboard")
    def dashboard(request: Request):
        return envelope(request, svc(request).dashboard())

    @router.post("/refresh")
    def refresh_quotes(request: Request):
        return envelope(request, svc(request).refresh_quotes())

    @router.post("/report/send")
    def send_report(request: Request):
        result = svc(request).run_check(trigger_type="manual", notify=True, force_notify=True)
        return envelope(request, result)

    @router.post("/notifications/test")
    def test_notification(request: Request):
        delivery = svc(request).send_test_notification()
        return envelope(request, delivery)

    @router.get("/history")
    def history(request: Request, limit: int = Query(default=30, ge=1, le=100)):
        return envelope(request, svc(request).history(limit=limit))

    @router.post("/pools", status_code=201)
    def create_pool(request: Request, payload: PoolCreate):
        return envelope(request, svc(request).create_pool(payload.model_dump()))

    @router.patch("/pools/{pool_id}")
    def patch_pool(request: Request, pool_id: int, payload: PoolPatch):
        row = svc(request).update_pool(pool_id, payload.model_dump(exclude_none=True))
        if row is None:
            raise HTTPException(404, "未找到该方向池")
        return envelope(request, row)

    @router.delete("/pools/{pool_id}")
    def delete_pool(request: Request, pool_id: int):
        if not svc(request).delete_pool(pool_id):
            raise HTTPException(404, "未找到该方向池")
        return envelope(request, {"id": pool_id})

    @router.post("/items", status_code=201)
    def create_item(request: Request, payload: FundItemCreate):
        try:
            row = svc(request).create_item(payload.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "所属方向池不存在")
        return envelope(request, row)

    @router.patch("/items/{item_id}")
    def patch_item(request: Request, item_id: int, payload: FundItemPatch):
        try:
            row = svc(request).update_item(item_id, payload.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, row)

    @router.delete("/items/{item_id}")
    def delete_item(request: Request, item_id: int):
        if not svc(request).delete_item(item_id):
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, {"id": item_id})

    @router.post("/items/{item_id}/sync")
    def sync_item(request: Request, item_id: int, payload: FundPositionSync):
        row = svc(request).sync_item_position(item_id, payload.current_value, payload.cumulative_profit)
        if row is None:
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, row)

    @router.post("/items/{item_id}/transactions", status_code=201)
    def add_transaction(request: Request, item_id: int, payload: TransactionCreate):
        try:
            row = svc(request).add_transaction(item_id, payload.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该基金记录")
        return envelope(request, row)

    @router.patch("/transactions/{tx_id}")
    def patch_transaction(request: Request, tx_id: int, payload: TransactionPatch):
        try:
            row = svc(request).update_transaction(tx_id, payload.model_dump(exclude_none=True))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if row is None:
            raise HTTPException(404, "未找到该笔交易记录")
        return envelope(request, row)

    @router.delete("/transactions/{tx_id}")
    def delete_transaction(request: Request, tx_id: int, adjust_value: bool = Query(default=False)):
        if not svc(request).delete_transaction(tx_id, adjust_value=adjust_value):
            raise HTTPException(404, "未找到该笔交易记录")
        return envelope(request, {"id": tx_id})

    @router.get("/settings")
    def get_settings(request: Request):
        return envelope(request, svc(request).get_settings())

    @router.put("/settings")
    def update_settings(request: Request, payload: FundSettingsInput):
        return envelope(request, svc(request).update_settings(payload.model_dump()))

    return router
