from datetime import date, timedelta
from unittest.mock import Mock
import pytest
import etf_risk as risk


def test_metrics_drawdown_and_denominator():
    m = risk.metrics([100, 110, 88, 99])
    assert m["drawdown"] == -20 and m["total"] == -1
    assert risk.metrics([1, 1, 1])["sharpe"] is None
    assert risk.metrics([1, 2, 3])["sortino"] is None


def test_common_dates_and_complete_years():
    start = date(2022, 11, 15)
    a = {start + timedelta(days=i): 100+i/100 for i in range(800)
         if (start + timedelta(days=i)).weekday() < 5}
    b = dict(a)
    del b[max(b)]
    result = risk.compare(a, b)
    assert result["as_of"] == str(max(b))
    assert [w["end"][:4] for w in result["years"]] == ["2023", "2024"]
    assert set(result["periods"]) == {"1"}
    b[sorted(b)[-10]] = 2
    assert not risk.compare(a, b)["periods"]
    with pytest.raises(ValueError):
        risk.compare(a, {})


def test_adjusted_only_and_close_cutoff():
    d = {"meta":{"symbol":"0050.TW","currency":"TWD"},
         "timestamp":[0,86400,172800],
         "indicators":{"adjclose":[{"adjclose":[1,None,3]}]}}
    raw = {"chart":{"result":[d]}}
    assert risk.prices(raw, "0050.TW", date(1970,1,2)) == {date(1970,1,1):1}
    with pytest.raises(ValueError):
        risk.prices(raw, "0056.TW", date.today())


def test_only_distinct_catalog_funds(monkeypatch):
    fetch = Mock()
    monkeypatch.setattr(risk.research, "cached", lambda *args: {"0050":"0050.TW"})
    for pair in ["0050", "0050,0050", "0050,2330", "0050,0056,006208"]:
        with pytest.raises(ValueError):
            risk.report(pair,fetch)
    fetch.assert_not_called()
