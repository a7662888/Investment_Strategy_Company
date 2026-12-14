"""Regressions for the 2026-12-14 full-site bug sweep (offline)."""
from pathlib import Path
import json
import shutil
import subprocess

import pytest

import etf_research

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")

CAPTURE = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
function capture(source, name) {
  const start = source.search(new RegExp(`^(?:async )?function ${name}\\(`, "m"));
  assert.ok(start >= 0, `missing function ${name}`);
  const tail = source.slice(start);
  const end = /\r?\n\}\r?(?:\n|$)/.exec(tail);
  return tail.slice(0, end.index + end[0].length);
}
"""

APP_TEST = CAPTURE + r"""
const app = fs.readFileSync(process.argv[1], "utf8");
const ctx = {livePrices: {}};
vm.createContext(ctx);
for (const name of ["fmtPrice", "freshnessBadge"]) vm.runInContext(capture(app, name), ctx);
// Range numbers are shown to the cent, never as raw floats.
ctx.livePrices["2884.TW"] = 18.2;
let html = ctx.freshnessBadge({symbol: "2884.TW", entry_range: [15.73, 17.1], reference_price: 16.5, data_cutoff: "2026-12-01"});
assert.match(html, /上緣 17\.10/);
assert.match(html, /凍結區間已過時/);
// Already above the range when the card was frozen: not "stale".
ctx.livePrices["2882.TW"] = 95.0;
html = ctx.freshnessBadge({symbol: "2882.TW", entry_range: [76.13, 82.35], reference_price: 93.1, data_cutoff: "2026-12-01"});
assert.match(html, /本卡凍結時價格已在區間之上/);
assert.doesNotMatch(html, /凍結區間已過時/);
ctx.livePrices["2330.TW"] = 57.5;
html = ctx.freshnessBadge({symbol: "2330.TW", entry_range: [50, 60], reference_price: 55, data_cutoff: "2026-12-01"});
assert.match(html, /50\.00–60\.00/);
console.log("ok");
"""

LAB_TEST = CAPTURE + r"""
const lab = fs.readFileSync(process.argv[1], "utf8");
const ctx = {};
vm.createContext(ctx);
for (const name of ["labPrice", "fundamentalsDenominator"]) vm.runInContext(capture(lab, name), ctx);
assert.equal(ctx.labPrice(78.4), "78.40");
assert.equal(ctx.labPrice(394), "394.00");
assert.equal(ctx.labPrice(null), "—");
assert.equal(ctx.fundamentalsDenominator({coverage: {present: 200, complete: 180, missing: 0}}, {}), 200);
assert.equal(ctx.fundamentalsDenominator({}, {mother_pool: 150}), 150);
console.log("ok");
"""


def _run(script: str, path: Path) -> None:
    result = subprocess.run([NODE, "-e", script, str(path)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_ledger_freshness_badge_formats_and_wording():
    _run(APP_TEST, ROOT / "web" / "app.js")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_lab_status_price_and_fundamentals_denominator():
    _run(LAB_TEST, ROOT / "web" / "lab-status.js")


def test_ledger_entry_range_uses_price_format():
    source = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "`${s.entry_range[0]} - ${s.entry_range[1]}`" not in source
    assert "fmtPrice(s.entry_range[0])" in source


def test_lab_status_no_hardcoded_100_and_taipei_time():
    source = (ROOT / "web" / "lab-status.js").read_text(encoding="utf-8")
    assert "}/100`" not in source
    assert 'timeZone: "Asia/Taipei"' in source


def test_etf_names_are_unescaped():
    row = etf_research.normalize_basic({"基金代號": "00646", "基金簡稱": "元大S&amp;P500", "基金類型": "國外成分證券指數股票型基金"})
    assert row["name"] == "元大S&P500"
    data = [{"stockNo": f"009{i:02d}", "stockName": "測試S&amp;P"} for i in range(20)]
    tpex = etf_research.normalize_tpex({"data": data}, set())
    assert tpex[0]["name"] == "測試S&P"
    assert tpex[0]["benchmark"] == "未揭露"
    basics = json.loads((ROOT / "web" / "etf-basics.json").read_text(encoding="utf-8"))
    assert not [r["name"] for r in basics["rows"] if "&amp;" in r["name"]]


def test_etf_benchmark_skips_placeholder():
    row = etf_research.normalize_basic({"基金代號": "0050", "基金簡稱": "元大台灣50", "基金類型": "國內成分證券指數股票型基金",
                                        "績效指標中文名稱": "不適用", "標的指數/追蹤指數名稱": "臺灣50指數"})
    assert row["benchmark"] == "臺灣50指數"
    row = etf_research.normalize_basic({"基金代號": "0050", "基金類型": "x", "績效指標中文名稱": "不適用"})
    assert row["benchmark"] == "未揭露"


def test_etf_page_share_change_is_integer_and_benchmark_placeholder():
    source = (ROOT / "web" / "etf.js").read_text(encoding="utf-8")
    assert "signedCount(change?.shares_change)" in source
    assert "benchmarkText(row.benchmark)" in source


def test_tpex_index_name_is_kept():
    data = [{"stockNo": f"009{i:02d}", "stockName": "x", "indexName": "Known index"} for i in range(20)]
    assert etf_research.normalize_tpex({"data": data}, set())[0]["benchmark"] == "Known index"
