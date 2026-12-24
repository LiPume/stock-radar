"""ETF real-time snapshot fetcher for the isolated fund module.

Primary source: HiThink Fuyao `/api/fund/market/snapshot` (single batch call, never touches Dad's market_usage budget).
Automatic fallbacks: Tencent `qt.gtimg.cn` -> Sina `hq.sinajs.cn` when HiThink key is absent, unauthorized, or fails.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from http.client import HTTPException
import json
import math
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from scripts.market_probe import NoKeyRedirect, SHANGHAI

ETF_CODE_RE = re.compile(r"^(\d{6})\.(SH|SZ)$")
SIX_DIGIT_RE = re.compile(r"^(\d{6})$")


def normalize_etf_code(raw: str) -> str:
    """Normalize an on-exchange ETF code into `6digits.SH` or `6digits.SZ`."""
    text = (raw or "").strip().upper()
    if ETF_CODE_RE.fullmatch(text):
        return text
    if text.startswith(("SH", "SZ")) and len(text) == 8 and text[2:].isdigit():
        return f"{text[2:]}.{text[:2]}"
    if SIX_DIGIT_RE.fullmatch(text):
        # 5xxxxx (51/56/58 etc.) are SSE funds/ETFs; 15xxxx/16xxxx are SZSE funds/ETFs.
        if text.startswith(("5", "6")):
            return f"{text}.SH"
        if text.startswith(("1", "0", "3")):
            return f"{text}.SZ"
    raise ValueError(f"场内 ETF 代码格式无效：{raw}（示例：562500.SH 或 159530.SZ）")


def _finite(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _ms_to_iso(value: object) -> str | None:
    if type(value) is not int or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1000, SHANGHAI).isoformat(timespec="seconds")
    except (OSError, OverflowError, ValueError):
        return None


def _fetch_hithink_etf(symbols: Sequence[str], now: datetime) -> tuple[dict[str, dict], str | None]:
    key = os.getenv("HITHINK_FINANCE_API_KEY", "").strip()
    base = os.getenv("HITHINK_FINANCE_BASE_URL", "https://fuyao.aicubes.cn").rstrip("/")
    if not key or not key.isascii() or not key.isprintable() or not base.startswith("https://"):
        return {}, "AUTH: 未配置同花顺 API Key"
    url = f"{base}/api/fund/market/snapshot?{urlencode({'thscode': ','.join(symbols)})}"
    req = Request(url, headers={"X-api-key": key, "Accept": "application/json"})
    try:
        with build_opener(NoKeyRedirect()).open(req, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        exc.close()
        return {}, f"HTTP_ERROR: status={exc.code}"
    except (URLError, OSError, HTTPException, ValueError):
        return {}, "NETWORK_UNAVAILABLE: 同花顺基金行情连接失败"

    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        return {}, "SCHEMA_CHANGED: 同花顺基金行情格式异常"
    if payload["code"] != 0:
        return {}, f"API_ERROR code={payload['code']}"
    data = payload.get("data")
    items = data.get("item") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {}, "SCHEMA_CHANGED: 同花顺基金快照缺少 item"

    stamp = _ms_to_iso(data.get("timestamp"))
    fetched = now.astimezone(SHANGHAI).isoformat(timespec="seconds")
    parsed: dict[str, dict] = {}
    wanted = set(symbols)
    for row in items:
        if not isinstance(row, dict):
            continue
        code = str(row.get("thscode") or "").strip().upper()
        if code not in wanted:
            continue
        price = _finite(row.get("last_price"))
        prev_close = _finite(row.get("prev_price"))
        change_pct = _finite(row.get("price_change_ratio_pct"))
        if change_pct is None and price is not None and prev_close and prev_close > 0:
            change_pct = (price - prev_close) / prev_close * 100.0
        if price is None or price <= 0 or change_pct is None:
            continue
        parsed[code] = {
            "etf_code": code,
            "name": str(row.get("name") or "").strip(),
            "price": round(price, 4),
            "prev_close": round(prev_close, 4) if prev_close is not None else None,
            "open_price": _finite(row.get("open_price")),
            "high_price": _finite(row.get("high_price")),
            "low_price": _finite(row.get("low_price")),
            "change_pct": round(change_pct, 4),
            "quote_time": stamp,
            "provider": "hithink-fund",
            "fetched_at": fetched,
            "error": None,
        }
    return parsed, None


def _parse_tencent_time(raw: str) -> str | None:
    raw = (raw or "").strip()
    if len(raw) == 14 and raw.isdigit():
        try:
            dt = datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=SHANGHAI)
            return dt.isoformat(timespec="seconds")
        except ValueError:
            return raw
    return raw or None


def _fetch_tencent_etf(symbols: Sequence[str], now: datetime) -> tuple[dict[str, dict], str | None]:
    codes = [f"{s.split('.')[1].lower()}{s.split('.')[0]}" for s in symbols]
    url = f"https://qt.gtimg.cn/q={','.join(codes)}"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with build_opener(NoKeyRedirect()).open(req, timeout=10) as response:
            raw = response.read().decode("gbk", errors="replace")
    except HTTPError as exc:
        exc.close()
        return {}, f"HTTP_ERROR: tencent status={exc.code}"
    except (URLError, OSError, HTTPException):
        return {}, "NETWORK_UNAVAILABLE: 腾讯行情连接失败"

    fetched = now.astimezone(SHANGHAI).isoformat(timespec="seconds")
    wanted = set(symbols)
    parsed: dict[str, dict] = {}
    for line in raw.strip().splitlines():
        if "=" not in line:
            continue
        head, _, tail = line.partition("=")
        body = tail.strip().strip(";").strip('"')
        parts = body.split("~")
        if len(parts) <= 32:
            continue
        match = re.search(r"v_(sh|sz)(\d{6})$", head.strip().lower())
        if not match:
            continue
        symbol = f"{match.group(2)}.{match.group(1).upper()}"
        if symbol not in wanted:
            continue
        price = _finite(parts[3])
        prev_close = _finite(parts[4])
        change_pct = _finite(parts[32])
        if change_pct is None and price is not None and prev_close and prev_close > 0:
            change_pct = (price - prev_close) / prev_close * 100.0
        if price is None or price <= 0 or change_pct is None:
            continue
        parsed[symbol] = {
            "etf_code": symbol,
            "name": parts[1].strip(),
            "price": round(price, 4),
            "prev_close": round(prev_close, 4) if prev_close is not None else None,
            "open_price": _finite(parts[5]),
            "high_price": _finite(parts[33]) if len(parts) > 33 else None,
            "low_price": _finite(parts[34]) if len(parts) > 34 else None,
            "change_pct": round(change_pct, 4),
            "quote_time": _parse_tencent_time(parts[30]),
            "provider": "tencent-etf",
            "fetched_at": fetched,
            "error": None,
        }
    return parsed, None


def _fetch_sina_etf(symbols: Sequence[str], now: datetime) -> tuple[dict[str, dict], str | None]:
    codes = [f"{s.split('.')[1].lower()}{s.split('.')[0]}" for s in symbols]
    url = f"https://hq.sinajs.cn/list={','.join(codes)}"
    req = Request(url, headers={"Referer": "https://finance.sina.com.cn", "User-Agent": "Mozilla/5.0"})
    try:
        with build_opener(NoKeyRedirect()).open(req, timeout=10) as response:
            raw = response.read().decode("gbk", errors="replace")
    except HTTPError as exc:
        exc.close()
        return {}, f"HTTP_ERROR: sina status={exc.code}"
    except (URLError, OSError, HTTPException):
        return {}, "NETWORK_UNAVAILABLE: 新浪行情连接失败"

    fetched = now.astimezone(SHANGHAI).isoformat(timespec="seconds")
    wanted = set(symbols)
    parsed: dict[str, dict] = {}
    for line in raw.strip().splitlines():
        match = re.search(r"hq_str_(sh|sz)(\d{6})=", line.lower())
        if not match:
            continue
        symbol = f"{match.group(2)}.{match.group(1).upper()}"
        if symbol not in wanted:
            continue
        _, _, tail = line.partition('"')
        parts = tail.split('"')[0].split(",")
        if len(parts) < 32:
            continue
        prev_close = _finite(parts[2])
        price = _finite(parts[3])
        if price is None or price <= 0 or not prev_close or prev_close <= 0:
            continue
        change_pct = (price - prev_close) / prev_close * 100.0
        quote_time = None
        if parts[30] and parts[31]:
            try:
                quote_time = datetime.strptime(f"{parts[30]} {parts[31]}", "%Y-%m-%d %H:%M:%S").replace(
                    tzinfo=SHANGHAI
                ).isoformat(timespec="seconds")
            except ValueError:
                quote_time = f"{parts[30]} {parts[31]}"
        parsed[symbol] = {
            "etf_code": symbol,
            "name": parts[0].strip(),
            "price": round(price, 4),
            "prev_close": round(prev_close, 4),
            "open_price": _finite(parts[1]),
            "high_price": _finite(parts[4]),
            "low_price": _finite(parts[5]),
            "change_pct": round(change_pct, 4),
            "quote_time": quote_time,
            "provider": "sina-etf",
            "fetched_at": fetched,
            "error": None,
        }
    return parsed, None


def fetch_etf_snapshots(
    symbols: Sequence[str],
    now: datetime | None = None,
    *,
    sources: Sequence[tuple[str, object]] | None = None,
) -> dict[str, dict]:
    """Fetch ETF real-time quotes with automatic primary -> fallback cascading."""
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    ordered = list(dict.fromkeys(normalize_etf_code(s) for s in symbols if s and s.strip()))
    if not ordered:
        return {}

    chain = sources or (
        ("hithink-fund", _fetch_hithink_etf),
        ("tencent-etf", _fetch_tencent_etf),
        ("sina-etf", _fetch_sina_etf),
    )

    results: dict[str, dict] = {}
    remaining = list(ordered)
    errors: list[str] = []

    for _name, fetcher in chain:
        if not remaining:
            break
        batch, err = fetcher(remaining, now)
        if err:
            errors.append(err)
        for code, row in batch.items():
            results[code] = row
        remaining = [code for code in remaining if code not in results]

    fetched = now.isoformat(timespec="seconds")
    for code in remaining:
        reason = "；".join(dict.fromkeys(errors)) if errors else "行情源未返回该 ETF 快照"
        results[code] = {
            "etf_code": code,
            "name": "",
            "price": None,
            "prev_close": None,
            "open_price": None,
            "high_price": None,
            "low_price": None,
            "change_pct": None,
            "quote_time": None,
            "provider": "",
            "fetched_at": fetched,
            "error": reason,
        }
    return results
