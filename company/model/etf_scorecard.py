# -*- coding: utf-8 -*-
"""ETF 體檢表：與 0050 同期間比較含息報酬、最大回檔、連動程度與定期定額結果。

為什麼不排名次：台股 ETF 上市時間不同、期間多為多頭，過去報酬排名主要反映題材。
這裡回答的是「這檔在組合裡扮演什麼角色」——和 0050 連動多高、同樣期間多賺或少賺多少、
跌的時候少跌多少。還原價已含配息並扣除內扣費用，所以不必另外加計費用率。
"""
from __future__ import annotations

from datetime import date, timedelta
from math import isfinite
from statistics import mean

BENCH = "0050"
PERIODS = (1, 3, 5)
MAX_JUMP = 0.25      # 單日還原價跳動超過 25% 視為拆分或資料錯誤，該期間不計
MIN_WEEKS = 40
MOVES_TOGETHER, PARTLY = 0.9, 0.6


def _path(series: dict[str, float], days: list[str]) -> list[float] | None:
    xs = [series[d] for d in days]
    return None if any(abs(b / a - 1) > MAX_JUMP for a, b in zip(xs, xs[1:])) else xs


def drawdown(xs: list[float]) -> float:
    peak, worst = xs[0], 0.0
    for x in xs:
        peak = max(peak, x)
        worst = min(worst, x / peak - 1)
    return worst


def correlation(a: list[float], b: list[float]) -> float | None:
    if len(a) < 2:
        return None
    ma, mb = mean(a), mean(b)
    sa, sb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb) ** 0.5 if sa > 0 and sb > 0 else None


def _weekly(days: list[str], xs: list[float]) -> list[float]:
    last: dict[tuple, float] = {}
    for d, x in zip(days, xs):
        last[date.fromisoformat(d).isocalendar()[:2]] = x
    w = list(last.values())
    return [b / a - 1 for a, b in zip(w, w[1:])]


def dca_multiple(days: list[str], xs: list[float]) -> float:
    """每月第一個交易日投入相同金額，期末市值 ÷ 總投入。"""
    units, paid, month = 0.0, 0, ""
    for d, x in zip(days, xs):
        if d[:7] != month:
            month, units, paid = d[:7], units + 1 / x, paid + 1
    return units * xs[-1] / paid


def compare(series: dict[str, float], bench: dict[str, float], years: int, end: str) -> dict | None:
    target = (date.fromisoformat(end) - timedelta(days=round(365.25 * years))).isoformat()
    days = sorted(d for d in series.keys() & bench.keys() if target <= d <= end)
    if len(days) < 210 * years or (date.fromisoformat(days[0]) - date.fromisoformat(target)).days > 12:
        return None
    a, b = _path(series, days), _path(bench, days)
    if a is None or b is None:
        return None
    wa, wb = _weekly(days, a), _weekly(days, b)
    corr = correlation(wa, wb) if len(wa) >= MIN_WEEKS else None
    ann = lambda xs: ((xs[-1] / xs[0]) ** (1 / years) - 1) * 100  # noqa: E731
    return {"start": days[0], "end": days[-1], "annual_pct": round(ann(a), 1), "bench_annual_pct": round(ann(b), 1),
            "drawdown_pct": round(drawdown(a) * 100, 1), "bench_drawdown_pct": round(drawdown(b) * 100, 1),
            "corr": None if corr is None else round(corr, 2),
            "dca": round(dca_multiple(days, a), 2), "bench_dca": round(dca_multiple(days, b), 2)}


def role_text(code: str, category: str, periods: dict) -> str:
    """一句話：連動程度＋同期間的代價與好處。只描述過去。"""
    if code == BENCH:
        return "比較基準：台股核心部位。"
    key = next((k for k in ("3", "1") if periods.get(k)), None)
    if not key:
        return "上市未滿一年或資料不足，先不評估。"
    p = periods[key]
    corr = p["corr"]
    link = ("連動資料不足" if corr is None else
            "和 0050 幾乎同漲同跌，算同一個部位，不算分散" if corr >= MOVES_TOGETHER else
            "和 0050 部分連動" if corr >= PARTLY else "和 0050 連動低，有分散效果")
    gap = p["annual_pct"] - p["bench_annual_pct"]
    dd = p["drawdown_pct"] - p["bench_drawdown_pct"]
    earn = "報酬相近" if abs(gap) < 1 else f"每年{'多' if gap > 0 else '少'}賺約 {abs(gap):.0f} 個百分點"
    fall = "最深跌幅相近" if abs(dd) < 2 else f"最深跌幅{'少' if dd > 0 else '多'} {abs(dd):.0f} 個百分點"
    return f"{link}；近 {key} 年含息{earn}，{fall}。"


def build(rows: list[dict], prices: dict[str, dict[str, float]]) -> dict:
    """rows 需含 code／name／category；prices 為 {code: {日期: 還原價}}。"""
    bench = prices.get(BENCH) or {}
    if not bench:
        raise ValueError("benchmark prices unavailable")
    end = max(bench)
    out, missing = [], []
    for r in rows:
        series = {d: v for d, v in (prices.get(r["code"]) or {}).items() if v and isfinite(v) and v > 0}
        if not series:
            missing.append(r["code"])
            continue
        periods = {str(n): c for n in PERIODS if (c := compare(series, bench, n, min(end, max(series))))}
        out.append({**{k: r.get(k) for k in ("code", "name", "category", "active", "aum_billion_twd", "premium_pct")},
                    "periods": periods, "role": role_text(r["code"], r.get("category") or "", periods)})
    return {"schema_version": 1, "as_of": end, "benchmark": BENCH, "rows": out, "missing": missing,
            "method": "還原收盤價（已含配息、已扣內扣費用），與 0050 取相同起訖日；連動程度為週報酬相關係數；"
                      "定期定額為每月第一個交易日投入等額。單日跳動超過 25% 的期間不計。",
            "disclaimer": "描述過去，不預測未來，不是買賣建議。台股近年以多頭為主，回檔與報酬都可能與未來不同。"}
