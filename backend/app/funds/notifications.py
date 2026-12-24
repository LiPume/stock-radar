"""Independent per-user Server酱 Turbo delivery for the fund discipline module.

Never reads Dad's `SERVERCHAN_SENDKEY`. Each user supplies their own encrypted SendKey
(owner account falls back to `FUND_SERVERCHAN_SENDKEY` env if not stored in DB).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from http.client import HTTPException
import json
import os
import re
import socket
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from sqlalchemy import func, select, text

from scripts.market_probe import NoKeyRedirect, SHANGHAI
from .db import FundDB, FundDelivery, FundUser

FUND_SITE = "https://lipume.github.io/stock-radar/#/fund"
SENDKEY_RE = re.compile(r"^SCT[a-zA-Z0-9_-]{8,}$")


def valid_sendkey(key: str | None) -> bool:
    return bool(key and SENDKEY_RE.fullmatch(key.strip()))


def fund_sendkey_configured() -> bool:
    return valid_sendkey(os.getenv("FUND_SERVERCHAN_SENDKEY", "").strip())


def send_fund_message(title: str, body: str, *, sendkey: str | None = None) -> tuple[str, str, str | None]:
    key = (sendkey if sendkey is not None else os.getenv("FUND_SERVERCHAN_SENDKEY", "")).strip()
    if not valid_sendkey(key):
        return "FAILED", "CONFIG", "请先配置个人方糖微信 SendKey"
    request = Request(
        f"https://sctapi.ftqq.com/{key}.send",
        data=json.dumps({"title": title, "desp": body}).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with build_opener(NoKeyRedirect()).open(request, timeout=10) as response:
            reply = json.loads(response.read(65536))
    except HTTPError as exc:
        exc.close()
        return "FAILED", str(exc.code), "方糖拒绝推送" if exc.code < 500 else "方糖服务返回错误"
    except URLError as exc:
        if isinstance(exc.reason, (socket.gaierror, ConnectionRefusedError)):
            return "FAILED", "CONNECT_FAILED", "连接方糖服务失败"
        return "UNKNOWN", "NETWORK", "网络响应中断，投递状态待核对"
    except (OSError, ValueError, HTTPException):
        return "UNKNOWN", "NO_RECEIPT", "未取得有效回执"
    code = reply.get("code") if isinstance(reply, dict) else None
    if type(code) is not int:
        return "UNKNOWN", "NO_CODE", "回执缺少业务码"
    if code:
        return "FAILED", str(code), "方糖返回非零业务码"
    return "SENT", "0", None


def fund_notification_quota(session, now: datetime, *, user_id: int = 1) -> dict:
    day = now.astimezone(SHANGHAI).date()
    used = (
        session.scalar(
            select(func.sum(FundDelivery.attempts)).where(
                FundDelivery.user_id == user_id,
                FundDelivery.created_at >= day.isoformat(),
                FundDelivery.created_at < (day + timedelta(days=1)).isoformat(),
            )
        )
        or 0
    )
    user = session.get(FundUser, user_id)
    limit = user.daily_limit if user else 5
    return {"used": int(used), "limit": int(limit), "remaining": max(0, int(limit) - int(used))}


def format_daily_report(evaluated_pools: list[dict], now: datetime) -> tuple[str, str, bool]:
    local = now.astimezone(SHANGHAI)
    enabled = [p for p in evaluated_pools if p["pool"]["enabled"]]
    actions = [p for p in enabled if p["decision"]["has_action"]]
    errors = [p for p in enabled if p["decision"]["action"] == "DATA_UNAVAILABLE"]
    near_25 = [p for p in enabled if p["metrics"]["near_profit_warning"]]

    if actions:
        names = "、".join(p["pool"]["name"] for p in actions)
        title = f"🔔【基金纪律日报】{len(actions)}个方向触发操作（{names}）"
    elif errors:
        title = "⚠️【基金纪律日报】部分 ETF 行情异常，请核对"
    elif near_25:
        title = "💛【基金纪律日报】接近保收益线，留意落袋"
    else:
        title = "😴【基金纪律日报】今日无操作信号，安心睡觉"

    total_budget = sum(p["pool"]["total_budget"] for p in enabled)
    total_value = sum(p["metrics"]["current_value"] for p in enabled)
    total_profit = sum(p["metrics"]["est_cumulative_profit"] for p in enabled)
    total_free = sum(p["metrics"]["eligible_sell_amount"] for p in enabled)

    lines = [
        f"📊 **基金纪律日报** · {local:%Y-%m-%d %H:%M}（北京时间）",
        f"总预算 `{total_budget:.0f}` 元 ｜ 当前持仓 `{total_value:.2f}` 元 ｜ 满期可卖 `{total_free:.2f}` 元 ｜ 预估累计收益 `{total_profit:+.2f}` 元",
    ]

    if actions:
        lines.append(
            "**今日重点信号**："
            + "；".join(f"{p['pool']['name']}→{p['decision']['suggested_layers_text']}" for p in actions)
        )
    else:
        lines.append("**今日小结**：所有方向均未触发强操作纪律，安心睡觉（15:00 前无需操作）。")

    for entry in enabled:
        pool = entry["pool"]
        m = entry["metrics"]
        dec = entry["decision"]
        lines.append("---")
        lines.append(
            f"### {pool['name']}（{m['current_layers']:.2f} / {pool['total_layers']} 层 · 1层={pool['layer_amount']:.0f}元）"
        )
        lines.append(f"**判定**：{dec['headline']}")
        lines.append(dec["detail"])

        etf_lines = []
        for item in entry["items"]:
            if not item["enabled"]:
                continue
            q = item["quote"]
            tag = f"{item['name']}（{item['fund_code']}）" if item["fund_code"] else item["name"]
            kind_badge = ""
            if q.get("quote_kind") == "OFFICIAL_NAV":
                kind_badge = "〔正式净值〕"
            elif q.get("quote_kind") == "HOLDINGS_EST":
                kind_badge = f"〔{q['detail']}〕" if q.get("detail") else "〔穿透估值〕"
            elif item.get("market") == "HK":
                kind_badge = "〔港股16:00收〕"
            if q["ok"]:
                price_fmt = f"{q['price']:.4f}" if q.get("quote_kind") == "OFFICIAL_NAV" else f"{q['price']:.3f}"
                etf_lines.append(
                    f"- {tag}{kind_badge} → `{q['etf_code']}`：现价 **{price_fmt}**，涨跌 **{q['change_pct']:+.2f}%**（持仓 {item['current_value']:.0f} 元）"
                )
            else:
                etf_lines.append(
                    f"- {tag} → `{q['etf_code']}`：⚠️ 行情异常（{q['error'] or '暂无数据'}，持仓 {item['current_value']:.0f} 元）"
                )
        if etf_lines:
            lines.append("\n".join(etf_lines))

        lines.append(
            f"仓位 `{m['current_value']:.2f}/{pool['total_budget']:.0f}` 元 ｜ 满期免手续费可卖 `{m['eligible_sell_amount']:.2f}` 元 ｜ 锁定期 `{m['locked_amount']:.2f}` 元"
        )
        if m.get("all_settled_today"):
            lines.append(
                f"累计收益 `{m['est_cumulative_profit']:+.2f}` 元（已含今日结算 / 保收益线 `{m['profit_target']:.0f}` 元）"
            )
        else:
            lines.append(
                f"累计收益 `{m['cumulative_profit']:+.2f}` 元（含今日估算 `{m['est_cumulative_profit']:+.2f}` 元 / 保收益线 `{m['profit_target']:.0f}` 元）"
            )
        for note in entry["extra_notes"]:
            lines.append(f"💡 提示：{note}")

    lines.append("---")
    lines.append(f"15:00 前请在支付宝确认操作，并顺手更新持仓记账。[打开我的基金页]({FUND_SITE})")
    return title, "\n\n".join(lines), bool(actions)


def deliver_fund_message(
    db: FundDB,
    *,
    user_id: int = 1,
    report_id: int | None,
    trigger_type: str,
    title: str,
    body: str,
    now: datetime,
    sendkey: str | None = None,
    sender=send_fund_message,
    force: bool = False,
) -> dict:
    """Persist per-user delivery intent and send through that user's SendKey only."""
    local = now.astimezone(SHANGHAI)
    today = local.date().isoformat()
    effective_key = sendkey
    if effective_key is None and user_id == 1:
        effective_key = os.getenv("FUND_SERVERCHAN_SENDKEY", "").strip()

    with db.sessions.begin() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        user = session.get(FundUser, user_id)
        quota = fund_notification_quota(session, local, user_id=user_id)
        row = FundDelivery(
            user_id=user_id,
            report_id=report_id,
            trade_date=today,
            trigger_type=trigger_type,
            title=title,
            body=body,
            status="SKIPPED",
            attempts=0,
            created_at=local.isoformat(timespec="seconds"),
        )
        session.add(row)
        if not force and user and not user.notifications_enabled:
            row.reason = "基金微信通知开关已关闭"
            session.flush()
            return _delivery_dict(row)
        if sender is send_fund_message and not valid_sendkey(effective_key):
            row.reason = "尚未绑定个人微信 SendKey（FUND_SERVERCHAN_SENDKEY）"
            session.flush()
            return _delivery_dict(row)
        if quota["remaining"] <= 0:
            row.reason = f"今日推送额度已达上限（{quota['limit']} 条）"
            session.flush()
            return _delivery_dict(row)
        row.status = "SENDING"
        row.attempts = 1
        session.flush()
        delivery_id = row.id

    for attempt in range(2):
        if attempt:
            sleep(1)
        try:
            if sender is send_fund_message:
                status, code, reason = sender(title, body, sendkey=effective_key)
            else:
                status, code, reason = sender(title, body)
        except Exception:
            status, code, reason = "UNKNOWN", "NO_RECEIPT", "发送中断，投递回执待核对"
        with db.sessions.begin() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            row = session.get(FundDelivery, delivery_id)
            row.response_code = code
            if not attempt and status == "FAILED" and code == "CONNECT_FAILED":
                quota = fund_notification_quota(session, local, user_id=user_id)
                if quota["remaining"] > 0:
                    row.attempts += 1
                    continue
            row.status = status
            row.reason = reason
            return _delivery_dict(row)
    with db.sessions() as session:
        return _delivery_dict(session.get(FundDelivery, delivery_id))


def _delivery_dict(row: FundDelivery) -> dict:
    return {c.key: getattr(row, c.key) for c in row.__table__.columns}


def _load_dotenv_if_present() -> None:
    if os.getenv("FUND_SERVERCHAN_SENDKEY"):
        return
    env_path = os.path.join(os.getcwd(), ".env")
    if not os.path.isfile(env_path):
        return
    with open(env_path, encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            if k == "FUND_SERVERCHAN_SENDKEY" and k not in os.environ:
                os.environ[k] = v.strip().strip("'\"")


if __name__ == "__main__":
    _load_dotenv_if_present()
    parser = argparse.ArgumentParser(description="独立基金微信通道测试（仅使用 FUND_SERVERCHAN_SENDKEY）")
    parser.add_argument("--send-test", action="store_true", help="向个人基金微信渠道发送一条测试通知")
    if parser.parse_args().send_test:
        status, code, reason = send_fund_message(
            "77基金雷达 · 个人通道测试",
            f"这是一条个人基金独立通道测试消息（仅走 FUND_SERVERCHAN_SENDKEY，与股票提醒完全隔离）。\n\n[打开我的基金页]({FUND_SITE})",
        )
        print(status, code, reason or "")
        raise SystemExit(0 if status == "SENT" else 1)
    print(
        "模拟预览：77基金雷达 · 个人通道测试（FUND_SERVERCHAN_SENDKEY 已配置："
        + ("是" if fund_sendkey_configured() else "否")
        + "）"
    )
