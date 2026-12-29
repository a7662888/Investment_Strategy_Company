"""趨勢／長線支撐、ETF 體檢表、寄信登入、傍晚籌碼、官方補洞。全部合成資料。"""
import json
import smtplib
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

import run_chip_flow as chips
from company import mailer
from company.data import official_ohlc as ohlc
from company.model import etf_scorecard as sc, trend_view as tv


def rows(closes, volume=1000):
    d0 = date(2023, 1, 2)
    return [{"date": (d0 + timedelta(days=i)).isoformat(), "open": c, "high": c * 1.01, "low": c * .99,
             "close": c, "volume": volume} for i, c in enumerate(closes)]


def test_steady_uptrend_and_downtrend():
    up = tv.build(rows([100 + i * .2 for i in range(700)]))
    assert up["title"] == "多頭" and [h["state"] for h in up["horizons"]] == ["偏多"] * 3
    ma = next(x for x in up["levels"] if x["name"].startswith("年線"))
    assert ma["side"] == "支撐" and ma["distance_pct"] < 0 and "長線支撐" in up["support_note"]
    down = tv.build(rows([300 - i * .2 for i in range(700)]))
    assert down["title"] == "空頭" and all(x["side"] == "壓力" for x in down["levels"] if "日）" in x["name"])


def test_pullback_and_rebound_are_not_called_reversals():
    assert tv.build(rows([100 + i * .3 for i in range(600)] + [280 - i * 3 for i in range(12)]))["title"] == "長多拉回"
    assert tv.build(rows([400 - i * .3 for i in range(600)] + [222 + i * 3 for i in range(8)]))["title"] == "空頭反彈"


def test_short_history_says_so_instead_of_guessing():
    assert tv.build(rows([10] * 20)) is None
    t = tv.build(rows([100 + i for i in range(120)]))
    assert t["title"] == "長線未知" and t["horizons"][2]["state"] == "資料不足"
    assert not any("年線（240" in x["name"] or "近一年" in x["name"] for x in t["levels"])


def test_levels_are_sorted_and_current_price_splits_support_from_resistance():
    t = tv.build(rows([100 + (i % 50) for i in range(700)]))
    vals = [x["value"] for x in t["levels"]]
    assert vals == sorted(vals, reverse=True)
    assert all((x["distance_pct"] <= 0) == (x["side"] == "支撐") for x in t["levels"])


def path(n, daily, start=date(2020, 1, 1)):
    out, v, i = {}, 100.0, 0
    while len(out) < n:
        d = start + timedelta(days=i); i += 1
        if d.weekday() < 5:
            v *= 1 + daily * (1.6 if len(out) % 3 else -2.2); out[d.isoformat()] = v
    return out


def test_scorecard_compares_same_window_and_names_overlap():
    bench = path(1400, .002)
    doc = sc.build([{"code": "0050", "category": "核心市值"}, {"code": "X", "category": "股息策略"}, {"code": "NEW"}, {"code": "NONE"}],
                   {"0050": bench, "X": dict(bench), "NEW": dict(list(bench.items())[-60:]), "NONE": {}})
    x = next(r for r in doc["rows"] if r["code"] == "X")
    assert x["periods"]["3"]["corr"] == 1.0 and x["periods"]["3"]["annual_pct"] == x["periods"]["3"]["bench_annual_pct"]
    assert "不算分散" in x["role"] and doc["missing"] == ["NONE"]
    new = next(r for r in doc["rows"] if r["code"] == "NEW")
    assert new["periods"] == {} and "先不評估" in new["role"]


def test_scorecard_rejects_unadjusted_split_and_requires_benchmark():
    bench = path(400, .001); broken = {d: v * (.25 if i > 200 else 1) for i, (d, v) in enumerate(bench.items())}
    assert sc.compare(broken, bench, 1, max(bench)) is None
    with pytest.raises(ValueError):
        sc.build([{"code": "X"}], {"X": bench})
    assert sc.dca_multiple(["2026-01-05", "2026-02-02"], [10, 20]) == pytest.approx(1.5)
    assert sc.drawdown([10, 12, 6, 9]) == -.5


def smtp_factory(monkeypatch, results):
    made = []
    def make(*a, **k):
        m = MagicMock(); r = results[min(len(made), len(results) - 1)]
        m.auth.side_effect = r if isinstance(r, Exception) else None
        m.auth.return_value = (235, b"ok"); made.append(m); return m
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", make); monkeypatch.setattr(mailer.time, "sleep", lambda s: None)
    return made


def test_bad_password_is_reported_once_not_retried(monkeypatch):
    made = smtp_factory(monkeypatch, [smtplib.SMTPAuthenticationError(535, b"5.7.8")])
    with pytest.raises(mailer.MailAuthError, match="應用程式密碼已失效"):
        mailer.connect("a@example.invalid", "secret-value")
    assert len(made) == 1


def test_transient_disconnect_is_retried_and_error_hides_secrets(monkeypatch):
    made = smtp_factory(monkeypatch, [smtplib.SMTPServerDisconnected("x"), None])
    assert mailer.connect("a@example.invalid", "secret-value") is made[1]
    made = smtp_factory(monkeypatch, [smtplib.SMTPServerDisconnected("secret-value")])
    with pytest.raises(RuntimeError) as e:
        mailer.connect("a@example.invalid", "secret-value")
    assert len(made) == 3 and "secret-value" not in str(e.value)


def evening(monkeypatch, flows, to="2026-12-28"):
    docs = {chips.HISTORY_REMOTE: {"days": {"2026-12-28": {"2330": [5, 5]}}, "shares": {"2330": 1000}},
            chips.REPORT_REMOTE: {"rows": [{"code": "2330", "close": 9}], "flow_window": {"to": to}}}
    saved = {}
    monkeypatch.delenv("GITHUB_DATA_REPO", raising=False)
    monkeypatch.setattr(chips, "load_document", lambda l, r: (json.loads(json.dumps(docs[r])), {"durable": True}))
    monkeypatch.setattr(chips, "save_document", lambda d, l, r, m: saved.update({r: d}) or {"durable": True})
    monkeypatch.setattr(chips, "recent_trading_days", lambda end, n: ["2026-12-28", "2026-12-29"])
    monkeypatch.setattr("company.model.daily_jobs.latest_completed_session", lambda now: "2026-12-29")
    monkeypatch.setattr(chips.src, "fetch_institutional", flows); monkeypatch.setattr(chips.time, "sleep", lambda s: None)
    return saved


def test_evening_flow_update_touches_only_flow_fields(monkeypatch):
    saved = evening(monkeypatch, lambda day: {"2330": (7.0, -3.0)})
    assert chips.flows_only() == 0
    row = saved[chips.REPORT_REMOTE]["rows"][0]
    assert row["close"] == 9 and row["foreign_streak"] == 2 and row["trust_streak"] == -1
    assert saved[chips.REPORT_REMOTE]["flow_window"]["to"] == "2026-12-29"


def test_evening_flow_waits_quietly_when_unpublished_or_current(monkeypatch):
    saved = evening(monkeypatch, lambda day: {}); assert chips.flows_only() == 0 and saved == {}
    def never(day): raise AssertionError
    saved = evening(monkeypatch, never, to="2026-12-29"); assert chips.flows_only() == 0 and saved == {}


def test_zero_volume_bar_is_replaced_and_otc_uses_lots(monkeypatch):
    otc = ohlc.parse_tpex_stock_day({"tables": [{"data": [["115/12/28", "27,123", "1", "523.00", "537.00", "508.00", "530.00"]]}]})
    assert otc == [{"date": "2026-12-28", "volume": 27123000, "open": 523.0, "high": 537.0, "low": 508.0, "close": 530.0}]
    monkeypatch.setattr("company.data.market_calendar.is_trading_day", lambda d: d.date().isoformat() == "2026-12-28")
    monkeypatch.setattr(ohlc, "_month", lambda code, month, otc_=False: otc)
    base = [{"date": "2026-12-01", "close": 1, "volume": "5"}, {"date": "2026-12-28", "close": 2, "volume": "0"}]
    out = ohlc.fill_recent("3105.TWO", base, datetime(2026, 12, 29, 20))
    assert len(out) == 2 and out[-1]["close"] == 530.0


def test_digest_email_status_flags_missed_session_after_grace(monkeypatch):
    import app
    tz = timezone(timedelta(hours=8))
    monkeypatch.setattr("company.model.durable_document.load_document", lambda *a, **k: ({"last_sent_date": "2026-12-28"}, {}))
    monkeypatch.setattr("company.model.daily_jobs.latest_completed_session", lambda now: "2026-12-29")
    for hour, late in ((14, False), (16, True)):
        app._digest_email_cache["until"] = 0
        assert app.digest_email_status(datetime(2026, 12, 29, hour, 30, tzinfo=tz))["late"] is late
    app._digest_email_cache.update(until=0, value=None)


def test_flow_history_parses_caches_and_falls_back(monkeypatch):
    from company.data import flow_history as fh
    raw = [{"date": "2026-12-29", "name": n, "buy": b, "sell": 1} for n, b in
           (("Foreign_Investor", 11), ("Foreign_Dealer_Self", 99), ("Investment_Trust", 0))]
    calls = []
    monkeypatch.setattr(fh, "_cache", {}); monkeypatch.setattr(fh, "_query", lambda **k: calls.append(k) or raw)
    assert fh.flows("3105.TWO")["rows"] == [{"date": "2026-12-29", "foreign": 10, "trust": -1}]
    fh.flows("3105"); assert len(calls) == 1 and calls[0]["data_id"] == "3105"
    assert fh.flows("TAIEX")["unit"] == "twd"
    def down(**k): raise OSError
    monkeypatch.setattr(fh, "_cache", {}); monkeypatch.setattr(fh, "_query", down)
    monkeypatch.setattr(fh, "stored_flows", lambda code: [{"date": "d", "foreign": 1, "trust": 2}])
    got = fh.flows("2330"); assert got["rows"] and "近月" in got["source"]
    assert fh.flows("TAIEX")["rows"] == []
    for bad in ("", "../x", "2330&x=1", "ABC"):
        with pytest.raises(ValueError):
            fh.flows(bad)


def test_flow_queries_stop_at_hourly_limit(monkeypatch):
    from company.data import flow_history as fh
    monkeypatch.setattr(fh, "_reads", fh.deque()); monkeypatch.setattr(fh, "HOURLY_LIMIT", 2)
    monkeypatch.setattr(fh, "get", lambda *a, **k: b'{"data": []}')
    fh._query(a=1); fh._query(a=1)
    with pytest.raises(fh.Busy):
        fh._query(a=1)


def test_index_rows_append_only_newer_live_bar(monkeypatch):
    from company.data import flow_history as fh
    base = [{"date": f"2026-{m:02d}-{d:02d}", "open": 1, "max": 2, "min": 1, "close": 2, "Trading_money": 5} for m in (10, 11) for d in range(1, 31)]
    monkeypatch.setattr(fh, "_cache", {}); monkeypatch.setattr(fh, "_query", lambda **k: base)
    bar = lambda d: {"date": d, "open": "1", "high": "2", "low": "1", "close": "1.5", "volume": "0"}
    out = fh.index_rows(lambda: [bar("2026-11-30"), bar("2026-12-01")])
    assert len(out) == 61 and out[-1]["volume"] is None and out[-2]["volume"] == 5
    def boom(): raise OSError
    assert len(fh.index_rows(boom)) == 60


def test_batch_retries_only_failed_symbols(monkeypatch):
    from company.screener import value_rescreen as vr
    calls = []
    def fake(sym, f, sector=None):
        calls.append(sym)
        return {"symbol": sym, "error": "no_price"} if sym == "2408.TW" and calls.count(sym) < 3 else {"symbol": sym, "price": 1}
    monkeypatch.setattr(vr, "evaluate", fake); monkeypatch.setattr(vr.time, "sleep", lambda s: None)
    out = vr.rescreen_all(["1101.TW", "2408.TW"], {}, {}, retry_waits=(1, 1))
    assert [r.get("price") for r in out] == [1, 1] and calls == ["1101.TW", "2408.TW", "2408.TW", "2408.TW"]
    calls.clear()
    assert vr.rescreen_all(["2408.TW"], {}, {})[0]["error"] and len(calls) == 1
