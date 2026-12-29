# -*- coding: utf-8 -*-
"""價值引擎每週重篩（TASK-018）。

背景：價值論點卡是凍結快照（shadow 驗證需不可竄改），但先前**沒有任何排程重新評估**，
導致清單永遠停在 2026-06-26，且 4 檔 accumulate 有 3 檔早已漲出買進區間仍顯示可買。

本模組每週重跑「規則層」（不需 LLM）：
  1. 以最新價格重算估值位階（個股 PE/PB 百分位、ETF 還原權值價百分位）
  2. 套 tw_value_method v2.2 規則重新判定 action（含金控／景氣／零售 sector schema）
  3. 與現行凍結卡比對 → 只有「判定改變」才凍新卡（revision_of），避免帳本無謂膨脹

基本面（ROE／margins／負債／OCF）取自 data/value_fundamentals.json 季度快照；
季報更新頻率本就是每季，不需每週重抓。
"""
from __future__ import annotations

import json
import math
import calendar
from collections import Counter
import os
import statistics
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from company.model.value_policy import CYCLICAL, FINHOLD
from company.model.fundamental_policy import evaluate_fundamentals

ROOT = Path(__file__).resolve().parents[2]
FUNDAMENTALS = ROOT / "data" / "value_fundamentals.json"

# v2.2 sector schema
RETAIL = {"1216", "2912"}
EMS = {"2317", "4938", "2382", "3231", "2356", "6669"}
LEASING = {"5871", "9941"}
TH = dict(roe_ttm=12.0, gpm=20.0, opm=8.0, eq=0.6, debt=60.0,
          cyc_pb=25.0, cyc_roe_floor=5.0, ret_roe=12.0, ret_ocfni=0.8, ret_pb=50.0,
          ems_roe=12.0, ems_ocfni=0.5, ems_debt=90.0, lease_roe=10.0)

# B 級（tier_b_v1，v2.5 shadow）：正式門檻 TH 不變，另列「只差一項、且合乎下列原則」的標的並行觀察。
# 門檻用原則定，不為個別股票調整；B 級不進正式候選與 Decision Ledger。
TIER_B = dict(
    band=0.10,                   # 單一項目與門檻差距在一成內
    fin_roe=9.0,                 # 金融保險業 ROE：公股行庫型金控長期 8–11%，12% 等於全數排除
    capital_intensive_debt=75.0, # 資本密集產業負債比上限（generic 門檻 60%）
    cash_quarters=8,             # 現金轉換改看近八季累計，排除備貨墊款造成的短期波動
)
FINANCIAL_SECTORS = {"金融保險業", "金融"}
# 官方產業別名稱，另含舊手寫名單的標籤（母池尚未依新規則月更前仍會出現）。
CAPITAL_INTENSIVE_SECTORS = {
    "航運業", "建材營造業", "電機機械", "油電燃氣業", "通信網路業", "觀光餐旅", "水泥工業", "鋼鐵工業",
    "航運", "營建", "重電", "電信", "水泥", "觀光",
}

_OFFICIAL_CLOSE_CACHE: dict[str, dict] | None = None


def _roc_date(value: object) -> str | None:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) != 7:
        return None
    try:
        return date(int(digits[:3]) + 1911, int(digits[3:5]), int(digits[5:7])).isoformat()
    except ValueError:
        return None


def _number(value: object) -> float | None:
    text = str(value or "").replace(",", "").strip()
    if text in ("", "--", "---"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _official_closes() -> dict[str, dict]:
    """Latest completed TWSE/TPEx closes, fetched once per batch.

    Yahoo can publish a provisional Taiwan daily candle before the market opens and
    can lag the completed candle well into the next day.  The exchange snapshots are
    therefore the close-of-record for the newest session; Yahoo remains the long
    history provider.
    """
    global _OFFICIAL_CLOSE_CACHE
    if _OFFICIAL_CLOSE_CACHE is not None:
        return _OFFICIAL_CLOSE_CACHE
    output: dict[str, dict] = {}
    feeds = (
        ("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", ".TW",
         "Code", "ClosingPrice", "TWSE OpenAPI"),
        ("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes", ".TWO",
         "SecuritiesCompanyCode", "Close", "TPEx OpenAPI"),
    )
    for url, suffix, code_key, close_key, source in feeds:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "investment-value-close/1.0"})
            with urllib.request.urlopen(req, timeout=30) as response:
                rows = json.loads(response.read().decode("utf-8"))
            for item in rows if isinstance(rows, list) else []:
                code = str(item.get(code_key) or "").strip()
                close = _number(item.get(close_key))
                close_date = _roc_date(item.get("Date"))
                if code and close is not None and close_date:
                    output[f"{code}{suffix}"] = {
                        "date": close_date, "close": close, "source": source,
                    }
        except Exception:
            # Availability of one official feed must not take down the other market;
            # the caller still has a Yahoo fallback and a freshness fail-closed gate.
            continue
    # 券商快照覆蓋交易所 feed，但只在日期較新時：交易所仍是預設 close-of-record，
    # Shioaji 的角色是補上交易所尚未發布的那一兩天。
    for symbol, row in _shioaji_closes().items():
        existing = output.get(symbol)
        if not existing or row["date"] > existing["date"]:
            output[symbol] = row
    _OFFICIAL_CLOSE_CACHE = output
    return output


def _shioaji_closes() -> dict[str, dict]:
    """永豐盤後快照作為 close-of-record 的補充來源。

    交易所 OpenAPI 經常延遲一至兩個交易日發布（實測 2026-09-22 19:53 仍停在
    09-21），而既有規則在官方未發布當日收盤時會丟棄 Yahoo 的當日 K 線，
    結果是整個系統長期落後——這是業主長期回報「資料過期」的結構性來源。
    券商自有行情是當日即得且已與 Yahoo／TWSE 三方交叉驗證一致，足以補上這段。

    只採用**已完成的交易日**：當日資料需過台北 14:00 才視為定稿，
    與 _yahoo_history 的未完成 bar 護欄同一標準。
    """
    try:
        from company.model.durable_document import load_document

        document, _ = load_document(
            ROOT / "data" / "shioaji_snapshot.json",
            os.environ.get("SHIOAJI_SNAPSHOT_PATH", "market/shioaji_snapshot.json"),
        )
    except Exception:  # noqa: BLE001 - 沒有快照就退回交易所 feed，不得讓重評失敗
        return {}
    if not document:
        return {}
    trade_date = document.get("trade_date")
    if not isinstance(trade_date, str):
        return {}
    try:
        if datetime.fromisoformat(trade_date).date().isoformat() != trade_date:
            return {}
    except ValueError:
        return {}
    taipei_now = datetime.now(timezone(timedelta(hours=8)))
    today = taipei_now.date().isoformat()
    if trade_date > today or (trade_date == today and taipei_now.hour < 14):
        return {}

    output: dict[str, dict] = {}
    for symbol, row in (document.get("snapshots") or {}).items():
        if row.get("timestamp_status") in ("invalid", "future", "stale"):
            continue
        # Legacy rows lack a date; newer rows must agree with the batch label.
        if "trade_date" in row and row["trade_date"] != trade_date:
            continue
        close = _number(row.get("close"))
        if close is not None and close > 0:
            output[symbol] = {"date": trade_date, "close": close, "source": "Shioaji snapshots"}
    return output


def latest_official_close_date(symbols: list[str] | None = None) -> str | None:
    """官方收盤的「本池」共識日期。

    不可跨市場取 max()：上市與上櫃發布時間不同步。實測 2026-09-11 17:44，
    TWSE 仍是 09-10（1379 檔）而 TPEx 已是 09-11（11193 檔），max() 因此回 09-11，
    但母池幾乎都是上市股、狀態只到 09-10，守門遂判定「狀態落後」而整份拒存。

    傳入 symbols 時只看這些標的的官方日期，回答的才是真正該問的問題：
    「就我們評估的這批標的而言，交易所已公布到哪一天」。
    """
    rows = _official_closes()
    if symbols:
        dates = [rows[symbol]["date"] for symbol in symbols
                 if symbol in rows and rows[symbol].get("date")]
    else:
        dates = [row.get("date") for row in rows.values() if row.get("date")]
    if not dates:
        return None
    counts = Counter(dates)
    threshold = max(counts.values()) / 2
    return max(date for date, count in counts.items() if count >= threshold)


# ---------- 資料取得 ----------
def _quote_value(quote: dict, key: str, i: int) -> float | None:
    values = quote.get(key) or []
    value = values[i] if i < len(values) else None
    return float(value) if value is not None else None


def _yahoo_history(symbol: str, days: int = 400) -> list[dict]:
    end = datetime.now() + timedelta(days=1)
    start = end - timedelta(days=days)
    params = {"period1": str(int(start.timestamp())), "period2": str(int(end.timestamp())),
              "interval": "1d", "events": "history", "includeAdjustedClose": "true"}
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        payload = json.loads(r.read().decode())
    res = (payload.get("chart") or {}).get("result")
    if not res:
        return []
    r0 = res[0]
    ts = r0.get("timestamp") or []
    q = r0["indicators"]["quote"][0]
    adj = ((r0.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or []
    rows = []
    for i, t in enumerate(ts):
        if q["close"][i] is None:
            continue
        rows.append({"date": datetime.fromtimestamp(t, timezone.utc).astimezone(
                         timezone(timedelta(hours=8))).date().isoformat(),
                     "close": float(q["close"][i]),
                     "adj_close": float(adj[i]) if i < len(adj) and adj[i] is not None else float(q["close"][i]),
                     # 開高低量供 K 線佐證（kline_signals）使用；缺值時該模組以收盤代替。
                     **{key: _quote_value(q, key, i) for key in ("open", "high", "low", "volume")},
                     "source": "Yahoo Finance"})
    # Yahoo 會在台股開盤前就先建立當日 K 線，盤中也持續更新。若照單全收，
    # 系統會把「尚未收盤的當日價」當成收盤價寫進決策與凍結紀錄
    # （實測 2026-08-31 04:57、台股未開盤，Yahoo 已回當日 bar）。
    # 台股 13:30 收盤，保守以台北 14:00 為界：未過收盤即剔除當日未完成 bar。
    taipei_now = datetime.now(timezone(timedelta(hours=8)))
    today = taipei_now.date().isoformat()
    if rows and rows[-1]["date"] == today and taipei_now.hour < 14:
        rows.pop()

    # A prior session is final even when a weekend rescreen runs before
    # 14:00. Never use a same-day provisional or future official snapshot.
    official = _official_closes().get(symbol)
    if official and (official["date"] < today or
                     (official["date"] == today and taipei_now.hour >= 14)):
        official_date = official["date"]
        if rows and rows[-1]["date"] == today and official_date < today:
            rows.pop()
        if not rows or official_date > rows[-1]["date"]:
            ratio = (rows[-1]["adj_close"] / rows[-1]["close"]) if rows and rows[-1]["close"] else 1.0
            rows.append({
                "date": official_date, "close": official["close"],
                "adj_close": official["close"] * ratio, "source": official["source"],
            })
        elif official_date == rows[-1]["date"]:
            ratio = rows[-1]["adj_close"] / rows[-1]["close"] if rows[-1]["close"] else 1.0
            rows[-1].update(
                close=official["close"], adj_close=official["close"] * ratio,
                source=official["source"],
            )
    return rows


def _finmind_per(symbol: str, years: int = 3, attempts: int = 3) -> list[dict]:
    """個股 PER/PBR 歷史（估值百分位用）。

    FinMind 免費層會限流；若這裡靜默回空，呼叫端會把「查不到估值」誤判成「估值偏貴→watch」，
    在每週自動排程中可能凍下錯誤的卡。故加重試與節流，並讓呼叫端能區分「真的沒資料」。
    """
    token = os.environ.get("FINMIND_TOKEN", "")
    code = symbol.replace(".TW", "").replace(".TWO", "")
    start = (date.today() - timedelta(days=365 * years)).isoformat()
    params = {"dataset": "TaiwanStockPER", "data_id": code, "start_date": start}
    if token:
        params["token"] = token
    url = "https://api.finmindtrade.com/api/v4/data?" + urllib.parse.urlencode(params)
    for i in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                data = (json.loads(r.read().decode()) or {}).get("data") or []
            if data:
                return data
        except Exception:
            pass
        time.sleep(2.0 * (i + 1))          # 退避後重試
    return []


# ---------- 指標 ----------
def _finite_number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _quarter_sequence_error(quarterly: list[dict], count: int) -> str | None:
    """Validate complete chronological quarter-end dates for every TTM input."""
    if len(quarterly) != count:
        return "requires_four_quarters" if count == 4 else "requires_consecutive_quarters"
    ordinals: list[int] = []
    for row in quarterly:
        try:
            period = date.fromisoformat(str(row.get("period") or ""))
            if period.month not in (3, 6, 9, 12) or period.day != calendar.monthrange(period.year, period.month)[1]:
                return "invalid_quarter_period"
            ordinals.append(period.year * 4 + (period.month // 3 - 1))
        except (ValueError, TypeError):
            return "invalid_quarter_period"
    if any(right - left != 1 for left, right in zip(ordinals, ordinals[1:])):
        return "nonconsecutive_quarters"
    return None


def _ttm(quarterly: list[dict], key: str):
    latest = quarterly[-4:]
    if _quarter_sequence_error(latest, 4):
        return None
    vals = [_finite_number(q.get(key)) for q in latest]
    if any(value is None for value in vals):
        return None
    total = sum(vals)
    return total if math.isfinite(total) else None


def _avg(quarterly: list[dict], key: str):
    total = _ttm(quarterly, key)
    return total / 4 if total is not None else None


def _earnings_quality_ttm(quarterly: list[dict], count: int = 4) -> tuple[float | None, str | None]:
    """Ratio of `count` consecutive stand-alone quarterly OCF/NI sums (default four).

    Averaging quarter-level ratios weights a small-profit quarter as heavily as
    a large-profit quarter and can invert the quality conclusion.
    """
    latest = quarterly[-count:]
    sequence_error = _quarter_sequence_error(latest, count)
    if sequence_error:
        return None, sequence_error
    ocfs: list[float] = []
    profits: list[float] = []
    for row in latest:
        try:
            for field, values in (("operating_cash_flow", ocfs), ("net_income", profits)):
                value = row.get(field)
                if isinstance(value, bool) or value is None:
                    return None, f"missing_{field}"
                number = float(value)
                if not math.isfinite(number):
                    return None, f"nonfinite_{field}"
                values.append(number)
        except (ValueError, TypeError, OverflowError):
            return None, "invalid_quarter_data"
    denominator = sum(profits)
    numerator = sum(ocfs)
    if not math.isfinite(denominator) or not math.isfinite(numerator):
        return None, "nonfinite_ttm_sums"
    if denominator <= 0:
        return None, "nonpositive_ttm_net_income"
    ratio = numerator / denominator
    if not math.isfinite(ratio):
        return None, "nonfinite_ttm_ratio"
    return ratio, None


def _growth_pct(current: object, prior: object) -> float | None:
    current_f, prior_f = _finite_number(current), _finite_number(prior)
    if current_f is None or prior_f is None or prior_f <= 0:
        return None
    result = (current_f / prior_f - 1.0) * 100.0
    return round(result, 2) if math.isfinite(result) else None


def _fundamental_trend(info: dict) -> dict:
    """Build point-in-time deterioration inputs from already persisted statements."""
    quarterly = info.get("quarterly") or []
    monthly = info.get("monthly_revenue") or []
    latest = quarterly[-1] if quarterly else {}
    # A missing quarter must not turn an 18-month comparison into a YoY label.
    try:
        period = date.fromisoformat(str(latest.get("period") or ""))
        prior_period = period.replace(year=period.year - 1).isoformat()
        year_ago = next((row for row in reversed(quarterly[:-1]) if row.get("period") == prior_period), {})
    except ValueError:
        year_ago = {}

    def declining_two_quarters(key: str) -> bool | None:
        recent = quarterly[-3:]
        values = [_finite_number(row.get(key)) for row in recent]
        if _quarter_sequence_error(recent, 3) or any(value is None for value in values):
            return None
        return values[0] > values[1] > values[2]

    monthly_yoys = [_finite_number(row.get("yoy")) for row in monthly]
    negative_streak = None
    if monthly_yoys:
        negative_streak = 0
        for value in reversed(monthly_yoys):
            if value is None:
                negative_streak = None
                break
            if value >= 0:
                break
            negative_streak += 1
    earnings_quality, earnings_quality_reason = _earnings_quality_ttm(quarterly)
    latest_debt = _finite_number(latest.get("debt_ratio"))
    prior_debt = _finite_number(year_ago.get("debt_ratio"))
    debt_change = (
        round(float(latest_debt) - float(prior_debt), 2)
        if latest_debt is not None and prior_debt is not None else None
    )
    if debt_change is not None and not math.isfinite(debt_change):
        debt_change = None
    monthly_mean = (sum(monthly_yoys[-3:]) / 3
                    if len(monthly_yoys) >= 3 and all(value is not None for value in monthly_yoys[-3:]) else None)
    if monthly_mean is not None and not math.isfinite(monthly_mean):
        monthly_mean = None
    result = {
        "latest_period": latest.get("period"),
        "quarterly_revenue_yoy": _growth_pct(latest.get("revenue"), year_ago.get("revenue")),
        "quarterly_eps_yoy": _growth_pct(latest.get("eps"), year_ago.get("eps")),
        "gross_margin_decline_2q": declining_two_quarters("gross_profit_margin"),
        "operating_margin_decline_2q": declining_two_quarters("operating_income_margin"),
        "earnings_quality_ttm": round(float(earnings_quality), 4) if earnings_quality is not None else None,
        "earnings_quality_method": "ttm_sum_ocf_over_sum_ni_v1",
        "earnings_quality_unavailable_reason": earnings_quality_reason,
        "debt_ratio_change_yoy": debt_change,
        "monthly_revenue_yoy_latest": round(monthly_yoys[-1], 2) if monthly_yoys and monthly_yoys[-1] is not None else None,
        "monthly_revenue_yoy_3m_mean": (
            round(monthly_mean, 2) if monthly_mean is not None else None
        ),
        "monthly_revenue_negative_streak": negative_streak,
    }
    result["observed_metrics"] = sum(
        result.get(key) is not None
        for key in (
            "quarterly_revenue_yoy", "quarterly_eps_yoy", "gross_margin_decline_2q",
            "operating_margin_decline_2q", "earnings_quality_ttm",
            "debt_ratio_change_yoy", "monthly_revenue_yoy_latest",
        )
    )
    return result


def _pct_rank(series: list[float], value: float):
    if not series or value is None:
        return None
    return round(sum(1 for v in series if v <= value) / len(series) * 100, 1)


def _pct_rank_quantiles(quantiles: list[float], value: float):
    """Approximate a percentile from compact 0,5,...,100 percentile points."""
    if not quantiles or value is None:
        return None
    if value <= quantiles[0]:
        return 0.0
    if value >= quantiles[-1]:
        return 100.0
    step = 100.0 / (len(quantiles) - 1)
    for idx in range(1, len(quantiles)):
        if value <= quantiles[idx]:
            low, high = quantiles[idx - 1], quantiles[idx]
            fraction = 0.0 if high == low else (value - low) / (high - low)
            return round((idx - 1 + fraction) * step, 1)
    return 100.0


def _at_pct(sorted_vals: list[float], p: float):
    idx = max(0, min(len(sorted_vals) - 1, int(len(sorted_vals) * p / 100)))
    return sorted_vals[idx]


ETF_MA_DAYS = 240


def etf_ma_band(deviation: float | None) -> str:
    """年線乖離的文字描述。僅供參考，不改變定期定額判定。"""
    if deviation is None:
        return "年線資料不足"
    if deviation < 0:
        return "低於年線（市場回檔）"
    if deviation < 0.10:
        return "年線附近"
    if deviation < 0.20:
        return "高於年線"
    return "大幅高於年線（偏熱）"


def _evaluate_etf_dca(out: dict, rows: list[dict]) -> dict:
    """ETF 子軌 v1（定期定額）。

    舊規則（近一年還原價第 20–40 百分位才買）在多頭後長期不給買進訊號。
    回測 0050／006208／0056／00878／00919（2008–2026，每月投入 1 單位，
    docs/etf_dca_backtest_20261007.md）：每月固定投入在全期間五檔皆最佳；
    滾動五年窗口中舊規則年化落後中位數 0.6–1.4 百分點，年線加權投入與定期定額
    打平但未勝出。因此判定改為定期定額，年線位置只作資訊，不調整投入金額。
    """
    adj = [r["adj_close"] for r in rows]
    cur_raw, cur_adj = rows[-1]["close"], rows[-1]["adj_close"]
    ratio = cur_raw / cur_adj if cur_adj else 1.0
    ma_adj = sum(adj[-ETF_MA_DAYS:]) / ETF_MA_DAYS if len(adj) >= ETF_MA_DAYS else None
    ma240 = round(ma_adj * ratio, 4) if ma_adj else None   # 換回現價尺度，可直接和即時價比
    deviation = cur_adj / ma_adj - 1.0 if ma_adj else None
    band = etf_ma_band(deviation)
    out.update(
        valuation_pct=None, entry_range=None, dca=True, ma240=ma240,
        ma240_deviation_pct=round(deviation * 100, 2) if deviation is not None else None,
        ma240_band=band, action="accumulate",
    )
    out["reasons"].append(
        "定期定額：每月固定投入，不依價位擇時；回測顯示擇時規則未勝過每月固定投入"
    )
    if deviation is not None:
        out["reasons"].append(
            f"年線（{ETF_MA_DAYS} 日）{ma240:.2f}，現價乖離 {deviation * 100:+.1f}%：{band}（僅供參考，不調整投入金額）"
        )
    return out


# ---------- 核心 ----------
def tier_b_basis(fail_items: list[dict], schema: str, sector: str | None, quarterly: list[dict]) -> str | None:
    """只差一項、且合乎 TIER_B 原則時回傳白話理由；否則 None。純函式。"""
    if len(fail_items) != 1:
        return None
    item = fail_items[0]
    key, value, threshold = item["key"], item.get("value"), item.get("threshold")
    if value is None or threshold is None:
        return None                                  # 景氣子軌等複合條件不放寬
    if key == "roe" and schema == "finhold" and value >= TIER_B["fin_roe"]:
        return (f"ROE {value:.1f}% 低於一般門檻 {threshold:g}%，但達金融業放寬門檻 {TIER_B['fin_roe']:g}%"
                "（金融業獲利率結構性較低）")
    if key == "debt" and sector in CAPITAL_INTENSIVE_SECTORS and value <= TIER_B["capital_intensive_debt"]:
        return (f"負債比 {value:.1f}% 高於一般門檻 {threshold:g}%，但屬資本密集產業（{sector}），"
                f"放寬至 {TIER_B['capital_intensive_debt']:g}%")
    if key == "eq":
        long_ratio, _ = _earnings_quality_ttm(quarterly, TIER_B["cash_quarters"])
        if long_ratio is not None and long_ratio >= threshold:
            return (f"近四季現金轉換 {value:.2f} 未達 {threshold:g}，但近八季累計 {long_ratio:.2f} 達標"
                    "（排除短期營運資金波動）")
    within = (value >= threshold * (1 - TIER_B["band"]) if item["higher_is_better"]
              else value <= threshold * (1 + TIER_B["band"]))
    if within:
        shown = f"{value:.2f}" if key == "eq" else f"{value:.1f}%"
        limit = f"{threshold:g}" if key == "eq" else f"{threshold:g}%"
        return f"{item['label']} {shown} 與門檻 {limit} 的差距在一成內"
    return None


def evaluate(symbol: str, fundamentals: dict, sector: str | None = None) -> dict:
    """回傳最新判定：action／位階／買進區間／依據。純規則、可重現。"""
    code = symbol.replace(".TWO", "").replace(".TW", "")
    info = fundamentals.get(code) or {}
    is_etf = bool(info.get("is_etf")) or code.startswith("00")
    rows = _yahoo_history(symbol)
    if not rows:
        return {"symbol": symbol, "error": "no_price"}
    cur_raw, cur_adj = rows[-1]["close"], rows[-1]["adj_close"]
    as_of = rows[-1]["date"]
    closes = [r["close"] for r in rows]
    ma20 = statistics.mean(closes[-20:]) if len(closes) >= 20 else None
    ma60 = statistics.mean(closes[-60:]) if len(closes) >= 60 else None
    momentum20 = (cur_raw / closes[-21] - 1.0) if len(closes) >= 21 and closes[-21] else None
    trailing_252 = closes[-252:] if len(closes) >= 252 else closes
    high_252 = max(trailing_252)
    distance_from_high_252 = cur_raw / high_252 - 1.0 if high_252 else None
    price_pct_252 = _pct_rank(trailing_252, cur_raw)
    out = {"symbol": symbol, "name": info.get("name") or code, "as_of": as_of,
           "price": cur_raw, "is_etf": is_etf, "reasons": [],
           "fundamentals_complete": bool(info.get("completeness", {}).get("complete", info.get("quarterly"))),
           "ma20": round(ma20, 4) if ma20 is not None else None,
           "ma60": round(ma60, 4) if ma60 is not None else None,
           "momentum20": round(momentum20, 6) if momentum20 is not None else None,
           "high_252": round(high_252, 4) if high_252 is not None else None,
           "distance_from_high_252": round(distance_from_high_252, 6)
           if distance_from_high_252 is not None else None,
           "price_pct_252": price_pct_252,
           "fundamental_trend": {} if is_etf else _fundamental_trend(info)}

    # 逐項資料來源時間戳：只有一個籠統的「最後更新」時，使用者無從判斷
    # 價格、財報、月營收各自新舊（可能價格是昨天、財報卻是上一季）。
    _qs = info.get("quarterly") or []
    _mr = info.get("monthly_revenue") or []
    _last_mr = _mr[-1] if _mr else None
    out["data_provenance"] = {
        "price_date": as_of,
        "price_source": rows[-1].get("source") or "Yahoo Finance",
        "financials_period": (_qs[-1].get("period") if _qs else None),
        "revenue_month": (f"{_last_mr.get('year')}-{int(_last_mr.get('month') or 0):02d}"
                          if _last_mr and _last_mr.get("year") else None),
    }

    # K 線技術面佐證（日線＋週線）。只描述、不改判定；計算失敗不得影響評估本身。
    try:
        from company.model.kline_signals import analyze as _kline_analyze
        out["kline"] = _kline_analyze(rows)
    except Exception:  # noqa: BLE001
        out["kline"] = None

    if is_etf:
        return _evaluate_etf_dca(out, rows)

    # 個股：估值百分位（FinMind PER/PBR），基本面沿用季度快照
    cached = info.get("valuation") or {}
    pe_quantiles = cached.get("pe_quantiles_5pct") or []
    pb_quantiles = cached.get("pb_quantiles_5pct") or []
    valuation_date = cached.get("date")
    cached_available = bool(valuation_date and (pe_quantiles or pb_quantiles))
    if cached_available:
        reference = next((row for row in reversed(rows) if row["date"] <= valuation_date), None)
        price_ratio = cur_raw / reference["close"] if reference and reference["close"] else 1.0
        cached_pe = float(cached["pe"]) if cached.get("pe") not in (None, 0) else None
        cached_pb = float(cached["pb"]) if cached.get("pb") not in (None, 0) else None
        cur_pe = cached_pe * price_ratio if cached_pe else None
        cur_pb = cached_pb * price_ratio if cached_pb else None
        pes, pbs = pe_quantiles, pb_quantiles
        pe_pct = _pct_rank_quantiles(pe_quantiles, cur_pe) if cur_pe else None
        pb_pct = _pct_rank_quantiles(pb_quantiles, cur_pb) if cur_pb else None
        out["valuation_as_of"] = valuation_date
        out["valuation_history_start"] = cached.get("history_start")
        out["valuation_observations"] = cached.get("observations")
        out["valuation_source"] = info.get("source") or "持久化估值快照"
    else:
        per_rows = _finmind_per(symbol)
        pes = [float(r["PER"]) for r in per_rows if r.get("PER") and float(r["PER"]) > 0]
        pbs = [float(r["PBR"]) for r in per_rows if r.get("PBR") and float(r["PBR"]) > 0]
        cur_pe = pes[-1] if pes else None
        cur_pb = pbs[-1] if pbs else None
        pe_pct = _pct_rank(sorted(pes), cur_pe) if cur_pe else None
        pb_pct = _pct_rank(sorted(pbs), cur_pb) if cur_pb else None
        out["valuation_as_of"] = per_rows[-1].get("date") if per_rows else None
        out["valuation_history_start"] = per_rows[0].get("date") if per_rows else None
        out["valuation_observations"] = len(per_rows)
        out["valuation_source"] = "FinMind TaiwanStockPER"
    if not pes and not pbs:
        out["data_incomplete"] = "valuation_unavailable"
        out["action"] = None          # 交由呼叫端跳過，不得改判定
        out["reasons"].append("估值資料取得失敗（FinMind 限流或無資料）→ 本次不重新判定")
        return out
    out.update(pe=cur_pe, pb=cur_pb, pe_pct=pe_pct, pb_pct=pb_pct)

    qs = info.get("quarterly") or []
    roe = _ttm(qs, "roe")
    gpm, opm = _avg(qs, "gross_profit_margin"), _avg(qs, "operating_income_margin")
    eq, eq_reason = _earnings_quality_ttm(qs)
    # The current quarter is the debt observation; do not silently substitute an
    # older valid quarter when the newest one is missing or non-finite.
    debt = _finite_number(qs[-1].get("debt_ratio")) if qs else None
    out.update(roe_ttm=roe)

    # --- 硬篩（含 sector schema）---
    fails = []
    fail_items = []
    missing_quality = []

    def gate(key, label, value, threshold, higher_is_better=True, text=None):
        failed = value < threshold if higher_is_better else value > threshold
        if failed:
            fails.append(text or (f"{label} {value}<{threshold}" if higher_is_better else f"{label} {value:.1f}>{threshold}"))
            fail_items.append({"key": key, "label": label, "value": float(value),
                               "threshold": float(threshold), "higher_is_better": higher_is_better})

    # 既有手寫分類優先；規則式母池新進的金融股沒有毛利率／營益率，依官方產業別走金融子軌。
    is_financial = code in FINHOLD or (sector in FINANCIAL_SECTORS and code not in LEASING)
    schema = ("finhold" if is_financial else "cyclical" if code in CYCLICAL
              else "retail" if code in RETAIL else "ems" if code in EMS
              else "leasing" if code in LEASING else "generic")
    if roe is None:
        missing_quality.append("ROE 四季資料不足")
    if schema in ("retail", "ems", "generic") and eq is None:
        missing_quality.append(f"現金轉換不可判定（{eq_reason}）")
    if schema in ("ems", "generic") and debt is None:
        missing_quality.append("負債比資料不足")
    if schema == "generic":
        if gpm is None:
            missing_quality.append("毛利率資料不足")
        if opm is None:
            missing_quality.append("營益率資料不足")
    if schema == "finhold":
        if roe is not None:
            gate("roe", "ROE", roe, TH["roe_ttm"], text=f"金控 ROE_ttm {roe}<{TH['roe_ttm']}")
        valuation_pct, basis = pb_pct, "PBR"          # 金控走 PBR 主
    elif schema == "cyclical":
        cheap = pb_pct is not None and pb_pct <= TH["cyc_pb"]
        trough = roe is not None and roe < TH["cyc_roe_floor"]
        ever_pos = any((q.get("roe") or 0) > 0 for q in qs)
        if pb_pct is None:
            missing_quality.append("景氣子軌 PBR 位階資料不足")
        elif roe is not None and not (cheap and trough and ever_pos):
            fails.append("景氣子軌未達（需 PB 低位＋ROE 谷底＋歷史有獲利力）")
            fail_items.append({"key": "cyclical", "label": "景氣子軌", "value": None,
                               "threshold": None, "higher_is_better": True})
        valuation_pct, basis = pb_pct, "PBR(景氣)"
    elif schema == "retail":
        if roe is not None:
            gate("roe", "ROE", roe, TH["ret_roe"], text=f"零售 ROE {roe}<{TH['ret_roe']}")
        if eq is not None:
            gate("eq", "現金轉換（OCF/NI）", eq, TH["ret_ocfni"], text=f"零售 OCF/NI {eq:.2f}<{TH['ret_ocfni']}")
        valuation_pct, basis = pb_pct, "PBR(零售)"
    elif schema == "ems":
        # EMS/ODM is structurally low-margin and working-capital intensive.  Applying
        # the generic GPM/OPM/debt gates rejects the whole business model, so retain
        # ROE, cash conversion and a conservative high debt ceiling instead.
        if roe is not None:
            gate("roe", "ROE", roe, TH["ems_roe"], text=f"EMS ROE {roe}<{TH['ems_roe']}")
        if eq is not None:
            gate("eq", "現金轉換（OCF/NI）", eq, TH["ems_ocfni"], text=f"EMS OCF/NI {eq:.2f}<{TH['ems_ocfni']}")
        if debt is not None:
            gate("debt", "負債比", debt, TH["ems_debt"], False, text=f"EMS 負債比 {debt:.1f}>{TH['ems_debt']}")
        valuation_pct, basis = pe_pct, "PER(EMS)"
    elif schema == "leasing":
        # Leasing is a credit-spread business: leverage is inventory, not a generic
        # industrial-company defect.  Use sustainable ROE plus PBR and leave asset
        # quality/funding-cost deterioration as explicit invalidation evidence.
        if roe is not None:
            gate("roe", "ROE", roe, TH["lease_roe"], text=f"租賃 ROE {roe}<{TH['lease_roe']}")
        valuation_pct, basis = pb_pct, "PBR(租賃)"
    else:
        if roe is not None:
            gate("roe", "ROE", roe, TH["roe_ttm"], text=f"ROE_ttm {roe}<{TH['roe_ttm']}")
        if gpm is not None:
            gate("gpm", "毛利率", gpm, TH["gpm"], text=f"GPM {gpm:.1f}<{TH['gpm']}")
        if opm is not None:
            gate("opm", "營益率", opm, TH["opm"], text=f"OPM {opm:.1f}<{TH['opm']}")
        if debt is not None:
            gate("debt", "負債比", debt, TH["debt"], False, text=f"負債比 {debt:.1f}>{TH['debt']}")
        if eq is not None:
            gate("eq", "現金轉換（OCF/NI）", eq, TH["eq"], text=f"OCF/NI {eq:.2f}<{TH['eq']}")
        valuation_pct, basis = pe_pct, "PER"

    out.update(quality_pass=False if fails else None if missing_quality else True,
               failed=fails, quality_missing=missing_quality, quality_schema=schema,
               valuation_basis=basis, valuation_pct=valuation_pct)
    if missing_quality:
        out["fundamentals_complete"] = False

    # --- B 級（並行觀察，不改正式判定）---
    basis_b = None if missing_quality else tier_b_basis(fail_items, schema, sector, qs)
    out["quality_tier"] = ("A" if out["quality_pass"] is True else "B" if basis_b
                           else "C" if fails else None)
    if basis_b:
        relaxed = ("watch" if valuation_pct is None else "accumulate" if valuation_pct <= 40
                   else "hold" if valuation_pct <= 70 else "watch")
        guard = evaluate_fundamentals({**out, "quality_pass": True, "action": relaxed})
        if relaxed == "accumulate" and not guard["allow_new"]:
            relaxed = "watch"
        if schema == "leasing" and relaxed == "accumulate":
            relaxed = "hold"
        out.update(tier_b_basis=basis_b, relaxed_action=relaxed, relaxed_fundamental_assessment=guard)

    # --- 估值 → action ---
    if fails:
        out["action"] = "avoid" if (valuation_pct or 0) > 80 else "watch"
        out["reasons"].append("品質硬篩未過：" + "；".join(fails))
    elif missing_quality:
        out["action"] = "watch"
        out["data_incomplete"] = "quality_inputs_unavailable"
        out["reasons"].extend(missing_quality)
    elif valuation_pct is None:
        out["action"] = "watch"
        out["reasons"].append("估值百分位無資料 → 依 §5.1 上限 watch")
    elif valuation_pct <= 40:
        out["action"] = "accumulate"
    elif valuation_pct <= 70:
        out["action"] = "hold"
    else:
        out["action"] = "watch"

    fundamental_assessment = evaluate_fundamentals(out)
    out["fundamental_assessment"] = fundamental_assessment
    if out["action"] == "accumulate" and not fundamental_assessment["allow_new"]:
        out["source_action"] = out["action"]
        out["action"] = "watch"
        out["reasons"].extend(fundamental_assessment["reasons"])

    if code in LEASING and out["action"] == "accumulate":
        # The current normalized dataset does not yet carry delinquency/NPL,
        # funding-cost or capital-adequacy trends.  Removing the industrial debt
        # gate fixes the false rejection, but must not silently promote a lender to
        # a buy without its credit-quality evidence.
        out["action"] = "hold"
        out["reasons"].append("租賃授信品質／資金成本資料尚未納入 → 本次上限續列觀察")

    # 買進區間：估值 P20–P40 對應價位（以現價/現值等比換算）
    src = pbs if basis.startswith("PBR") else pes
    cur_v = cur_pb if basis.startswith("PBR") else cur_pe
    if src and cur_v:
        s = sorted(src)
        # 由估值百分位反推價位。注意：當現價估值已「低於」歷史 P20（即現在比過去都便宜），
        # P20/現值 > 1 會算出高於現價的數字——那是「估值回升到 P20 時的價格」，
        # 不是「便宜到可以買的價位」。若直接輸出，等於建議「等漲上去再買」，與價值投資相反
        # （實際發生過：南亞科現價 481 卻標買進區間 747–930）。
        # 故買進區間上緣不得高於現價：現價已在便宜區時，現價本身就是可買價。
        lo, hi = sorted([cur_raw * _at_pct(s, 20) / cur_v,
                         cur_raw * _at_pct(s, 40) / cur_v])
        if cur_raw <= hi:
            hi = cur_raw
            lo = min(lo, cur_raw * 0.92)
        out["entry_range"] = [round(lo, 2), round(hi, 2)]
    if valuation_pct is not None:
        out["reasons"].append(f"{basis} 位階：現值 {cur_v:.2f} 位於近 3 年第 {valuation_pct} 百分位")
    if roe is not None:
        out["reasons"].append(f"ROE_ttm {roe:.1f}%")
    if distance_from_high_252 is not None and distance_from_high_252 >= -0.02:
        out["reasons"].append(
            f"價格距近一年高點僅 {abs(distance_from_high_252) * 100:.1f}%（價格位階 P{price_pct_252}）"
        )
    return out


def pool_sectors() -> dict[str, str]:
    """母池檔案中的 {代號: 產業別}；讀不到回空（等同沿用手寫分類）。"""
    try:
        pool = json.loads((ROOT / "model_artifacts" / "active_pool.json").read_text(encoding="utf-8"))
        return {str(row["symbol"]).split(".")[0]: row.get("sector") for row in pool.get("stocks", [])
                if row.get("sector")}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def rescreen_all(symbols: list[str], fundamentals: dict | None = None,
                 sectors: dict[str, str] | None = None, retry_waits: tuple[float, ...] = ()) -> list[dict]:
    """retry_waits：批次用。行情偶發失敗的標的，每等一段時間就只重試那幾檔。

    實例 2026-12-29：209 檔中僅 2408 一時抓不到股價，每日紀錄整天拒存、寄信被跳過。
    """
    fundamentals = fundamentals if fundamentals is not None else (
        json.load(open(FUNDAMENTALS, encoding="utf-8")) if FUNDAMENTALS.exists() else {}
    )
    sectors = pool_sectors() if sectors is None else sectors
    results = []
    for i, sym in enumerate(symbols):
        if i:
            code = sym.replace(".TWO", "").replace(".TW", "")
            cached = (fundamentals.get(code) or {}).get("valuation") or {}
            time.sleep(0.1 if cached.get("pe_quantiles_5pct") or cached.get("pb_quantiles_5pct") else 1.5)
        try:
            results.append(evaluate(sym, fundamentals,
                                    sectors.get(sym.replace(".TWO", "").replace(".TW", ""))))
        except Exception as exc:  # 單檔失敗不得中斷整批
            results.append({"symbol": sym, "error": f"{type(exc).__name__}: {exc}"})
    for wait in retry_waits:
        failed = [i for i, r in enumerate(results) if r.get("error")]
        if not failed:
            break
        time.sleep(wait)
        for i in failed:
            sym = symbols[i]
            try:
                results[i] = evaluate(sym, fundamentals, sectors.get(sym.split(".")[0]))
            except Exception as exc:  # noqa: BLE001
                results[i] = {"symbol": sym, "error": f"{type(exc).__name__}: {exc}"}
    return results
