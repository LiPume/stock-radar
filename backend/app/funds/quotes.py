"""Multi-asset quote, official NAV, and holdings-penetration valuation engine for the fund module.

Supports:
- OFF_FUND (场外基金): Official NAV (Eastmoney F10 lsjz / HiThink /api/fund/performance/nav) once published
  (matches Alipay to the cent) + intraday holdings-penetration valuation via HiThink `/api/fund/portfolio/holdings`
  + live Tencent quotes (both A-shares & HK-shares/indices), with graceful proxy ETF fallback.
- ETF (场内 ETF): HiThink `/api/fund/market/snapshot` -> Tencent -> Sina.
- A_STOCK (A 股个股): Tencent -> Sina (never touches Dad's HiThink stock quota).
- HK_STOCK (港股个股与港股指数): Tencent HK (`hk00700`, `hkHSTECH`, `hkHSI`, `hkHSCEI`) -> Sina HK.
- lookup_assets(q): Instant code/name search via Tencent Smartbox + HiThink holdings enrichment.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from http.client import HTTPException
import json
import math
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener

from scripts.market_probe import NoKeyRedirect, SHANGHAI

CN_CODE_RE = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$")
ETF_CODE_RE = re.compile(r"^(\d{6})\.(SH|SZ)$")
OF_CODE_RE = re.compile(r"^(\d{6})\.OF$")
SIX_DIGIT_RE = re.compile(r"^(\d{6})$")
HK_NUM_RE = re.compile(r"^(\d{1,5})(?:\.HK)?$")
HK_INDEX_ALIASES = {
    "HSTECH": ("HSTECH.HK", "恒生科技指数"),
    "HSTECH.HK": ("HSTECH.HK", "恒生科技指数"),
    "HKHSTECH": ("HSTECH.HK", "恒生科技指数"),
    "HSI": ("HSI.HK", "恒生指数"),
    "HSI.HK": ("HSI.HK", "恒生指数"),
    "HKHSI": ("HSI.HK", "恒生指数"),
    "HSCEI": ("HSCEI.HK", "国企指数"),
    "HSCEI.HK": ("HSCEI.HK", "国企指数"),
    "HKHSCEI": ("HSCEI.HK", "国企指数"),
}
HK_PROXY_ETFS = {
    "513180.SH", "513130.SH", "513330.SH", "513010.SH", "159740.SZ",
    "513060.SH", "513050.SH", "513120.SH", "513090.SH", "159792.SZ",
    "513660.SH", "159920.SZ", "513190.SH", "513230.SH",
}
US_PROXY_ETFS = {
    "159941.SZ", "513100.SH", "513500.SH", "159655.SZ", "513300.SH",
    "513110.SH", "159632.SZ", "159509.SZ", "513870.SH", "513650.SH",
    "159612.SZ", "513400.SH",
}
US_KEYWORDS = ("纳斯达克", "纳指", "标普", "美股", "道琼斯", "美国", "S&P", "NASDAQ", "NDX", "费城半导体", "全球科技", "海外科技", "全球精选")
HK_KEYWORDS = ("恒生", "恒科", "港股", "H股", "香港", "中概互联", "中国互联", "QDII")


def normalize_etf_code(raw: str) -> str:
    """Normalize an on-exchange ETF code into `6digits.SH` or `6digits.SZ`."""
    text = (raw or "").strip().upper()
    if ETF_CODE_RE.fullmatch(text):
        return text
    if text.startswith(("SH", "SZ")) and len(text) == 8 and text[2:].isdigit():
        return f"{text[2:]}.{text[:2]}"
    if SIX_DIGIT_RE.fullmatch(text):
        if text.startswith(("5", "6")):
            return f"{text}.SH"
        if text.startswith(("1", "0", "3")):
            return f"{text}.SZ"
    raise ValueError(f"场内 ETF 代码格式无效：{raw}（示例：562500.SH 或 159530.SZ）")


def normalize_fund_code(raw: str) -> str:
    """Normalize a 6-digit Chinese off-exchange fund code (strip optional .OF)."""
    text = (raw or "").strip().upper()
    if not text:
        return ""
    if OF_CODE_RE.fullmatch(text):
        return text[:6]
    if SIX_DIGIT_RE.fullmatch(text):
        return text
    raise ValueError(f"场外基金代码格式无效：{raw}（应为 6 位数字，如 018344）")


def normalize_market_code(raw: str, asset_type: str = "ETF") -> str:
    """Normalize ticker for OFF_FUND / ETF / A_STOCK / HK_STOCK."""
    text = (raw or "").strip().upper()
    atype = (asset_type or "ETF").strip().upper()
    if not text:
        raise ValueError("标的代码不能为空")

    if atype == "OFF_FUND":
        return f"{normalize_fund_code(text)}.OF"

    if text in HK_INDEX_ALIASES:
        return HK_INDEX_ALIASES[text][0]

    if atype == "HK_STOCK" or text.endswith(".HK") or text.startswith("HK"):
        cleaned = text[2:] if text.startswith("HK") else text
        if cleaned in HK_INDEX_ALIASES:
            return HK_INDEX_ALIASES[cleaned][0]
        match = HK_NUM_RE.fullmatch(cleaned)
        if match:
            return f"{match.group(1).zfill(5)}.HK"
        raise ValueError(f"港股代码格式无效：{raw}（示例：00700.HK 或 HSTECH.HK）")

    if atype == "A_STOCK":
        if CN_CODE_RE.fullmatch(text):
            return text
        if text.startswith(("SH", "SZ", "BJ")) and len(text) == 8 and text[2:].isdigit():
            return f"{text[2:]}.{text[:2]}"
        if SIX_DIGIT_RE.fullmatch(text):
            if text.startswith(("6", "5")):
                return f"{text}.SH"
            if text.startswith(("0", "3", "1")):
                return f"{text}.SZ"
            if text.startswith(("4", "8", "9")):
                return f"{text}.BJ"
        raise ValueError(f"A 股代码格式无效：{raw}（示例：600519.SH 或 300750.SZ）")

    # Default ETF (or CN code)
    if CN_CODE_RE.fullmatch(text):
        return text
    return normalize_etf_code(text)


def item_primary_quote_key(item: object) -> str:
    """Resolve the canonical FundQuote primary key for a FundItem."""
    atype = str(getattr(item, "asset_type", None) or "OFF_FUND").upper()
    fcode = str(getattr(item, "fund_code", None) or "").strip().upper()
    pcode = str(getattr(item, "proxy_etf_code", None) or "").strip().upper()
    if atype == "OFF_FUND":
        if SIX_DIGIT_RE.fullmatch(fcode):
            return f"{fcode}.OF"
        if OF_CODE_RE.fullmatch(fcode):
            return fcode
        return pcode
    return pcode or fcode


def infer_hk_index_for_fund(name: str, proxy_etf_code: str = "") -> str | None:
    """Detect canonical HK index for Hong Kong index/QDII linker funds (trades until 16:00)."""
    nm = (name or "").upper()
    pc = (proxy_etf_code or "").upper()
    if pc in ("513180.SH", "513130.SH", "513330.SH", "513010.SH", "159740.SZ") or "恒生科技" in nm or "恒科" in nm:
        return "HSTECH.HK"
    if pc in ("159920.SZ", "513660.SH") or ("恒生指数" in nm) or ("恒生ETF" in nm and "科技" not in nm and "医疗" not in nm and "医药" not in nm and "红利" not in nm):
        return "HSI.HK"
    if "国企指数" in nm or "恒生中国企业" in nm or pc == "510900.SH":
        return "HSCEI.HK"
    return None


def infer_market_and_confirm(
    *,
    asset_type: str,
    name: str = "",
    proxy_etf_code: str = "",
    market: str | None = None,
    confirm_days: int | None = None,
) -> tuple[str, int]:
    atype = (asset_type or "OFF_FUND").upper()
    pc = (proxy_etf_code or "").upper()
    nm = name or ""
    nm_upper = nm.upper()
    if market in ("CN", "HK", "US"):
        resolved_market = market
    elif atype == "HK_STOCK" or pc.endswith(".HK"):
        resolved_market = "HK"
    elif atype == "OFF_FUND" and (pc in US_PROXY_ETFS or any(k in nm_upper for k in US_KEYWORDS)):
        resolved_market = "US"
    elif atype == "OFF_FUND" and (pc in HK_PROXY_ETFS or any(k in nm for k in HK_KEYWORDS)):
        resolved_market = "HK"
    else:
        resolved_market = "CN"

    if confirm_days is not None:
        resolved_confirm = int(confirm_days)
    elif atype in ("ETF", "A_STOCK", "HK_STOCK"):
        resolved_confirm = 0
    else:
        resolved_confirm = 2 if resolved_market in ("HK", "US") else 1
    return resolved_market, resolved_confirm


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


def _parse_tencent_time(raw: str) -> tuple[str | None, str | None]:
    raw = (raw or "").strip()
    if len(raw) == 14 and raw.isdigit():
        try:
            dt = datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=SHANGHAI)
            return dt.isoformat(timespec="seconds"), dt.date().isoformat()
        except ValueError:
            return raw, None
    # HK format: "2026/12/24 11:59:59"
    if "/" in raw and ":" in raw:
        try:
            dt = datetime.strptime(raw, "%Y/%m/%d %H:%M:%S").replace(tzinfo=SHANGHAI)
            return dt.isoformat(timespec="seconds"), dt.date().isoformat()
        except ValueError:
            return raw, None
    return raw or None, None


def _to_tencent_param(symbol: str) -> str | None:
    sym = symbol.strip().upper()
    if CN_CODE_RE.fullmatch(sym):
        code, exch = sym.split(".")
        return f"{exch.lower()}{code}"
    if sym.endswith(".HK"):
        code = sym[:-3]
        if code.isdigit():
            code = code.zfill(5)
        return f"hk{code}"
    return None


def _fetch_hithink_etf(symbols: Sequence[str], now: datetime) -> tuple[dict[str, dict], str | None]:
    etf_only = [s for s in symbols if ETF_CODE_RE.fullmatch(s) and s[:2] in ("51", "56", "58", "15", "16", "50")]
    if not etf_only:
        return {}, None
    key = os.getenv("HITHINK_FINANCE_API_KEY", "").strip()
    base = os.getenv("HITHINK_FINANCE_BASE_URL", "https://fuyao.aicubes.cn").rstrip("/")
    if not key or not key.isascii() or not key.isprintable() or not base.startswith("https://"):
        return {}, "AUTH: 未配置同花顺 API Key"
    url = f"{base}/api/fund/market/snapshot?{urlencode({'thscode': ','.join(etf_only)})}"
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
    qdate = stamp[:10] if stamp and len(stamp) >= 10 else now.astimezone(SHANGHAI).date().isoformat()
    fetched = now.astimezone(SHANGHAI).isoformat(timespec="seconds")
    parsed: dict[str, dict] = {}
    wanted = set(etf_only)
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
            "quote_date": qdate,
            "quote_kind": "MARKET",
            "detail": "",
            "provider": "hithink-fund",
            "fetched_at": fetched,
            "error": None,
        }
    return parsed, None


def _fetch_tencent_quotes(symbols: Sequence[str], now: datetime) -> tuple[dict[str, dict], str | None]:
    param_to_symbol: dict[str, str] = {}
    for sym in symbols:
        p = _to_tencent_param(sym)
        if p:
            param_to_symbol[p.lower()] = sym
    if not param_to_symbol:
        return {}, None

    # Fetch in chunks of 40 so batch URLs stay compact
    fetched = now.astimezone(SHANGHAI).isoformat(timespec="seconds")
    parsed: dict[str, dict] = {}
    keys = list(param_to_symbol.keys())
    for start in range(0, len(keys), 40):
        chunk = keys[start : start + 40]
        # Tencent HK indices require uppercase HSTECH / HSI / HSCEI after `hk`
        api_codes = [
            f"hk{k[2:].upper()}" if k.startswith("hk") and not k[2:].isdigit() else k
            for k in chunk
        ]
        url = f"https://qt.gtimg.cn/q={','.join(api_codes)}"
        req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with build_opener(NoKeyRedirect()).open(req, timeout=10) as response:
                raw = response.read().decode("gbk", errors="replace")
        except HTTPError as exc:
            exc.close()
            return parsed, f"HTTP_ERROR: tencent status={exc.code}"
        except (URLError, OSError, HTTPException):
            return parsed, "NETWORK_UNAVAILABLE: 腾讯行情连接失败"

        for line in raw.strip().splitlines():
            if "=" not in line:
                continue
            head, _, tail = line.partition("=")
            body = tail.strip().strip(";").strip('"')
            parts = body.split("~")
            if len(parts) <= 32:
                continue
            match = re.search(r"v_((?:sh|sz|bj)\d{6}|hk[a-z0-9]+)$", head.strip(), re.IGNORECASE)
            if not match:
                continue
            param_key = match.group(1).lower()
            symbol = param_to_symbol.get(param_key)
            if not symbol:
                continue
            price = _finite(parts[3])
            prev_close = _finite(parts[4])
            change_pct = _finite(parts[32])
            if change_pct is None and price is not None and prev_close and prev_close > 0:
                change_pct = (price - prev_close) / prev_close * 100.0
            if price is None or price <= 0 or change_pct is None:
                continue
            qtime, qdate = _parse_tencent_time(parts[30])
            is_hk = symbol.endswith(".HK")
            parsed[symbol] = {
                "etf_code": symbol,
                "name": parts[1].strip(),
                "price": round(price, 4),
                "prev_close": round(prev_close, 4) if prev_close is not None else None,
                "open_price": _finite(parts[5]),
                "high_price": _finite(parts[33]) if len(parts) > 33 else None,
                "low_price": _finite(parts[34]) if len(parts) > 34 else None,
                "change_pct": round(change_pct, 4),
                "quote_time": qtime,
                "quote_date": qdate,
                "quote_kind": "MARKET",
                "detail": "港股行情" if is_hk else "",
                "provider": "tencent-hk" if is_hk else "tencent-etf",
                "fetched_at": fetched,
                "error": None,
            }
    return parsed, None


_fetch_tencent_etf = _fetch_tencent_quotes


def _fetch_sina_etf(symbols: Sequence[str], now: datetime) -> tuple[dict[str, dict], str | None]:
    cn_syms = [s for s in symbols if ETF_CODE_RE.fullmatch(s)]
    if not cn_syms:
        return {}, None
    codes = [f"{s.split('.')[1].lower()}{s.split('.')[0]}" for s in cn_syms]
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
    wanted = set(cn_syms)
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
        qdate = parts[30].strip() if len(parts[30].strip()) == 10 else None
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
            "quote_date": qdate,
            "quote_kind": "MARKET",
            "detail": "",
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
    """Fetch exchange market quotes (CN ETF, A-share, HK-share/index) with primary -> fallback cascade."""
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)
    ordered: list[str] = []
    for raw in symbols:
        if not raw or not raw.strip():
            continue
        text = raw.strip().upper()
        if text.endswith(".HK") or text in HK_INDEX_ALIASES or text.startswith("HK"):
            norm = normalize_market_code(text, "HK_STOCK")
        elif text.endswith(".BJ") or (SIX_DIGIT_RE.fullmatch(text) and text.startswith(("4", "8", "9"))):
            norm = normalize_market_code(text, "A_STOCK")
        elif CN_CODE_RE.fullmatch(text):
            norm = text
        else:
            norm = normalize_etf_code(text)
        if norm not in ordered:
            ordered.append(norm)
    if not ordered:
        return {}

    chain = sources or (
        ("hithink-fund", _fetch_hithink_etf),
        ("tencent", _fetch_tencent_quotes),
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
        reason = "；".join(dict.fromkeys(errors)) if errors else "行情源未返回该标的快照"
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
            "quote_date": None,
            "quote_kind": "MARKET",
            "detail": "",
            "provider": "",
            "fetched_at": fetched,
            "error": reason,
        }
    return results


# ---------------------------------------------------------------------------
# Off-exchange fund official NAV + HiThink holdings penetration valuation
# ---------------------------------------------------------------------------

def fetch_official_fund_nav(fund_code: str, now: datetime | None = None) -> dict | None:
    """Fetch latest official published NAV for a 6-digit Chinese fund (Eastmoney F10 -> HiThink fallback)."""
    code = normalize_fund_code(fund_code)
    if not code:
        return None
    now = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI)

    # Primary: Eastmoney F10 official NAV history (free, includes exact JZZZL daily change %)
    url = f"https://api.fund.eastmoney.com/f10/lsjz?fundCode={code}&pageIndex=1&pageSize=2"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://fundf10.eastmoney.com/"})
    try:
        with build_opener(NoKeyRedirect()).open(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        rows = (payload.get("Data") or {}).get("LSJZList") or []
        if rows:
            latest = rows[0]
            nav_date = str(latest.get("FSRQ") or "").strip()[:10]
            unit_nav = _finite(latest.get("DWJZ"))
            prev_nav = _finite(rows[1].get("DWJZ")) if len(rows) > 1 else None
            chg = _finite(latest.get("JZZZL"))
            has_div = bool(str(latest.get("FHSP") or "").strip() or str(latest.get("FHFCZ") or "").strip())
            if unit_nav and prev_nav and prev_nav > 0:
                exact_chg = (unit_nav - prev_nav) / prev_nav * 100.0
                if chg is None or (not has_div and abs(exact_chg - chg) < 0.02):
                    chg = exact_chg
            if nav_date and unit_nav and unit_nav > 0 and chg is not None:
                return {
                    "fund_code": code,
                    "nav_date": nav_date,
                    "unit_nav": round(unit_nav, 4),
                    "prev_nav": round(prev_nav, 4) if prev_nav else None,
                    "change_pct": round(chg, 4),
                    "provider": "eastmoney-nav",
                }
    except (HTTPError, URLError, OSError, HTTPException, ValueError):
        pass

    # Fallback: HiThink `/api/fund/performance/nav`
    key = os.getenv("HITHINK_FINANCE_API_KEY", "").strip()
    base = os.getenv("HITHINK_FINANCE_BASE_URL", "https://fuyao.aicubes.cn").rstrip("/")
    if not key or not base.startswith("https://"):
        return None
    ht_url = f"{base}/api/fund/performance/nav?{urlencode({'thscode': f'{code}.OF'})}"
    ht_req = Request(ht_url, headers={"X-api-key": key, "Accept": "application/json"})
    try:
        with build_opener(NoKeyRedirect()).open(ht_req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        items = (data.get("data") or {}).get("item") if isinstance(data, dict) and data.get("code") == 0 else None
        if isinstance(items, list) and items:
            items_sorted = sorted(items, key=lambda x: int(x.get("nav_date") or 0), reverse=True)
            latest = items_sorted[0]
            unit_nav = _finite(latest.get("unit_nav"))
            prev_nav = _finite(items_sorted[1].get("unit_nav")) if len(items_sorted) > 1 else None
            stamp = _ms_to_iso(latest.get("nav_date"))
            nav_date = stamp[:10] if stamp else ""
            if nav_date and unit_nav and unit_nav > 0:
                chg = ((unit_nav - prev_nav) / prev_nav * 100.0) if (prev_nav and prev_nav > 0) else 0.0
                return {
                    "fund_code": code,
                    "nav_date": nav_date,
                    "unit_nav": round(unit_nav, 4),
                    "prev_nav": round(prev_nav, 4) if prev_nav else None,
                    "change_pct": round(chg, 4),
                    "provider": "hithink-nav",
                }
    except (HTTPError, URLError, OSError, HTTPException, ValueError):
        pass
    return None


def _normalize_holding_code(thscode: str, asset_type: str) -> str | None:
    raw = (thscode or "").strip().upper()
    if not raw:
        return None
    if raw.endswith(".HK"):
        num = raw[:-3]
        if num.isdigit():
            return f"{num.zfill(5)}.HK"
        return raw
    if CN_CODE_RE.fullmatch(raw):
        return raw
    if SIX_DIGIT_RE.fullmatch(raw):
        try:
            return normalize_market_code(raw, "ETF" if asset_type == "fund" else "A_STOCK")
        except ValueError:
            return None
    return None


def fetch_fund_holdings(fund_code: str, now: datetime | None = None) -> dict | None:
    """Fetch quarterly fund holdings (ETF + top 10 stocks & position ratios) from HiThink Fuyao."""
    code = normalize_fund_code(fund_code)
    if not code:
        return None
    key = os.getenv("HITHINK_FINANCE_API_KEY", "").strip()
    base = os.getenv("HITHINK_FINANCE_BASE_URL", "https://fuyao.aicubes.cn").rstrip("/")
    if not key or not base.startswith("https://"):
        return None

    url = f"{base}/api/fund/portfolio/holdings?{urlencode({'thscode': f'{code}.OF'})}"
    req = Request(url, headers={"X-api-key": key, "Accept": "application/json"})
    try:
        with build_opener(NoKeyRedirect()).open(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (HTTPError, URLError, OSError, HTTPException, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("code") != 0:
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    holdings: list[dict] = []
    for row in data.get("item") or []:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("asset_type") or "").strip().lower()
        if kind not in ("fund", "stock"):
            continue
        norm = _normalize_holding_code(str(row.get("thscode") or row.get("ticker") or ""), kind)
        ratio = _finite(row.get("hold_ratio"))
        if norm and ratio and ratio > 0:
            holdings.append(
                {
                    "code": norm,
                    "name": str(row.get("stock_name") or "").strip(),
                    "ratio": round(ratio, 4),
                    "kind": kind,
                }
            )
    if not holdings:
        return None

    fetched = (now or datetime.now(SHANGHAI)).astimezone(SHANGHAI).isoformat(timespec="seconds")
    return {
        "fund_code": code,
        "total_fund_ratio_pct": _finite(data.get("total_fund_ratio_pct")),
        "total_stock_ratio_pct": _finite(data.get("total_stock_ratio_pct")),
        "stock_ratio_pct": _finite(data.get("stock_ratio_pct")),
        "holdings": holdings,
        "fetched_at": fetched,
    }


def compute_off_fund_snapshot(
    *,
    fund_code: str,
    name: str,
    market: str,
    proxy_etf_code: str,
    position_ratio: float | None,
    official_nav: Mapping | None,
    holdings: Mapping | None,
    underlying_quotes: Mapping[str, Mapping],
    now: datetime,
    is_trading_day: bool,
    overseas_holiday: str | None = None,
) -> dict:
    """Pure computation combining Official NAV + Holdings-Penetration Intraday Estimate + Proxy Fallback.

    Priority:
      1. Official NAV when `nav_date == today` (evening published -> matches Alipay 100%),
         OR when market is closed/holiday/pre-open (before 09:30), OR when overseas market is on holiday.
      2. Intraday holdings penetration (ETF ratio + top stocks, or HK index * ratio for HK QDII).
      3. Proxy ETF scaled fallback when holdings unavailable.
    """
    local = now.astimezone(SHANGHAI)
    today_str = local.date().isoformat()
    fetched = local.isoformat(timespec="seconds")
    key = f"{fund_code}.OF"
    now_min = local.hour * 60 + local.minute
    pre_open_or_holiday = (not is_trading_day) or (now_min < 9 * 60 + 30) or bool(overseas_holiday)

    # 1. Official NAV: exact match to Alipay when today's NAV is out, or before trading starts / on holidays
    if official_nav and official_nav.get("unit_nav") and official_nav.get("change_pct") is not None:
        nav_date = str(official_nav.get("nav_date") or "")
        if nav_date == today_str or pre_open_or_holiday:
            if nav_date == today_str:
                label = f"正式净值 {nav_date[5:]}"
            elif overseas_holiday:
                label = f"{overseas_holiday} · 上日净值 {nav_date[5:]}"
            else:
                label = f"上日净值 {nav_date[5:]}"
            return {
                "etf_code": key,
                "name": name or key,
                "price": round(float(official_nav["unit_nav"]), 4),
                "prev_close": official_nav.get("prev_nav"),
                "open_price": None,
                "high_price": None,
                "low_price": None,
                "change_pct": round(float(official_nav["change_pct"]), 4),
                "quote_time": f"{nav_date}T20:00:00+08:00" if nav_date else fetched,
                "quote_date": nav_date or today_str,
                "quote_kind": "OFFICIAL_NAV",
                "detail": label,
                "provider": str(official_nav.get("provider") or "official-nav"),
                "fetched_at": fetched,
                "error": None,
            }

    prev_nav = float(official_nav["unit_nav"]) if (official_nav and official_nav.get("unit_nav")) else None
    etf_ratio_from_holdings = (
        float(holdings["total_fund_ratio_pct"]) / 100.0
        if holdings and holdings.get("total_fund_ratio_pct")
        else None
    )
    eff_ratio = position_ratio if (position_ratio and 0.05 <= position_ratio <= 1.2) else etf_ratio_from_holdings

    # 2A. HK QDII Index Linker (tracks live HK index through 16:00 close, zero A-share ETF premium noise!)
    if market == "HK":
        hk_idx = infer_hk_index_for_fund(name, proxy_etf_code)
        hk_q = underlying_quotes.get(hk_idx) if hk_idx else None
        if hk_idx and hk_q and hk_q.get("error") is None and hk_q.get("change_pct") is not None:
            ratio = eff_ratio or 0.94
            est_chg = round(float(hk_q["change_pct"]) * ratio, 4)
            est_price = round(prev_nav * (1.0 + est_chg / 100.0), 4) if prev_nav else hk_q.get("price")
            return {
                "etf_code": key,
                "name": name or key,
                "price": est_price,
                "prev_close": prev_nav or hk_q.get("prev_close"),
                "open_price": None,
                "high_price": None,
                "low_price": None,
                "change_pct": est_chg,
                "quote_time": hk_q.get("quote_time") or fetched,
                "quote_date": hk_q.get("quote_date") or today_str,
                "quote_kind": "HOLDINGS_EST",
                "detail": f"港指穿透 {ratio * 100:.0f}% · {hk_idx.split('.')[0]}",
                "provider": "holdings-hk",
                "fetched_at": fetched,
                "error": None,
            }

    # 2B. Holdings penetration from HiThink quarterly report (ETF linker OR active stock fund!)
    if holdings and holdings.get("holdings"):
        items = holdings["holdings"]
        fund_parts = [h for h in items if h.get("kind") == "fund"]
        stock_parts = [h for h in items if h.get("kind") == "stock"]

        etf_contrib = 0.0
        etf_weight = 0.0
        for h in fund_parts:
            q = underlying_quotes.get(h["code"])
            if q and q.get("error") is None and q.get("change_pct") is not None:
                w = float(h["ratio"])
                etf_contrib += (w / 100.0) * float(q["change_pct"])
                etf_weight += w

        stock_contrib = 0.0
        stock_weight = 0.0
        for h in stock_parts:
            q = underlying_quotes.get(h["code"])
            if q and q.get("error") is None and q.get("change_pct") is not None:
                w = float(h["ratio"])
                stock_contrib += (w / 100.0) * float(q["change_pct"])
                stock_weight += w

        # Active stock fund (no ETF, only stocks): extrapolate top-10 weighted move to total stock_ratio_pct
        if etf_weight <= 0.1 and stock_weight >= 5.0:
            total_stock_target = float(holdings.get("stock_ratio_pct") or stock_weight)
            scale = min(3.0, max(1.0, total_stock_target / stock_weight))
            est_chg = round(stock_contrib * scale, 4)
            est_price = round(prev_nav * (1.0 + est_chg / 100.0), 4) if prev_nav else None
            # Fall back to 1.0 nav placeholder only if no official prev_nav at all
            if est_price is None:
                est_price = round(1.0 + est_chg / 100.0, 4)
            return {
                "etf_code": key,
                "name": name or key,
                "price": est_price,
                "prev_close": prev_nav,
                "open_price": None,
                "high_price": None,
                "low_price": None,
                "change_pct": est_chg,
                "quote_time": fetched,
                "quote_date": today_str,
                "quote_kind": "HOLDINGS_EST",
                "detail": f"重仓股穿透 {total_stock_target:.0f}%",
                "provider": "holdings-stock",
                "fetched_at": fetched,
                "error": None,
            }

        # ETF linker fund (ETF + small direct stock slice + cash)
        if etf_weight >= 30.0:
            if position_ratio and 0.05 <= position_ratio <= 1.2:
                etf_contrib = (etf_contrib / (etf_weight / 100.0)) * position_ratio
                covered_pct = position_ratio * 100.0
            else:
                covered_pct = etf_weight
            if stock_weight > 0:
                total_stock_target = float(holdings.get("stock_ratio_pct") or stock_weight)
                stock_scale = min(2.5, max(1.0, total_stock_target / stock_weight))
                stock_contrib *= stock_scale
                covered_pct += min(total_stock_target, stock_weight * stock_scale)
            est_chg = round(etf_contrib + stock_contrib, 4)
            est_price = round(prev_nav * (1.0 + est_chg / 100.0), 4) if prev_nav else None
            if est_price is None:
                ref_q = underlying_quotes.get(fund_parts[0]["code"])
                est_price = ref_q.get("price") if ref_q else None
            return {
                "etf_code": key,
                "name": name or key,
                "price": est_price,
                "prev_close": prev_nav,
                "open_price": None,
                "high_price": None,
                "low_price": None,
                "change_pct": est_chg,
                "quote_time": fetched,
                "quote_date": today_str,
                "quote_kind": "HOLDINGS_EST",
                "detail": f"持仓穿透 {covered_pct:.0f}%",
                "provider": "holdings-etf",
                "fetched_at": fetched,
                "error": None,
            }

    # 3. Proxy ETF fallback
    pq = underlying_quotes.get(proxy_etf_code) if proxy_etf_code else None
    if pq and pq.get("error") is None and pq.get("change_pct") is not None:
        ratio = eff_ratio or 0.95
        est_chg = round(float(pq["change_pct"]) * ratio, 4)
        est_price = round(prev_nav * (1.0 + est_chg / 100.0), 4) if prev_nav else pq.get("price")
        return {
            "etf_code": key,
            "name": name or key,
            "price": est_price,
            "prev_close": prev_nav or pq.get("prev_close"),
            "open_price": None,
            "high_price": None,
            "low_price": None,
            "change_pct": est_chg,
            "quote_time": pq.get("quote_time") or fetched,
            "quote_date": pq.get("quote_date") or today_str,
            "quote_kind": "PROXY_EST",
            "detail": f"代理估值 {ratio * 100:.0f}% · {proxy_etf_code.split('.')[0]}",
            "provider": f"proxy:{pq.get('provider') or 'market'}",
            "fetched_at": fetched,
            "error": None,
        }

    # 4. Last resort: stale official NAV if available (better than empty error if market source down)
    if official_nav and official_nav.get("unit_nav") and official_nav.get("change_pct") is not None:
        nav_date = str(official_nav.get("nav_date") or "")
        return {
            "etf_code": key,
            "name": name or key,
            "price": round(float(official_nav["unit_nav"]), 4),
            "prev_close": official_nav.get("prev_nav"),
            "open_price": None,
            "high_price": None,
            "low_price": None,
            "change_pct": round(float(official_nav["change_pct"]), 4),
            "quote_time": f"{nav_date}T20:00:00+08:00" if nav_date else fetched,
            "quote_date": nav_date,
            "quote_kind": "OFFICIAL_NAV",
            "detail": f"最近净值 {nav_date[5:]}",
            "provider": str(official_nav.get("provider") or "official-nav"),
            "fetched_at": fetched,
            "error": None,
        }

    return {
        "etf_code": key,
        "name": name or key,
        "price": None,
        "prev_close": None,
        "open_price": None,
        "high_price": None,
        "low_price": None,
        "change_pct": None,
        "quote_time": None,
        "quote_date": None,
        "quote_kind": "OFFICIAL_NAV",
        "detail": "",
        "provider": "",
        "fetched_at": fetched,
        "error": "暂未获取到该场外基金的净值或持仓估值",
    }


# ---------------------------------------------------------------------------
# Instant Multi-Asset Lookup (Code or Chinese Name)
# ---------------------------------------------------------------------------

def lookup_assets(query: str, *, enrich_holdings: bool = True) -> list[dict]:
    """Search off-exchange funds, ETFs, A-shares, and HK-shares by code or name."""
    q = (query or "").strip()
    if not q or len(q) > 40:
        return []

    results: list[dict] = []
    seen: set[str] = set()

    # Check direct HK index shortcuts first
    q_up = q.upper()
    if q_up in HK_INDEX_ALIASES or any(k in q for k in ("恒生科技指数", "恒生指数", "国企指数")):
        for alias, (code, label) in (
            ("HSTECH", ("HSTECH.HK", "恒生科技指数")),
            ("HSI", ("HSI.HK", "恒生指数")),
            ("HSCEI", ("HSCEI.HK", "国企指数")),
        ):
            if alias in q_up or label[:4] in q:
                seen.add(code)
                results.append(
                    {
                        "asset_type": "HK_STOCK",
                        "name": label,
                        "fund_code": "",
                        "proxy_etf_code": code,
                        "proxy_etf_name": label,
                        "share_class": "OTHER",
                        "market": "HK",
                        "confirm_days": 0,
                        "default_hold_days": 0,
                        "position_ratio": None,
                        "badge": "港股指数",
                    }
                )

    url = f"https://smartbox.gtimg.cn/s3/?v=2&q={quote(q)}&t=all"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with build_opener(NoKeyRedirect()).open(req, timeout=6) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        m = re.search(r'v_hint="([^"]*)"', raw)
        entries = m.group(1).split("^") if m and m.group(1) else []
    except (HTTPError, URLError, OSError, HTTPException):
        entries = []

    for row in entries:
        parts = row.split("~")
        if len(parts) < 5:
            continue
        mkt, code, name_raw, _py, cat = parts[0].lower(), parts[1].strip().upper(), parts[2], parts[3], parts[4].upper()
        try:
            name = name_raw.encode("utf-8").decode("unicode_escape")
        except UnicodeDecodeError:
            name = name_raw

        if mkt == "jj" and SIX_DIGIT_RE.fullmatch(code):
            dedup = f"{code}.OF"
            if dedup in seen:
                continue
            seen.add(dedup)
            sc = "A" if name.endswith("A") else "C" if name.endswith("C") else "C"
            market, confirm_days = infer_market_and_confirm(asset_type="OFF_FUND", name=name)
            results.append(
                {
                    "asset_type": "OFF_FUND",
                    "name": name,
                    "fund_code": code,
                    "proxy_etf_code": "",
                    "proxy_etf_name": "",
                    "share_class": sc,
                    "market": market,
                    "confirm_days": confirm_days,
                    "default_hold_days": 30 if sc == "A" else 7,
                    "position_ratio": None,
                    "badge": (
                        "美股QDII · T+2"
                        if market == "US"
                        else ("港股QDII · T+2" if confirm_days == 2 else "场外基金 · T+1")
                    ),
                }
            )
        elif mkt in ("sh", "sz", "bj") and SIX_DIGIT_RE.fullmatch(code):
            symbol = f"{code}.{mkt.upper()}"
            if symbol in seen:
                continue
            seen.add(symbol)
            is_etf = "ETF" in cat or "LOF" in cat or (mkt in ("sh", "sz") and code.startswith(("51", "56", "58", "159", "16")))
            atype = "ETF" if is_etf else "A_STOCK"
            results.append(
                {
                    "asset_type": atype,
                    "name": name,
                    "fund_code": "",
                    "proxy_etf_code": symbol,
                    "proxy_etf_name": name,
                    "share_class": "ETF" if is_etf else "OTHER",
                    "market": "CN",
                    "confirm_days": 0,
                    "default_hold_days": 0,
                    "position_ratio": None,
                    "badge": "场内ETF · T+0" if is_etf else "A股 · 15:00收",
                }
            )
        elif mkt == "hk" and (code.isdigit() or code in HK_INDEX_ALIASES):
            symbol = f"{code.zfill(5)}.HK" if code.isdigit() else HK_INDEX_ALIASES[code][0]
            if symbol in seen:
                continue
            seen.add(symbol)
            results.append(
                {
                    "asset_type": "HK_STOCK",
                    "name": name,
                    "fund_code": "",
                    "proxy_etf_code": symbol,
                    "proxy_etf_name": name,
                    "share_class": "OTHER",
                    "market": "HK",
                    "confirm_days": 0,
                    "default_hold_days": 0,
                    "position_ratio": None,
                    "badge": "港股 · 16:00收",
                }
            )
        if len(results) >= 10:
            break

    # Enrich exact 6-digit OFF_FUND match with HiThink underlying ETF & ratio
    if enrich_holdings and SIX_DIGIT_RE.fullmatch(q):
        for item in results:
            if item["asset_type"] == "OFF_FUND" and item["fund_code"] == q:
                h = fetch_fund_holdings(q)
                if h and h.get("holdings"):
                    etfs = [x for x in h["holdings"] if x.get("kind") == "fund"]
                    if etfs:
                        item["proxy_etf_code"] = etfs[0]["code"]
                        item["proxy_etf_name"] = etfs[0]["name"]
                    if h.get("total_fund_ratio_pct"):
                        item["position_ratio"] = round(float(h["total_fund_ratio_pct"]) / 100.0, 4)
                    elif h.get("stock_ratio_pct"):
                        item["position_ratio"] = round(float(h["stock_ratio_pct"]) / 100.0, 4)
                    market, confirm_days = infer_market_and_confirm(
                        asset_type="OFF_FUND",
                        name=item["name"],
                        proxy_etf_code=item["proxy_etf_code"],
                    )
                    item["market"] = market
                    item["confirm_days"] = confirm_days
                    item["badge"] = (
                        "美股QDII · T+2"
                        if market == "US"
                        else ("港股QDII · T+2" if confirm_days == 2 else "场外基金 · T+1")
                    )
                break

    return results[:8]


# ---------------------------------------------------------------------------
# Real-time off-exchange fund subscription / SIP status & daily purchase limit
# ---------------------------------------------------------------------------

_PURCHASE_STATUS_CACHE: dict[str, tuple[float, str, dict]] = {}
_PURCHASE_STATUS_TTL_SECONDS = 900.0  # 15 min per-day cache


def _parse_limit_amount(raw: object) -> float | None:
    """Parse daily purchase limit in CNY (returns None for unlimited / >= 1e8)."""
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text or "无限" in text or text in ("---", "--", "-"):
        return None
    mult = 1.0
    if "亿" in text:
        mult = 1e8
        text = text.replace("亿元", "").replace("亿", "")
    elif "万" in text:
        mult = 1e4
        text = text.replace("万元", "").replace("万", "")
    text = text.replace("元", "").strip()
    try:
        val = float(text) * mult
    except ValueError:
        return None
    if not math.isfinite(val) or val <= 0 or val >= 1e8:
        return None
    return round(val, 2)


def _fetch_purchase_status_mobapi(code: str, timeout: float = 5.0) -> dict | None:
    qs = urlencode(
        {
            "FCODE": code,
            "deviceid": "stockradar",
            "plat": "Android",
            "product": "EFund",
            "version": "6.5.5",
        }
    )
    url = f"https://fundmobapi.eastmoney.com/FundMNewApi/FundMNBasicInformation?{qs}"
    req = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36",
            "Referer": "https://fund.eastmoney.com/",
        },
    )
    opener = build_opener(NoKeyRedirect())
    with opener.open(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
    datas = payload.get("Datas")
    if not isinstance(datas, Mapping) or not datas:
        return None
    returned_code = str(datas.get("FCODE") or "").strip()
    if returned_code != code:
        # Guard against edge CDN cross-fund cache pollution (observed on HK nodes returning a wrong FCODE).
        return None
    sgzt = str(datas.get("SGZT") or "").strip()
    shzt = str(datas.get("SHZT") or "").strip()
    dtzt_raw = datas.get("DTZT")
    buy_raw = datas.get("BUY")

    if isinstance(buy_raw, bool):
        buy_open = buy_raw
    elif str(buy_raw).strip().lower() in ("false", "0"):
        buy_open = False
    else:
        buy_open = True

    if dtzt_raw is None or str(dtzt_raw).strip() == "":
        dt_open = buy_open
    else:
        dt_open = str(dtzt_raw).strip().lower() not in ("0", "false", "暂停", "不支持")

    suspended_kw = any(k in sgzt for k in ("暂停", "封闭", "终止", "清算"))
    sip_open = bool(buy_open and dt_open and not suspended_kw)
    daily_limit = _parse_limit_amount(datas.get("MAXSG"))

    return {
        "fund_code": code,
        "ok": True,
        "sgzt": sgzt or ("开放申购" if sip_open else "暂停申购"),
        "shzt": shzt,
        "sip_open": sip_open,
        "daily_limit": daily_limit,
        "source": "eastmoney-mobapi",
        "checked_at": datetime.now(SHANGHAI).isoformat(timespec="seconds"),
    }


def _fetch_purchase_status_jjfl(code: str, timeout: float = 6.0) -> dict | None:
    url = f"https://fundf10.eastmoney.com/jjfl_{code}.html"
    req = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://fund.eastmoney.com/",
        },
    )
    opener = build_opener(NoKeyRedirect())
    with opener.open(req, timeout=timeout) as resp:
        html = resp.read().decode("utf-8", errors="ignore")
    if code not in html:
        return None
    clean = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    m_dt = re.search(r"定投状态\s+(\S+)", clean)
    m_lim = re.search(r"日累计申购限额\s+(\S+)", clean) or re.search(r"单日累计购买上限\s*([0-9.,]+(?:万|亿)?元)", clean)
    m_sg = re.search(r"交易状态[\s\S]{0,120}?申购状态\s+(\S+)", clean) or re.search(r"交易状态[：:]\s*(\S+)", clean)
    if not m_dt and not m_sg:
        return None
    dt_text = m_dt.group(1) if m_dt else ""
    sg_text = m_sg.group(1) if m_sg else ""
    suspended_kw = any(k in sg_text for k in ("暂停", "封闭", "终止")) or any(k in dt_text for k in ("暂停", "不支持"))
    sip_open = not suspended_kw
    daily_limit = _parse_limit_amount(m_lim.group(1) if m_lim else None)
    return {
        "fund_code": code,
        "ok": True,
        "sgzt": sg_text or ("开放申购" if sip_open else "暂停申购"),
        "shzt": "",
        "sip_open": sip_open,
        "daily_limit": daily_limit,
        "source": "eastmoney-jjfl",
        "checked_at": datetime.now(SHANGHAI).isoformat(timespec="seconds"),
    }


def fetch_fund_purchase_status(fund_code: str, *, force: bool = False) -> dict:
    """Fetch real-time off-exchange fund subscription / SIP status and daily limit."""
    code = normalize_fund_code(fund_code)
    if not code:
        return {"fund_code": "", "ok": False, "sip_open": True, "daily_limit": None, "sgzt": "", "source": "none"}

    today_str = datetime.now(SHANGHAI).date().isoformat()
    now_ts = datetime.now(SHANGHAI).timestamp()
    if not force:
        cached = _PURCHASE_STATUS_CACHE.get(code)
        if cached and cached[1] == today_str and (now_ts - cached[0]) < _PURCHASE_STATUS_TTL_SECONDS:
            return dict(cached[2])

    # Path-keyed jjfl HTML is immune to overseas CDN query-param cache mixups; mobapi serves as fallback.
    for fn in (_fetch_purchase_status_jjfl, _fetch_purchase_status_mobapi):
        try:
            res = fn(code)
            if res and res.get("ok"):
                _PURCHASE_STATUS_CACHE[code] = (now_ts, today_str, res)
                return dict(res)
        except (HTTPError, URLError, HTTPException, TimeoutError, OSError, ValueError, KeyError):
            continue

    return {
        "fund_code": code,
        "ok": False,
        "sgzt": "",
        "shzt": "",
        "sip_open": True,
        "daily_limit": None,
        "source": "unavailable",
        "checked_at": datetime.now(SHANGHAI).isoformat(timespec="seconds"),
    }


def fetch_fund_purchase_statuses(fund_codes: Sequence[str]) -> dict[str, dict]:
    """Batch-fetch real-time subscription/SIP status for multiple 6-digit off-exchange fund codes."""
    clean_codes = list(dict.fromkeys(c for c in (normalize_fund_code(x) for x in fund_codes) if c))
    if not clean_codes:
        return {}
    if len(clean_codes) == 1:
        return {clean_codes[0]: fetch_fund_purchase_status(clean_codes[0])}

    from concurrent.futures import ThreadPoolExecutor

    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(clean_codes))) as pool:
        for code, st in zip(clean_codes, pool.map(fetch_fund_purchase_status, clean_codes)):
            out[code] = st
    return out


def evaluate_sip_purchase_gate(status: Mapping | None, sip_amount: float) -> tuple[bool, str | None]:
    """Decide whether an off-exchange SIP installment can proceed today.

    Returns `(allowed, skip_reason)`:
    - Conservative on network errors (`status is None` or `not status.get("ok")`): allows SIP so
      transient upstream hiccups never silently drop ordinary A-share SIPs.
    - Skips when `sip_open` is False (e.g. QDII 暂停申购 / 暂停定投).
    - Skips when `daily_limit` is explicitly set and strictly below `sip_amount`
      (matching Alipay's rule where over-limit SIP fails and skips the current installment).
    """
    if not status or not status.get("ok"):
        return True, None
    if not status.get("sip_open", True):
        sgzt = str(status.get("sgzt") or "").strip()
        if sgzt and any(k in sgzt for k in ("暂停", "封闭", "终止")):
            return False, f"今日{sgzt}，已自动跳过"
        return False, "今日暂停定投，已自动跳过"
    limit = status.get("daily_limit")
    if limit is not None:
        try:
            lim_val = float(limit)
        except (TypeError, ValueError):
            lim_val = 0.0
        if 0 < lim_val < float(sip_amount) - 1e-6:
            return False, f"今日限购 ¥{lim_val:g}（低于定投 ¥{float(sip_amount):g}），已自动跳过"
    return True, None
