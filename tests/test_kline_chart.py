# -*- coding: utf-8 -*-
import math
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from company.model import kline_chart
from company.model.kline_signals import kd_series, macd_series, normalize


def _rows(n=400, start=date(2024, 1, 1)):
    rows, d, price = [], start, 100.0
    while len(rows) < n:
        if d.weekday() < 5:
            price *= 1 + 0.01 * math.sin(len(rows) / 7)
            rows.append({"date": d.isoformat(), "open": f"{price * 0.995:.4f}", "high": f"{price * 1.01:.4f}",
                         "low": f"{price * 0.985:.4f}", "close": f"{price:.4f}", "volume": str(1000 + len(rows))})
        d += timedelta(days=1)
    return rows


class KlineChartTest(unittest.TestCase):
    def test_rolling_mean(self):
        self.assertEqual(kline_chart.rolling_mean([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])

    def test_daily_slice_lengths_and_last_bar(self):
        raw = _rows()
        chart = kline_chart.build_chart(raw)
        daily = chart["daily"]
        self.assertEqual(daily["bars"], kline_chart.DAILY_BARS)
        for key in ("date", "open", "high", "low", "close", "volume", "ma5", "ma20", "ma60", "k", "d", "dif", "dea", "hist"):
            self.assertEqual(len(daily[key]), kline_chart.DAILY_BARS, key)
        self.assertEqual(daily["date"][-1], raw[-1]["date"])
        self.assertEqual(chart["as_of"], raw[-1]["date"])
        self.assertFalse(chart["last_bar_partial"])

    def test_indicators_use_full_history_not_slice(self):
        raw = _rows()
        rows = normalize(raw)
        chart = kline_chart.build_chart(raw)
        k, d = kd_series(rows)[-1]
        dif, dea, hist = (series[-1] for series in macd_series([r["close"] for r in rows]))
        daily = chart["daily"]
        self.assertAlmostEqual(daily["k"][-1], round(k, 2))
        self.assertAlmostEqual(daily["d"][-1], round(d, 2))
        self.assertAlmostEqual(daily["dif"][-1], round(dif, 4))
        self.assertAlmostEqual(daily["hist"][-1], round(hist, 4))
        ma20 = sum(r["close"] for r in rows[-20:]) / 20
        self.assertAlmostEqual(daily["ma20"][-1], round(ma20, 4))
        self.assertIsNotNone(daily["ma60"][0])  # 切片前就有足夠歷史

    def test_short_history_warmup_is_none(self):
        chart = kline_chart.build_chart(_rows(n=30))
        daily = chart["daily"]
        self.assertEqual(daily["bars"], 30)
        self.assertIsNone(daily["ma60"][-1])
        self.assertIsNone(daily["ma20"][18])
        self.assertIsNotNone(daily["ma20"][19])
        self.assertIsNone(daily["k"][7])
        self.assertIsNone(daily["dif"][24])
        self.assertIsNone(daily["summary"])  # 少於 35 根，不給訊號

    def test_weekly_bars(self):
        raw = _rows()
        chart = kline_chart.build_chart(raw)
        weekly = chart["weekly"]
        self.assertEqual(weekly["bars"], 80)  # 400 個交易日 = 80 週，少於 104
        self.assertEqual(weekly["date"][-1], raw[-1]["date"])
        self.assertIn(weekly["summary"]["direction"], ("轉強", "偏弱", "中性"))

    def test_partial_flag_only_when_last_bar_is_today(self):
        raw = _rows()
        self.assertTrue(kline_chart.build_chart(raw, today=raw[-1]["date"])["last_bar_partial"])
        self.assertFalse(kline_chart.build_chart(raw, today="1999-01-01")["last_bar_partial"])

    def test_empty(self):
        chart = kline_chart.build_chart([])
        self.assertIsNone(chart["as_of"])
        self.assertEqual(chart["daily"]["bars"], 0)


class KlineChartEndpointTest(unittest.TestCase):
    def test_payload_rejects_bad_symbol(self):
        import app
        for bad in ("", "2330;rm", "../etc", "2330.US"):
            with self.assertRaises(ValueError):
                app.kline_chart_payload(bad)

    def test_payload_falls_back_to_tpex(self):
        import app
        raw = _rows()
        calls = []

        def fake(symbol, start, end):
            calls.append(symbol)
            if symbol.endswith(".TW"):
                raise RuntimeError("not listed")
            return raw

        now = datetime(2026, 12, 14, 20, 0, tzinfo=timezone(timedelta(hours=8)))
        with mock.patch.object(app, "fetch_history", side_effect=fake):
            out = app.kline_chart_payload("6488", now=now)
        self.assertEqual(calls, ["6488.TW", "6488.TWO"])
        self.assertEqual(out["symbol"], "6488.TWO")
        self.assertEqual(out["daily"]["bars"], kline_chart.DAILY_BARS)
        self.assertFalse(out["last_bar_partial"])

    def test_payload_marks_today_partial_during_session(self):
        import app
        raw = _rows()
        last = date.fromisoformat(raw[-1]["date"])
        now = datetime(last.year, last.month, last.day, 10, 0, tzinfo=timezone(timedelta(hours=8)))
        with mock.patch.object(app, "fetch_history", return_value=raw):
            out = app.kline_chart_payload("2330.TW", now=now)
        self.assertTrue(out["last_bar_partial"])


if __name__ == "__main__":
    unittest.main()


def test_frontend_quick_picks_reachable_without_cards():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "web" / "index.html").read_text(encoding="utf-8")
    js = (root / "web" / "app.js").read_text(encoding="utf-8")
    assert 'id="klineQuickPicks"' in html
    assert "function renderKlineQuickPicks" in js
    # 持股快捷鍵要在「永豐庫存未驗證」提早結束之前產生，否則那時看不到任何 K 線入口。
    body = js[js.index("async function renderMyHoldings"):]
    assert body.index("renderKlineQuickPicks(pos)") < body.index("if (brokerPositionsEnabled && !brokerInventory)")


def test_build_chart_includes_daily_weekly_agreement():
    from company.model.kline_signals import agreement
    chart = kline_chart.build_chart(_rows())
    assert chart["agreement"] == agreement(chart["daily"]["summary"], chart["weekly"]["summary"])
    assert kline_chart.build_chart(_rows(n=30))["agreement"] == "資料不足"


def test_frontend_every_evaluated_stock_has_kline_with_analysis():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "web" / "app.js").read_text(encoding="utf-8")
    panel = js[js.index("function renderDailyValuePanel"):js.index("function renderFundamentalWarnings")]
    # 評估池與候選數量、資料是否落後無關，一定會放進面板。
    assert "${klinePoolBlock(data)}" in panel
    pool = js[js.index("function klinePoolBlock"):js.index("function applyKlinePoolFilter")]
    assert "data.evaluations" in pool and 'klineChartBlock(item.symbol, "pool"' in pool
    # 展開時技術分析放在圖的上方。
    assert "${klineTechAnalysis(data)}<div class=\"kline-chart-tabs\">" in js

def test_lookup_result_precedes_expanding_scan_and_shows_chart_first():
    from pathlib import Path
    web = Path(__file__).resolve().parents[1] / "web"
    html = (web / "index.html").read_text(encoding="utf-8")
    js = (web / "app.js").read_text(encoding="utf-8")
    assert html.count('id="klineLookupPanel"') == 1
    assert html.index('id="klineLookupButton"') < html.index('id="klineLookupPanel"') < html.index('id="klineQuickPicks"') < html.index('id="signalRows"')
    assert 'body.closest("#klineLookupPanel")' in js and "body.append(analysis)" in js
