"""Deterministic 77 trading discipline engine, FIFO lot accounting, and 7-day hold checks."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from scripts.market_probe import SHANGHAI, is_trading_day as sse_is_trading_day


def is_cn_trading_day(day: date) -> tuple[bool, bool]:
    """Return (is_trading_day, calendar_covered). Falls back to weekday outside SSE table."""
    try:
        return sse_is_trading_day(day), True
    except ValueError:
        return day.weekday() < 5, False


def next_trading_day(day: date) -> date:
    cursor = day + timedelta(days=1)
    while not is_cn_trading_day(cursor)[0]:
        cursor += timedelta(days=1)
    return cursor


def current_or_next_trading_day(day: date) -> date:
    cursor = day
    while not is_cn_trading_day(cursor)[0]:
        cursor += timedelta(days=1)
    return cursor


def estimate_confirm_date(trade_date: date, before_cutoff: bool = True) -> date:
    """Estimate Alipay off-exchange fund confirmation date (T+1 trading day)."""
    is_open, _ = is_cn_trading_day(trade_date)
    if is_open and before_cutoff:
        apply_day = trade_date
    else:
        apply_day = next_trading_day(trade_date)
    return next_trading_day(apply_day)


def sell_confirm_date(as_of: date) -> date:
    """If redeeming on `as_of` before 15:00, shares confirm redemption on the next trading day."""
    apply_day = current_or_next_trading_day(as_of)
    return next_trading_day(apply_day)


def earliest_eligible_sell_date(confirm_date: date, min_hold_days: int) -> date:
    """Earliest trading day after `confirm_date` whose redemption confirm satisfies min_hold_days."""
    cursor = current_or_next_trading_day(confirm_date + timedelta(days=1))
    # Cap search defensively at min_hold_days + 30 days.
    for _ in range(max(min_hold_days + 30, 45)):
        if is_cn_trading_day(cursor)[0]:
            redeem_confirm = next_trading_day(cursor)
            if (redeem_confirm - confirm_date).days >= min_hold_days:
                return cursor
        cursor += timedelta(days=1)
    return confirm_date + timedelta(days=min_hold_days)


def evaluate_lot_eligibility(confirm_date: date, min_hold_days: int, as_of: date) -> dict:
    """Check whether a buy lot is free of punitive short-term redemption fee on `as_of`.

    Rule 4 explicitly excludes shares bought yesterday (confirmed today) or still unconfirmed.
    """
    redeem_confirm = sell_confirm_date(as_of)
    held_days = (redeem_confirm - confirm_date).days
    # Strictly require confirm_date < as_of so yesterday's buy (confirmed today) is never counted.
    eligible = confirm_date < as_of and held_days >= min_hold_days
    eligible_date = earliest_eligible_sell_date(confirm_date, min_hold_days)
    days_remaining = 0 if eligible else max(1, (eligible_date - as_of).days)
    return {
        "eligible": eligible,
        "held_days": max(0, held_days),
        "min_hold_days": min_hold_days,
        "eligible_sell_date": eligible_date.isoformat(),
        "days_remaining": days_remaining,
    }


def compute_fifo_remainings(transactions: Iterable[object]) -> dict[int, float]:
    """Deterministically recompute remaining_amount for BUY transactions using FIFO.

    Prioritizes older confirmed lots (`confirm_date < sell.trade_date`) just like Alipay.
    """
    ordered = sorted(
        transactions,
        key=lambda t: (t.trade_date, 0 if t.direction == "BUY" else 1, t.confirm_date, t.id),
    )
    buys: list[tuple[object, float]] = []
    remainings: dict[int, float] = {}

    for tx in ordered:
        if tx.direction == "BUY":
            amt = round(max(0.0, float(tx.amount)), 2)
            remainings[tx.id] = amt
            buys.append((tx, amt))
        elif tx.direction == "SELL":
            need = round(max(0.0, float(tx.amount)), 2)
            remainings[tx.id] = 0.0
            # Pass 1: strictly confirmed before the sell date (FIFO by confirm_date, id)
            # Pass 2: fallback to any remaining lot if user recorded a full liquidation
            for strict_confirmed in (True, False):
                if need <= 1e-6:
                    break
                for buy_tx, _orig in sorted(buys, key=lambda pair: (pair[0].confirm_date, pair[0].id)):
                    if need <= 1e-6:
                        break
                    if strict_confirmed and buy_tx.confirm_date >= tx.trade_date:
                        continue
                    avail = remainings.get(buy_tx.id, 0.0)
                    if avail <= 1e-6:
                        continue
                    deduct = min(avail, need)
                    remainings[buy_tx.id] = round(avail - deduct, 2)
                    need = round(need - deduct, 2)
    return remainings


@dataclass(frozen=True)
class PoolConfig:
    id: int
    slug: str
    name: str
    total_budget: float
    total_layers: int = 10
    max_buy_layers: float = 8.0
    safe_min_layers: float = 2.0
    safe_max_layers: float = 3.0
    daily_target_layers: float = 5.0
    profit_take_ratio: float = 0.25
    profit_warn_ratio: float = 0.225
    base_layers: float = 1.0
    notes: str = ""
    enabled: bool = True


def _round2(value: float) -> float:
    return round(float(value), 2)


def evaluate_item(item: object, transactions: Iterable[object], quote: Mapping | None, as_of: date) -> dict:
    tx_list = list(transactions)
    remainings = compute_fifo_remainings(tx_list)
    raw_eligible = 0.0
    raw_locked = 0.0
    locked_lots = []
    special_30d_ready = []
    lot_details = []

    for tx in sorted(tx_list, key=lambda t: (t.trade_date, t.id), reverse=True):
        rem = remainings.get(tx.id, 0.0) if tx.direction == "BUY" else 0.0
        elig = None
        if tx.direction == "BUY" and rem > 0.005:
            cdate = date.fromisoformat(tx.confirm_date)
            elig = evaluate_lot_eligibility(cdate, int(tx.min_hold_days or 7), as_of)
            if elig["eligible"]:
                raw_eligible += rem
                if int(tx.min_hold_days or 7) >= 30:
                    special_30d_ready.append({"tx_id": tx.id, "amount": _round2(rem), "confirm_date": tx.confirm_date})
            else:
                raw_locked += rem
                locked_lots.append(
                    {
                        "tx_id": tx.id,
                        "amount": _round2(rem),
                        "confirm_date": tx.confirm_date,
                        "min_hold_days": int(tx.min_hold_days or 7),
                        "eligible_sell_date": elig["eligible_sell_date"],
                        "days_remaining": elig["days_remaining"],
                    }
                )
        lot_details.append(
            {
                "id": tx.id,
                "fund_item_id": tx.fund_item_id,
                "direction": tx.direction,
                "trade_date": tx.trade_date,
                "before_cutoff": bool(tx.before_cutoff),
                "confirm_date": tx.confirm_date,
                "amount": _round2(tx.amount),
                "remaining_amount": _round2(rem),
                "min_hold_days": int(tx.min_hold_days or 7),
                "note": tx.note or "",
                "eligibility": elig,
            }
        )

    current_value = _round2(max(0.0, float(item.current_value or 0.0)))
    cumulative_profit = _round2(float(item.cumulative_profit or 0.0))

    # Map lot eligibility onto current market value (if lots exist, scale/cap cleanly to current_value).
    total_lots_remaining = raw_eligible + raw_locked
    if current_value <= 0.0:
        eligible_sell_amount = 0.0
        locked_amount = 0.0
    elif total_lots_remaining <= 0.005:
        # No open BUY lots tracked yet: conservatively treat as locked until user records lot date.
        eligible_sell_amount = 0.0
        locked_amount = current_value
    else:
        ratio = raw_eligible / total_lots_remaining
        eligible_sell_amount = _round2(min(current_value, current_value * ratio))
        locked_amount = _round2(max(0.0, current_value - eligible_sell_amount))

    quote_ok = bool(quote and quote.get("error") is None and quote.get("change_pct") is not None and quote.get("price") is not None)
    change_pct = float(quote["change_pct"]) if quote_ok else None
    est_today_profit = _round2(current_value * change_pct / 100.0) if (quote_ok and change_pct is not None) else 0.0
    est_cumulative_profit = _round2(cumulative_profit + est_today_profit)

    locked_lots.sort(key=lambda x: (x["days_remaining"], x["eligible_sell_date"]))
    next_unlock = locked_lots[0] if locked_lots else None

    return {
        "id": item.id,
        "pool_id": item.pool_id,
        "name": item.name,
        "fund_code": item.fund_code or "",
        "share_class": item.share_class or "C",
        "proxy_etf_code": item.proxy_etf_code,
        "proxy_etf_name": (quote.get("name") if quote_ok and quote.get("name") else None) or item.proxy_etf_name or item.proxy_etf_code,
        "default_hold_days": int(item.default_hold_days or 7),
        "current_value": current_value,
        "cumulative_profit": cumulative_profit,
        "est_today_profit": est_today_profit,
        "est_cumulative_profit": est_cumulative_profit,
        "eligible_sell_amount": eligible_sell_amount,
        "locked_amount": locked_amount,
        "eligible_lots_principal": _round2(raw_eligible),
        "locked_lots_principal": _round2(raw_locked),
        "next_unlock": next_unlock,
        "special_30d_ready": special_30d_ready,
        "notes": item.notes or "",
        "enabled": bool(item.enabled),
        "synced_at": item.synced_at,
        "quote": {
            "etf_code": item.proxy_etf_code,
            "name": (quote.get("name") if quote and quote.get("name") else None) or item.proxy_etf_name or "",
            "price": quote.get("price") if quote else None,
            "prev_close": quote.get("prev_close") if quote else None,
            "change_pct": round(float(quote["change_pct"]), 2) if quote_ok else None,
            "raw_change_pct": change_pct,
            "quote_time": quote.get("quote_time") if quote else None,
            "provider": quote.get("provider") if quote else "",
            "fetched_at": quote.get("fetched_at") if quote else None,
            "error": quote.get("error") if quote else "尚未拉取行情",
            "ok": quote_ok,
        },
        "transactions": lot_details,
    }


def _select_reference_quote(evaluated_items: list[dict]) -> dict | None:
    """Pick the triggering ETF quote within a pool while preserving all ETFs for display.

    - All down -> deepest dip (catch the strongest buy-the-dip signal).
    - All up -> strongest rally (catch the strongest take-profit signal).
    - Mixed -> largest absolute move.
    """
    valid = [item for item in evaluated_items if item["enabled"] and item["quote"]["ok"]]
    if not valid:
        return None
    changes = [item["quote"]["raw_change_pct"] for item in valid]
    if all(c < 0 for c in changes):
        chosen = min(valid, key=lambda x: x["quote"]["raw_change_pct"])
    elif all(c > 0 for c in changes):
        chosen = max(valid, key=lambda x: x["quote"]["raw_change_pct"])
    else:
        chosen = max(valid, key=lambda x: abs(x["quote"]["raw_change_pct"]))
    return {
        "etf_code": chosen["proxy_etf_code"],
        "etf_name": chosen["proxy_etf_name"],
        "item_name": chosen["name"],
        "change_pct": chosen["quote"]["raw_change_pct"],
        "price": chosen["quote"]["price"],
    }


def evaluate_pool(
    pool: PoolConfig,
    items_with_txs: list[tuple[object, Iterable[object]]],
    quotes: Mapping[str, Mapping],
    as_of: date,
) -> dict:
    """Evaluate one strategy direction pool under the exact 77 discipline rules."""
    evaluated_items = [
        evaluate_item(item, txs, quotes.get(item.proxy_etf_code), as_of)
        for item, txs in items_with_txs
    ]
    active_items = [i for i in evaluated_items if i["enabled"]]
    layer_amount = _round2(pool.total_budget / max(1, pool.total_layers))
    current_value = _round2(sum(i["current_value"] for i in active_items))
    current_layers = round(current_value / layer_amount, 2) if layer_amount > 0 else 0.0
    eligible_sell_amount = _round2(sum(i["eligible_sell_amount"] for i in active_items))
    locked_amount = _round2(sum(i["locked_amount"] for i in active_items))
    cumulative_profit = _round2(sum(i["cumulative_profit"] for i in active_items))
    est_today_profit = _round2(sum(i["est_today_profit"] for i in active_items))
    est_cumulative_profit = _round2(cumulative_profit + est_today_profit)

    profit_target = _round2(pool.total_budget * pool.profit_take_ratio)
    profit_warn = _round2(pool.total_budget * pool.profit_warn_ratio)
    profit_progress_pct = round(est_cumulative_profit / profit_target * 100.0, 1) if profit_target > 0 else 0.0
    safe_floor_amount = _round2(pool.safe_min_layers * layer_amount)
    base_amount = _round2(pool.base_layers * layer_amount)

    ref = _select_reference_quote(evaluated_items)
    missing_etfs = [i["proxy_etf_code"] for i in active_items if not i["quote"]["ok"]]

    # Notes & alerts shared across branches
    extra_notes: list[str] = []
    near_profit_warning = False
    for it in active_items:
        for ready in it["special_30d_ready"]:
            extra_notes.append(f"{it['name']}有 {ready['amount']:.0f} 元 A 类份额已满 30 天，可免赎回费清掉")

    # Priority 1: 25% profit protection line (清到底仓 1 层)
    if est_cumulative_profit >= profit_target and current_value > base_amount + 0.01:
        need_sell = _round2(max(0.0, current_value - base_amount))
        free_sell = _round2(min(need_sell, eligible_sell_amount))
        locked_part = _round2(max(0.0, need_sell - free_sell))
        detail = (
            f"预估累计收益 {est_cumulative_profit:+.2f} 元已达 25% 保收益线（{profit_target:.0f} 元），"
            f"建议一键清到底仓 1 层（留 {base_amount:.0f} 元），需卖出约 {need_sell:.0f} 元。"
        )
        if locked_part > 0.01:
            detail += f" 其中已满期免手续费可卖 {free_sell:.0f} 元，另有 {locked_part:.0f} 元未满期需留意费率。"
        else:
            detail += f" 已满期免手续费份额充足（{eligible_sell_amount:.0f} 元）。"
        decision = {
            "action": "TAKE_PROFIT_25",
            "severity": "ALERT",
            "has_action": True,
            "headline": f"🚨 触发 25% 保收益线，清到底仓 1 层（留 {base_amount:.0f} 元）",
            "detail": detail,
            "suggested_min_amount": free_sell,
            "suggested_max_amount": need_sell,
            "suggested_layers_text": f"清到底仓 {pool.base_layers:g} 层",
            "sell_fraction": "CLEAR_TO_BASE",
        }
    elif ref is None:
        decision = {
            "action": "DATA_UNAVAILABLE",
            "severity": "ERROR",
            "has_action": False,
            "headline": "⚠️ 行情获取异常，暂无法生成操作建议",
            "detail": f"未能取得监控 ETF（{', '.join(missing_etfs) or '未配置'}）的有效实时快照，请稍后刷新或手动核对。",
            "suggested_min_amount": 0.0,
            "suggested_max_amount": 0.0,
            "suggested_layers_text": "待行情恢复",
            "sell_fraction": None,
        }
    else:
        if est_cumulative_profit >= profit_warn:
            near_profit_warning = True
            extra_notes.append(
                f"接近 25% 保收益线：预估累计收益 {est_cumulative_profit:+.2f} 元 / 目标 {profit_target:.0f} 元"
            )

        chg = float(ref["change_pct"])
        ref_label = f"{ref['etf_name']}({ref['etf_code']}) {chg:+.2f}%"

        if chg < 0:
            # Down day: buy-the-dip discipline
            if current_layers >= pool.max_buy_layers - 1e-6:
                decision = {
                    "action": "HOLD_MAX_LAYERS",
                    "severity": "MUTED",
                    "has_action": False,
                    "headline": f"🛑 已达 {pool.max_buy_layers:g} 层加仓上限，保持不动",
                    "detail": f"参考 {ref_label}；当前仓位 {current_layers:.2f} 层已触及 {pool.max_buy_layers:g} 层上限，按纪律继续下跌不再补仓。",
                    "suggested_min_amount": 0.0,
                    "suggested_max_amount": 0.0,
                    "suggested_layers_text": "0 层（已满 8 层上限）",
                    "sell_fraction": None,
                }
            else:
                room_layers = round(max(0.0, pool.max_buy_layers - current_layers), 2)
                room_amount = _round2(room_layers * layer_amount)
                if chg <= -8.0:
                    tier_label, lo, hi, strong = "大跌 ≥ 8%", 2.0, 2.0, True
                elif chg <= -6.0:
                    tier_label, lo, hi, strong = "大跌 6%~8%", 1.5, 2.0, True
                elif chg <= -4.0:
                    tier_label, lo, hi, strong = "大跌 4%~6%", 1.0, 1.0, True
                elif chg <= -3.0:
                    tier_label, lo, hi, strong = "大跌 3%~4%", 0.5, 1.0, True
                else:
                    tier_label, lo, hi, strong = "跌幅 < 3%", 0.0, 0.25, False

                if not strong:
                    opt_amt = _round2(min(0.25, room_layers) * layer_amount)
                    decision = {
                        "action": "WATCH_DIP",
                        "severity": "OK",
                        "has_action": False,
                        "headline": f"😴 小跌（{chg:+.2f}%），安心睡觉或轻补 0.25 层",
                        "detail": f"参考 {ref_label}（{tier_label}）；当前 {current_layers:.2f} 层，按纪律可睡觉，或视盘面补 0.25 层（约 {opt_amt:.0f} 元）。",
                        "suggested_min_amount": 0.0,
                        "suggested_max_amount": opt_amt,
                        "suggested_layers_text": "睡觉 / 0.25 层",
                        "sell_fraction": None,
                    }
                else:
                    eff_lo = round(min(lo, room_layers), 2)
                    eff_hi = round(min(hi, room_layers), 2)
                    amt_lo = _round2(eff_lo * layer_amount)
                    amt_hi = _round2(eff_hi * layer_amount)
                    if abs(eff_lo - eff_hi) < 1e-6:
                        layers_txt = f"加 {eff_hi:g} 层"
                        money_txt = f"{amt_hi:.0f} 元"
                    else:
                        layers_txt = f"加 {eff_lo:g}~{eff_hi:g} 层"
                        money_txt = f"{amt_lo:.0f}~{amt_hi:.0f} 元"
                    cap_note = ""
                    if hi > room_layers + 1e-6:
                        cap_note = f"（距 {pool.max_buy_layers:g} 层上限仅剩 {room_layers:g} 层 / {room_amount:.0f} 元，已按上限截断）"
                    decision = {
                        "action": "BUY_DIP",
                        "severity": "BUY",
                        "has_action": True,
                        "headline": f"🟢 触发补仓纪律：{layers_txt}（{money_txt}）",
                        "detail": f"参考 {ref_label}（{tier_label}）；当前 {current_layers:.2f} 层，建议{layers_txt}（{money_txt}）{cap_note}。",
                        "suggested_min_amount": amt_lo,
                        "suggested_max_amount": amt_hi,
                        "suggested_layers_text": layers_txt,
                        "sell_fraction": None,
                    }
        elif chg < 2.0:
            # Mild rally or flat (< +2.0%): sleep
            decision = {
                "action": "SLEEP",
                "severity": "OK",
                "has_action": False,
                "headline": "😴 平时微涨/震荡（< +2.0%），安心睡觉",
                "detail": f"参考 {ref_label}，未达 +2.0% 止盈触发线，今日无操作信号。",
                "suggested_min_amount": 0.0,
                "suggested_max_amount": 0.0,
                "suggested_layers_text": "0 层（睡觉）",
                "sell_fraction": None,
            }
        else:
            # Rally >= +2.0%: take-profit discipline with safe-position and 7-day hard guards
            if current_layers <= pool.safe_min_layers + 1e-6:
                decision = {
                    "action": "HOLD_SAFE",
                    "severity": "OK",
                    "has_action": False,
                    "headline": f"🛡️ 安全仓保护（≤ {pool.safe_min_layers:g} 层），不减仓",
                    "detail": f"参考 {ref_label}；当前仅 {current_layers:.2f} 层（≤ {pool.safe_min_layers:g} 层安全仓底线），按硬规则无论涨多少一律不触发减仓。",
                    "suggested_min_amount": 0.0,
                    "suggested_max_amount": 0.0,
                    "suggested_layers_text": "不减仓（安全仓保护）",
                    "sell_fraction": None,
                }
            elif eligible_sell_amount <= 0.01:
                decision = {
                    "action": "HOLD_LOCKED",
                    "severity": "MUTED",
                    "has_action": False,
                    "headline": "🔒 无满 7 天免手续费份额，今日睡觉",
                    "detail": f"参考 {ref_label}；当前 {current_layers:.2f} 层，但已满 7 天可免手续费卖出份额为 0 元（锁定期 {locked_amount:.0f} 元），按纪律不做未满 7 天 T。",
                    "suggested_min_amount": 0.0,
                    "suggested_max_amount": 0.0,
                    "suggested_layers_text": "0 元（等待满 7 天）",
                    "sell_fraction": None,
                }
            else:
                if chg >= 8.0:
                    tier_label, frac_code, frac_text, raw_sell = "大涨 ≥ 8%", "1/2", "减仓 1/2", _round2(eligible_sell_amount * 0.5)
                elif chg >= 5.0:
                    tier_label, frac_code, frac_text, raw_sell = "大涨 5%~8%", "1/3", "减仓 1/3", _round2(eligible_sell_amount / 3.0)
                elif chg >= 4.0:
                    tier_label, frac_code, frac_text, raw_sell = "大涨 4%~5%", "1/4", "减仓 1/4", _round2(eligible_sell_amount * 0.25)
                else:
                    tier_label, frac_code, frac_text, raw_sell = (
                        "涨 2%~4%",
                        "MANUAL_1_LAYER",
                        "手动减仓 1 层",
                        _round2(min(layer_amount, eligible_sell_amount)),
                    )

                max_above_safe = _round2(max(0.0, current_value - safe_floor_amount))
                safe_sell = _round2(min(raw_sell, max_above_safe))
                safe_note = ""
                if raw_sell > max_above_safe + 0.01:
                    safe_note = f"；为守住 {pool.safe_min_layers:g} 层安全仓（{safe_floor_amount:.0f} 元），建议实际最多减约 {safe_sell:.0f} 元"
                alipay_hint = "（手动输入金额，仅卖满 7 天部分）" if frac_code == "MANUAL_1_LAYER" else f"（支付宝选 {frac_code}，仅针对满 7 天部分）"
                decision = {
                    "action": "SELL_RALLY",
                    "severity": "SELL",
                    "has_action": True,
                    "headline": f"🔴 触发止盈纪律：{frac_text}（约 {safe_sell:.0f} 元）",
                    "detail": (
                        f"参考 {ref_label}（{tier_label}）；当前 {current_layers:.2f} 层，满 7 天可卖 {eligible_sell_amount:.0f} 元，"
                        f"建议{frac_text}{alipay_hint}，折合满 7 天部分约 {raw_sell:.0f} 元{safe_note}。"
                    ),
                    "suggested_min_amount": safe_sell,
                    "suggested_max_amount": raw_sell,
                    "suggested_layers_text": frac_text,
                    "sell_fraction": frac_code,
                }

        # Rule 6: above 5-layer daily target -> remind to recycle bullets on rebound
        if current_layers > pool.daily_target_layers + 0.05 and chg >= 1.0:
            extra_notes.append(
                f"当前 {current_layers:.2f} 层高于 {pool.daily_target_layers:g} 层日常仓，博完反弹注意回收子弹退回 {pool.daily_target_layers:g} 层左右"
            )

    if missing_etfs and ref is not None:
        extra_notes.append(f"注意：{', '.join(missing_etfs)} 行情暂缺，其余 ETF 已正常评估")

    return {
        "pool": {
            "id": pool.id,
            "slug": pool.slug,
            "name": pool.name,
            "total_budget": _round2(pool.total_budget),
            "total_layers": pool.total_layers,
            "layer_amount": layer_amount,
            "max_buy_layers": pool.max_buy_layers,
            "safe_min_layers": pool.safe_min_layers,
            "safe_max_layers": pool.safe_max_layers,
            "daily_target_layers": pool.daily_target_layers,
            "profit_take_ratio": pool.profit_take_ratio,
            "profit_warn_ratio": pool.profit_warn_ratio,
            "base_layers": pool.base_layers,
            "notes": pool.notes,
            "enabled": pool.enabled,
        },
        "metrics": {
            "current_value": current_value,
            "current_layers": current_layers,
            "eligible_sell_amount": eligible_sell_amount,
            "locked_amount": locked_amount,
            "cumulative_profit": cumulative_profit,
            "est_today_profit": est_today_profit,
            "est_cumulative_profit": est_cumulative_profit,
            "profit_target": profit_target,
            "profit_warn": profit_warn,
            "profit_progress_pct": profit_progress_pct,
            "near_profit_warning": near_profit_warning,
            "safe_floor_amount": safe_floor_amount,
            "base_amount": base_amount,
        },
        "reference_quote": ref,
        "decision": decision,
        "extra_notes": extra_notes,
        "items": evaluated_items,
    }
