"""Collect additional public data for fees/availability, intraday proxy tests and stock unit constraints."""
from __future__ import annotations

from datetime import date
import json
import time

from backend.app.funds.history import _fetch_tencent_kline, _http_get_text
from .sources import FUNDS, STOCKS, ORIGINAL, CACHE, CUTOFF, frozen

PROXY = {"020973": "sz159530", "012620": "sz159852", "013403": "sh513180", "018344": "sh562500"}
MORE = {
    "005658": "sh510330", "001549": "sh510050", "004348": "sh510500", "004744": "sz159915",
    "004742": "sz159901", "007301": "sh512480", "008586": "sh515070", "007818": "sh515880",
    "001630": "sz159998", "004753": "sh512980", "005693": "sh512680", "009068": "sz159806",
    "011103": "sz159857", "006757": "sh512290", "001632": "sz159736", "004070": "sh512900",
    "001595": "sh515290", "004643": "sh512200", "004433": "sh512400", "008280": "sh515220",
    "008190": "sh515210", "000217": "sh518880",
}
CHECK = [*ORIGINAL, "018125", "018344", *(c for c, g in FUNDS.items() if g == "跨境" and c not in ORIGINAL)]


def status(code):
    out = {}
    page = 1
    # The public F10 endpoint can cap a page at 20 even if a larger page size is requested.
    while True:
        url = (f"https://api.fund.eastmoney.com/f10/lsjz?fundCode={code}&pageIndex={page}"
               f"&pageSize=20&startDate=2021-01-01&endDate={CUTOFF}")
        obj = json.loads(_http_get_text(url, headers={"Referer": f"https://fundf10.eastmoney.com/jjlsjz_{code}.html"}))
        rows = (obj["Data"] or {}).get("LSJZList")
        if not rows or obj["PageIndex"] != page:
            raise ValueError(f"no rows on page {page}")
        for r in rows:
            if r["FSRQ"] in out:
                raise ValueError("duplicate status")
            out[r["FSRQ"]] = [r["SGZT"], r["SHZT"], float(r["DWJZ"])]
        if len(out) == obj["TotalCount"]:
            break
        page += 1
        time.sleep(0.35)
    return out


def daily(symbol):
    # The broad-window Tencent forward adjustment subtracts historical dividends and may
    # distort returns, especially in high yield names. Use multiplicative Sina factors.
    from akshare import stock_zh_a_daily
    levels = stock_zh_a_daily(symbol, start_date="20201201", end_date="20261225", adjust="")
    factors = stock_zh_a_daily(symbol, adjust="qfq-factor")
    fac = sorted((str(x.date)[:10], float(x.qfq_factor)) for x in factors.itertuples())
    out = {}
    for row in levels.itertuples():
        d = str(row.date)[:10]
        if d <= str(CUTOFF):
            factor = next(v for date_key, v in reversed(fac) if date_key <= d)
            out[d] = [float(row.close), factor]
    if str(CUTOFF) not in out:
        raise ValueError("missing last date")
    return out


def intraday(symbol, scale):
    url = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
           f"?symbol={symbol}&scale={scale}&ma=no&datalen=1970")
    prices = json.loads(_http_get_text(url))
    return {p["day"][:16]: float(p["close"]) for p in prices if p["day"][:10] <= str(CUTOFF)}


def etf_adjustments():
    """Detect ETF split & ex-dividend corporate actions by comparing raw Sina 15:00 vs Tencent adjusted daily bars."""
    all_etf = {**PROXY, **MORE}
    out = {}
    for code, sym in all_etf.items():
        tx_code = f"{sym[2:]}.{sym[:2].upper()}"
        _, tbars = _fetch_tencent_kline(tx_code, "ETF", date(2024, 12, 20), CUTOFF)
        raw60 = frozen(f"{code}_60m")
        tmap = {b.day: b for b in tbars}
        days_common = sorted(d for d in tmap if f"{d} 15:00" in raw60)
        evs = {}
        for d0, d1 in zip(days_common, days_common[1:]):
            r_raw = raw60[f"{d1} 15:00"] / raw60[f"{d0} 15:00"]
            r_adj = tmap[d1].adj_nav / tmap[d0].adj_nav
            ratio = r_raw / r_adj
            if abs(ratio - 1.0) > 0.008:
                evs[str(d1)] = round(ratio, 6)
        if evs:
            out[code] = evs
        time.sleep(0.12)
    return out


def main():
    tasks = []
    tasks += [(f"{c}_raw", daily, [c[-2:].lower() + c[:6]]) for c in STOCKS]
    for c, sym in PROXY.items():
        tasks.extend([(f"{c}_60m", intraday, [sym, 60]), (f"{c}_5m", intraday, [sym, 5]),
                      (f"{c}_30m", intraday, [sym, 30])])
    tasks += [(f"{c}_60m", intraday, [sym, 60]) for c, sym in MORE.items()]
    tasks += [(f"{c}_status", status, [c]) for c in CHECK]
    failed = []
    for key, f, args in tasks:
        path = CACHE / f"{key}.json"
        if path.exists():
            continue
        try:
            time.sleep(.5)
            data = f(*args)
            if f == status:
                for d, v, *_ in frozen(args[0])["rows"]:
                    if d >= "2021-01-01" and (d not in data or data[d][-1] != v):
                        raise ValueError(f"NAV mismatch: {d}")
            print(key, len(data), min(data), max(data), flush=True)
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            print(key, "failed", str(exc)[:120], flush=True)
            failed.append(key)
    adj_path = CACHE / "etf_adj.json"
    if not adj_path.exists():
        try:
            adj_data = etf_adjustments()
            adj_path.write_text(json.dumps(adj_data, ensure_ascii=False, indent=2), encoding="utf-8")
            print("etf_adj", len(adj_data), flush=True)
        except Exception as exc:
            print("etf_adj failed", str(exc)[:120], flush=True)
            failed.append("etf_adj")
    if failed:
        raise SystemExit("missing: " + ", ".join(failed))


if __name__ == "__main__":
    main()
