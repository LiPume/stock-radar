"""Public historical NAV & adjusted K-line fetcher with disk + memory caching for backtesting.

Strictly isolated from Dad's stock module and HiThink quota:
- OFF_FUND (场外基金): Eastmoney `pingzhongdata/{code}.js` (single fast request with dividend-adjusted
  daily `equityReturn`) -> fallback to paginated Eastmoney F10 `lsjz`.
- ETF / A_STOCK / HK_STOCK: Tencent forward-adjusted daily K-line (`fqkline/get`).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import unescape
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from scripts.market_probe import NoKeyRedirect, SHANGHAI
from .quotes import (
    infer_market_and_confirm,
    normalize_fund_code,
    normalize_market_code,
)

_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL_SECONDS = 6 * 3600  # 6h cache for public historical series
_CACHE_SCHEMA_VERSION = 2  # v2: exact NAV ratio + official Eastmoney redemption fee schedule

_NAME_RE = re.compile(r'var\s+fS_name\s*=\s*"([^"]+)"')
_TREND_RE = re.compile(r"var\s+Data_netWorthTrend\s*=\s*(\[.*?\]);", re.S)


@dataclass(frozen=True)
class NavBar:
    day: date
    unit_nav: float
    adj_nav: float
    pct_chg: float  # percentage, e.g. -2.97 means -2.97%


def _cache_dir() -> Path | None:
    import tempfile

    candidates: list[Path] = []
    explicit = os.getenv("FUND_BACKTEST_CACHE_DIR", "").strip()
    if explicit:
        candidates.append(Path(explicit))
    for env_key in ("FUND_DATABASE_URL", "DATABASE_URL"):
        db_url = os.getenv(env_key, "").strip()
        if db_url.startswith("sqlite:///"):
            candidates.append(Path(db_url.removeprefix("sqlite:///")).parent / "backtest_nav_cache")
    candidates.append(Path("data/backtest_nav_cache"))
    candidates.append(Path(tempfile.gettempdir()) / "stock_radar_backtest_cache")
    for p in candidates:
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p
        except OSError:
            continue
    return None


def _http_get_text(url: str, *, headers: dict[str, str] | None = None, timeout: float = 12.0, retries: int = 2) -> str:
    opener = build_opener(NoKeyRedirect())
    hdrs = {"User-Agent": "Mozilla/5.0 (compatible; StockRadarBacktest/1.0)"}
    if headers:
        hdrs.update(headers)
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, headers=hdrs)
            with opener.open(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except (HTTPError, URLError, TimeoutError, HTTPException, OSError) as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(0.45 * (attempt + 1))
    raise RuntimeError(f"历史行情接口请求失败：{last_err}")


def _ts_ms_to_shanghai_date(ms: int | float) -> date:
    dt = datetime.fromtimestamp(float(ms) / 1000.0, tz=SHANGHAI)
    return dt.date()


def _parse_fee_schedule_text(text: str) -> tuple[list[list[float]], int, str]:
    """Parse Eastmoney redemption fee text into ([[upper_days, rate], ...], free_days, concise_label)."""
    rates = [float(x) / 100.0 for x in re.findall(r"([\d.]+)%", text)]
    cutoffs = [int(x) for x in re.findall(r"大于等于(\d+)天", text) if int(x) > 1]
    if not rates or len(rates) != len(cutoffs) + 1 or rates[-1] > 1e-9 or sorted(cutoffs) != cutoffs:
        return [], 0, ""
    tiers = [[int(d), round(r, 6)] for d, r in zip(cutoffs, rates[:-1])]
    free_days = int(cutoffs[-1])
    if len(tiers) == 1 and free_days == 7:
        label = "满7天0费"
    elif len(tiers) >= 2 and tiers[0][0] == 7 and free_days == 30:
        mid_pct = tiers[1][1] * 100.0
        label = f"满30天0费(7-29天{mid_pct:g}%)"
    else:
        label = f"满{free_days}天0费"
    return tiers, free_days, label


def _fetch_off_fund_fee_schedule(code: str, name: str = "") -> tuple[list[list[float]], int, str]:
    """Fetch official per-fund redemption fee schedule from Eastmoney jjfl page with safe fallback."""
    try:
        url = f"https://fundf10.eastmoney.com/jjfl_{code}.html"
        raw = _http_get_text(url, headers={"Referer": f"https://fundf10.eastmoney.com/jjfl_{code}.html"}, timeout=6.0, retries=1)
        page = " ".join(unescape(re.sub("<[^>]+>", " ", raw)).split())
        if "适用期限 赎回费率" in page:
            seg = page.split("适用期限 赎回费率")[-1].split("友情提示")[0].split("注：")[0].strip()
            tiers, free_days, label = _parse_fee_schedule_text(seg)
            if tiers and free_days > 0:
                return tiers, free_days, label
    except Exception:
        pass
    # Safe fallback by share class suffix if jjfl page unreachable or unparseable
    if name.strip().upper().endswith("A"):
        return [[7, 0.015], [30, 0.005]], 30, "默认满30天0费"
    return [[7, 0.015]], 7, "默认满7天0费"


def _build_adj_bars_from_raw(
    raw_rows: list[tuple[date, float, float | None]] | list[tuple[date, float, float | None, str | None]],
) -> list[NavBar]:
    """Build chronologically sorted dividend-adjusted NavBars.

    Uses exact unit_nav ratio on normal trading days (preventing QDII post-holiday & ramp-up
    jumps from being dropped when Eastmoney reports equityReturn=0), and switches to official
    `equityReturn` on dividend/split days or large corporate-action gaps.
    """
    by_day: dict[date, tuple[float, float | None, str]] = {}
    for row in raw_rows:
        d, nav, pct = row[0], row[1], row[2]
        ev = str(row[3] or "").strip() if len(row) >= 4 else ""
        if nav > 0:
            by_day[d] = (nav, pct, ev)
    ordered = sorted(by_day.items(), key=lambda kv: kv[0])
    if not ordered:
        return []
    bars: list[NavBar] = []
    adj = ordered[0][1][0]
    prev_nav = ordered[0][1][0]
    for idx, (d, (nav, pct_opt, ev)) in enumerate(ordered):
        if idx == 0:
            pct = float(pct_opt) if pct_opt is not None else 0.0
            adj = nav
        else:
            raw_pct = ((nav - prev_nav) / prev_nav * 100.0) if prev_nav > 0 else 0.0
            has_corp_event = bool(ev) and ("分红" in ev or "拆分" in ev or "折算" in ev)
            # Also detect unlabelled dividend/split in 3-tuple inputs when unit_nav jumps >3% away from non-zero official pct
            unlabelled_corp = (
                len(raw_rows[0]) < 4
                and pct_opt is not None
                and abs(pct_opt) > 1e-6
                and abs(raw_pct - pct_opt) > 3.0
            )
            if (has_corp_event or unlabelled_corp) and pct_opt is not None and -35.0 < pct_opt < 35.0:
                pct = float(pct_opt)
            else:
                pct = raw_pct
            adj = adj * (1.0 + pct / 100.0)
        bars.append(NavBar(day=d, unit_nav=round(nav, 6), adj_nav=round(adj, 6), pct_chg=round(pct, 4)))
        prev_nav = nav
    return bars


def _fetch_off_fund_pingzhong(code: str) -> tuple[str, list[NavBar]]:
    url = f"https://fund.eastmoney.com/pingzhongdata/{code}.js"
    text = _http_get_text(url, headers={"Referer": "https://fund.eastmoney.com/"}, timeout=12.0, retries=2)
    m_name = _NAME_RE.search(text)
    name = m_name.group(1).strip() if m_name else code
    m_trend = _TREND_RE.search(text)
    if not m_trend:
        raise RuntimeError(f"pingzhongdata 未返回基金 {code} 净值曲线")
    pts = json.loads(m_trend.group(1))
    raw: list[tuple[date, float, float | None, str | None]] = []
    for pt in pts:
        try:
            d = _ts_ms_to_shanghai_date(pt["x"])
            y = float(pt["y"])
            eq = pt.get("equityReturn")
            pct = float(eq) if eq not in (None, "") else None
            ev = str(pt.get("unitMoney") or "").strip()
            raw.append((d, y, pct, ev))
        except (KeyError, TypeError, ValueError):
            continue
    return name, _build_adj_bars_from_raw(raw)


def _fetch_off_fund_lsjz(code: str, start_date: date, end_date: date) -> tuple[str, list[NavBar]]:
    """Fallback paginated Eastmoney F10 lsjz fetcher."""
    raw: list[tuple[date, float, float | None]] = []
    page_size = 40
    # Pull up to 40 pages (~1600 trading days) cleanly
    for page in range(1, 41):
        url = (
            f"https://api.fund.eastmoney.com/f10/lsjz?fundCode={code}"
            f"&pageIndex={page}&pageSize={page_size}"
            f"&startDate={start_date.isoformat()}&endDate={end_date.isoformat()}"
        )
        text = _http_get_text(
            url,
            headers={"Referer": f"https://fundf10.eastmoney.com/jjjz_{code}.html"},
            timeout=10.0,
            retries=1,
        )
        payload = json.loads(text)
        rows = (payload.get("Data") or {}).get("LSJZList") or []
        if not rows:
            break
        for row in rows:
            fsrq = str(row.get("FSRQ") or "").strip()
            dwjz = row.get("DWJZ")
            jzzzl = row.get("JZZZL")
            if not fsrq or dwjz in (None, ""):
                continue
            try:
                d = date.fromisoformat(fsrq)
                nav = float(dwjz)
                pct = float(jzzzl) if jzzzl not in (None, "", "--") else None
                raw.append((d, nav, pct))
            except ValueError:
                continue
        total = int(payload.get("TotalCount") or 0)
        if page * page_size >= total:
            break
    return code, _build_adj_bars_from_raw(raw)


def _tencent_symbol_for(code: str, asset_type: str) -> str:
    norm = normalize_market_code(code, asset_type)
    if norm.endswith(".HK"):
        return "hk" + norm[:-3]
    num, exch = norm.split(".")
    return exch.lower() + num


def _fetch_tencent_kline(code: str, asset_type: str, start_date: date, end_date: date) -> tuple[str, list[NavBar]]:
    sym = _tencent_symbol_for(code, asset_type)
    # Fetch slightly before start_date so first day's pct_chg is exact
    fetch_start = (start_date - timedelta(days=15)).isoformat()
    fetch_end = end_date.isoformat()
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,{fetch_start},{fetch_end},1600,qfq"
    text = _http_get_text(url, timeout=12.0, retries=2)
    payload = json.loads(text)
    node = (payload.get("data") or {}).get(sym) or {}
    bars_raw = node.get("qfqday") or node.get("day") or []
    qt = node.get("qt") or {}
    qt_row = qt.get(sym) if isinstance(qt, dict) else None
    name = str(qt_row[1]).strip() if isinstance(qt_row, list) and len(qt_row) > 1 and qt_row[1] else code

    raw: list[tuple[date, float, float | None]] = []
    for row in bars_raw:
        if not isinstance(row, list) or len(row) < 3:
            continue
        try:
            d = date.fromisoformat(str(row[0])[:10])
            close = float(row[2])
            raw.append((d, close, None))
        except ValueError:
            continue
    return name, _build_adj_bars_from_raw(raw)


def fetch_historical_series(
    code: str,
    asset_type: str = "OFF_FUND",
    *,
    start_date: date,
    end_date: date,
    force_refresh: bool = False,
) -> dict:
    """Fetch and cache full historical adjusted NAV bars for one fund/ETF/stock.

    Returns dict: {"code", "asset_type", "name", "market", "confirm_days", "source", "bars": list[NavBar]}
    """
    atype = (asset_type or "OFF_FUND").strip().upper()
    if atype == "OFF_FUND":
        norm_code = normalize_fund_code(code)
        cache_key = f"OFF_FUND_{norm_code}"
    else:
        norm_code = normalize_market_code(code, atype)
        cache_key = f"{atype}_{norm_code.replace('.', '_')}"

    now_ts = time.time()
    cdir = _cache_dir()
    cache_file = (cdir / f"{cache_key}.json") if cdir is not None else None

    def _deserialize(obj: dict) -> dict:
        bars = [
            NavBar(
                day=date.fromisoformat(b["d"]),
                unit_nav=float(b["u"]),
                adj_nav=float(b["a"]),
                pct_chg=float(b["p"]),
            )
            for b in obj.get("bars", [])
        ]
        return {**obj, "bars": bars}

    if not force_refresh:
        with _CACHE_LOCK:
            mem = _MEM_CACHE.get(cache_key)
            if mem and (now_ts - mem[0]) < _CACHE_TTL_SECONDS:
                cached = mem[1]
                if cached.get("schema_version") == _CACHE_SCHEMA_VERSION and (
                    atype == "OFF_FUND" or not cached["bars"] or cached["bars"][0].day <= start_date + timedelta(days=10)
                ):
                    return cached
        if cache_file is not None and cache_file.exists():
            try:
                disk = json.loads(cache_file.read_text(encoding="utf-8"))
                fetched_at = float(disk.get("fetched_at") or 0.0)
                if (
                    (now_ts - fetched_at) < _CACHE_TTL_SECONDS
                    and disk.get("schema_version") == _CACHE_SCHEMA_VERSION
                    and disk.get("bars")
                ):
                    parsed = _deserialize(disk)
                    if atype == "OFF_FUND" or parsed["bars"][0].day <= start_date + timedelta(days=10):
                        with _CACHE_LOCK:
                            _MEM_CACHE[cache_key] = (fetched_at, parsed)
                        return parsed
            except (OSError, ValueError, KeyError):
                pass

    source = ""
    fee_tiers: list[list[float]] = []
    free_hold_days = 0
    fee_label = "场内无锁定期"
    if atype == "OFF_FUND":
        try:
            name, bars = _fetch_off_fund_pingzhong(norm_code)
            source = "eastmoney-pingzhong"
        except Exception:
            # Fallback to paginated lsjz covering extra buffer before start_date
            name, bars = _fetch_off_fund_lsjz(norm_code, min(start_date - timedelta(days=20), date(2020, 1, 1)), end_date)
            source = "eastmoney-lsjz"
        fee_tiers, free_hold_days, fee_label = _fetch_off_fund_fee_schedule(norm_code, name)
    else:
        # Always pull broad window (at least from 2020-01-01) so cache serves arbitrary date adjustments
        broad_start = min(start_date - timedelta(days=20), date(2020, 1, 1))
        name, bars = _fetch_tencent_kline(norm_code, atype, broad_start, end_date)
        source = "tencent-qfq"

    if not bars:
        raise ValueError(f"未能获取到标的 {norm_code} 的历史净值/K线数据，请检查代码是否正确")

    market, confirm_days = infer_market_and_confirm(
        asset_type=atype,
        name=name,
        proxy_etf_code=norm_code if atype != "OFF_FUND" else "",
    )
    serializable = {
        "schema_version": _CACHE_SCHEMA_VERSION,
        "code": norm_code,
        "asset_type": atype,
        "name": name,
        "market": market,
        "confirm_days": confirm_days,
        "fee_tiers": fee_tiers,
        "free_hold_days": free_hold_days,
        "fee_label": fee_label,
        "source": source,
        "fetched_at": now_ts,
        "bars": [{"d": b.day.isoformat(), "u": b.unit_nav, "a": b.adj_nav, "p": b.pct_chg} for b in bars],
    }
    if cache_file is not None:
        try:
            cache_file.write_text(json.dumps(serializable, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    result = {**serializable, "bars": bars}
    with _CACHE_LOCK:
        _MEM_CACHE[cache_key] = (now_ts, result)
    return result


def fetch_many_series(
    items: list[tuple[str, str]],
    *,
    start_date: date,
    end_date: date,
) -> dict[tuple[str, str], dict]:
    """Fetch multiple asset historical series in parallel safely."""
    unique = list(dict.fromkeys((c.strip().upper(), (t or "OFF_FUND").strip().upper()) for c, t in items))
    if not unique:
        return {}
    if len(unique) == 1:
        c, t = unique[0]
        return {(c, t): fetch_historical_series(c, t, start_date=start_date, end_date=end_date)}

    out: dict[tuple[str, str], dict] = {}
    with ThreadPoolExecutor(max_workers=min(4, len(unique))) as ex:
        futs = {
            ex.submit(fetch_historical_series, c, t, start_date=start_date, end_date=end_date): (c, t)
            for c, t in unique
        }
        for fut, key in futs.items():
            out[key] = fut.result()
    return out
