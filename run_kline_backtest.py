# -*- coding: utf-8 -*-
"""回測「等待止跌」時等 K 線訊號再買 vs 立刻買／立刻分批（研究用，不改任何規則）。

用法：python run_kline_backtest.py [--years 6] [--limit 200] [--out reports/kline_backtest]

資料：母池（model_artifacts/active_pool.json）各檔 Yahoo 日 K（含還原權值）。
只讀公開行情，不需要永豐或任何金鑰；在 GitHub Actions 執行（見 kline-backtest.yml）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from company.model.kline_backtest import build_report, to_markdown

ROOT = Path(__file__).resolve().parent
POOL = ROOT / "model_artifacts" / "active_pool.json"
TAIPEI = timezone(timedelta(hours=8))


def fetch_history(symbol: str, years: int) -> list[dict]:
    params = {"range": f"{years}y", "interval": "1d", "events": "history", "includeAdjustedClose": "true"}
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?"
           f"{urllib.parse.urlencode(params)}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        payload = json.loads(r.read().decode())
    res = (payload.get("chart") or {}).get("result")
    if not res:
        return []
    r0 = res[0]
    quote = r0["indicators"]["quote"][0]
    adj = ((r0["indicators"].get("adjclose") or [{}])[0]).get("adjclose") or []
    today = datetime.now(TAIPEI).date().isoformat()
    rows = []
    for i, ts in enumerate(r0.get("timestamp") or []):
        close = quote["close"][i]
        if close is None:
            continue
        day = datetime.fromtimestamp(ts, timezone.utc).astimezone(TAIPEI).date().isoformat()
        if day == today:
            continue   # 只用已收盤的日 K
        rows.append({"date": day, "open": quote["open"][i], "high": quote["high"][i],
                     "low": quote["low"][i], "close": close, "volume": quote["volume"][i],
                     "adj_close": adj[i] if i < len(adj) else None})
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--years", type=int, default=6)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--out", default="reports/kline_backtest")
    args = parser.parse_args()

    pool = json.loads(POOL.read_text(encoding="utf-8"))
    symbols = [s["symbol"] for s in pool.get("stocks") or [] if not s["symbol"].startswith("00")][:args.limit]
    histories, failed = {}, []
    for symbol in symbols:
        for attempt in range(2):
            try:
                rows = fetch_history(symbol, args.years)
                if rows:
                    histories[symbol] = rows
                break
            except Exception:  # noqa: BLE001 - 單檔失敗不影響其他檔
                if attempt:
                    failed.append(symbol)
                time.sleep(2)
        time.sleep(0.3)

    started = time.time()
    report = build_report(histories)
    report["generated_at"] = datetime.now(timezone.utc).isoformat()
    report["fetch_failed"] = failed
    report["runtime_seconds"] = round(time.time() - started, 1)
    markdown = to_markdown(report)

    out = ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "report.md").write_text(markdown, encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")
    print(markdown)
    print("KLINE_BACKTEST_JSON " + json.dumps(report, ensure_ascii=False))
    return 0 if histories else 1


if __name__ == "__main__":
    sys.exit(main())
