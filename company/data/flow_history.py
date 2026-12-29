# -*- coding: utf-8 -*-
"""K 線圖下方的法人買賣超歷史（外資、投信），以及加權指數日線。只供圖表，不進任何判定。

來源：FinMind（整理自證交所、櫃買中心）。使用者打開圖才查一次並快取；
查詢失敗或本程序的每小時額度用完時，個股退回私有庫已存的近 20–30 日法人資料。
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from collections import deque
from datetime import date, timedelta
from pathlib import Path
from threading import Lock

from company.data.chip_sources import get, num

API = "https://api.finmindtrade.com/api/v4/data"
INDEX = "TAIEX"
SYMBOL = re.compile(r"[0-9]{4,6}[A-Z]?(\.(TW|TWO))?|TAIEX")
YEARS = 2.1                 # 週線圖約兩年
HOURLY_LIMIT = 200          # 匿名額度每小時 300，留一些給其他用途
FRESH, RETRY = 1200, 300
ROOT = Path(__file__).resolve().parents[2]
_lock = Lock()
_cache: dict[str, tuple[float, object]] = {}
_reads: deque = deque()


class Busy(RuntimeError):
    pass


def _query(**params) -> list[dict]:
    now = time.monotonic()
    while _reads and now - _reads[0] > 3600:
        _reads.popleft()
    if len(_reads) >= HOURLY_LIMIT:
        raise Busy("hourly limit")
    _reads.append(now)
    payload = json.loads(get(f"{API}?{urllib.parse.urlencode(params)}", timeout=15, tries=1))
    return payload.get("data") or []


def _cached(key: str, producer):
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() < hit[0]:
            return hit[1]
        try:
            value, ttl = producer(), FRESH
        except Exception:  # noqa: BLE001 - 圖表輔助資料；失敗時沿用舊值或回空
            value, ttl = (hit[1] if hit else None), RETRY
        if len(_cache) > 300:
            _cache.clear()
        _cache[key] = (time.monotonic() + ttl, value)
        return value


def parse_flows(rows: list[dict]) -> list[dict]:
    """外資不含外資自營商，與網站其他地方同一口徑。"""
    days: dict[str, dict] = {}
    keys = {"Foreign_Investor": "foreign", "Investment_Trust": "trust"}
    for r in rows:
        key, buy, sell = keys.get(r.get("name")), num(r.get("buy")), num(r.get("sell"))
        if key and r.get("date") and buy is not None and sell is not None:
            days.setdefault(r["date"], {})[key] = int(buy - sell)
    return [{"date": d, "foreign": v.get("foreign"), "trust": v.get("trust")} for d, v in sorted(days.items())]


def stored_flows(code: str) -> list[dict]:
    from company.model.durable_document import load_document

    doc, _ = load_document(ROOT / "data" / "chip_history.json", "market/chip_history.json")
    return [{"date": d, "foreign": v[code][0], "trust": v[code][1]}
            for d, v in sorted(((doc or {}).get("days") or {}).items()) if code in v]


def flows(symbol: str, today: date | None = None) -> dict:
    text = str(symbol or "").strip().upper()
    if not SYMBOL.fullmatch(text):
        raise ValueError("請輸入台股代號")
    code = text.split(".")[0]
    start = ((today or date.today()) - timedelta(days=round(365 * YEARS))).isoformat()
    index = code == INDEX

    def read():
        params = ({"dataset": "TaiwanStockTotalInstitutionalInvestors"} if index else
                  {"dataset": "TaiwanStockInstitutionalInvestorsBuySell", "data_id": code})
        rows = parse_flows(_query(**params, start_date=start))
        if not rows:
            raise ValueError("empty")
        return rows

    rows, source = _cached(f"flow:{code}", read), "FinMind（整理自證交所、櫃買中心）"
    if not rows and not index:
        rows, source = _cached(f"stored:{code}", lambda: stored_flows(code)) or [], "本站每日保存的近月資料（完整歷史暫時讀不到）"
    return {"symbol": text, "unit": "twd" if index else "shares", "source": source, "rows": rows or []}


def index_rows(live=None) -> list[dict]:
    """加權指數日線，成交量欄放成交金額（元）。live 為盤中或較新的那幾根（Yahoo）。"""
    def read():
        start = (date.today() - timedelta(days=365 * 3)).isoformat()
        out = [{"date": r["date"], "open": r["open"], "high": r["max"], "low": r["min"], "close": r["close"],
                "volume": int(r.get("Trading_money") or 0) or None}
               for r in _query(dataset="TaiwanStockPrice", data_id=INDEX, start_date=start) if num(r.get("close"))]
        if len(out) < 60:
            raise ValueError("short index history")
        return out

    rows = list(_cached("index", read) or [])
    try:
        newer = [{**{k: r[k] for k in ("date", "open", "high", "low", "close")}, "volume": None}
                 for r in (live() if live else []) if not rows or r["date"] > rows[-1]["date"]]
    except Exception:  # noqa: BLE001
        newer = []
    return rows + newer
