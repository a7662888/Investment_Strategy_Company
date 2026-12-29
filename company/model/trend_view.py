# -*- coding: utf-8 -*-
"""短、中、長線趨勢與長線支撐的白話整理（只供 K 線圖說明，不改判定、不進排序）。

趨勢：短線看月線（20 日）、中線看季線（60 日）、長線看年線（240 日）。
收盤在線上且均線上彎＝偏多；在線下且均線下彎＝偏空；其餘＝整理。

2018–2026 母池回測（docs/trend_support_etf_backtest_20261229.md）：
- 三條線全多的股票，之後平均較強；跌破年線且年線下彎者平均較弱。
- 「回測年線有守」之後並沒有比較好。所以支撐在這裡是防守參考，不是買點。
"""
from __future__ import annotations

HORIZONS = (("短線", "月線", 20, 5), ("中線", "季線", 60, 5), ("長線", "年線", 240, 20))
SUPPORT_MA = (("季線（60 日）", 60), ("半年線（120 日）", 120), ("年線（240 日）", 240))
YEAR = 240
VOLUME_BINS = 24


def _ma(closes: list[float], n: int, back: int = 0) -> float | None:
    end = len(closes) - back
    return sum(closes[end - n:end]) / n if end >= n else None


def horizon(closes: list[float], label: str, name: str, n: int, back: int) -> dict:
    now, before = _ma(closes, n), _ma(closes, n, back)
    if now is None or before is None:
        return {"label": label, "line": name, "state": "資料不足", "text": f"{label}：上市天數不足以算{name}。"}
    c = closes[-1]
    above, rising = c > now, now > before
    state = "偏多" if above and rising else "偏空" if not above and not rising else "整理"
    gap = abs(c / now - 1) * 100
    where = f"股價在{name} {now:.2f} {'之上' if above else '之下'} {gap:.1f}%"
    slope = f"{name}{'往上' if rising else '往下'}"
    tail = ("" if state != "整理" else "，先看能不能站穩" if above else "，屬於拉回，還沒轉空")
    return {"label": label, "line": name, "state": state, "value": round(now, 2),
            "distance_pct": round((c / now - 1) * 100, 1), "rising": rising,
            "text": f"{label}{state}：{where}，{slope}{tail}。"}


def overall(states: list[str]) -> tuple[str, str]:
    """(短, 中, 長) → (標題, 白話)。"""
    s, m, long_ = states
    if "資料不足" in (s, m):
        return "資料不足", "上市時間太短，暫時無法判斷趨勢。"
    if long_ == "資料不足":
        return "長線未知", "上市未滿一年，只能看短中線，長線支撐還沒形成。"
    if states == ["偏多"] * 3:
        return "多頭", "短中長三條線方向一致往上。留意的是跌破季線，那代表中線開始轉弱。"
    if states == ["偏空"] * 3:
        return "空頭", "短中長三條線方向一致往下。反彈先當反彈看，要重新站回季線才算改善。"
    if long_ == "偏多":
        return ("長多拉回", "長線還在往上，短中線正在修正。重點是季線與年線守不守得住。") if s != "偏多" else (
            "長多、短線轉強", "長線往上，短線重新站回月線；中線還在確認。")
    if long_ == "偏空":
        return ("空頭反彈", "短線雖然轉強，但長線仍往下。沒站回年線之前，先當反彈看。") if s == "偏多" else (
            "長線偏弱", "長線往下，短中線也還沒轉強。")
    return "盤整", "長線方向不明顯，股價在年線附近來回，等方向出來。"


def volume_zone(rows: list[dict]) -> tuple[float, float] | None:
    """近一年成交最密集的價格區間（以每日均價近似）。"""
    pts = [((r["high"] + r["low"] + r["close"]) / 3, r["volume"]) for r in rows[-YEAR:] if r.get("volume")]
    if len(pts) < YEAR // 2:
        return None
    lo, hi = min(p for p, _ in pts), max(p for p, _ in pts)
    if hi <= lo:
        return None
    step, bins = (hi - lo) / VOLUME_BINS, [0.0] * VOLUME_BINS
    for p, v in pts:
        bins[min(VOLUME_BINS - 1, int((p - lo) / step))] += v
    i = max(range(VOLUME_BINS), key=bins.__getitem__)
    return lo + i * step, lo + (i + 1) * step


def levels(rows: list[dict]) -> list[dict]:
    """長線關卡：季線、半年線、年線、近一年低點、近三年低點、近一年成交密集區。"""
    closes = [r["close"] for r in rows]
    c, out = closes[-1], []

    def add(name: str, value: float | None, upper: float | None = None):
        if value is None or value <= 0:
            return
        edge = value if upper is None else value if c >= value else upper
        out.append({"name": name, "value": round(value, 2), "upper": None if upper is None else round(upper, 2),
                    "side": "支撐" if edge <= c else "壓力", "distance_pct": round((edge / c - 1) * 100, 1)})

    for name, n in SUPPORT_MA:
        add(name, _ma(closes, n))
    if len(rows) >= YEAR:
        add("近一年低點", min(r["low"] for r in rows[-YEAR:]))
    if len(rows) >= YEAR * 2.5:
        low3 = min(r["low"] for r in rows)
        if low3 < min(r["low"] for r in rows[-YEAR:]):
            add("近三年低點", low3)
    zone = volume_zone(rows) if len(rows) >= YEAR else None
    if zone:
        add("近一年成交密集區", *zone)
    return sorted(out, key=lambda x: -(x["value"]))


def build(rows: list[dict]) -> dict | None:
    """rows 為 normalize 後、由舊到新的完整日 K。"""
    if len(rows) < 25:
        return None
    closes = [r["close"] for r in rows]
    hs = [horizon(closes, *h) for h in HORIZONS]
    title, text = overall([h["state"] for h in hs])
    lv = levels(rows)
    support = sorted((x for x in lv if x["side"] == "支撐"), key=lambda x: -x["distance_pct"])
    note = ""
    if support:
        near = support[0]
        # 離現價四成以上的低點沒有實用意義，只留在表裡。
        last = [x for x in support if x["distance_pct"] >= -40][-1:] or [near]
        last = last[0]
        if not any("日）" in x["name"] for x in support):
            note = "季線以上的長期均線都在上方，已變成壓力。"
        note += f"下方最近的長線支撐是{near['name']} {near['value']:g}（低 {abs(near['distance_pct']):.1f}%）"
        note += f"，最後一道是{last['name']} {last['value']:g}（低 {abs(last['distance_pct']):.1f}%）。" if last is not near else "。"
    elif lv:
        first = min((x for x in lv), key=lambda x: x["distance_pct"])
        note = f"已跌破所有長線支撐，往上第一關是{first['name']} {first['upper'] or first['value']:g}。"
    return {"title": title, "text": text, "horizons": hs, "levels": lv, "support_note": note}
