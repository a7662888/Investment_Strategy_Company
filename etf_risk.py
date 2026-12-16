"""Read-only, matched ETF market returns. No account, order or cost data."""
from datetime import datetime, timedelta
from math import isfinite, sqrt
import re
from statistics import mean, stdev
from threading import BoundedSemaphore, Lock
from collections import deque
from time import monotonic
from zoneinfo import ZoneInfo

import etf_research as research

TZ = ZoneInfo("Asia/Taipei")
_slots = BoundedSemaphore(4)
_lock = Lock()
_reads = deque()


def allow_read():
    # Bound new upstream calls per process, including repeated failures.
    with _lock:
        now = monotonic()
        while _reads and now - _reads[0] >= 60:
            _reads.popleft()
        if len(_reads) >= 60:
            return False
        _reads.append(now)
        return True


def prices(payload, symbol, cutoff):
    item = payload["chart"]["result"][0]
    meta = item["meta"]
    if meta["symbol"] != symbol or meta["currency"] != "TWD":
        raise ValueError("行情代號或幣別不符")
    values = item["indicators"]["adjclose"][0]["adjclose"]
    out = {}
    for t, v in zip(item["timestamp"], values, strict=True):
        day = datetime.fromtimestamp(t, TZ).date()
        if day <= cutoff and v is not None and isfinite(v) and v > 0:
            out[day] = v
    return out


def metrics(xs):
    returns = [b/a-1 for a, b in zip(xs, xs[1:])]
    high, drawdown = xs[0], 0
    for x in xs:
        high = max(high, x)
        drawdown = min(drawdown, x/high-1)
    vol = stdev(returns)
    downside = sqrt(mean(min(0, r)**2 for r in returns))
    def ratio(den):
        return round(mean(returns)*sqrt(252)/den, 3) if den > 1e-12 else None
    return dict(total=round((xs[-1]/xs[0]-1)*100, 4), drawdown=round(drawdown*100, 3),
                volatility=round(vol*sqrt(252)*100, 3), sharpe=ratio(vol), sortino=ratio(downside))


def compare(left, right):
    dates = sorted(left.keys() & right.keys())
    if not dates:
        raise ValueError("無共同交易日")
    end = dates[-1]
    def window(days):
        if len(days) < 200 or any((b-a).days > 15 for a,b in zip(days,days[1:])):
            return None
        paths = [[series[d] for d in days] for series in (left, right)]
        if any(abs(y/x-1) > .25 for path in paths for x,y in zip(path,path[1:])):
            return None
        return dict(start=str(days[0]), end=str(days[-1]), n=len(days)-1,
                    funds=[metrics(xs) for xs in paths])
    periods, years = {}, []
    for n in (1, 3, 5):
        target = end - timedelta(days=round(365.25*n))
        days = [d for d in dates if d >= target]
        if (days[0]-target).days <= 12 and len(days) >= 210*n:
            w = window(days)
            if w:
                periods[str(n)] = w
    for year in range(dates[0].year+1, end.year):
        prior = [d for d in dates if d.year == year-1]
        current = [d for d in dates if d.year == year]
        if not prior or not current or any(d.month != 12 or d.day < 22 for d in (prior[-1],current[-1])):
            continue
        w = window([prior[-1]]+current)
        if w:
            years.append(w)
    return dict(as_of=str(end), periods=periods, years=years,
                latest=[str(max(left)),str(max(right))])


def report(raw, fetch):
    codes = raw.split(",")
    if len(codes) != 2 or len(set(codes)) != 2 or not all(re.fullmatch(r"[0-9]{4,6}[A-Z]?", c) for c in codes):
        raise ValueError("請選兩檔不同的 ETF")
    if not _slots.acquire(blocking=False):
        return {"error": "研究查詢忙碌中"}
    try:
        catalog = research.cached("risk:universe", 900, lambda: {
            r["code"]: r["quote_symbol"] for r in research.catalog()["rows"]})
        if any(c not in catalog for c in codes):
            raise ValueError("僅接受已收錄的 ETF")
        now = datetime.now(TZ)
        cutoff = now.date() - timedelta(days=int(now.hour < 15))
        def history(code):
            symbol = catalog[code]
            if symbol not in (code+".TW", code+".TWO"):
                raise ValueError("資料來源不支援")
            def read():
                if not allow_read():
                    raise ValueError("研究查詢忙碌中，請稍後重試")
                try:
                    data = fetch("https://query1.finance.yahoo.com/v8/finance/chart/"+symbol+
                                 "?range=10y&interval=1d&events=div%2Csplits&includeAdjustedClose=true",
                                 timeout=10, retries=0)
                    return prices(data, symbol, cutoff)
                except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError, OverflowError):
                    return {}
            return research.cached(f"risk:{symbol}:{cutoff}", 900, read)
        return dict(codes=codes, **compare(*map(history, codes)))
    finally:
        _slots.release()
