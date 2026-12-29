"""Public, frozen inputs for the offline 77 study. No app database, credentials or trading APIs."""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date
from html import unescape
from pathlib import Path

from backend.app.funds.history import (
    _NAME_RE, _TREND_RE, _http_get_text, _ts_ms_to_shanghai_date, _fetch_tencent_kline,
)

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "reports/discipline_77"
CACHE = OUT / "snapshot"
CUTOFF = date(2026, 12, 25)
START = date(2016, 11, 1)
# One share class per product. Discretionary coverage by theme, not a popularity ranking.
FUND_GROUPS = {
    "宽基红利": "005658 001549 004348 004744 004195 004742 005125 005562",
    "科技军工": "007301 008586 007818 001630 004753 005693 012620 020973 018344",
    "制造能源": "009068 011103 002984 005064 005627 004855",
    "医药消费": "001551 006757 001632 012414 010770 012738",
    "金融周期": "004070 001595 004643 004433 008280 008190",
    "主动管理": "003096 004813 002697 005969 003299 005928 004815 018125",
    "跨境": "006328 005659 006075 008971 013403",
    "黄金": "000217",
}
STOCK_GROUPS = {
    "科技": "002230.SZ 002415.SZ 600570.SH 002475.SZ 300033.SZ",
    "制造": "002594.SZ 300750.SZ 300124.SZ 002050.SZ 601689.SH 601012.SH",
    "消费": "600519.SH 000858.SZ 000333.SZ 600887.SH",
    "医药": "600276.SH 000538.SZ 300760.SZ",
    "金融": "600036.SH 601318.SH 600030.SH 601398.SH",
    "资源公用": "601899.SH 601088.SH 600900.SH 601857.SH",
}
FUNDS = {c: g for g, codes in FUND_GROUPS.items() for c in codes.split()}
STOCKS = {c: g for g, codes in STOCK_GROUPS.items() for c in codes.split()}
ORIGINAL = {"020973": 4000, "013403": 2000, "012620": 2000}
CALENDAR = "000300.SH"


def fund(code):
    url = f"https://fund.eastmoney.com/pingzhongdata/{code}.js"
    body = _http_get_text(url, headers={"Referer": "https://fund.eastmoney.com/"})
    if not re.search(r'fS_code\s*=\s*"' + code + '"', body):
        raise ValueError("incorrect code")
    name = _NAME_RE.search(body)[1]
    rows = []
    for pt in json.loads(_TREND_RE.search(body)[1]):
        day = _ts_ms_to_shanghai_date(pt["x"])
        if START <= day <= CUTOFF:
            rows.append([str(day), float(pt["y"]), pt.get("equityReturn"), pt.get("unitMoney")])
    fee_url = f"https://fundf10.eastmoney.com/jjfl_{code}.html"
    raw = _http_get_text(fee_url)
    page = " ".join(unescape(re.sub("<[^>]+>", " ", raw)).split())
    fee = page.split("适用期限 赎回费率")[-1].split("友情提示")[0].split("注：")[0].strip()
    if len(fee) > 210:
        fee = "待核对"
    return dict(name=name, rows=rows, urls=[url, fee_url], fees=fee)


def stock(code):
    # Tencent caps single responses. Request overlapping 2-year blocks and check consistency.
    prices = {}
    for year in range(2017, 2027, 2):
        name, bars = _fetch_tencent_kline(
            code, "A_STOCK", date(year - 1, 12, 1), min(date(year + 1, 12, 31), CUTOFF)
        )
        if len(bars) >= 640:
            raise ValueError(f"truncated {year}")
        if prices and not any(str(b.day) in prices for b in bars):
            raise ValueError(f"no overlap {year}")
        for b in bars:
            d = str(b.day)
            if d in prices and prices[d] != b.unit_nav:
                raise ValueError(f"inconsistent adjusted prices {d}")
            prices[d] = b.unit_nav
    return dict(name=name, rows=[[d, p] for d, p in sorted(prices.items())],
                urls=["https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"], fees="场内情景")


def frozen(code):
    return json.loads((CACHE / f"{code}.json").read_text(encoding="utf-8"))


def fingerprint(code):
    return hashlib.sha256((CACHE / f"{code}.json").read_bytes()).hexdigest()


def main():
    CACHE.mkdir(parents=True, exist_ok=True)
    failed = []
    for code in [CALENDAR, *FUNDS, *STOCKS]:
        path = CACHE / f"{code}.json"
        if path.exists():
            continue
        try:
            info = fund(code) if code in FUNDS else stock(code)
            rows = info["rows"]
            if not rows or rows[-1][0] < "2026-12-21":
                raise ValueError("stale or empty")
            info.update(code=code, fetched=time.time(), as_of=str(CUTOFF))
            path.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
            print(code, info["name"], len(rows), rows[0][0], rows[-1][0], info["fees"], flush=True)
        except (RuntimeError, ValueError, TypeError, KeyError) as exc:
            print("FAIL", code, str(exc)[:180], flush=True)
            failed.append(code)
        time.sleep(0.14)
    if failed:
        raise SystemExit("missing: " + ", ".join(failed))


if __name__ == "__main__":
    main()
