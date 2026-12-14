"""Regressions for the 2026-12-14 display/quote fixes (offline)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch

import pytest

import app
from company.model.intraday_flash import build_flash

TAIPEI = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parents[1]


def test_mis_keeps_otc_symbols_requested_as_two():
    payload = {"msgArray": [
        {"c": "5536", "ex": "otc", "n": "聖暉", "z": "702.00", "y": "687.00",
         "d": "20261214", "t": "09:20:00", "o": "690", "h": "705", "l": "688", "v": "120"},
        {"c": "2330", "ex": "tse", "n": "台積電", "z": "2015.00", "y": "2010.00",
         "d": "20261214", "t": "09:20:00", "o": "2010", "h": "2020", "l": "2005", "v": "900"},
    ]}
    with patch.object(app, "http_json", return_value=payload):
        rows = app.fetch_twse_mis_quotes(["5536.TWO", "2330.TW"])
    by_symbol = {row["symbol"]: row for row in rows}
    assert set(by_symbol) == {"5536.TWO", "2330.TW"}
    assert by_symbol["5536.TWO"]["regularMarketPrice"] == pytest.approx(702.0)
    assert by_symbol["5536.TWO"]["source"] == "TPEx/TWSE MIS"


def _yahoo_chart(stamp: int, close: float) -> dict:
    return {"chart": {"result": [{
        "meta": {"previousClose": 39.1, "shortName": "E.SUN"},
        "timestamp": [stamp],
        "indicators": {"quote": [{"open": [close], "high": [close], "low": [close],
                                   "close": [close], "volume": [10]}]},
    }]}}


def test_yahoo_intraday_price_rounded_to_cents():
    stamp = int(datetime(2026, 12, 14, 9, 20, tzinfo=TAIPEI).timestamp())
    with patch.object(app, "yahoo_json", return_value=_yahoo_chart(stamp, 38.599998474121094)):
        rows = app.fetch_yahoo_intraday_quotes(["2884.TW"])
    assert rows[0]["regularMarketPrice"] == 38.6


def test_previous_session_yahoo_bar_is_not_flagged_as_intraday():
    friday_close = int(datetime(2026, 12, 11, 13, 30, tzinfo=TAIPEI).timestamp())
    stale = {"symbol": "5536.TWO", "regularMarketPrice": 687.0, "regularMarketTime": friday_close,
             "marketDate": "2026-12-11", "source": "Yahoo 1m intraday"}
    monday = datetime(2026, 12, 14, 1, 20, tzinfo=timezone.utc)  # 09:20 Taipei

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return monday if tz is None else monday.astimezone(tz)

    with patch.object(app, "datetime", FrozenDatetime), \
            patch.object(app, "load_market_snapshots", return_value={}), \
            patch.object(app, "fetch_twse_mis_quotes", return_value=[]), \
            patch.object(app, "fetch_official_daily_quotes", return_value=[]), \
            patch.object(app, "is_tw_market_session", return_value=True), \
            patch.object(app, "fetch_yahoo_intraday_quotes", return_value=[dict(stale)]):
        result = app.fetch_quote(["5536.TWO"])
    quote = result["quoteResponse"]["result"][0]
    assert quote["staleSession"] is True
    assert "非盤中" in quote["realtimeStatus"]


def _flash_state():
    return {"as_of": "2026-12-11", "evaluations": [{
        "symbol": "5536.TWO", "name": "聖暉", "as_of": "2026-12-11", "quality_pass": True,
        "action": "accumulate", "decision": "可分批研究", "entry_range": [650.0, 700.0],
        "rank_score": 80, "is_etf": False, "price": 687.0,
    }]}


def test_flash_ignores_previous_session_price_during_market_hours():
    friday_close = int(datetime(2026, 12, 11, 13, 30, tzinfo=TAIPEI).timestamp())
    quotes = {"5536.TWO": {"regularMarketPrice": 687.0, "regularMarketTime": friday_close,
                           "source": "Yahoo 1m intraday"}}
    doc = build_flash(_flash_state(), quotes, now=datetime(2026, 12, 14, 9, 15, tzinfo=TAIPEI))
    assert doc["items"][0]["live_price"] is None
    assert doc["items"][0]["position"] == "無即時報價"


def test_flash_keeps_same_day_price():
    today = int(datetime(2026, 12, 14, 9, 14, tzinfo=TAIPEI).timestamp())
    quotes = {"5536.TWO": {"regularMarketPrice": 691.999, "regularMarketTime": today,
                           "source": "TPEx/TWSE MIS"}}
    doc = build_flash(_flash_state(), quotes, now=datetime(2026, 12, 14, 9, 15, tzinfo=TAIPEI))
    assert doc["items"][0]["live_price"] == 692.0
    assert doc["items"][0]["position"] == "落在買進區內"


def test_market_ranking_options_are_unambiguous():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    start = html.index('id="marketResearchMode"')
    select = html[start:html.index("</select>", start)]
    import re
    labels = re.findall(r"<option[^>]*>([^<]+)</option>", select)
    assert len(labels) == len(set(labels)), labels


NODE = shutil.which("node")

VM_TEST = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(process.argv[1], "utf8");
function capture(name) {
  const start = source.search(new RegExp(`^(?:async )?function ${name}\\(`, "m"));
  assert.ok(start >= 0, `missing function ${name}`);
  const tail = source.slice(start);
  const end = /\r?\n\}\r?(?:\n|$)/.exec(tail);
  return tail.slice(0, end.index + end[0].length);
}
const ctx = {dailyValueState: null, asArray: v => Array.isArray(v) ? v : []};
vm.createContext(ctx);
for (const name of ["fmtPrice", "currentEvaluation", "dataQualityBadge", "premarketLabels"]) vm.runInContext(capture(name), ctx);
assert.equal(ctx.fmtPrice(38.599998474121094), "38.60");
assert.equal(ctx.fmtPrice(null), "—");
// Missing data_quality must not render a green High badge.
assert.equal(ctx.dataQualityBadge({symbol: "9999.TW"}), "");
assert.match(ctx.dataQualityBadge({symbol: "9999.TW", data_quality: {valuation: "high"}}), /DQ: High/);
// Today's insufficient evaluation overrides the frozen card's High.
ctx.dailyValueState = {evaluations: [{symbol: "2884.TW", decision: "資料不足，暫停判定"}]};
const badge = ctx.dataQualityBadge({symbol: "2884.TW", data_quality: {valuation: "high"}});
assert.match(badge, /今日不足/);
assert.doesNotMatch(badge, /DQ: High/);
// Premarket bucket label and decision must not repeat each other.
assert.deepEqual([...ctx.premarketLabels("可分批研究", "可分批研究")], ["可分批研究"]);
assert.deepEqual([...ctx.premarketLabels("等待止跌／觀察", "等待止跌")], ["等待止跌"]);
assert.deepEqual([...ctx.premarketLabels("等待止跌／觀察", "續列觀察")], ["等待止跌／觀察", "續列觀察"]);
assert.deepEqual([...ctx.premarketLabels("", "等待止跌")], ["等待止跌"]);
console.log("ok");
"""


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_frontend_dq_badge_and_price_format():
    result = subprocess.run([NODE, "-e", VM_TEST, str(ROOT / "web" / "app.js")],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_ledger_chip_pillar_ignores_card_replacement_note():
    source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert '/^本卡取代|^凍結當下/' in source
    assert 'claim.includes("買") || claim.includes("賣")' not in source


def test_premarket_label_deduplicated():
    source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "premarketLabels(w.bucket_label, w.decision)" in source
