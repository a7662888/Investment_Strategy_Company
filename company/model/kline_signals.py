# -*- coding: utf-8 -*-
"""K 線技術面佐證：日線＋週線（shadow，不改判定、不進排序）。

價值引擎的趨勢判定只看「收盤 vs 20／60 日均線」。看盤時常用的另一組線索——
均線排列、KD 低檔交叉、MACD、支撐、量能、止跌 K 棒、多週期是否同向——
系統原本沒有。本模組把這些線索算出來，**只作描述與佐證**：

- 不改 `decision`、不改 `rank_score`。專案紀律是 freeze-then-verify：
  2026-10-20 的回測（見 chip_flow 模組說明）顯示單純均線進出在 38 檔中
  37–38 檔落後買進持有，技術訊號是否真能改善進場時機，要先用
  `kline_backtest` 回測並累積每日紀錄驗證，通過後才考慮進規則。
- 資料只用已收盤的日 K（與判定同一份 Yahoo／官方收盤日線），不需要額外
  呼叫永豐：永豐 `kbars` 只提供 1 分 K、單次 30 天，且官方禁止盤中反覆查詢。
- 週線含「本週至今」未完成的那根，與一般看盤軟體相同；本模組只用 as_of
  以前的資料，不會偷看未來。

指標參數採台股看盤軟體常見預設：KD(9,3,3)、MACD(12,26,9)、MA 5/10/20。
"""
from __future__ import annotations

import math
from datetime import date

KD_PERIOD = 9
KD_LOW = 30.0
KD_HIGH = 70.0
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9
VOLUME_LOOKBACK = 20
VOLUME_SURGE = 1.5
SUPPORT_LOOKBACK = 20
BREAK_LOOKBACK = 60
CROSS_RECENT_DAILY = 5    # 日線：交叉發生在最近 5 根（約一週）內才算「剛出現」
CROSS_RECENT_WEEKLY = 2   # 週線：最近 2 根
KD_TOLERANCE = 0.5        # KD 差距小於 0.5 點視為貼合，不算交叉（避免數值雜訊）
MACD_TOLERANCE = 1e-4     # MACD 相對收盤的差距門檻，同上
MIN_BARS = MACD_SLOW + MACD_SIGNAL   # 35 根：MACD 訊號線至少有一根有效值
STRONG, WEAK = 2, -2


# ---------- 基礎 ----------
def _num(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def normalize(rows: list[dict]) -> list[dict]:
    """整理日 K：缺開高低時以收盤代替（官方收盤補上的那一根只有收盤）。"""
    out = []
    for row in rows or []:
        close = _num(row.get("close"))
        if close is None or close <= 0 or not row.get("date"):
            continue
        open_ = _num(row.get("open"))
        open_ = open_ if open_ is not None and open_ > 0 else close
        high = _num(row.get("high"))
        low = _num(row.get("low"))
        high = max(v for v in (high, open_, close) if v is not None and v > 0)
        low = min(v for v in (low, open_, close) if v is not None and v > 0)
        volume = _num(row.get("volume"))
        out.append({"date": str(row["date"]), "open": open_, "high": high, "low": low,
                    "close": close, "volume": volume if volume is not None and volume >= 0 else None})
    out.sort(key=lambda r: r["date"])
    return out


def to_weekly(rows: list[dict]) -> list[dict]:
    """日 K 合成週 K（ISO 週）。最後一根若本週未結束，就是本週至今。"""
    weeks: list[dict] = []
    key = None
    for row in rows:
        iso = date.fromisoformat(row["date"]).isocalendar()
        k = (iso[0], iso[1])
        if k != key:
            weeks.append({"date": row["date"], "open": row["open"], "high": row["high"],
                          "low": row["low"], "close": row["close"], "volume": row["volume"]})
            key = k
            continue
        w = weeks[-1]
        w["date"] = row["date"]
        w["high"] = max(w["high"], row["high"])
        w["low"] = min(w["low"], row["low"])
        w["close"] = row["close"]
        w["volume"] = (None if w["volume"] is None or row["volume"] is None
                       else w["volume"] + row["volume"])
    return weeks


def sma(values: list[float], n: int) -> float | None:
    return sum(values[-n:]) / n if len(values) >= n else None


def ema_series(values: list[float], n: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (n + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + alpha * (v - out[-1]))
    return out


def kd_series(rows: list[dict], n: int = KD_PERIOD) -> list[tuple[float, float]]:
    """台股慣用 KD：RSV=(C−最低)/(最高−最低)×100，K=⅔K前+⅓RSV，D=⅔D前+⅓K，起始 50。"""
    out = []
    k = d = 50.0
    for i in range(len(rows)):
        if i + 1 < n:
            out.append((k, d))
            continue
        window = rows[i + 1 - n:i + 1]
        lo = min(r["low"] for r in window)
        hi = max(r["high"] for r in window)
        rsv = 50.0 if hi == lo else (rows[i]["close"] - lo) / (hi - lo) * 100.0
        k = k * 2 / 3 + rsv / 3
        d = d * 2 / 3 + k / 3
        out.append((k, d))
    return out


def macd_series(closes: list[float]) -> tuple[list[float], list[float], list[float]]:
    fast, slow = ema_series(closes, MACD_FAST), ema_series(closes, MACD_SLOW)
    dif = [f - s for f, s in zip(fast, slow)]
    dea = ema_series(dif, MACD_SIGNAL)
    return dif, dea, [a - b for a, b in zip(dif, dea)]


def _recent_cross(a: list[float], b: list[float], up: bool, within: int, tol: float = 0.0) -> int | None:
    """回傳最近一次 a 上穿（或下穿）b 距今幾根；within 根內沒有則 None。

    穿越後的差距要超過 tol 才算，避免兩條線幾乎重疊時的數值雜訊被當成交叉；
    且穿越後到今天都要維持在同一側。
    """
    sign = 1 if up else -1
    if (a[-1] - b[-1]) * sign <= tol:
        return None
    for back in range(0, min(within, len(a) - 1)):
        i = len(a) - 1 - back
        if (a[i - 1] - b[i - 1]) * sign <= 0 < (a[i] - b[i]) * sign:
            return back
    return None


def _round(value, digits=2):
    return round(value, digits) if value is not None else None


# ---------- 單一週期 ----------
def timeframe_signals(rows: list[dict], *, use_volume: bool = True,
                      cross_within: int = CROSS_RECENT_DAILY) -> dict | None:
    """單一週期（日或週）的訊號。rows 需已 normalize，最後一根是最新。"""
    if len(rows) < MIN_BARS:
        return None
    closes = [r["close"] for r in rows]
    last, prev = rows[-1], rows[-2]
    close = last["close"]
    score = 0
    signals: list[str] = []

    # 均線排列
    ma5, ma10, ma20 = sma(closes, 5), sma(closes, 10), sma(closes, 20)
    if close > ma5 > ma10 > ma20:
        alignment, score = "多頭排列", score + 1
    elif close < ma5 < ma10 < ma20:
        alignment, score = "空頭排列", score - 1
    else:
        alignment = "均線糾結"
    signals.append(alignment)

    # KD
    kd = kd_series(rows)
    ks, ds = [x[0] for x in kd], [x[1] for x in kd]
    k, d = ks[-1], ds[-1]
    kd_state = None
    up = _recent_cross(ks, ds, True, cross_within, KD_TOLERANCE)
    down = _recent_cross(ks, ds, False, cross_within, KD_TOLERANCE)
    if up is not None and (down is None or up < down):
        i = len(ks) - 1 - up
        if min(ks[i - 1], ds[i - 1]) <= KD_LOW:
            kd_state, score = "KD 低檔黃金交叉", score + 1
        else:
            kd_state = "KD 黃金交叉"
    elif down is not None:
        i = len(ks) - 1 - down
        if max(ks[i - 1], ds[i - 1]) >= KD_HIGH:
            kd_state, score = "KD 高檔死亡交叉", score - 1
        else:
            kd_state = "KD 死亡交叉"
    elif k < 20:
        kd_state = "KD 低檔鈍化"
    elif k > 80:
        kd_state = "KD 高檔鈍化"
    if kd_state:
        signals.append(kd_state)

    # MACD
    dif, dea, hist = macd_series(closes)
    macd_state = None
    tol = close * MACD_TOLERANCE
    up = _recent_cross(dif, dea, True, cross_within, tol)
    down = _recent_cross(dif, dea, False, cross_within, tol)
    if up is not None and (down is None or up < down):
        macd_state, score = "MACD 黃金交叉", score + 1
    elif down is not None:
        macd_state, score = "MACD 死亡交叉", score - 1
    elif hist[-1] < -tol and hist[-1] > hist[-2] + tol > hist[-3] + 2 * tol:
        macd_state = "MACD 綠柱收斂"
    elif hist[-1] > tol and hist[-1] < hist[-2] - tol < hist[-3] - 2 * tol:
        macd_state = "MACD 紅柱縮短"
    if macd_state:
        signals.append(macd_state)

    # 量能（週線量能受未完成週影響，只看日線）
    volume_ratio = None
    volume_state = None
    if use_volume:
        vols = [r["volume"] for r in rows[-VOLUME_LOOKBACK - 1:-1] if r["volume"]]
        if last["volume"] and len(vols) >= VOLUME_LOOKBACK // 2:
            volume_ratio = last["volume"] / (sum(vols) / len(vols))
            if volume_ratio >= VOLUME_SURGE and close > prev["close"]:
                volume_state, score = "帶量上漲", score + 1
            elif volume_ratio >= VOLUME_SURGE and close < prev["close"]:
                volume_state, score = "帶量下跌", score - 1
            elif volume_ratio < 0.6:
                volume_state = "量縮"
        if volume_state:
            signals.append(volume_state)

    # 止跌 K 棒
    candle = None
    body = abs(close - last["open"])
    span = last["high"] - last["low"]
    lower_shadow = min(close, last["open"]) - last["low"]
    upper_shadow = last["high"] - max(close, last["open"])
    if (span > 0 and lower_shadow >= 2 * body and lower_shadow >= 0.6 * span
            and upper_shadow <= max(body, 0.15 * span)):
        candle = "長下影線"
    elif (prev["close"] < prev["open"] and close > last["open"]
          and last["open"] <= prev["close"] and close >= prev["open"]):
        candle = "多頭吞噬"
    if candle:
        signals.append(candle)
        score += 1

    # 支撐：近 20 根最低點；跌破前 60 根最低點代表破底
    support = min(r["low"] for r in rows[-SUPPORT_LOOKBACK:])
    prior_low = min(r["low"] for r in rows[-BREAK_LOOKBACK - 1:-1])
    broke_low = close < prior_low
    if broke_low:
        signals.append("收盤跌破前低")
        score -= 1

    direction = "轉強" if score >= STRONG else ("偏弱" if score <= WEAK else "中性")
    return {
        "as_of": last["date"], "direction": direction, "score": score,
        "signals": signals, "alignment": alignment,
        "ma5": _round(ma5), "ma10": _round(ma10), "ma20": _round(ma20),
        "k": _round(k, 1), "d": _round(d, 1),
        "dif": _round(dif[-1], 3), "macd_signal": _round(dea[-1], 3), "macd_hist": _round(hist[-1], 3),
        "volume_ratio": _round(volume_ratio), "support": _round(support),
        "support_gap_pct": _round((close / support - 1) * 100) if support else None,
        "broke_prior_low": broke_low,
    }


# ---------- 多週期 ----------
def agreement(daily: dict | None, weekly: dict | None) -> str:
    if not daily or not weekly:
        return "資料不足"
    if daily["direction"] == weekly["direction"] == "轉強":
        return "日週同步轉強"
    if daily["direction"] == weekly["direction"] == "偏弱":
        return "日週同步偏弱"
    if daily["direction"] == "轉強":
        return "日線轉強、週線未跟上"
    if daily["direction"] == "偏弱" and weekly["direction"] == "轉強":
        return "週線偏多、日線拉回"
    return "方向不明"


def analyze(rows: list[dict]) -> dict | None:
    """日線＋週線佐證。rows 為已收盤日 K（date/open/high/low/close/volume）。"""
    daily_rows = normalize(rows)
    daily = timeframe_signals(daily_rows)
    if daily is None:
        return None
    weekly = timeframe_signals(to_weekly(daily_rows), use_volume=False, cross_within=CROSS_RECENT_WEEKLY)
    return {
        "as_of": daily["as_of"], "daily": daily, "weekly": weekly,
        "agreement": agreement(daily, weekly), "validated": False,
    }


def entry_hint(decision: str | None, kline: dict | None) -> str | None:
    """把技術面翻成對現有判定的一句描述。只描述、不改判定，也不建議多等或提早買：

    2026-12-14 母池 200 檔、2,452 次「跌破 MA20 與 MA60」事件回測（kline_backtest）
    顯示，等 KD、MACD、日線轉強或日週同步轉強再買，平均都沒有勝過事件當天就買
    （差 −0.0 到 −5.9 個百分點）。所以提示只說明 K 線現況。
    """
    if not kline:
        return None
    agree = kline.get("agreement")
    daily = kline.get("daily") or {}
    if decision == "等待止跌":
        if agree == "日週同步轉強":
            return "日線和週線同時出現轉強訊號"
        if agree == "日線轉強、週線未跟上":
            return "日線轉強，週線還沒跟上"
        if agree == "日週同步偏弱" or daily.get("broke_prior_low"):
            return "日線和週線都還偏弱"
        return None
    if decision == "可分批研究":
        if agree == "日週同步偏弱":
            return "在買進區，但日週技術面同步偏弱"
        if daily.get("broke_prior_low"):
            return "在買進區，但收盤跌破前低"
    return None
