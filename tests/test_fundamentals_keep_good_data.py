"""2026-12-11 regression: FinMind 402 + Yahoo fallback overwrote 20 complete records."""
from __future__ import annotations

from unittest.mock import patch

from company.data.value_fundamentals import refresh_pool

QUOTA = "RuntimeError: FinMind TaiwanStockFinancialStatements 2884: HTTPError: HTTP Error 402: Payment Required"


def _complete(code, period="2026-09-30", source="FinMind"):
    return {"symbol": code, "source": source, "refreshed_at": "2026-11-13T00:00:00+00:00",
            "quarterly": [{"period": period}],
            "completeness": {"complete": True, "score": 5, "total": 5}}


def _yahoo_partial(code, period="2025-12-31"):
    return {"symbol": code, "source": "Yahoo Finance fallback", "refreshed_at": "2026-12-11T06:27:00+00:00",
            "quarterly": [{"period": period}], "finmind_error": QUOTA,
            "completeness": {"complete": False, "score": 3, "total": 5}}


def _pool(*codes):
    return {"as_of": "2026-12-01", "stocks": [{"symbol": f"{c}.TW", "name": c} for c in codes]}


def test_worse_fallback_does_not_replace_complete_record():
    existing = {"stocks": {"2884": _complete("2884")}}
    with patch("company.data.value_fundamentals.fetch_stock", return_value=_yahoo_partial("2884")):
        doc, meta = refresh_pool(_pool("2884"), existing, batch_size=1)
    kept = doc["stocks"]["2884"]
    assert kept["source"] == "FinMind"
    assert kept["completeness"]["complete"] is True
    assert "402" in kept["last_refresh_error"]
    assert meta["refreshed"] == [] and "2884" in meta["kept_previous"]
    assert doc["coverage"]["complete"] == 1


def test_fallback_after_quota_uses_yahoo_only():
    existing = {"stocks": {"2884": _complete("2884")}}
    existing["stocks"]["2884"]["refreshed_at"] = "2026-11-01T00:00:00+00:00"
    calls = []

    def fake(code, name, use_finmind=True):
        calls.append((code, use_finmind))
        return _yahoo_partial(code)

    # 1111 has no record and is fetched first; it hits the quota, so 2222 (also new) uses Yahoo only.
    with patch("company.data.value_fundamentals.fetch_stock", side_effect=fake):
        refresh_pool(_pool("1111", "2222", "2884"), existing, batch_size=3)
    assert calls == [("1111", True), ("2222", False)]  # complete 2884 is not fetched after the quota hit


def test_complete_but_older_fallback_does_not_replace_newer_record():
    existing = {"stocks": {"2884": _complete("2884", period="2026-09-30")}}
    older = _complete("2884", period="2025-12-31", source="Yahoo Finance fallback")
    with patch("company.data.value_fundamentals.fetch_stock", return_value=older):
        doc, _ = refresh_pool(_pool("2884"), existing, batch_size=1)
    assert doc["stocks"]["2884"]["quarterly"][-1]["period"] == "2026-09-30"


def test_better_result_replaces_incomplete_record():
    existing = {"stocks": {"2884": _yahoo_partial("2884")}}
    fresh = _complete("2884", period="2026-09-30")
    with patch("company.data.value_fundamentals.fetch_stock", return_value=fresh):
        doc, meta = refresh_pool(_pool("2884"), existing, batch_size=1)
    assert doc["stocks"]["2884"]["source"] == "FinMind"
    assert meta["refreshed"] == ["2884"]


def test_kept_record_rotates_to_back_of_refresh_order():
    """A record kept after a worse fetch must not block later stocks forever."""
    older = _complete("2884")
    newer = {**_complete("2330"), "refreshed_at": "2026-11-20T00:00:00+00:00"}
    existing = {"stocks": {"2884": older, "2330": newer}}
    with patch("company.data.value_fundamentals.fetch_stock",
               side_effect=lambda code, *a, **k: {**_yahoo_partial(code), "finmind_error": "partial"}):
        doc, meta = refresh_pool(_pool("2884", "2330"), existing, batch_size=1)
    assert "2884" in meta["kept_previous"]
    seen = []
    with patch("company.data.value_fundamentals.fetch_stock",
               side_effect=lambda code, *a, **k: seen.append(code) or _yahoo_partial(code)):
        refresh_pool(_pool("2884", "2330"), doc, batch_size=1)
    assert seen == ["2330"]
