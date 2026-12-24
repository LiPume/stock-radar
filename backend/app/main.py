"""Authenticated HTTP API for the single-process local holdings monitor."""
from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteHTTPException

from scripts.market_probe import current_time, latest_closed_session, parse_market_code
from .auth import Auth, LoginDenied
from .db import CheckRun, DailyBar, DB, Delivery, Holding, Setting, SignalEvent, timestamp


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Payload):
    password: str = Field(min_length=1, max_length=512)


class HoldingInput(Payload):
    symbol: str = Field(min_length=6, max_length=12)
    market: Literal["A", "B"]
    display_name: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=500)


class HoldingPatch(Payload):
    enabled: bool | None = None
    display_name: str | None = Field(default=None, max_length=80)
    notes: str | None = Field(default=None, max_length=500)


class SettingsInput(Payload):
    overbought: float = Field(gt=0, le=100)
    high_level: float = Field(ge=0, le=100)
    notifications_enabled: bool
    intraday_enabled: bool = False
    interval_minutes: Literal[15, 30, 60] = 30
    brief_enabled: bool = True
    brief_time: str = Field(default="14:30", pattern=r"^[0-2][0-9]:[0-5][0-9]$")
    urgent_enabled: bool = True
    watch_enabled: bool = True
    message_daily_limit: int = Field(default=5, ge=1, le=10000)
    api_daily_limit: int = Field(default=30, ge=1, le=10000)

    @field_validator("brief_time")
    @classmethod
    def trading_time(cls, value: str) -> str:
        if not ("09:30" <= value <= "11:30" or "13:00" <= value <= "14:59"):
            raise ValueError("简报时间须在盘中交易时段")
        return value

    @classmethod
    def public_values(cls, row: Setting) -> dict:
        return {key: getattr(row, key) for key in cls.model_fields}


def record(row) -> dict | None:
    if row is None:
        return None
    return {c.key: getattr(row, c.key) for c in row.__table__.columns}


def named_record(row) -> dict:
    from .securities import verified_name
    return {**record(row), "security_name": verified_name(row.symbol)}


def holding_record(row: Holding) -> dict:
    data = record(row)
    del data["deleted"]
    if row.enabled and row.data_status == "OK":
        try:
            expected = latest_closed_session(current_time()).isoformat()
        except ValueError:
            data.update(data_status="DATA_UNAVAILABLE", status="DATA_UNAVAILABLE", reason="当前年份的交易日历待更新")
        else:
            if row.bar_date != expected:
                data.update(data_status="STALE", status="STALE", reason=f"最新完整交易日为 {expected}，请重新检测")
    return data


def _extract_bearer(request: Request) -> tuple[str, str]:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "请重新登录", headers={"WWW-Authenticate": "Bearer"})
    role = request.app.state.auth.role_of(token)
    if role is not None:
        return token, role
    if request.app.state.fund_service.resolve_session_user(token) is not None:
        return token, "fund"
    raise HTTPException(401, "请重新登录", headers={"WWW-Authenticate": "Bearer"})


def require_token(request: Request) -> str:
    token, _role = _extract_bearer(request)
    return token


def require_stock_token(request: Request) -> str:
    token, role = _extract_bearer(request)
    if role != "stock":
        raise HTTPException(403, "当前登录密码仅用于个人基金页面")
    return token


def require_fund_user(request: Request) -> int:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "请重新登录", headers={"WWW-Authenticate": "Bearer"})
    user_id = request.app.state.fund_service.resolve_session_user(token)
    if user_id is not None:
        return user_id
    role = request.app.state.auth.role_of(token)
    if role is None:
        raise HTTPException(401, "请重新登录", headers={"WWW-Authenticate": "Bearer"})
    if role == "fund":
        return request.app.state.fund_service.get_owner_id()
    if request.app.state.auth.has_separate_fund_password():
        raise HTTPException(403, "请使用个人基金账号或基金密码登录")
    return request.app.state.fund_service.get_owner_id()


def _read_hash_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""


def _default_fund_hash_path() -> Path:
    explicit = os.getenv("FUND_PASSWORD_HASH_FILE", "").strip()
    if explicit:
        return Path(explicit)
    admin_path = Path(os.getenv("ADMIN_PASSWORD_HASH_FILE", "data/admin.hash"))
    return admin_path.parent / "fund.hash"


def envelope(request: Request, data=None, error=None) -> dict:
    return {"data": data, "error": error, "meta": {"request_id": request.state.request_id, "as_of": timestamp()}}


def create_app(database_url: str | None = None, password_hash: str | None = None,
               scanner_factory=None, *, fund_database_url: str | None = None,
               fund_service_factory=None, fund_password_hash: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = DB(database_url or os.getenv("DATABASE_URL", "sqlite:///./data/stock_radar.db"))
        db.migrate()
        if scanner_factory is None:
            from .scanner import ScanService
            scanner = ScanService(db)
        else:
            scanner = scanner_factory(db)
        from .funds.db import FundDB, resolve_fund_database_url
        from .funds.service import FundService
        if fund_service_factory is None:
            fund_db = FundDB(resolve_fund_database_url(database_url, fund_database_url))
            fund_service = FundService(fund_db, scheduler_enabled=False if scanner_factory is not None else None)
        else:
            fund_service = fund_service_factory()
        app.state.db = db
        app.state.scanner = scanner
        app.state.fund_service = fund_service
        initial_stock_hash = password_hash if password_hash is not None else os.getenv("ADMIN_PASSWORD_HASH", "")
        initial_fund_hash = (
            fund_password_hash
            if fund_password_hash is not None
            else ("" if password_hash is not None else os.getenv("FUND_PASSWORD_HASH", ""))
        )
        app.state.auth = Auth(initial_stock_hash, initial_fund_hash)
        try:
            scanner.start()
            fund_service.start()
            yield
        finally:
            try:
                fund_service.stop()
            finally:
                scanner.stop()
                db.engine.dispose()

    app = FastAPI(title="持仓雷达", version="1.1.0", lifespan=lifespan)
    default_origins = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:4173,http://127.0.0.1:4173"
    origins = [o.strip().rstrip("/") for o in os.getenv("CORS_ORIGINS", default_origins).split(",") if o.strip()]
    if "*" in origins:
        raise ValueError("CORS_ORIGINS requires explicit origins")
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
                       allow_headers=["Authorization", "Content-Type"], expose_headers=["X-Request-ID"])

    @app.middleware("http")
    async def response_headers(request: Request, call_next):
        request.state.request_id = uuid4().hex
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, ex: StarletteHTTPException):
        return JSONResponse(envelope(request, error={"code": ex.status_code, "message": str(ex.detail)}),
                            status_code=ex.status_code, headers=ex.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, ex: RequestValidationError):
        # The submitted body can contain an administrator password.
        field = ".".join(str(part) for part in ex.errors()[0]["loc"][1:])
        return JSONResponse(envelope(request, error={"code": 422, "message": f"请求参数无效：{field}"}), status_code=422)

    @app.get("/api/v1/health")
    def health(request: Request):
        return envelope(request, {"status": "ok"})

    @app.post("/api/v1/auth/login")
    def login(request: Request, payload: Login):
        auth = request.app.state.auth
        if password_hash is None and not os.getenv("ADMIN_PASSWORD_HASH"):
            auth.password_hash = _read_hash_file(Path(os.getenv("ADMIN_PASSWORD_HASH_FILE", "data/admin.hash")))
        if fund_password_hash is None and password_hash is None and not os.getenv("FUND_PASSWORD_HASH"):
            auth.fund_password_hash = _read_hash_file(_default_fund_hash_path())
        try:
            token, role = auth.login_with_role(payload.password, request.client.host if request.client else "local")
        except LoginDenied as ex:
            # Also allow owner account password stored in fund_users to quick-login here
            if ex.status == 401:
                owner_id = request.app.state.fund_service.verify_owner_password(payload.password)
                if owner_id is not None:
                    return envelope(request, request.app.state.fund_service.create_session(owner_id))
            raise HTTPException(ex.status, str(ex)) from None
        if role == "fund":
            auth.revoke(token)
            owner_id = request.app.state.fund_service.get_owner_id()
            return envelope(request, request.app.state.fund_service.create_session(owner_id))
        return envelope(request, {"access_token": token, "token_type": "bearer", "expires_in": auth.ttl, "role": role})

    @app.post("/api/v1/auth/logout")
    def logout(request: Request, token: str = Depends(require_token)):
        request.app.state.auth.revoke(token)
        request.app.state.fund_service.revoke_session(token)
        return envelope(request, {"logged_out": True})

    api = APIRouter(prefix="/api/v1", dependencies=[Depends(require_stock_token)])

    @api.get("/holdings")
    def holdings(request: Request):
        from .dashboard import quote_fields
        now = current_time()
        with request.app.state.db.sessions() as session:
            rows = session.scalars(select(Holding).where(Holding.deleted.is_(False)).order_by(Holding.id))
            items = []
            for row in rows:
                item = holding_record(row)
                quote_fields(session, row, item, now)
                items.append(item)
        order = {"ALERT": 0, "WATCH": 1, "DATA_UNAVAILABLE": 2, "STALE": 2, "INSUFFICIENT_DATA": 2}
        items.sort(key=lambda h: (not h["enabled"], order.get(h["status"], 3), h["id"]))
        return envelope(request, items)

    @api.post("/holdings", status_code=201)
    def add_holding(request: Request, payload: HoldingInput):
        try:
            symbol = parse_market_code(payload.symbol, payload.market)
        except ValueError:
            raise HTTPException(422, "请核对六位代码、交易所及 A/B 股分类") from None
        with request.app.state.db.sessions() as session:
            row = session.scalar(select(Holding).where(Holding.symbol == symbol))
            if row and not row.deleted:
                raise HTTPException(409, "该股票已登记")
            if row is None:
                row = Holding(symbol=symbol, market=payload.market)
                session.add(row)
            else:
                row.deleted, row.enabled = False, True
                row.status, row.data_status, row.reason = "PENDING", "PENDING", None
                row.bar_date, row.fetched_at = None, None
                row.rsi6, row.rsi12, row.rsi24 = None, None, None
            row.display_name = payload.display_name.strip() or symbol
            row.notes = payload.notes.strip()
            try:
                session.commit()
            except IntegrityError:
                raise HTTPException(409, "该股票已登记") from None
            return envelope(request, holding_record(row))

    def active(session, holding_id: int) -> Holding:
        row = session.get(Holding, holding_id)
        if row is None or row.deleted:
            raise HTTPException(404, "未找到持仓")
        return row

    @api.patch("/holdings/{holding_id}")
    def edit_holding(request: Request, holding_id: int, payload: HoldingPatch):
        with request.app.state.db.sessions() as session:
            row = active(session, holding_id)
            for key, value in payload.model_dump(exclude_none=True).items():
                if isinstance(value, str):
                    value = value.strip()
                setattr(row, key, row.symbol if key == "display_name" and not value else value)
            session.commit()
            return envelope(request, holding_record(row))

    @api.delete("/holdings/{holding_id}")
    def delete_holding(request: Request, holding_id: int):
        with request.app.state.db.sessions() as session:
            row = active(session, holding_id)
            row.deleted, row.enabled = True, False
            session.commit()
            return envelope(request, {"id": holding_id})

    @api.get("/stocks/{symbol}/bars")
    def bars(request: Request, symbol: str, days: int = Query(default=120, ge=1, le=500)):
        from .moving_averages import WARMUP_BARS, bar_averages, closing_bars
        with request.app.state.db.sessions() as session:
            market = session.scalar(select(Holding.market).where(Holding.symbol == symbol, Holding.deleted.is_(False)))
            if market is None:
                raise HTTPException(404, "未找到持仓")
            newest = session.scalars(closing_bars(symbol, market)
                .where(DailyBar.bar_date <= current_time().date().isoformat()).limit(days + WARMUP_BARS)).all()
            rows = list(reversed(newest))
            points = [{**record(row), **averages} for row, averages in zip(rows, bar_averages(rows))]
            return envelope(request, points[-days:])

    @api.get("/signals")
    def signals(request: Request, symbol: str | None = None, limit: int = Query(default=50, ge=1, le=500)):
        query = select(SignalEvent)
        if symbol:
            query = query.where(SignalEvent.symbol == symbol)
        with request.app.state.db.sessions() as session:
            rows = session.scalars(query.order_by(SignalEvent.bar_date.desc(), SignalEvent.id.desc()).limit(limit))
            return envelope(request, [named_record(r) for r in rows])

    @api.post("/checks", status_code=202)
    def start_check(request: Request):
        from .scanner import ScanBusy, ScanCooldown
        try:
            run_id = request.app.state.scanner.trigger(trigger_type="manual")
        except ScanBusy as ex:
            raise HTTPException(409, str(ex)) from None
        except ScanCooldown as ex:
            raise HTTPException(429, str(ex)) from None
        return envelope(request, {"run_id": run_id})

    @api.get("/checks/{run_id}")
    def check(request: Request, run_id: int):
        with request.app.state.db.sessions() as session:
            row = session.get(CheckRun, run_id)
            if row is None:
                raise HTTPException(404, "未找到检测记录")
            return envelope(request, record(row))

    @api.get("/settings")
    def settings(request: Request):
        with request.app.state.db.sessions() as session:
            return envelope(request, SettingsInput.public_values(session.get(Setting, 1)))

    @api.put("/settings")
    def change_settings(request: Request, payload: SettingsInput):
        from .scheduler import plan_status
        if payload.intraday_enabled and not plan_status(request.app.state.db, current_time())["intraday_validated"]:
            raise HTTPException(409, "尚待完成交易时段行情、复权和权益核验")
        if payload.notifications_enabled and not os.getenv("SERVERCHAN_SENDKEY", "").strip():
            raise HTTPException(409, "请先在后端配置 Server酱 SendKey")
        with request.app.state.db.sessions() as session:
            row = session.get(Setting, 1)
            for key, value in payload.model_dump(exclude_unset=True).items():
                setattr(row, key, value)
            session.commit()
            return envelope(request, SettingsInput.public_values(row))

    @api.get("/system/status")
    def status(request: Request):
        from .briefings import notification_status
        from .dashboard import run_counts
        from .market_usage import usage_summary
        from .scheduler import plan_status
        db = request.app.state.db
        now = current_time()
        plan = plan_status(db, now)
        usage = usage_summary(db, now)
        with request.app.state.db.sessions() as session:
            return envelope(request, {
                "version": "1.2", "plan": plan,
                "runs_today": run_counts(session, now.date().isoformat()),
                "sources": usage, "messages": notification_status(session, now),
                "latest_run": record(session.scalar(select(CheckRun).order_by(CheckRun.id.desc()).limit(1))),
                "latest_delivery": record(session.scalar(select(Delivery).order_by(Delivery.id.desc()).limit(1))),
                "hithink_configured": bool(os.getenv("HITHINK_FINANCE_API_KEY", "").strip()),
                "notification_configured": bool(os.getenv("SERVERCHAN_SENDKEY", "").strip()),
                "scheduler_enabled": os.getenv("SCHEDULER_ENABLED", "true").lower() in ("true", "1", "yes", "on"),
            })

    @api.get("/history")
    def monitor_history(request: Request, limit: int = Query(default=30, ge=1, le=100),
                        symbol: str | None = None):
        from .db import DailyBrief, RiskTransition
        with request.app.state.db.sessions() as session:
            def recent(model):
                return [record(row) for row in session.scalars(
                    select(model).order_by(model.id.desc()).limit(limit))]
            briefs = recent(DailyBrief)
            for item in briefs:
                delivery = session.scalar(select(Delivery).where(Delivery.run_id == item["run_id"]))
                item["delivery_status"] = delivery.status if delivery else "PENDING"
            query = select(RiskTransition)
            if symbol:
                query = query.where(RiskTransition.symbol == symbol)
            transitions = session.scalars(query.order_by(RiskTransition.id.desc()).limit(limit))
            return envelope(request, {"transitions": [named_record(r) for r in transitions],
                                      "briefings": briefs, "deliveries": recent(Delivery)})

    from .funds.router import create_fund_router
    app.include_router(api)
    app.include_router(create_fund_router(require_fund_user, envelope))
    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/stock-radar", StaticFiles(directory=dist, html=True), name="pwa")

        @app.get("/", include_in_schema=False)
        def home():
            return RedirectResponse("/stock-radar/")
    return app


app = create_app()
