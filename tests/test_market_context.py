from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import app
import market_context


def test_fx_and_market():
    raw = "".join(f'<span>2026/12/{d:02}</span></td><td data-th="NTD/USD"><span>33.00{d}</span>' for d in range(1,7))
    fx = market_context.parse("fx", raw.encode())
    assert fx["rate"] == 33.006 and fx["previous"] == 33.005 and fx["base"] == 33.001
    raw = '{"date":"20261215","fields":["單位名稱","買賣差額"],"data":[["外資及陸資(不含外資自營商)","-1,200"]]}'
    assert market_context.parse("market", raw.encode()) == {"net":-1200,"date":"2026-12-15"}


def test_chart_uses_shares_for_mis_and_preserves_yahoo_units():
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    quote = {"marketDate":today, "regularMarketPrice":11, "volume":123}
    for symbol in ["1234.TW","1234.TWO"]:
        for mis in [True,False]:
            with patch.object(app,"fetch_twse_mis_quotes",return_value=[quote] if mis else []), \
                 patch.object(app,"fetch_yahoo_intraday_quotes",return_value=[quote]):
                rows = [{"date":today}]
                if symbol.endswith(".TW"):
                    rows = app.merge_live_quote_into_history(symbol,rows)
                with patch.object(app,"fetch_history",return_value=rows):
                    assert app.kline_chart_payload(symbol)["daily"]["volume"] == [123000 if mis else 123]


def test_tpex_official_openapi_fallback():
    import json
    import pytest
    row = {"Date":"1151215","SecuritiesCompanyCode":"1234",
           "Foreign Investors include Mainland Area Investors (Foreign Dealers excluded)-Difference":"-3,000"}
    parsed = market_context.parse("TWO_OPEN",json.dumps([row]))
    assert parsed == {"date":"2026-12-15","shares":{"1234":-3000},"trust":{"1234":None}}
    with pytest.raises(ValueError):
        market_context.parse("TWO_OPEN",json.dumps([row,{**row,"Date":"1151214"}]))
