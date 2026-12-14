# -*- coding: utf-8 -*-
import math
import unittest
from datetime import date, timedelta

from company.model import kline_backtest as kb


def make_rows(closes, start=date(2020, 1, 6)):
    rows, day = [], start
    for c in closes:
        while day.weekday() >= 5:
            day += timedelta(days=1)
        rows.append({"date": day.isoformat(), "open": c, "high": c * 1.01, "low": c * 0.99,
                     "close": c, "volume": 1000.0, "adj_close": c})
        day += timedelta(days=1)
    return rows


def wave(n=700):
    # 週期約 120 日的漲跌，製造多次「跌破均線」事件
    return [100 + 20 * math.sin(i / 19.0) + i * 0.02 for i in range(n)]


class TestKlineBacktest(unittest.TestCase):
    def test_episodes_found_and_returns_share_exit(self):
        episodes = kb.episodes_for_symbol("TEST", make_rows(wave()))
        self.assertGreater(len(episodes), 0)
        for e in episodes:
            self.assertEqual(set(e["results"]), set(kb.STRATEGIES))
            self.assertEqual(e["results"]["immediate"]["wait"], 0)
            for s, r in e["results"].items():
                self.assertLessEqual(r["wait"], kb.WINDOW)
                self.assertTrue(math.isfinite(r["ret"]))

    def test_episodes_do_not_overlap(self):
        rows = make_rows(wave())
        dates = [e["date"] for e in kb.episodes_for_symbol("TEST", rows)]
        index = {r["date"]: i for i, r in enumerate(rows)}
        gaps = [index[b] - index[a] for a, b in zip(dates, dates[1:])]
        self.assertTrue(all(g >= kb.WINDOW for g in gaps))

    def test_no_future_data_used_for_signals(self):
        rows = make_rows(wave())
        base = kb.episodes_for_symbol("TEST", rows)
        # 改動最後一個事件出場日之後的價格，不得改變任何進場時點
        last_exit = max(rows.index(next(r for r in rows if r["date"] == e["date"])) for e in base) + kb.HORIZON
        changed = [dict(r) for r in rows]
        for r in changed[last_exit + 1:]:
            r.update(close=r["close"] * 3, high=r["high"] * 3, low=r["low"] * 3, open=r["open"] * 3,
                     adj_close=r["adj_close"] * 3)
        again = kb.episodes_for_symbol("TEST", changed)
        self.assertEqual([(e["date"], {s: v["wait"] for s, v in e["results"].items()}) for e in base],
                         [(e["date"], {s: v["wait"] for s, v in e["results"].items()}) for e in again[:len(base)]])

    def test_costs_applied(self):
        row = {"close": 100.0, "adj_close": 100.0}
        self.assertLess(kb._net_return(row, row), 0)
        self.assertAlmostEqual(kb._net_return(row, row), (1 - kb.FEE - kb.TAX) / (1 + kb.FEE) - 1)

    def test_report_and_markdown(self):
        report = kb.build_report({"A": make_rows(wave()), "B": make_rows([100.0] * 50)})
        self.assertEqual(report["symbols"], 2)
        self.assertFalse(report["validated"])
        self.assertGreater(report["all"]["episodes"], 0)
        self.assertEqual(report["all"]["immediate"]["mean_excess_pct"], 0.0)
        md = kb.to_markdown(report)
        self.assertIn("立刻一次買", md)
        self.assertIn("等日線＋週線同步轉強", md)

    def test_empty_report(self):
        report = kb.build_report({})
        self.assertEqual(report["all"], {"episodes": 0})
        self.assertIn("樣本不足", kb.to_markdown(report))


if __name__ == "__main__":
    unittest.main()
