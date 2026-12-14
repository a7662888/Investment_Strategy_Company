# -*- coding: utf-8 -*-
import unittest
from datetime import date, timedelta

from company.model import kline_signals as ks
from company.model.value_daily import _daily_item


def make_rows(closes, start=date(2025, 1, 6), volumes=None, spread=0.01):
    rows, day = [], start
    for i, c in enumerate(closes):
        while day.weekday() >= 5:
            day += timedelta(days=1)
        rows.append({"date": day.isoformat(), "open": c, "high": c * (1 + spread),
                     "low": c * (1 - spread), "close": c,
                     "volume": (volumes[i] if volumes else 1000.0)})
        day += timedelta(days=1)
    return rows


class TestKlineBasics(unittest.TestCase):
    def test_normalize_fills_missing_ohlc_with_close(self):
        rows = ks.normalize([{"date": "2026-12-11", "close": 39.1}])
        self.assertEqual(rows[0]["high"], 39.1)
        self.assertEqual(rows[0]["low"], 39.1)
        self.assertEqual(rows[0]["open"], 39.1)
        self.assertIsNone(rows[0]["volume"])

    def test_normalize_drops_bad_rows_and_sorts(self):
        rows = ks.normalize([{"date": "2026-12-11", "close": 10}, {"date": "2026-12-10", "close": None},
                             {"date": "2026-12-09", "close": 9, "high": 8}])
        self.assertEqual([r["date"] for r in rows], ["2026-12-09", "2026-12-11"])
        self.assertEqual(rows[0]["high"], 9)   # high below close is clamped up

    def test_weekly_aggregation(self):
        rows = ks.normalize(make_rows([10, 11, 12, 13, 14, 15, 16]))   # Mon..Fri + Mon, Tue
        weeks = ks.to_weekly(rows)
        self.assertEqual(len(weeks), 2)
        self.assertEqual(weeks[0]["open"], 10)
        self.assertEqual(weeks[0]["close"], 14)
        self.assertAlmostEqual(weeks[0]["high"], 14 * 1.01)
        self.assertEqual(weeks[0]["volume"], 5000)
        self.assertEqual(weeks[1]["close"], 16)
        self.assertEqual(weeks[1]["date"], rows[-1]["date"])

    def test_kd_matches_hand_calculation(self):
        rows = ks.normalize(make_rows([10] * 8 + [12], spread=0))
        k, d = ks.kd_series(rows)[-1]
        # 9 根最低 10、最高 12、收 12 → RSV=100；K=50·⅔+100·⅓
        self.assertAlmostEqual(k, 50 * 2 / 3 + 100 / 3)
        self.assertAlmostEqual(d, 50 * 2 / 3 + k / 3)

    def test_too_short_history_returns_none(self):
        self.assertIsNone(ks.analyze(make_rows([10] * 20)))


class TestKlineDirection(unittest.TestCase):
    def test_downtrend_is_weak_on_both_timeframes(self):
        closes = [100 * (0.995 ** i) for i in range(300)]
        vols = [1000.0] * 299 + [3000.0]
        result = ks.analyze(make_rows(closes, volumes=vols))
        self.assertEqual(result["daily"]["alignment"], "空頭排列")
        self.assertEqual(result["daily"]["direction"], "偏弱")
        self.assertIn("帶量下跌", result["daily"]["signals"])
        self.assertEqual(result["weekly"]["direction"], "偏弱")
        self.assertEqual(result["agreement"], "日週同步偏弱")
        self.assertFalse(result["validated"])

    def test_rebound_after_decline_turns_daily_up(self):
        closes = [100 * (0.99 ** i) for i in range(250)]
        base = closes[-1]
        closes += [base * (1 + 0.03 * j) for j in range(1, 4)]
        vols = [1000.0] * (len(closes) - 1) + [2500.0]
        result = ks.analyze(make_rows(closes, volumes=vols))
        daily = result["daily"]
        self.assertEqual(daily["direction"], "轉強")
        self.assertIn("KD 低檔黃金交叉", daily["signals"])
        self.assertIn("帶量上漲", daily["signals"])

    def test_no_lookahead_last_bar_is_as_of(self):
        rows = make_rows([50 + (i % 7) for i in range(120)])
        full = ks.analyze(rows)
        cut = ks.analyze(rows[:100])
        self.assertEqual(cut["as_of"], rows[99]["date"])
        self.assertNotEqual(full["as_of"], cut["as_of"])
        self.assertEqual(ks.analyze(rows[:100]), cut)   # deterministic

    def test_broke_prior_low_flag(self):
        closes = [100.0] * 80 + [90.0]
        result = ks.analyze(make_rows(closes))
        self.assertTrue(result["daily"]["broke_prior_low"])
        self.assertIn("收盤跌破前低", result["daily"]["signals"])

    def test_long_lower_shadow_candle(self):
        rows = make_rows([100.0] * 60)
        rows[-1].update(open=99.0, high=100.2, low=94.0, close=100.0)
        daily = ks.analyze(rows)["daily"]
        self.assertIn("長下影線", daily["signals"])


class TestKlineHints(unittest.TestCase):
    def test_hints_follow_decision(self):
        strong = {"agreement": "日週同步轉強", "daily": {"broke_prior_low": False}}
        weak = {"agreement": "日週同步偏弱", "daily": {"broke_prior_low": True}}
        bounce = {"agreement": "日線轉強、週線未跟上", "daily": {}}
        self.assertIn("同時出現轉強", ks.entry_hint("等待止跌", strong))
        self.assertIn("週線還沒跟上", ks.entry_hint("等待止跌", bounce))
        self.assertIn("都還偏弱", ks.entry_hint("等待止跌", weak))
        self.assertIn("同步偏弱", ks.entry_hint("可分批研究", weak))
        self.assertIsNone(ks.entry_hint("可分批研究", strong))
        self.assertIsNone(ks.entry_hint("等待更便宜", weak))
        self.assertIsNone(ks.entry_hint("等待止跌", None))


class TestDailyItemCarriesKline(unittest.TestCase):
    def test_daily_item_adds_hint_without_changing_decision(self):
        base = {"symbol": "2330.TW", "name": "台積電", "as_of": "2026-12-11", "price": 90.0,
                "ma20": 100.0, "ma60": 105.0, "valuation_pct": 15.0, "roe_ttm": 25.0,
                "quality_pass": True, "action": "accumulate"}
        kline = ks.analyze(make_rows([100 * (0.995 ** i) for i in range(300)],
                                     volumes=[1000.0] * 299 + [3000.0]))
        with_kline = _daily_item({**base, "kline": kline}, True)
        without = _daily_item(base, True)
        self.assertEqual(with_kline["decision"], without["decision"])
        self.assertEqual(with_kline["rank_score"], without["rank_score"])
        self.assertEqual(with_kline["kline_agreement"], "日週同步偏弱")
        self.assertIsInstance(with_kline["kline_daily_score"], int)
        self.assertFalse(with_kline["kline"]["validated"])
        self.assertIsNone(without["kline"])
        self.assertIsNone(without["kline_agreement"])
        # rerunning on its own output (the website does this) keeps the evidence
        again = _daily_item(with_kline, True)
        self.assertEqual(again["kline"]["agreement"], with_kline["kline"]["agreement"])


if __name__ == "__main__":
    unittest.main()
