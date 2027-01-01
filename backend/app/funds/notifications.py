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


def _pnl_dot(value: float) -> str:
    if value > 0.004:
        return "🔴"
    if value < -0.004:
        return "🟢"
    return "⚪️"


def _pool_short_name(name: str) -> str:
    return str(name).removesuffix("方向")


def _short_fund_name(name: str) -> str:
    """Shorten verbose Chinese fund names for narrow mobile screens while keeping trailing A/C class."""
    raw = str(name or "").strip()
    cleaned = re.sub(
        r"(?:ETF)?(?:发起式)?联接|人民币|[\(（]QDII[\)）]|股票|混合发起|混合|指数",
        "",
        raw,
        flags=re.IGNORECASE,
    )
    cleaned = cleaned.replace("纳斯达克", "纳指").replace("软件服务", "软件")
    # Strip verbose index-family prefixes ("中证"/"国证") when enough name remains
    compact = re.sub(r"中证|国证", "", cleaned)
    if len(compact) >= 4:
        cleaned = compact
    cleaned = re.sub(r"\s+", "", cleaned).strip("-_·")
    return cleaned if len(cleaned) >= 2 else raw


def _build_display_names(evaluated_pools: list[dict]) -> dict[int, str]:
    """Build concise display names and guarantee A/C disambiguation whenever two items share a base name."""
    raw_items: list[dict] = []
    for p in evaluated_pools:
        for it in p.get("items", []):
            if it.get("enabled"):
                raw_items.append(it)

    base_map: dict[int, str] = {}
    counts: dict[str, int] = {}
    for it in raw_items:
        short = _short_fund_name(it["name"])
        base_map[int(it["id"])] = short
        # Normalize without trailing A/C to detect same-fund A vs C siblings
        stem = re.sub(r"[AC]$", "", short)
        counts[stem] = counts.get(stem, 0) + 1

    resolved: dict[int, str] = {}
    used_labels: dict[str, int] = {}
    for it in raw_items:
        iid = int(it["id"])
        label = base_map[iid]
        stem = re.sub(r"[AC]$", "", label)
        sc = str(it.get("share_class") or "").upper()
        if counts.get(stem, 0) > 1 and sc in ("A", "C") and not label.endswith(("A", "C")):
            label = f"{label}{sc}"
        used_labels[label] = used_labels.get(label, 0) + 1
        resolved[iid] = label

    # Last-resort disambiguation if two items STILL share an identical label (e.g. same class, different fund_code)
    for it in raw_items:
        iid = int(it["id"])
        label = resolved[iid]
        if used_labels.get(label, 0) > 1:
            code = str(it.get("fund_code") or "").strip()
            if code:
                resolved[iid] = f"{label}({code[-4:]})"
    return resolved


def _short_holiday_status(hol_reason: str | None) -> str:
    if not hol_reason:
        return "休市"
    m = re.search(r"（(.+?)）", hol_reason)
    if m:
        name = m.group(1)
        return f"{name}休市" if not name.endswith("休市") else name
    return hol_reason


def _fmt_money_compact(value: float) -> str:
    return f"{value:.0f}" if abs(value - round(value)) < 0.005 or abs(value) >= 100 else f"{value:.2f}"


def _table_row_summary(entry: dict) -> tuple[str, str, str]:
    """Return (dot, pct_text, short_conclusion) for the compact 3-column mobile overview table."""
    dec = entry["decision"]
    act = dec["action"]
    ref = entry.get("reference_quote")
    ref_chg = round(float(ref["change_pct"]), 2) if ref else None
    pct_txt = f"{ref_chg:+.2f}%" if ref_chg is not None else "—"

    if act == "HOLIDAY":
        hol = entry["items"][0].get("holiday_reason") if entry.get("items") else None
        return "⚪️", "休市", _short_holiday_status(hol)
    if act == "TAKE_PROFIT_25":
        return "🚨", pct_txt, "清到底仓"
    if act == "BUY_DIP":
        return "🟢", pct_txt, dec["suggested_layers_text"].replace(" ", "")
    if act == "SELL_RALLY":
        return "🔴", pct_txt, dec["suggested_layers_text"].replace("手动", "").replace(" ", "")
    if act == "HOLD_SAFE":
        return "🟡", pct_txt, "安全仓不动"
    if act == "HOLD_MAX_LAYERS":
        return "🟣", pct_txt, "封顶不动"
    if act == "HOLD_LOCKED":
        return "🟡", pct_txt, "未满7天"
    if act == "DATA_UNAVAILABLE":
        return "⚠️", "异常", "行情异常"
    if act == "WATCH_DIP":
        return "🟢", pct_txt, "小跌观望"
    dot = _pnl_dot(ref_chg) if ref_chg is not None else "⚪️"
    return dot, pct_txt, "安心睡觉"


def _pool_verdict_quote(entry: dict) -> str:
    dec = entry["decision"]
    act = dec["action"]
    pool = entry["pool"]
    m = entry["metrics"]
    if act == "HOLIDAY":
        hol = entry["items"][0].get("holiday_reason") if entry.get("items") else "境外休市"
        return f"{hol}，暂停申赎，定投顺延"
    if act == "TAKE_PROFIT_25":
        return f"触及保收益线，清到底仓留 **¥{m['base_amount']:.0f}**"
    if act == "BUY_DIP":
        lo, hi = dec["suggested_min_amount"], dec["suggested_max_amount"]
        amt = f"¥{hi:.0f}" if abs(lo - hi) < 0.5 else f"¥{lo:.0f}~{hi:.0f}"
        return f"建议补 **{amt}**（15:00前{dec['suggested_layers_text'].replace(' ', '')}）"
    if act == "SELL_RALLY":
        return f"建议 **{dec['suggested_layers_text']}**（约 ¥{dec['suggested_min_amount']:.0f}）"
    if act == "HOLD_SAFE":
        return f"≤{pool['safe_min_layers']:g}层安全仓保护，大涨不卖"
    if act == "HOLD_MAX_LAYERS":
        return f"已达{pool['max_buy_layers']:g}层上限，继续跌不加仓"
    if act == "HOLD_LOCKED":
        return "未满7天不做T，今日安心睡觉"
    if act == "DATA_UNAVAILABLE":
        return "部分行情暂缺，请进网页刷新核对"
    if act == "WATCH_DIP":
        mild = float((pool.get("rules") or {}).get("mild_dip_layers", 0) or 0)
        if mild > 0:
            return f"小跌观望（可轻补 {mild:g} 层约 ¥{dec['suggested_max_amount']:.0f}）"
        return "小跌未达补仓线，安心睡觉"
    if not (pool.get("rules") or {}).get("sell_tiers"):
        return f"日常不小卖，静待 {pool['profit_take_ratio'] * 100:g}% 清底仓"
    return "平时震荡，未达触发线，安心睡觉"


def _sellable_line(entry: dict) -> str:
    m = entry["metrics"]
    cur = m["current_value"]
    free = m["eligible_sell_amount"]
    locked = m["locked_amount"]
    if cur <= 0.01:
        return f"当前空仓（1层 ¥{entry['pool']['layer_amount']:.0f}）"

    unlock_days = [
        int(it["next_unlock"]["days_remaining"])
        for it in entry.get("items", [])
        if it.get("enabled") and it.get("next_unlock") and it["next_unlock"].get("days_remaining") is not None
    ]
    min_days = min(unlock_days) if unlock_days else None

    if free > 0.01 and locked <= 0.01:
        return f"可卖 **¥{free:.0f}**（已全满期）"
    if free > 0.01 and locked > 0.01:
        if min_days is not None:
            return f"可卖 **¥{free:.0f}**（锁 ¥{locked:.0f}，剩{min_days}天）"
        return f"可卖 **¥{free:.0f}**（另锁 ¥{locked:.0f}）"
    if min_days is not None:
        return f"可卖 **¥0**（全锁，最快剩{min_days}天）"
    return "可卖 **¥0**（全锁定，满7天解冻）"


def format_daily_report(
    evaluated_pools: list[dict],
    now: datetime,
    *,
    today_sips: list[dict] | None = None,
    skipped_sips: list[dict] | None = None,
) -> tuple[str, str, bool]:
    local = now.astimezone(SHANGHAI)
    enabled = [p for p in evaluated_pools if p["pool"]["enabled"]]
    actions = [p for p in enabled if p["decision"]["has_action"]]
    errors = [p for p in enabled if p["decision"]["action"] == "DATA_UNAVAILABLE"]
    near_25 = [p for p in enabled if p["metrics"]["near_profit_warning"]]
    display_names = _build_display_names(enabled)

    total_budget = sum(p["pool"]["total_budget"] for p in enabled)
    total_value = sum(p["metrics"]["current_value"] for p in enabled)
    total_today = sum(p["metrics"]["est_today_profit"] for p in enabled)
    total_profit = sum(p["metrics"]["est_cumulative_profit"] for p in enabled)
    total_free = sum(p["metrics"]["eligible_sell_amount"] for p in enabled)

    today_brief = f"今日 {total_today:+.2f}元"
    if actions:
        names = "、".join(_pool_short_name(p["pool"]["name"]) for p in actions)
        title = f"🔔【基金日报】{names}触发操作 · {today_brief}"
    elif errors:
        title = f"⚠️【基金日报】部分行情异常 · {today_brief}"
    elif near_25:
        title = f"🟡【基金日报】接近保收益线 · {today_brief}"
    else:
        title = f"😴【基金日报】安心睡觉 · {today_brief}"

    today_dot = _pnl_dot(total_today)
    cum_dot = _pnl_dot(total_profit)

    # Use trailing double-space ("  \n") everywhere for genuine hard line breaks in ServerChan Markdown!
    hero = (
        f"📊 **基金日报** · {local:%m-%d %H:%M}  \n"
        f"今日 {today_dot} **{total_today:+.2f}元**　累计 {cum_dot} **{total_profit:+.2f}元**  \n"
        f"总持仓 {_fmt_money_compact(total_value)} / {total_budget:.0f}　可卖 ¥{total_free:.0f}"
    )
    sections: list[str] = [hero]

    if today_sips:
        sip_parts = [f"{_short_fund_name(s['item_name'])} ¥{float(s['amount']):.0f}" for s in today_sips]
        sections.append("📅 **今日定投**：" + "、".join(sip_parts))
    if skipped_sips:
        skip_parts = [f"{_short_fund_name(s['item_name'])}（{s['reason']}）" for s in skipped_sips]
        sections.append("⏭️ **定投跳过**：" + "、".join(skip_parts))

    # 3-column mobile overview table (keeps user's exact direction order)
    if enabled:
        tbl = [
            "| 方向 | 涨跌 | 结论 |",
            "| :--- | :---: | :--- |",
        ]
        for entry in enabled:
            sname = _pool_short_name(entry["pool"]["name"])
            layers = entry["metrics"]["current_layers"]
            dot, pct_txt, status_txt = _table_row_summary(entry)
            pct_cell = f"**{pct_txt}**" if entry["decision"]["has_action"] else pct_txt
            st_cell = f"**{status_txt}**" if entry["decision"]["has_action"] else status_txt
            tbl.append(f"| {dot} {sname} ({layers:.1f}层) | {pct_cell} | {st_cell} |")
        sections.append("\n".join(tbl))

    # Detail sections: actionable first -> active/watching -> overseas holiday last
    def _detail_rank(entry: dict) -> int:
        act = entry["decision"]["action"]
        if entry["decision"]["has_action"] or entry["metrics"]["near_profit_warning"]:
            return 0
        if act == "DATA_UNAVAILABLE":
            return 1
        if act == "HOLIDAY":
            return 3
        return 2

    ordered_details = [e for _, e in sorted(enumerate(enabled), key=lambda pair: (_detail_rank(pair[1]), pair[0]))]

    for entry in ordered_details:
        pool = entry["pool"]
        m = entry["metrics"]
        act = entry["decision"]["action"]
        sname = _pool_short_name(pool["name"])
        dot, _, _ = _table_row_summary(entry)

        block: list[str] = [
            f"### {dot} {sname} · {m['current_layers']:.2f} / {pool['total_layers']}层",
            f"> {_pool_verdict_quote(entry)}",
        ]

        # Fund lines: no "- " markdown bullet (avoids "• 🟢" collision), trailing double-space hard breaks!
        fund_lines: list[str] = []
        for item in entry["items"]:
            if not item["enabled"]:
                continue
            q = item["quote"]
            fname = display_names.get(int(item["id"]), _short_fund_name(item["name"]))
            hold_txt = f"（持 ¥{item['current_value']:.0f}）" if item["current_value"] > 0.01 else ""
            if item.get("holiday_reason"):
                fund_lines.append(f"⚪️ **休市**　{fname}{hold_txt}")
            elif q["ok"]:
                chg_v = round(float(q["change_pct"]), 2)
                fund_lines.append(f"{_pnl_dot(chg_v)} **{chg_v:+.2f}%**　{fname}{hold_txt}")
            else:
                fund_lines.append(f"⚠️ **异常**　{fname}{hold_txt}")
        if fund_lines:
            block.append("  \n".join(fund_lines))

        if act == "HOLIDAY":
            stats = (
                f"累计 **{m['est_cumulative_profit']:+.2f}**　持仓 **{m['current_value']:.0f} / {pool['total_budget']:.0f}**  \n"
                f"可卖 **¥{m['eligible_sell_amount']:.0f}**（目标 ¥{m['profit_target']:.0f}）"
            )
        else:
            stats = (
                f"今日 **{m['est_today_profit']:+.2f}**　累计 **{m['est_cumulative_profit']:+.2f}**  \n"
                f"持仓 **{m['current_value']:.0f} / {pool['total_budget']:.0f}**　目标 ¥{m['profit_target']:.0f}  \n"
                f"{_sellable_line(entry)}"
            )
        block.append(stats)

        for note in entry["extra_notes"]:
            block.append(f"💡 {note}")

        sections.append("---\n\n" + "\n\n".join(block))

    sections.append(f"---\n\n[📱 打开我的基金页]({FUND_SITE})")
    return title, "\n\n".join(sections), bool(actions)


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
