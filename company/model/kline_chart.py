# -*- coding: utf-8 -*-
"""個股 K 線圖資料：日線與週線的 K 棒、均線、成交量、KD、MACD。

只負責把日 K 整理成畫圖用的陣列，不做任何買賣判定，也不進排序。
指標算法與 `kline_signals` 共用（台股慣用 KD(9,3,3)、MACD(12,26,9)），
所以圖上看到的 KD、MACD 與卡片上的「K 線」描述是同一組數字。

指標先用完整歷史算，再切最後 N 根，避免切片後重新起算造成前段失真。
暖身期不足的值回傳 None，前端會留白而不是畫錯的線。
"""
from __future__ import annotations

from . import trend_view
from .kline_signals import (
    KD_PERIOD,
    MACD_SLOW,
    agreement,
    kd_series,
    macd_series,
    normalize,
    timeframe_signals,
    to_weekly,
    CROSS_RECENT_DAILY,
    CROSS_RECENT_WEEKLY,
)

MA_WINDOWS = (5, 20, 60)
LONG_MA = (120, 240)  # 半年線、年線：只有日線需要，當長線關卡看
DAILY_BARS = 120   # 約半年日線
WEEKLY_BARS = 104  # 約兩年週線


def rolling_mean(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = []
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        out.append(total / n if i + 1 >= n else None)
    return out


def _round(value, digits: int = 4):
    return None if value is None else round(float(value), digits)


def series(rows: list[dict], bars: int, *, weekly: bool = False) -> dict:
    """rows 為已 normalize 的日 K；weekly=True 時先合成週 K。"""
    data = to_weekly(rows) if weekly else list(rows)
    if not data:
        return {"bars": 0}
    closes = [r["close"] for r in data]
    windows = MA_WINDOWS if weekly else MA_WINDOWS + LONG_MA
    mas = {n: rolling_mean(closes, n) for n in windows}
    kd = kd_series(data)
    dif, dea, hist = macd_series(closes)
    start = max(0, len(data) - bars)
    out = {
        "bars": len(data) - start,
        "date": [], "open": [], "high": [], "low": [], "close": [], "volume": [],
        "k": [], "d": [], "dif": [], "dea": [], "hist": [],
        **{f"ma{n}": [] for n in windows},
    }
    for i in range(start, len(data)):
        row = data[i]
        out["date"].append(row["date"])
        for key in ("open", "high", "low", "close"):
            out[key].append(_round(row[key]))
        out["volume"].append(None if row["volume"] is None else int(row["volume"]))
        for n in windows:
            out[f"ma{n}"].append(_round(mas[n][i]))
        warm_kd = i + 1 >= KD_PERIOD
        out["k"].append(_round(kd[i][0], 2) if warm_kd else None)
        out["d"].append(_round(kd[i][1], 2) if warm_kd else None)
        warm_macd = i + 1 >= MACD_SLOW
        out["dif"].append(_round(dif[i]) if warm_macd else None)
        out["dea"].append(_round(dea[i]) if warm_macd else None)
        out["hist"].append(_round(hist[i]) if warm_macd else None)
    sig = timeframe_signals(data, use_volume=not weekly,
                            cross_within=CROSS_RECENT_WEEKLY if weekly else CROSS_RECENT_DAILY)
    out["summary"] = None if sig is None else {
        "direction": sig.get("direction"),
        "score": sig.get("score"),
        "signals": sig.get("signals") or [],
        "alignment": sig.get("alignment"),
    }
    return out


def build_chart(raw_rows: list[dict], *, today: str | None = None,
                daily_bars: int = DAILY_BARS, weekly_bars: int = WEEKLY_BARS) -> dict:
    """回傳 {as_of, last_bar_partial, daily, weekly, agreement}。

    today（台北日期字串）有給、且最後一根就是今天時，標記 last_bar_partial：
    那根可能是盤中暫定價，收盤後才定案；週線最後一根本來就是本週至今。
    """
    rows = normalize(raw_rows)
    if not rows:
        return {"as_of": None, "last_bar_partial": False, "daily": {"bars": 0}, "weekly": {"bars": 0}}
    daily = series(rows, daily_bars)
    weekly = series(rows, weekly_bars, weekly=True)
    return {
        "as_of": rows[-1]["date"],
        "last_bar_partial": bool(today and rows[-1]["date"] == today),
        "daily": daily,
        "weekly": weekly,
        "trend": trend_view.build(rows),
        # 日週一致性：與卡片上「K 線」描述同一套規則，只作技術面參考。
        "agreement": agreement(daily.get("summary"), weekly.get("summary")),
    }
