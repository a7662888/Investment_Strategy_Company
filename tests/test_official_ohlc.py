from datetime import datetime

from company.data import official_ohlc as o

PAYLOAD = {"stat": "OK", "fields": ["日期", "成交股數", "成交金額", "開盤價", "最高價", "最低價", "收盤價"],
           "data": [["115/12/18", "1,000", "1", "10", "12", "9", "11"], ["115/12/21", "2,000", "1", "11", "13", "10", "12"],
                    ["115/12/22", "3,000", "1", "--", "--", "--", "--"]]}
ROWS = [{"date": "2026-12-01", "close": 9}, {"date": "2026-12-18", "close": 11}, {"date": "2026-12-22", "close": 13}]
NOW = datetime(2026, 12, 23, 0, 30)


def weekday(d):
    return d.weekday() < 5


def test_parse_converts_dates_and_drops_days_without_trades():
    rows = o.parse_stock_day(PAYLOAD)
    assert [r["date"] for r in rows] == ["2026-12-18", "2026-12-21"]
    assert rows[1]["volume"] == 2000 and rows[1]["close"] == 12
    assert o.parse_stock_day({"stat": "很抱歉，沒有符合條件的資料!"}) == []


def test_only_completed_sessions_count_as_missing():
    assert "2026-12-23" not in o.missing_sessions(ROWS, datetime(2026, 12, 23, 14, 0), weekday)
    assert "2026-12-23" in o.missing_sessions(ROWS, datetime(2026, 12, 23, 14, 30), weekday)
    assert o.missing_sessions([], NOW, weekday) == []


def test_fill_inserts_hole_without_replacing_existing(monkeypatch):
    monkeypatch.setattr("company.data.market_calendar.is_trading_day", weekday)
    monkeypatch.setattr(o, "_month", lambda code, month, otc=False: o.parse_stock_day(PAYLOAD))
    out = o.fill_recent("0050.TW", ROWS, NOW)
    assert [r["date"] for r in out][-3:] == ["2026-12-18", "2026-12-21", "2026-12-22"]
    assert out[-1]["close"] == 13 and out[-3]["close"] == 11
    assert o.fill_recent("^TWII", ROWS, NOW) is ROWS
    monkeypatch.setattr(o, "_month", lambda code, month, otc=False: [])
    assert o.fill_recent("0050.TW", ROWS, NOW) is ROWS


def test_failed_fetch_is_cached_and_never_raises(monkeypatch):
    calls = []
    def boom(*a, **k):
        calls.append(1); raise OSError
    monkeypatch.setattr(o, "get", boom); monkeypatch.setattr(o, "_cache", {}); monkeypatch.setattr(o, "SPACING_SECONDS", 0)
    assert o._month("0050", "202612") == [] and o._month("0050", "202612") == [] and len(calls) == 1
