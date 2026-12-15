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
    if kind == "TWO":
        table = p["tables"][0]
        date = _roc(table["date"])
        if not date or table["fields"][4] != "買賣超股數":
            raise ValueError("TPEx format")
        rows, col = table["data"], 4
    else:
        date = datetime.strptime(p["date"], "%Y%m%d").date().isoformat()
        rows = p["data"]
        if kind == "market":
            col = p["fields"].index("買賣差額")
            return {"date": date, "net": next(num(r[col]) for r in rows if r[0] == "外資及陸資(不含外資自營商)")}
        col = p["fields"].index("外陸資買賣超股數(不含外資自營商)")
    return {"date": date, "shares": {r[0].strip(): num(r[col]) for r in rows}}


def _load(kind):
    try:
        return parse(kind, get(_SOURCES[kind], timeout=5, tries=1))
    except (OSError, ValueError, KeyError, IndexError, TypeError, StopIteration):
        return None


def snapshot():
    global _cache, _until
    with _lock:
        if time.monotonic() >= _until:
            with ThreadPoolExecutor(max_workers=4) as pool:
                _cache = dict(zip(_SOURCES, pool.map(_load, _SOURCES)))
            _until = time.monotonic() + (600 if all(_cache.values()) else 120)
        return _cache
