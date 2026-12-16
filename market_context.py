"""Public, fixed-source closing data only. No portfolio or request parameters."""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Lock

from company.data.chip_sources import get, num, _roc

_SOURCES = {
    "fx": "https://www.cbc.gov.tw/tw/lp-645-1.html",
    "market": "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json",
    "TW": "https://www.twse.com.tw/rwd/zh/fund/T86?response=json&selectType=ALLBUT0999",
    "TWO_OPEN": "https://www.tpex.org.tw/openapi/v1/tpex_3insti_daily_trading",
    "TWO": "https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&response=json",
}
_lock = Lock()
_cache = {}
_until = 0


def parse(kind, raw):
    if kind == "fx":
        pairs = re.findall(r'<span>(\d{4}/\d\d/\d\d)</span></td>\s*<td data-th="NTD/USD"><span>([\d.]+)</span>', raw.decode())
        rates = sorted({d.replace("/", "-"): float(v) for d, v in pairs}.items(), reverse=True)
        return {"date": rates[0][0], "rate": rates[0][1], "previous": rates[1][1],
                "base": rates[5][1], "since": rates[5][0]}
    p = json.loads(raw)
    if kind == "TWO_OPEN":
        col = "Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference"
        dates = {_roc(row["Date"]) for row in p}
        if len(dates) != 1 or None in dates:
            raise ValueError("TPEx mixed or missing dates")
        trust_col = next((k for k in p[0] if "trust" in k.lower() and "difference" in k.lower()), None)
        return {"date": dates.pop(), "trust": {row["SecuritiesCompanyCode"].strip(): num(row.get(trust_col)) for row in p}, "shares": {row["SecuritiesCompanyCode"].strip(): num(row[col]) for row in p}}
    if kind == "TWO":
        table = p["tables"][0]
        date = _roc(table["date"])
        if not date or table["fields"][4] != "買賣超股數":
            raise ValueError("TPEx format")
        rows, col = table["data"], 4
        ti = 13 if len(table["fields"])>13 and table["fields"][13]=="買賣超股數" else None
    else:
        date = datetime.strptime(p["date"], "%Y%m%d").date().isoformat()
        rows = p["data"]
        if kind == "market":
            col = p["fields"].index("買賣差額")
            return {"date": date, "net": next(num(r[col]) for r in rows if r[0] == "外資及陸資(不含外資自營商)")}
        col = p["fields"].index("外陸資買賣超股數(不含外資自營商)")
        ti = p["fields"].index("投信買賣超股數") if "投信買賣超股數" in p["fields"] else None
    trust = {r[0].strip(): num(r[ti]) for r in rows if ti is not None and len(r)>ti}
    return {"date": date, "trust": trust, "shares": {r[0].strip(): num(r[col]) for r in rows}}


def _load(kind):
    try:
        return parse(kind, get(_SOURCES[kind], timeout=5, tries=1))
    except (OSError, ValueError, KeyError, IndexError, TypeError, StopIteration):
        return None


def snapshot():
    global _cache, _until
    with _lock:
        if time.monotonic() >= _until:
            with ThreadPoolExecutor(max_workers=len(_SOURCES)) as pool:
                _cache = dict(zip(_SOURCES, pool.map(_load, _SOURCES)))
            alternative = _cache.pop("TWO_OPEN")
            boards = [b for b in (_cache["TWO"], alternative) if b and b.get("shares")]
            _cache["TWO"] = max(boards, key=lambda b:b["date"], default=None)
            _until = time.monotonic() + (600 if all(_cache.values()) else 120)
        return _cache
