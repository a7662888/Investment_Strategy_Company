# -*- coding: utf-8 -*-
"""「等待止跌」進場時機回測：等 K 線訊號再買，是否勝過立刻買或立刻分批？

問題設定（純規則、無前視）：
- **事件**：收盤同時低於 20 日與 60 日均線，且前一日不是——與網站
  `value_daily._trend` 判定「下跌趨勢」→「等待止跌」同一口徑。事件起點記為 t0。
  同一檔的下一個事件要等上一個事件的觀察窗結束才開始，避免重複計算。
- **觀察窗**：t0 起 60 個交易日內，逐日用「當天為止」的日 K 計算訊號
  （與網站卡片共用 `kline_signals.analyze`），訊號第一次出現那天以收盤價買進。
  60 日內等不到訊號，就在第 60 日收盤買（記為「沒等到」）。
- **共同出場**：所有策略都在 t0 後第 120 個交易日收盤賣出。出場日相同，
  差異只來自進場時點，這正是要回答的問題。報酬以還原權值收盤計算（含除息），
  扣手續費 0.1425%×2 與證交稅 0.3%。

比較的進場方式：
- immediate：t0 當天收盤一次買足（基準）
- thirds：t0、t0+20、t0+40 各買三分之一（立刻開始分批）
- ma_turn：收盤站回 20 日或 60 日均線中較低者（網站目前的「止跌」參考價）
- kd_low_cross：日線 KD 低檔黃金交叉
- macd_cross：日線 MACD 黃金交叉
- daily_up：日線方向「轉強」（分數 ≥ 2）
- daily_up_weekly_ok：日線轉強，且週線不是「偏弱」
- multi_tf_up：日線與週線同步轉強

限制（報告會一併列出）：用的是現在的母池（存活者偏差），也沒有歷史估值／品質
濾網，只用「價格位於近一年區間下緣 40%」近似「便宜」另列一組。
"""
from __future__ import annotations

from statistics import mean, median

from company.model.kline_signals import analyze, normalize

FEE, TAX = 0.001425, 0.003
WINDOW = 60
HORIZON = 120
WARMUP = 260            # 至少一年日 K 才開始找事件（週線 MACD 需約 35 週）
SLICE = 420             # 每次計算訊號只取最近 420 根，足夠日／週指標收斂
CHEAP_PCT = 40.0
STRATEGIES = ("immediate", "thirds", "ma_turn", "kd_low_cross", "macd_cross", "daily_up",
              "daily_up_weekly_ok", "multi_tf_up")
LABELS = {
    "immediate": "立刻一次買",
    "thirds": "立刻開始分三批（0／20／40 日）",
    "ma_turn": "等收盤站回均線（網站現行止跌價）",
    "kd_low_cross": "等日線 KD 低檔黃金交叉",
    "macd_cross": "等日線 MACD 黃金交叉",
    "daily_up": "等日線轉強（多訊號 ≥2）",
    "daily_up_weekly_ok": "等日線轉強且週線不偏弱",
    "multi_tf_up": "等日線＋週線同步轉強",
}


def _rolling_mean(values: list[float], n: int) -> list[float | None]:
    out, total = [], 0.0
    for i, v in enumerate(values):
        total += v
        if i >= n:
            total -= values[i - n]
        out.append(total / n if i >= n - 1 else None)
    return out


def _value(row: dict) -> float:
    adj = row.get("adj_close")
    return float(adj) if adj else row["close"]


def _net_return(entry_row: dict, exit_row: dict) -> float:
    gross = _value(exit_row) / _value(entry_row)
    return gross * (1 - FEE - TAX) / (1 + FEE) - 1


def _price_pct(closes: list[float], i: int, n: int = 252) -> float:
    window = closes[max(0, i - n + 1):i + 1]
    lo, hi = min(window), max(window)
    return 50.0 if hi == lo else (closes[i] - lo) / (hi - lo) * 100.0


def _signals_on(rows: list[dict], i: int) -> dict:
    result = analyze(rows[max(0, i + 1 - SLICE):i + 1])
    if not result:
        return {}
    daily = result["daily"]
    return {
        "kd_low_cross": "KD 低檔黃金交叉" in daily["signals"],
        "macd_cross": "MACD 黃金交叉" in daily["signals"],
        "daily_up": daily["direction"] == "轉強",
        "daily_up_weekly_ok": daily["direction"] == "轉強" and bool(result["weekly"])
        and result["weekly"]["direction"] != "偏弱",
        "multi_tf_up": result["agreement"] == "日週同步轉強",
    }


def episodes_for_symbol(symbol: str, raw_rows: list[dict]) -> list[dict]:
    rows = normalize(raw_rows)
    # normalize 不保留還原權值；依日期接回
    adj = {r.get("date"): r.get("adj_close") for r in raw_rows or []}
    for r in rows:
        r["adj_close"] = adj.get(r["date"])
    closes = [r["close"] for r in rows]
    ma20, ma60 = _rolling_mean(closes, 20), _rolling_mean(closes, 60)

    def down(i: int) -> bool:
        return ma20[i] is not None and ma60[i] is not None and closes[i] < ma20[i] and closes[i] < ma60[i]

    out: list[dict] = []
    i = WARMUP
    while i + HORIZON < len(rows):
        if not (down(i) and not down(i - 1)):
            i += 1
            continue
        t0, exit_row = i, rows[i + HORIZON]
        entries: dict[str, int | None] = {s: None for s in STRATEGIES}
        entries["immediate"] = t0
        for j in range(t0, t0 + WINDOW):
            if entries["ma_turn"] is None and closes[j] >= min(ma20[j], ma60[j]):
                entries["ma_turn"] = j
            pending = [s for s in ("kd_low_cross", "macd_cross", "daily_up",
                                                    "daily_up_weekly_ok", "multi_tf_up") if entries[s] is None]
            if pending:
                sig = _signals_on(rows, j)
                for s in pending:
                    if sig.get(s):
                        entries[s] = j
            if all(entries[s] is not None for s in STRATEGIES if s != "thirds"):
                break
        episode = {"symbol": symbol, "date": rows[t0]["date"],
                   "cheap": _price_pct(closes, t0) <= CHEAP_PCT, "results": {}}
        for s in STRATEGIES:
            if s == "thirds":
                rets = [_net_return(rows[t0 + k], exit_row) for k in (0, 20, 40)]
                episode["results"][s] = {"ret": mean(rets), "wait": 20, "missed": False}
                continue
            j = entries[s]
            missed = j is None
            j = t0 + WINDOW if missed else j
            episode["results"][s] = {"ret": _net_return(rows[j], exit_row), "wait": j - t0, "missed": missed}
        out.append(episode)
        i = t0 + WINDOW
    return out


def _stats(episodes: list[dict]) -> dict:
    if not episodes:
        return {"episodes": 0}
    out = {"episodes": len(episodes)}
    base = [e["results"]["immediate"]["ret"] for e in episodes]
    for s in STRATEGIES:
        rets = [e["results"][s]["ret"] for e in episodes]
        excess = [r - b for r, b in zip(rets, base)]
        out[s] = {
            "label": LABELS[s],
            "mean_return_pct": round(mean(rets) * 100, 2),
            "median_return_pct": round(median(rets) * 100, 2),
            "mean_excess_pct": round(mean(excess) * 100, 2),
            "median_excess_pct": round(median(excess) * 100, 2),
            "beat_immediate_pct": round(sum(x > 0 for x in excess) / len(excess) * 100, 1),
            "avg_wait_days": round(mean(e["results"][s]["wait"] for e in episodes), 1),
            "missed_pct": round(sum(e["results"][s]["missed"] for e in episodes) / len(episodes) * 100, 1),
        }
    return out


def build_report(histories: dict[str, list[dict]]) -> dict:
    episodes: list[dict] = []
    for symbol, rows in histories.items():
        episodes.extend(episodes_for_symbol(symbol, rows))
    dates = sorted(e["date"] for e in episodes)
    split = dates[len(dates) // 2] if dates else None
    return {
        "method": {
            "event": "收盤同時低於 MA20 與 MA60（網站「等待止跌」口徑）的第一天",
            "window_days": WINDOW, "exit_after_days": HORIZON,
            "costs": "手續費 0.1425%×2＋證交稅 0.3%；報酬以還原權值收盤計算",
            "missed_rule": f"{WINDOW} 日內沒出現訊號，第 {WINDOW} 日收盤買",
            "cheap_definition": f"事件當天價格位於近一年區間下緣 {CHEAP_PCT:g}% 內",
            "limitations": ["使用現在的母池，有存活者偏差", "沒有歷史估值與品質濾網",
                            "樣本只描述過去，不保證未來"],
        },
        "symbols": len(histories),
        "period": {"first_event": dates[0] if dates else None, "last_event": dates[-1] if dates else None,
                   "split_date": split},
        "all": _stats(episodes),
        "cheap_only": _stats([e for e in episodes if e["cheap"]]),
        "first_half": _stats([e for e in episodes if split and e["date"] < split]),
        "second_half": _stats([e for e in episodes if split and e["date"] >= split]),
        "validated": False,
    }


def to_markdown(report: dict) -> str:
    lines = ["# 「等待止跌」進場時機回測", "",
             f"標的 {report['symbols']} 檔；事件 {report['all'].get('episodes', 0)} 個；"
             f"期間 {report['period']['first_event']} ～ {report['period']['last_event']}。", "",
             f"共同出場：事件後第 {HORIZON} 個交易日；等不到訊號者第 {WINDOW} 日買。", ""]
    for key, title in (("all", "全部事件"), ("cheap_only", "只看價格在近一年低檔"),
                       ("first_half", "前半期間"), ("second_half", "後半期間")):
        stats = report[key]
        lines += [f"## {title}（{stats.get('episodes', 0)} 個事件）", ""]
        if not stats.get("episodes"):
            lines += ["樣本不足", ""]
            continue
        lines += ["| 進場方式 | 平均報酬 | 中位數 | 平均勝過立刻買 | 勝過立刻買的比例 | 平均等待 | 沒等到 |",
                  "|---|---|---|---|---|---|---|"]
        for s in STRATEGIES:
            r = stats[s]
            lines.append(f"| {r['label']} | {r['mean_return_pct']:+.2f}% | {r['median_return_pct']:+.2f}% | "
                         f"{r['mean_excess_pct']:+.2f}% | {r['beat_immediate_pct']:.1f}% | "
                         f"{r['avg_wait_days']:.0f} 日 | {r['missed_pct']:.0f}% |")
        lines.append("")
    lines += ["限制：" + "；".join(report["method"]["limitations"]) + "。", ""]
    return "\n".join(lines)
