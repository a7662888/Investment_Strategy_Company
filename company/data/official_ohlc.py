# -*- coding: utf-8 -*-
"""用證交所官方日成交補 Yahoo 日線的近日缺口（只供 K 線圖與燈號，不改策略輸入）。

實例 2026-12-22：Yahoo 對 0050 等 ETF 的 12/21、12/22 回空值，K 線停在 12/18，
技術面因此變灰燈。只在近期確實缺交易日時才查，逐檔逐月快取；查不到就維持原資料。
目前只涵蓋上市（.TW）。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from threading import Lock

from company.data.chip_sources import _roc, get, num

URL = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date={month}01&stockNo={code}&response=json"
LOOKBACK_DAYS = 14
SPACING_SECONDS = 1.0          # 證交所會封鎖短時間大量請求
_lock = Lock()
_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_last = 0.0


def parse_stock_day(payload: dict) -> list[dict]:
    if payload.get("stat") != "OK":
        return []
    fields = payload.get("fields") or []
    cols = {k: fields.index(v) for k, v in {"date": "日期", "volume": "成交股數", "open": "開盤價",
                                            "high": "最高價", "low": "最低價", "close": "收盤價"}.items()}
    out = []
    for r in payload.get("data") or []:
        row = {k: num(r[i]) for k, i in cols.items() if k != "date"}
        day = _roc(r[cols["date"]])
        if day and all(row[k] and row[k] > 0 for k in ("open", "high", "low", "close")):
            out.append({"date": day, **row, "volume": int(row["volume"] or 0)})
    return out


def _month(code: str, month: str) -> list[dict]:
    global _last
    with _lock:
        hit = _cache.get((code, month))
        if hit and time.monotonic() < hit[0]:
            return hit[1]
        time.sleep(max(0.0, _last + SPACING_SECONDS - time.monotonic()))
        try:
            rows = parse_stock_day(json.loads(get(URL.format(month=month, code=code), timeout=6, tries=1)))
        except Exception:  # noqa: BLE001 - 補洞失敗維持原本日線
            rows = []
        _last = time.monotonic()
        _cache[(code, month)] = (_last + (3600 if rows else 300), rows)
        return rows


def missing_sessions(rows: list[dict], now: datetime, is_trading_day) -> list[str]:
    """最近兩週內、已收盤（14:30 後才算當天）卻不在日線裡的交易日。"""
    if not rows:
        return []
    have, first = {r["date"] for r in rows}, rows[0]["date"]
    start = 0 if (now.hour, now.minute) >= (14, 30) else 1
    days = [now - timedelta(days=i) for i in range(start, LOOKBACK_DAYS)]
    return sorted(d.date().isoformat() for d in days
                  if d.date().isoformat() > first and d.date().isoformat() not in have and is_trading_day(d))


def fill_recent(symbol: str, rows: list[dict], now: datetime) -> list[dict]:
    from company.data.market_calendar import is_trading_day

    if not symbol.endswith(".TW"):
        return rows
    missing = missing_sessions(rows, now, is_trading_day)
    if not missing:
        return rows
    code = symbol[:-3]
    found = [r for month in sorted({d[:7].replace("-", "") for d in missing}) for r in _month(code, month)
             if r["date"] in missing]
    return sorted([*rows, *({**r, "symbol": symbol} for r in found)], key=lambda r: r["date"]) if found else rows
