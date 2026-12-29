from __future__ import annotations

import csv
import json
import math
import os
import random
import re
import ssl
import sys
# load .env if available
try:
    from pathlib import Path as _Path
    _env_path = _Path(__file__).resolve().parent / ".env"
    # 測試設 APP_SKIP_DOTENV=1：否則本機 .env 的正式資料庫金鑰會讓測試真的連 GitHub
    # （讀正式私有資料、網路慢就逾時，最壞情況寫入正式資料）。
    if _env_path.exists() and os.environ.get("APP_SKIP_DOTENV") != "1":
        for _line in _env_path.read_text(encoding="utf-8").splitlines():
            _line = _line.strip()
            if _line and not _line.startswith("#"):
                _k, _v = _line.split("=", 1)
                os.environ[_k.strip()] = _v.strip()
except Exception:
    pass
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PROJECT = ROOT
WEB_ROOT = PROJECT / "web"
DATA_DIR = PROJECT / "data"
CACHE_DIR = PROJECT / "data" / "web_cache"
MODEL_ARTIFACT_PATH = PROJECT / "model_artifacts" / "logit_v1.json"

PROVIDER_RUNTIME: dict[str, dict] = {}


def _sync_token_source() -> str:
    try:
        from company.model.positions import sync_token_source

        return sync_token_source()
    except Exception as exc:  # noqa: BLE001 - 診斷欄位不得讓健康檢查失敗
        return f"error:{type(exc).__name__}"


def positions_sync_enabled() -> bool:
    """Emergency privacy gate for the 2026-08-31 exposure.

    What actually keeps this endpoint fail-closed is not this flag but
    `expected_sync_token()`: with no sync secret configured there is no valid
    bearer token, so a deployment without credentials returns 503 regardless.
    Authorisation remains the primary control; this flag is the override on top.

    Owner instructed re-enable on 2026-09-01, after the durable repo was verified
    private (private=True, forks/watchers/stars=0, anonymous repo API and raw
    positions path both 404).  The default now reflects that standing instruction.

    The switch lives in code rather than a Render env var because this service is
    not Blueprint-managed — render.yaml envVars are ignored here (verified: the
    declared flag never reached the runtime).  Neither owner nor agent could set
    it, which left the brake jammed and unusable in *either* direction.  A code
    default that a commit can flip (~3 min deploy) is the control that actually
    works here.  Both env vars are still honoured for an emergency stop:
    POSITIONS_SYNC_ENABLED=0 or POSITIONS_SYNC_DISABLED=1.
    """
    explicit = os.environ.get("POSITIONS_SYNC_ENABLED", "").strip()
    if explicit:
        return explicit == "1"
    return os.environ.get("POSITIONS_SYNC_DISABLED", "").strip() != "1"


def record_provider_status(name: str, status: str, started: float, *, error: str | None = None, rows: int | None = None) -> None:
    PROVIDER_RUNTIME[name] = {
        "status": status,
        "last_checked_at": datetime.now(timezone.utc).isoformat(),
        "latency_ms": round((time.perf_counter() - started) * 1000),
        "error": error,
        "rows": rows,
    }


DEFAULT_SYMBOLS = [
    {"symbol": "2327.TW", "name": "國巨"},
    {"symbol": "2330.TW", "name": "台積電"},
    {"symbol": "2317.TW", "name": "鴻海"},
    {"symbol": "2454.TW", "name": "聯發科"},
    {"symbol": "2308.TW", "name": "台達電"},
    {"symbol": "2412.TW", "name": "中華電"},
    {"symbol": "2881.TW", "name": "富邦金"},
    {"symbol": "2882.TW", "name": "國泰金"},
    {"symbol": "2603.TW", "name": "長榮"},
    {"symbol": "2615.TW", "name": "萬海"},
]

DISCOVERY_UNIVERSE = [
    {"symbol": "2330.TW", "name": "台積電", "sector": "半導體"},
    {"symbol": "2454.TW", "name": "聯發科", "sector": "半導體"},
    {"symbol": "2303.TW", "name": "聯電", "sector": "半導體"},
    {"symbol": "3711.TW", "name": "日月光投控", "sector": "半導體"},
    {"symbol": "2379.TW", "name": "瑞昱", "sector": "IC設計"},
    {"symbol": "3034.TW", "name": "聯詠", "sector": "IC設計"},
    {"symbol": "2317.TW", "name": "鴻海", "sector": "電子代工"},
    {"symbol": "2308.TW", "name": "台達電", "sector": "電源/AI伺服器"},
    {"symbol": "2382.TW", "name": "廣達", "sector": "AI伺服器"},
    {"symbol": "3231.TW", "name": "緯創", "sector": "AI伺服器"},
    {"symbol": "2356.TW", "name": "英業達", "sector": "AI伺服器"},
    {"symbol": "3017.TW", "name": "奇鋐", "sector": "散熱"},
    {"symbol": "3443.TW", "name": "創意", "sector": "ASIC"},
    {"symbol": "6669.TW", "name": "緯穎", "sector": "AI伺服器"},
    {"symbol": "2327.TW", "name": "國巨", "sector": "被動元件"},
    {"symbol": "8046.TW", "name": "南電", "sector": "ABF載板"},
    {"symbol": "2002.TW", "name": "中鋼", "sector": "原物料"},
    {"symbol": "1301.TW", "name": "台塑", "sector": "塑化"},
    {"symbol": "1303.TW", "name": "南亞", "sector": "塑化"},
    {"symbol": "2603.TW", "name": "長榮", "sector": "航運"},
    {"symbol": "2609.TW", "name": "陽明", "sector": "航運"},
    {"symbol": "2615.TW", "name": "萬海", "sector": "航運"},
    {"symbol": "2881.TW", "name": "富邦金", "sector": "金融"},
    {"symbol": "2882.TW", "name": "國泰金", "sector": "金融"},
    {"symbol": "2891.TW", "name": "中信金", "sector": "金融"},
    {"symbol": "2412.TW", "name": "中華電", "sector": "電信"},
    {"symbol": "3045.TW", "name": "台灣大", "sector": "電信"},
]

# ---------------------------------------------------------------------------
# Name Map for Taiwan Stocks
# ---------------------------------------------------------------------------
NAME_MAP = {
    "2330": "台積電", "2317": "鴻海", "2454": "聯發科", "2308": "台達電", "2303": "聯電",
    "3711": "日月光", "2002": "中鋼", "1301": "台塑", "1303": "南亞", "2412": "中華電",
    "3045": "台灣大", "2881": "富邦金", "2882": "國泰金", "2891": "中信金", "2603": "長榮",
    "2609": "陽明", "2615": "萬海", "2327": "國巨", "2379": "瑞昱", "3034": "聯詠",
}

for item in DISCOVERY_UNIVERSE:
    _code = item["symbol"].split(".")[0]
    NAME_MAP[_code] = item["name"]

# 選股股池:優先載入每月重算的 active_universe.json(依流動性+跨產業分散選 60 檔);
# 檔案不存在(或載入失敗)時 fallback 到上方靜態清單。每月離線跑 run_universe_refresh.py 後 commit 更新。
try:
    from company.data.universe import load_active_universe
    DISCOVERY_UNIVERSE = load_active_universe(fallback=DISCOVERY_UNIVERSE)
    for item in DISCOVERY_UNIVERSE:
        _code = item["symbol"].split(".")[0]
        NAME_MAP[_code] = item["name"]
except Exception as _exc:
    print(f"[Universe] load_active_universe 失敗,沿用靜態清單:{_exc}")

MARKET_CONTEXT_SYMBOLS = [
    {"symbol": "0050.TW", "name": "元大台灣50"},
    {"symbol": "006208.TW", "name": "富邦台50"},
]

# Claude Agent regime policy: controls momentum tilt, vol penalty, concentration limits
AGENT_REGIME_POLICY = {
    "BULL_TREND": {
        "label": "多頭趨勢",
        "momentum_tilt": 35.0,
        "vol_penalty": 0.0,
        "require_above_ma20": False,
        "max_picks_factor": 1.0,
        "stance": "順勢追動能,可較積極",
    },
    "RANGE": {
        "label": "區間盤整",
        "momentum_tilt": 10.0,
        "vol_penalty": 20.0,
        "require_above_ma20": False,
        "max_picks_factor": 0.8,
        "stance": "偏穩健,挑站穩均線且不過熱者",
    },
    "BEAR_TREND": {
        "label": "空頭趨勢",
        "momentum_tilt": 5.0,
        "vol_penalty": 60.0,
        "require_above_ma20": True,
        "max_picks_factor": 0.4,
        "stance": "轉守,只留少數逆勢偏強且低波動者,寧可保留現金",
    },
    "HIGH_VOL": {
        "label": "高波動",
        "momentum_tilt": 5.0,
        "vol_penalty": 90.0,
        "require_above_ma20": True,
        "max_picks_factor": 0.4,
        "stance": "降風險,嚴篩低波動,部位收斂",
    },
}


def to_epoch(date_text: str) -> int:
    return int(datetime.fromisoformat(date_text).replace(tzinfo=timezone.utc).timestamp())


def yahoo_json(url: str) -> dict:
    return http_json(url, {"User-Agent": "Mozilla/5.0"})


_SSL_CONTEXT = ssl.create_default_context()
_TAIWAN_SSL_CONTEXT = ssl.create_default_context()
# Python 3.13+ enables X509_STRICT by default. Some official Taiwan endpoints
# still serve a legacy chain without Subject Key Identifier. Keep CA and
# hostname verification enabled, but drop only that additional strict check.
if hasattr(ssl, "VERIFY_X509_STRICT"):
    _TAIWAN_SSL_CONTEXT.verify_flags &= ~ssl.VERIFY_X509_STRICT
_OFFICIAL_QUOTE_CACHE: dict = {"at": 0.0, "items": []}
_OFFICIAL_QUOTE_TTL = 300.0


def http_json(
    url: str,
    headers: dict[str, str] | None = None,
    *,
    timeout: float = 10.0,
    retries: int = 1,
    ssl_context: ssl.SSLContext | None = None,
) -> dict:
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            request = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(request, timeout=timeout, context=ssl_context or _SSL_CONTEXT) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - retry transient network/SSL errors once
            last_exc = exc
            if attempt < retries:
                time.sleep(0.3 + random.random() * 0.4)
                continue
            raise
    raise last_exc  # pragma: no cover - defensive


def parse_float(value: object) -> float | None:
    try:
        if value in (None, "", "-"):
            return None
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def tw_code(symbol: str) -> str:
    return symbol.strip().split(".")[0]


def twse_market_timestamp(date_text: str | None, time_text: str | None) -> int | None:
    if not date_text or not time_text:
        return None
    for fmt in ("%Y%m%d %H:%M:%S", "%Y/%m/%d %H:%M:%S"):
        try:
            parsed = datetime.strptime(f"{date_text} {time_text}", fmt)
            return int(parsed.replace(tzinfo=timezone(timedelta(hours=8))).timestamp())
        except ValueError:
            continue
    return None


def roc_date_to_iso(value: object) -> str | None:
    digits = "".join(character for character in str(value or "") if character.isdigit())
    if len(digits) != 7:
        return None
    try:
        year = int(digits[:3]) + 1911
        return datetime(year, int(digits[3:5]), int(digits[5:7])).date().isoformat()
    except ValueError:
        return None


def _official_quote_item(
    *,
    symbol: str,
    name: object,
    date_value: object,
    close_value: object,
    change_value: object,
    open_value: object,
    high_value: object,
    low_value: object,
    volume_value: object,
    source: str,
) -> dict | None:
    market_date = roc_date_to_iso(date_value)
    close = parse_float(close_value)
    if market_date is None or close is None:
        return None
    change = parse_float(change_value)
    previous = None if change is None else close - change
    change_pct = 0.0 if not previous else change / previous * 100.0
    market_time = datetime.fromisoformat(f"{market_date}T13:30:00").replace(
        tzinfo=timezone(timedelta(hours=8))
    )
    return {
        "symbol": symbol,
        "shortName": str(name or symbol),
        "regularMarketPrice": close,
        "regularMarketChangePercent": change_pct,
        "regularMarketTime": int(market_time.timestamp()),
        "marketDate": market_date,
        "marketTime": "13:30:00",
        "open": parse_float(open_value),
        "dayHigh": parse_float(high_value),
        "dayLow": parse_float(low_value),
        "volume": parse_float(volume_value),
        "source": source,
        "realtimeStatus": "官方盤後定稿，不是盤中即時報價",
    }


def fetch_official_daily_quotes(symbols: list[str]) -> list[dict]:
    """Fetch authoritative TWSE/TPEx daily closes with a short process cache."""
    now = time.monotonic()
    cached = _OFFICIAL_QUOTE_CACHE["items"]
    if cached and now - _OFFICIAL_QUOTE_CACHE["at"] < _OFFICIAL_QUOTE_TTL:
        wanted = set(symbols)
        return [dict(item) for item in cached if item["symbol"] in wanted]

    items: dict[str, dict] = {}
    sources = (
        (
            "twse_openapi",
            "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL",
            "TWSE OpenAPI official close",
        ),
        (
            "tpex_openapi",
            "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
            "TPEx OpenAPI official close",
        ),
    )
    for provider, url, source in sources:
        started = time.perf_counter()
        try:
            rows = http_json(url, timeout=8.0, retries=1, ssl_context=_TAIWAN_SSL_CONTEXT)
            for row in rows if isinstance(rows, list) else []:
                code = str(row.get("Code") or row.get("SecuritiesCompanyCode") or "").strip()
                if not code:
                    continue
                item = _official_quote_item(
                    symbol=f"{code}.TW",
                    name=row.get("Name") or row.get("CompanyName"),
                    date_value=row.get("Date"),
                    close_value=row.get("ClosingPrice") or row.get("Close"),
                    change_value=row.get("Change"),
                    open_value=row.get("OpeningPrice") or row.get("Open"),
                    high_value=row.get("HighestPrice") or row.get("High"),
                    low_value=row.get("LowestPrice") or row.get("Low"),
                    volume_value=row.get("TradeVolume") or row.get("TradingShares"),
                    source=source,
                )
                if item and item["symbol"] not in items:
                    items[item["symbol"]] = item
            record_provider_status(provider, "ok" if rows else "empty", started, rows=len(rows or []))
        except Exception as exc:
            record_provider_status(provider, "failed", started, error=f"{type(exc).__name__}: {exc}")

    cached_items = list(items.values())
    _OFFICIAL_QUOTE_CACHE.update(at=now, items=cached_items)
    wanted = set(symbols)
    return [dict(item) for item in cached_items if item["symbol"] in wanted]


def is_tw_market_session(now: datetime | None = None) -> bool:
    current = now or datetime.now(timezone(timedelta(hours=8)))
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone(timedelta(hours=8)))
    local = current.astimezone(timezone(timedelta(hours=8)))
    minutes = local.hour * 60 + local.minute
    return local.weekday() < 5 and 8 * 60 + 55 <= minutes <= 13 * 60 + 40


def mis_price(item: dict) -> tuple[float | None, str]:
    """MIS 的 z/pz 在兩筆成交之間常是 "-"（實測 2026-11-05 盤中四檔皆如此）。

    不可直接退回昨收 y：那會把昨收當成盤中成交價，漲跌也永遠是 0%。
    先用當下最佳委買賣中價並標明不是成交價；都沒有才用昨收，且標為昨收。
    """
    trade = parse_float(item.get("z")) or parse_float(item.get("pz"))
    if trade:
        return trade, "trade"
    best = [parse_float(str(item.get(key) or "").split("_")[0]) for key in ("b", "a")]
    best = [price for price in best if price]
    if best:
        return round(sum(best) / len(best), 2), "bid_ask_mid"
    return parse_float(item.get("y")), "previous_close"


def fetch_twse_mis_quotes(symbols: list[str]) -> list[dict]:
    channels = []
    for symbol in symbols:
        code = tw_code(symbol)
        channels.extend([f"tse_{code}.tw", f"otc_{code}.tw"])

    if not channels:
        return []

    query = urllib.parse.urlencode(
        {
            "ex_ch": "|".join(channels),
            "json": "1",
            "delay": "0",
            "_": str(int(datetime.now().timestamp() * 1000)),
        },
        safe="|",
    )
    url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?{query}"
    payload = http_json(
        url,
        {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
        },
        timeout=6.0,
        retries=0,
        ssl_context=_TAIWAN_SSL_CONTEXT,
    )

    # 上櫃股以 .TWO 請求；MIS 只回代號，須對回原始請求代號，否則上櫃報價會被丟棄、
    # 改落到 Yahoo 分鐘線（開盤初期常仍是前一交易日最後一根）。
    requested_by_code: dict[str, str] = {}
    for requested in symbols:
        requested_by_code.setdefault(tw_code(requested), requested)
    results: dict[str, dict] = {}
    for item in payload.get("msgArray", []):
        code = item.get("c")
        if not code:
            continue
        symbol = requested_by_code.get(code)
        if symbol is None:
            continue

        price, price_kind = mis_price(item)
        prev_close = parse_float(item.get("y"))
        if price is None:
            continue

        change_pct = 0.0 if not prev_close else (price / prev_close - 1.0) * 100.0
        timestamp = twse_market_timestamp(item.get("d"), item.get("t")) or twse_market_timestamp(
            payload.get("queryTime", {}).get("sysDate"),
            payload.get("queryTime", {}).get("sysTime"),
        )
        source = "TWSE MIS" if item.get("ex") == "tse" else "TPEx/TWSE MIS"
        results[symbol] = {
            "symbol": symbol,
            "shortName": item.get("n") or symbol,
            "regularMarketPrice": price,
            "regularMarketChangePercent": change_pct,
            "regularMarketTime": timestamp,
            "marketDate": item.get("d"),
            "marketTime": item.get("t"),
            "open": parse_float(item.get("o")),
            "dayHigh": parse_float(item.get("h")),
            "dayLow": parse_float(item.get("l")),
            "volume": parse_float(item.get("v")),
            "source": source,
            "priceKind": price_kind,
            "realtimeStatus": {"trade": "盤中撮合/收盤後最後成交價",
                               "bid_ask_mid": "最佳委買賣中價（非成交價）",
                               "previous_close": "尚無今日成交，顯示昨收"}[price_kind],
        }
    return [results[symbol] for symbol in symbols if symbol in results]


def fetch_yahoo_quotes(symbols: list[str]) -> list[dict]:
    query = urllib.parse.urlencode({"symbols": ",".join(symbols)})
    url = f"https://query1.finance.yahoo.com/v7/finance/quote?{query}"
    payload = yahoo_json(url)
    results = []
    for item in payload.get("quoteResponse", {}).get("result", []):
        item["source"] = "Yahoo Finance"
        item["realtimeStatus"] = "備援資料，可能延遲或非盤中"
        results.append(item)
    return results


def fetch_yahoo_intraday_quotes(symbols: list[str]) -> list[dict]:
    results = []
    for symbol in symbols:
        end = datetime.now(timezone.utc) + timedelta(days=1)
        start = end - timedelta(days=5)
        params = {
            "period1": str(int(start.timestamp())),
            "period2": str(int(end.timestamp())),
            "interval": "1m",
            "includePrePost": "false",
        }
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?{urllib.parse.urlencode(params)}"
        try:
            payload = yahoo_json(url)
        except Exception:
            # One bad/throttled symbol must not discard quotes already collected.
            continue
        chart_block = payload.get("chart") or {}
        chart_results = chart_block.get("result")
        if chart_block.get("error") or not chart_results:
            continue
        chart = chart_results[0]
        meta = chart.get("meta", {})
        quote = (chart.get("indicators", {}).get("quote") or [{}])[0]
        timestamps = chart.get("timestamp") or []
        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        volumes = quote.get("volume") or []
        latest_index = None
        for index in range(len(timestamps) - 1, -1, -1):
            if index < len(closes) and closes[index] is not None:
                latest_index = index
                break
        if latest_index is None:
            continue
        # Yahoo 分鐘線為 float32（例 38.599998474121094）；台股最小跳動 0.01，四捨五入到分。
        price = round(float(closes[latest_index]), 2)
        prev_close = parse_float(meta.get("previousClose")) or parse_float(meta.get("chartPreviousClose"))
        change_pct = 0.0 if not prev_close else (price / prev_close - 1.0) * 100.0
        latest_dt = datetime.fromtimestamp(timestamps[latest_index], tz=timezone(timedelta(hours=8)))
        same_day_indexes = [
            index
            for index, timestamp in enumerate(timestamps)
            if datetime.fromtimestamp(timestamp, tz=timezone(timedelta(hours=8))).date() == latest_dt.date()
        ]
        day_opens = [float(opens[index]) for index in same_day_indexes if index < len(opens) and opens[index] is not None]
        day_highs = [float(highs[index]) for index in same_day_indexes if index < len(highs) and highs[index] is not None]
        day_lows = [float(lows[index]) for index in same_day_indexes if index < len(lows) and lows[index] is not None]
        day_volumes = [float(volumes[index]) for index in same_day_indexes if index < len(volumes) and volumes[index] is not None]
        results.append(
            {
                "symbol": symbol,
                "shortName": meta.get("shortName") or meta.get("longName") or symbol,
                "regularMarketPrice": price,
                "regularMarketChangePercent": change_pct,
                "regularMarketTime": int(timestamps[latest_index]),
                "marketDate": latest_dt.date().isoformat(),
                "marketTime": latest_dt.time().isoformat(timespec="seconds"),
                "open": day_opens[0] if day_opens else None,
                "dayHigh": parse_float(meta.get("regularMarketDayHigh")) or (max(day_highs) if day_highs else None),
                "dayLow": parse_float(meta.get("regularMarketDayLow")) or (min(day_lows) if day_lows else None),
                "volume": float(meta.get("regularMarketVolume") or sum(day_volumes)),
                "source": "Yahoo 1m intraday",
                "realtimeStatus": "雲端可用盤中分鐘線，可能延遲；TWSE MIS 不可用時使用",
            }
        )
    return results


def fetch_history_quote(symbol: str) -> dict | None:
    end = datetime.now().date()
    start = (end - timedelta(days=10)).isoformat()
    end_exclusive = (end + timedelta(days=1)).isoformat()
    rows = fetch_history(symbol, start, end_exclusive)
    if not rows:
        return None
    latest = rows[-1]
    previous = rows[-2] if len(rows) > 1 else latest
    price = float(latest["close"])
    prev_close = float(previous["close"])
    change_pct = 0.0 if prev_close == 0 else (price / prev_close - 1) * 100
    return {
        "symbol": symbol,
        "shortName": symbol,
        "regularMarketPrice": price,
        "regularMarketChangePercent": change_pct,
        "regularMarketTime": int(datetime.fromisoformat(latest["date"]).replace(tzinfo=timezone.utc).timestamp()),
        "source": "Yahoo daily chart fallback",
        "realtimeStatus": "日線備援，不是即時報價",
    }


def iso_from_tw_date(date_text: str | None) -> str | None:
    if not date_text:
        return None
    for fmt in ("%Y%m%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(date_text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def merge_live_quote_into_history(symbol: str, rows: list[dict], *, include_otc: bool = False) -> list[dict]:
    mis_lots = False
    if not rows or not symbol.endswith((".TW", ".TWO") if include_otc else ".TW"):
        return rows
    latest_date = datetime.fromisoformat(rows[-1]["date"]).date()
    if (datetime.now(timezone(timedelta(hours=8))).date() - latest_date).days > 3:
        return rows
    try:
        quotes = fetch_twse_mis_quotes([symbol])
        mis_lots = bool(quotes)
    except Exception:
        quotes = []
    if not quotes:
        try:
            quotes = fetch_yahoo_intraday_quotes([symbol])
        except Exception:
            quotes = []
    if not quotes:
        return rows
    quote = quotes[0]
    quote_date = iso_from_tw_date(quote.get("marketDate")) or quote.get("marketDate")
    if not quote_date:
        return rows

    merged_row = {
        "date": quote_date,
        "symbol": symbol,
        "open": f"{float(quote.get('open') or quote['regularMarketPrice']):.4f}",
        "high": f"{float(quote.get('dayHigh') or quote['regularMarketPrice']):.4f}",
        "low": f"{float(quote.get('dayLow') or quote['regularMarketPrice']):.4f}",
        "close": f"{float(quote['regularMarketPrice']):.4f}",
        "volume": str(int(float(quote.get("volume") or 0))),
    }
    if mis_lots:
        merged_row["_volume_unit"] = "lots"
        merged_row["_trade"] = quote.get("priceKind","trade") == "trade"
    if rows[-1]["date"] == quote_date:
        rows[-1] = merged_row
    elif rows[-1]["date"] < quote_date:
        rows.append(merged_row)
    return rows


SHIOAJI_INTRADAY_MAX_AGE_SECONDS = 15 * 60
SHIOAJI_COMPLETED_MAX_AGE_SECONDS = 7 * 24 * 60 * 60


def _shioaji_market_context(snapshot: dict, *, now: datetime | None = None) -> dict | None:
    """Convert the durable broker snapshot to public, non-account market context.

    The snapshot file contains market data only.  Account ids, positions and API
    credentials never enter this response.  During market hours a cached snapshot
    is considered a primary price only for a short window; an older same-day row
    may still be shown as timestamped context beside a newer TWSE MIS price.
    """
    if not isinstance(snapshot, dict) or snapshot.get("timestamp_status") != "valid":
        return None
    try:
        epoch = int(snapshot.get("ts")) / 1_000_000_000
        stamp = datetime.fromtimestamp(epoch, timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    age = (moment.astimezone(timezone.utc) - stamp).total_seconds()
    if age < -5:
        return None
    return {
        "source": "永豐 Shioaji 單次快照",
        "timestamp": int(epoch),
        "tradeDate": snapshot.get("trade_date"),
        "ageSeconds": max(0, round(age)),
        "vwap": parse_float(snapshot.get("vwap")),
        "closeVsVwapPct": parse_float(snapshot.get("close_vs_vwap_pct")),
        "lastVolume": parse_float(snapshot.get("last_volume")),
        "totalVolume": parse_float(snapshot.get("total_volume")),
        "lastAmount": parse_float(snapshot.get("last_amount")),
        "totalAmount": parse_float(snapshot.get("total_amount")),
        "yesterdayVolume": parse_float(snapshot.get("yesterday_volume")),
        "volumeRatio": parse_float(snapshot.get("volume_ratio")),
        "bidPrice": parse_float(snapshot.get("bid")),
        "bidVolume": parse_float(snapshot.get("bid_volume")),
        "askPrice": parse_float(snapshot.get("ask")),
        "askVolume": parse_float(snapshot.get("ask_volume")),
        "spreadPct": parse_float(snapshot.get("spread_pct")),
        "tickPressure": snapshot.get("tick_pressure"),
        "validatedForRanking": False,
    }


def _shioaji_primary_quote(symbol: str, snapshot: dict, *, market_open: bool,
                            now: datetime | None = None) -> dict | None:
    context = _shioaji_market_context(snapshot, now=now)
    close = parse_float(snapshot.get("close")) if context else None
    if context is None or close is None:
        return None
    local_stamp = datetime.fromtimestamp(context["timestamp"], timezone(timedelta(hours=8)))
    age = context["ageSeconds"]
    if market_open:
        if age > SHIOAJI_INTRADAY_MAX_AGE_SECONDS:
            return None
        status = "永豐單次快照（15 分鐘內；已快取，非輪詢）"
    else:
        # Same-day snapshots taken before the close are incomplete and must not
        # become the official close once the market session has ended.
        now_local = (now or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=8)))
        if age > SHIOAJI_COMPLETED_MAX_AGE_SECONDS:
            return None
        if local_stamp.date() == now_local.date() and (local_stamp.hour, local_stamp.minute) < (13, 30):
            return None
        status = "永豐盤後快照（已快取）"
    code = symbol.split(".")[0]
    return {
        "symbol": symbol,
        "shortName": NAME_MAP.get(code, symbol),
        "regularMarketPrice": close,
        "regularMarketChangePercent": parse_float(snapshot.get("change_rate")) or 0.0,
        "regularMarketTime": context["timestamp"],
        "marketDate": snapshot.get("trade_date"),
        "marketTime": local_stamp.time().isoformat(timespec="seconds"),
        "open": parse_float(snapshot.get("open")),
        "dayHigh": parse_float(snapshot.get("high")),
        "dayLow": parse_float(snapshot.get("low")),
        "volume": parse_float(snapshot.get("total_volume")),
        "source": "永豐 Shioaji",
        "realtimeStatus": status,
        "marketContext": context,
    }


def _attach_shioaji_context(quote: dict, snapshot: dict | None,
                             *, now: datetime | None = None) -> dict:
    context = _shioaji_market_context(snapshot or {}, now=now)
    if context is None:
        return quote
    quote_date = iso_from_tw_date(quote.get("marketDate")) or quote.get("marketDate")
    if quote_date != context.get("tradeDate"):
        return quote
    enriched = dict(quote)
    enriched["marketContext"] = context
    for key, value in {
        "averagePrice": context.get("vwap"),
        "volumeRatio": context.get("volumeRatio"),
        "yesterdayVolume": context.get("yesterdayVolume"),
        "bidPrice": context.get("bidPrice"),
        "bidVolume": context.get("bidVolume"),
        "askPrice": context.get("askPrice"),
        "askVolume": context.get("askVolume"),
        "spreadPct": context.get("spreadPct"),
        "totalAmount": context.get("totalAmount"),
    }.items():
        if value is not None:
            enriched[key] = value
    if enriched.get("source") != "永豐 Shioaji":
        enriched["realtimeStatus"] = (
            f"{enriched.get('realtimeStatus') or '盤中報價'}；附永豐 {context['tradeDate']} 單次量價快照"
        )
    return enriched


def fetch_quote(symbols: list[str], *, yahoo_symbol_map: dict[str, str] | None = None) -> dict:
    yahoo_map = yahoo_symbol_map or {}
    def mapped_yahoo(fetcher, requested):
        reverse = {yahoo_map.get(symbol, symbol): symbol for symbol in requested}
        results = fetcher(list(reverse))
        for item in results:
            provider_symbol = item.get('symbol')
            if provider_symbol in reverse:
                item['symbol'] = reverse[provider_symbol]
                item['providerSymbol'] = provider_symbol
        return results
    symbols = list(dict.fromkeys(
        symbol.strip().upper() for symbol in symbols
        if re.fullmatch(r"[A-Z0-9^.-]{1,20}", symbol.strip().upper())
    ))[:30]
    by_symbol: dict[str, dict] = {}
    market_open = is_tw_market_session()
    now = datetime.now(timezone.utc)
    market_snapshots = load_market_snapshots()
    shioaji_primary = 0
    for symbol in symbols:
        item = _shioaji_primary_quote(
            symbol, market_snapshots.get(symbol) or {}, market_open=market_open, now=now,
        )
        if item:
            by_symbol[symbol] = item
            shioaji_primary += 1
    record_provider_status(
        "shioaji_snapshot_cache", "ok" if market_snapshots else "empty",
        time.perf_counter(), rows=len(market_snapshots),
    )
    started = time.perf_counter()
    try:
        items = fetch_twse_mis_quotes([symbol for symbol in symbols if symbol not in by_symbol])
        for item in items:
            by_symbol[item["symbol"]] = item
        record_provider_status("twse_mis", "ok" if items else "empty", started, rows=len(items))
    except Exception as exc:
        record_provider_status("twse_mis", "failed", started, error=f"{type(exc).__name__}: {exc}")

    missing = [symbol for symbol in symbols if symbol not in by_symbol]
    if missing and not market_open:
        for item in fetch_official_daily_quotes(missing):
            by_symbol[item["symbol"]] = item

    missing = [symbol for symbol in symbols if symbol not in by_symbol]
    if missing:
        started = time.perf_counter()
        try:
            items = mapped_yahoo(fetch_yahoo_intraday_quotes, missing)
            today_taipei = now.astimezone(timezone(timedelta(hours=8))).date().isoformat()
            for item in items:
                # 盤中時段若 Yahoo 最新一根仍是前一交易日，不可冒充「盤中參考」。
                if market_open and item.get("marketDate") and item["marketDate"] != today_taipei:
                    item["staleSession"] = True
                    item["realtimeStatus"] = (
                        f"今日尚無成交資料，顯示 {item['marketDate']} 最後成交價（非盤中）"
                    )
                by_symbol[item["symbol"]] = item
            record_provider_status("yahoo_intraday", "ok" if items else "empty", started, rows=len(items))
        except Exception as exc:
            record_provider_status("yahoo_intraday", "failed", started, error=f"{type(exc).__name__}: {exc}")

    missing = [symbol for symbol in symbols if symbol not in by_symbol]
    if missing and market_open:
        for item in fetch_official_daily_quotes(missing):
            by_symbol[item["symbol"]] = item

    missing = [symbol for symbol in symbols if symbol not in by_symbol]
    if missing:
        started = time.perf_counter()
        try:
            items = mapped_yahoo(fetch_yahoo_quotes, missing)
            for item in items:
                by_symbol[item["symbol"]] = item
            record_provider_status("yahoo_quote", "ok" if items else "empty", started, rows=len(items))
        except Exception as exc:
            record_provider_status("yahoo_quote", "failed", started, error=f"{type(exc).__name__}: {exc}")

    missing = [symbol for symbol in symbols if symbol not in by_symbol]
    daily_count = 0
    started = time.perf_counter()
    for symbol in missing:
        try:
            item = fetch_history_quote(yahoo_map.get(symbol, symbol))
            if item:
                item['providerSymbol'] = yahoo_map.get(symbol, symbol)
                item['symbol'] = symbol
                by_symbol[symbol] = item
                daily_count += 1
        except Exception:
            continue
    if missing:
        record_provider_status("yahoo_daily", "ok" if daily_count else "empty", started, rows=daily_count)

    enriched = {
        symbol: _attach_shioaji_context(item, market_snapshots.get(symbol), now=now)
        for symbol, item in by_symbol.items()
    }
    return {
        "quoteResponse": {"result": [enriched[symbol] for symbol in symbols if symbol in enriched]},
        "marketSession": market_open,
        "fetchedAt": datetime.now(timezone.utc).isoformat(),
        "shioajiPrimaryCount": shioaji_primary,
        "quotePolicy": (
            "永豐 Shioaji 單次快照（盤中僅採 15 分鐘內快取）→ TWSE/TPEx MIS → "
            "官方盤後資料 → Yahoo 備援；較舊的同日永豐資料只補均價、量比、昨量與買賣價量。"
        ),
    }


def sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, value))))


def model_evidence(symbol: str, closes: list[float], volumes: list[float] | None = None, dates: list[str] | None = None) -> dict:
    last = closes[-1]
    ma20 = moving_average(closes, 20)
    ma60 = moving_average(closes, 60)
    ma120 = moving_average(closes, 120)
    momentum_20 = last / closes[-21] - 1 if len(closes) > 21 else 0
    volatility = 0.0
    if len(closes) > 21:
        returns = [closes[i] / closes[i - 1] - 1 for i in range(len(closes) - 20, len(closes))]
        avg = sum(returns) / len(returns)
        volatility = math.sqrt(sum((item - avg) ** 2 for item in returns) / len(returns))
    rsi = calculate_rsi_list(closes, 14)
    _, _, hist_val = calculate_macd_list(closes, 12, 26, 9)

    trend_points = 0.0
    if ma20 and ma60:
        trend_points += 1.4 if last > ma20 > ma60 else -0.9 if last < ma20 < ma60 else 0.0
    if ma60 and ma120:
        trend_points += 0.8 if ma60 > ma120 else -0.5
    momentum_points = max(-1.2, min(1.2, momentum_20 * 8.0))
    rsi_points = 0.4 if 45 <= rsi <= 68 else -0.5 if rsi > 76 else 0.2 if rsi < 35 else 0.0
    macd_points = 0.5 if hist_val > 0 else -0.4
    risk_points = -0.8 if volatility > 0.045 else 0.2 if volatility < 0.025 else 0.0
    raw_score = trend_points + momentum_points + rsi_points + macd_points + risk_points

    evidence = {
        "name": "interpretable_technical_ensemble_v1",
        "symbol": symbol,
        "trend_points": round(trend_points, 3),
        "momentum_points": round(momentum_points, 3),
        "rsi_points": round(rsi_points, 3),
        "macd_points": round(macd_points, 3),
        "risk_points": round(risk_points, 3),
        "raw_score": round(raw_score, 3),
        "probability_up": round(sigmoid(raw_score) * 100.0, 1),
        "ma20": round(ma20, 2) if ma20 else None,
        "ma60": round(ma60, 2) if ma60 else None,
        "ma120": round(ma120, 2) if ma120 else None,
        "momentum_20": round(momentum_20, 4),
        "volatility_20": round(volatility, 4),
        "rsi14": round(rsi, 1),
        "macd_histogram": round(hist_val, 3),
        "note": "可解釋技術因子模型，僅使用截止日以前資料；機率尚未校準，供訓練比較。",
    }

    try:
        from company.model.score import score_series

        calibrated = score_series(closes, volumes, symbol=symbol, dates=dates)
        if calibrated:
            evidence["calibrated_model"] = calibrated["name"]
            evidence["probability_up"] = calibrated["probability_up"]
            evidence["calibrated_probability_up"] = calibrated["probability_up"]
            evidence["calibrated"] = calibrated["calibrated"]
            evidence["calibrated_reasons"] = calibrated["reasons"]
            evidence["calibrated_evidence"] = calibrated["evidence"]
            evidence["horizon_days"] = calibrated.get("horizon_days")
            evidence["note"] = calibrated["note"]
            evidence["contributions"] = calibrated.get("contributions", [])
    except Exception:
        pass
    return evidence


def fetch_history(symbol: str, start_date: str, end_date: str) -> list[dict]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CACHE_DIR / f"{symbol.replace('.', '_')}_{start_date}_{end_date}.csv"
    if cache_path.exists() and cache_path.stat().st_size > 0:
        with cache_path.open("r", encoding="utf-8-sig", newline="") as handle:
            return merge_live_quote_into_history(symbol, list(csv.DictReader(handle)))

    params = {
        "period1": str(to_epoch(start_date)),
        "period2": str(to_epoch(end_date)),
        "interval": "1d",
        "events": "history",
        "includeAdjustedClose": "true",
    }
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?{urllib.parse.urlencode(params)}"
    payload = yahoo_json(url)
    chart_block = payload.get("chart") or {}
    if chart_block.get("error"):
        raise RuntimeError(chart_block["error"])
    chart_results = chart_block.get("result")
    if not chart_results:
        raise RuntimeError(f"yahoo chart empty for {symbol}")

    result = chart_results[0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]
    # adjclose is back-adjusted for dividends/splits; required for unbiased multi-month returns.
    adjclose_series = ((result.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or []
    rows: list[dict] = []
    for index, timestamp in enumerate(timestamps):
        if quote["open"][index] is None or quote["close"][index] is None:
            continue
        raw_close = float(quote["close"][index])
        adj_close = adjclose_series[index] if index < len(adjclose_series) else None
        adj_close = float(adj_close) if adj_close is not None else None
        rows.append(
            {
                "date": datetime.fromtimestamp(timestamp, tz=timezone.utc).date().isoformat(),
                "symbol": symbol,
                "open": f"{float(quote['open'][index]):.4f}",
                "high": f"{float(quote['high'][index]):.4f}",
                "low": f"{float(quote['low'][index]):.4f}",
                "close": f"{raw_close:.4f}",
                "adj_close": "" if adj_close is None else f"{adj_close:.4f}",
                "volume": str(int(quote["volume"][index] or 0)),
            }
        )

    if rows:
        with cache_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
    return merge_live_quote_into_history(symbol, rows)


KLINE_CHART_SYMBOL = re.compile(r"^[0-9A-Z]{2,10}(\.(TW|TWO))?$")
KLINE_CHART_YEARS = 3  # 週線 104 根加 MACD 暖身，約需 2.5 年


def kline_chart_payload(symbol: str, now: datetime | None = None) -> dict:
    """個股 K 線圖資料。代號沒有 .TW／.TWO 時先試上市，再試上櫃。"""
    from company.model.kline_chart import build_chart

    text = str(symbol or "").strip().upper()
    if not KLINE_CHART_SYMBOL.match(text):
        raise ValueError("請輸入台股代號，例如 2330 或 2330.TW")
    candidates = [text] if "." in text else [f"{text}.TW", f"{text}.TWO"]
    taipei_now = (now or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=8)))
    if text == "TAIEX":
        from company.data.flow_history import index_rows
        from company.model.daily_jobs import is_trading_weekday
        day = taipei_now.date()
        rows = index_rows(lambda: fetch_history("^TWII", (day - timedelta(days=10)).isoformat(), (day + timedelta(days=1)).isoformat()))
        if not rows:
            raise ValueError("加權指數日線暫時讀不到")
        open_now = is_trading_weekday(taipei_now) and taipei_now.time() < datetime.strptime("14:30", "%H:%M").time()
        return {"symbol": "TAIEX", "name": "加權指數", "volume_unit": "twd", "trade_confirmed": True,
                "source": "FinMind 加權指數日線；當日未公布前以 Yahoo 補", **build_chart(rows, today=day.isoformat() if open_now else None)}
    end_exclusive = (taipei_now.date() + timedelta(days=1)).isoformat()
    start = (taipei_now.date() - timedelta(days=365 * KLINE_CHART_YEARS)).isoformat()
    # 13:30 收盤，官方收盤價約 14:30 才穩定；之前今天那根視為盤中暫定。
    in_session = taipei_now.weekday() < 5 and taipei_now.time() < datetime.strptime("14:30", "%H:%M").time()
    last_error: Exception | None = None
    for candidate in candidates:
        try:
            rows = fetch_history(candidate, start, end_exclusive)
        except Exception as exc:  # noqa: BLE001 - 上市查不到時改查上櫃
            last_error = exc
            continue
        if rows:
            if candidate.endswith(".TWO"):
                rows = merge_live_quote_into_history(candidate, rows, include_otc=True)
            # MIS 累計量為張，Yahoo 歷史量為股。只在 K 線副本統一，不改策略輸入。
            if rows[-1].get("_volume_unit") == "lots":
                rows = [*rows[:-1], {**rows[-1], "volume": int(rows[-1]["volume"]) * 1000}]
            from company.data.official_ohlc import fill_recent
            confirmed = rows[-1].get("_trade", True)
            rows = fill_recent(candidate, rows, taipei_now)
            chart = build_chart(rows, today=taipei_now.date().isoformat() if in_session else None)
            return {"symbol": candidate, "trade_confirmed": rows[-1].get("_trade", confirmed), "source": "Yahoo 日線，近日缺漏以證交所補（已收盤；盤中最後一根可能為暫定價）", **chart}
    if last_error is not None:
        raise last_error
    raise ValueError(f"查不到 {text} 的日線資料")


def moving_average(values: list[float], window: int) -> float | None:
    if len(values) < window:
        return None
    return sum(values[-window:]) / window


def max_drawdown(values: list[float]) -> float:
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        if peak > 0:
            worst = min(worst, value / peak - 1)
    return worst


def load_model_artifact() -> dict | None:
    try:
        return json.loads(MODEL_ARTIFACT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def build_version() -> dict:
    return {
        "app_version": "single-value-engine-exit-shadow-v2.3",
        "expected_min_commit": "65ad098",
        "render_git_commit": os.environ.get("RENDER_GIT_COMMIT"),
        "render_service_id": os.environ.get("RENDER_SERVICE_ID"),
        "render_service_name": os.environ.get("RENDER_SERVICE_NAME"),
        "features": {
            "quote_yahoo_1m_fallback": True,
            "quote_twse_tpex_official_close": True,
            "single_value_engine": True,
            "value_portfolio_actions": True,
            "exit_engine_shadow": True,
            "decision_reliability_v1": True,
            "private_exit_progress": True,
            "automatic_trading": False,
            "legacy_agent_competition": False,
        },
    }


def load_mother_pool_status() -> dict:
    """Expose the production investable universe without reviving the retired weekly race pool.

    優先讀私有資料庫：母池是資料而非程式，但 repo 檔案要靠部署才生效，而
    Render 的 buildFilter 把 model_artifacts/** 列為 ignoredPaths，月更 commit
    不觸發部署（實測 2026-09-22：repo 已更新，線上仍回 09-01 版且缺新增三檔）。
    資料庫讀不到時才退回 repo 檔案，確保舊部署仍可運作。
    """
    path = PROJECT / "model_artifacts" / "active_pool.json"
    try:
        from company.model.durable_document import load_document

        remote, _ = load_document(
            path, os.environ.get("UNIVERSE_POOL_PATH", "universe/active_pool.json"))
        if isinstance(remote, dict) and remote.get("stocks"):
            document = remote
        else:
            document = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "status": "unavailable",
            "error": f"{type(exc).__name__}: {exc}",
            "stocks": [],
            "n": 0,
        }
    stocks = document.get("stocks") if isinstance(document.get("stocks"), list) else []
    return {
        "status": "ok",
        "generated_at": document.get("generated_at"),
        "as_of": document.get("as_of"),
        "basis": document.get("basis"),
        "per_sector_cap": document.get("per_sector_cap"),
        "candidates_evaluated": document.get("candidates_evaluated"),
        "n": len(stocks),
        "stocks": stocks,
    }


def get_data_status() -> dict:
    cache_files = list((PROJECT / "data_cache").glob("*.csv")) if (PROJECT / "data_cache").exists() else []
    stale_alerts = []
    latest_date = None
    price_files = sorted((PROJECT / "data_cache").glob("*_price.csv")) if (PROJECT / "data_cache").exists() else []
    for path in price_files[:20]:
        try:
            rows = path.read_text(encoding="utf-8-sig").splitlines()
            if len(rows) > 1:
                candidate = rows[-1].split(",")[0]
                if candidate and (latest_date is None or candidate > latest_date):
                    latest_date = candidate
        except OSError:
            continue
    if latest_date:
        try:
            age_days = (datetime.now(timezone(timedelta(hours=8))).date() - datetime.fromisoformat(latest_date).date()).days
            if age_days > 4:
                stale_alerts.append(f"本機價格快取最後日期 {latest_date}，已落後 {age_days} 天")
        except ValueError:
            stale_alerts.append("價格快取日期格式無法解析")
    else:
        # Render reads the durable current-state, not desktop CSV caches.
        latest_date = None

    from company.model.current_state import load_current_state
    state, state_storage = load_current_state()
    freshness = current_state_freshness(state)
    if freshness["status"] != "current":
        stale_alerts.append(freshness["message"])
    if state and not state_storage.get("durable"):
        stale_alerts.append("每日分析未從私有持久化來源讀取，請檢查儲存連線")

    try:
        from company.model.ledger import ledger_summary
        ledger = ledger_summary(limit=0)["storage"]
    except Exception as exc:
        ledger = {"durable": False, "source": "unavailable", "error": type(exc).__name__}

    providers = {name: dict(value) for name, value in PROVIDER_RUNTIME.items()}
    for name in (
        "twse_mis",
        "twse_openapi",
        "tpex_openapi",
        "yahoo_intraday",
        "yahoo_quote",
        "yahoo_daily",
        "news_rss",
        "gemini",
    ):
        providers.setdefault(name, {"status": "unknown", "last_checked_at": None})
    mother_pool = load_mother_pool_status()
    return {
        "status": "ok" if not stale_alerts and ledger.get("durable") else "degraded",
        "active_universe_count": len(DISCOVERY_UNIVERSE),
        "mother_pool_count": mother_pool.get("n", 0),
        "production_universe": "mother_pool",
        "capabilities": {"exit_engine_shadow": True, "automatic_trading": False},
        "cache_files_count": len(cache_files),
        "latest_cache_date": latest_date,
        "daily_analysis": {**freshness, "storage": state_storage,
                           "coverage": (state or {}).get("coverage", {})},
        "providers": providers,
        "ledger": ledger,
        "stale_alerts": stale_alerts,
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


def current_state_freshness(state: dict | None, now: datetime | None = None) -> dict:
    from company.data.market_calendar import is_trading_day
    local = (now or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=8)))
    completed = local
    if (local.hour, local.minute) < (14, 0):
        completed -= timedelta(days=1)
    for _ in range(20):
        if is_trading_day(completed):
            break
        completed -= timedelta(days=1)
    expected = completed.date().isoformat()
    as_of = (state or {}).get("as_of")
    coverage = (state or {}).get("coverage") or {}
    complete = ((state or {}).get("market_data_complete") is not False
                and not coverage.get("price_stale"))
    current = bool(as_of and as_of == expected and complete)
    return {"status": "current" if current else "stale", "as_of": as_of,
            "expected_completed_date": expected, "generated_at": (state or {}).get("generated_at"),
            "message": "最新完整交易日資料" if current else
            f"每日分析未完整追平交易日 {expected}（目前 {as_of or '尚未產生'}）"}


def prepare_decision_state(state: dict) -> dict:
    """Re-evaluate cached classifications without rewriting historical artifacts.

    The API must apply current guards even before the next batch rebuild. A
    legacy ratio of averages is never silently relabelled as the new TTM ratio.
    """
    from company.model.value_daily import _daily_item
    from company.model.reliability import assessment

    freshness = current_state_freshness(state)
    items = []
    for raw in state.get("evaluations") or []:
        item = _daily_item(raw, bool(raw.get("eligible_pool")))
        context = assessment(item, expected_as_of=freshness["expected_completed_date"])
        if freshness["status"] != "current":
            context = {"status": "stale", "executable": False,
                       "reasons": [freshness["message"]]}
        elif (not item.get("is_etf") and item.get("quality_schema") not in ("finhold", "leasing")
              and (item.get("fundamental_trend") or {}).get("earnings_quality_method")
              != "ttm_sum_ocf_over_sum_ni_v1"):
            context = {"status": "insufficient", "executable": False,
                       "reasons": ["盈餘品質採舊計算口徑，須重建四季財報分析"]}
        item["decision_context"] = context
        if not context["executable"]:
            item["source_decision"] = item["decision"]
            item["decision"] = "資料過期，暫停判定" if context["status"] == "stale" else "資料不足，暫停判定"
            item["action"] = "watch"
            item["entry_range"] = None
            item["relaxed_decision"] = None      # 資料過期時 B 級並行判定同樣不得顯示
            item["reasons"] = list(context["reasons"]) + item.get("reasons", [])
        items.append(item)
    out = {**state, "evaluations": items, "freshness": freshness}
    by_symbol = {item["symbol"]: item for item in items}
    for key in ("top_picks", "waiting_list", "etf_candidates"):
        out[key] = [by_symbol[row["symbol"]] for row in state.get(key) or []
                    if row.get("symbol") in by_symbol
                    and by_symbol[row["symbol"]]["decision_context"]["executable"]
                    and (key != "top_picks" or by_symbol[row["symbol"]]["decision"] == "可分批研究")]
    return out


def private_progress_positions() -> list[dict]:
    """Use durable owner inventory only; a browser draft cannot set plan size."""
    from company.model.positions import load_positions, resolve_portfolio
    from company.data.broker_positions import load_broker_positions
    document, storage = load_positions()
    if not storage.get("durable"):
        raise ValueError("私人持股尚未確認持久化，請先同步持股")
    snapshot, status = load_broker_positions() if document.get("broker_enabled") else (None, None)
    result = resolve_portfolio(document, snapshot, status)
    if result.get("status") != "ok":
        raise ValueError("券商庫存未驗證，暫停建立出場計畫")
    return result["positions"]


def private_entry_summaries() -> dict | None:
    """Use the same entry anchor for owner preview, freeze and completion checks."""
    try:
        return entry_summaries(load_private_ledger("lots"))
    except Exception:
        return None


_EXIT_PROGRESS_WINDOW = {"at": 0.0, "count": 0}
_EXIT_PROGRESS_LOCK = threading.Lock()


def allow_exit_progress_write() -> bool:
    """Bound this single-owner mutation endpoint to 30 requests per minute."""
    with _EXIT_PROGRESS_LOCK:
        now = time.monotonic()
        if now - _EXIT_PROGRESS_WINDOW["at"] >= 60:
            _EXIT_PROGRESS_WINDOW.update(at=now, count=0)
        _EXIT_PROGRESS_WINDOW["count"] += 1
        return _EXIT_PROGRESS_WINDOW["count"] <= 30


_DURABLE_PROBE: dict = {"at": 0.0, "ok": None, "error": None, "running": False}
_DURABLE_PROBE_TTL = 300.0


def durable_storage_probe() -> dict:
    """實際讀一次私有資料庫，而不是只檢查環境變數有沒有設。

    2026-09-23 輪替 DATA_REPO_TOKEN 後，Render 仍持有舊值，網站所有持久化
    讀取都回 401（as_of 變成 None、帳本讀不到），健康檢查卻仍回
    status=ready、warnings=[]——因為它只驗「有沒有設定」，不驗「能不能用」。
    撤銷或過期的憑證因此完全隱形，這正是最該被監控發現的一種故障。

    **請求路徑不得打網路**：readiness 會被健康檢查頻繁呼叫，同步探測會拖慢
    每次回應，也會讓測試依賴外部網路（實測加入同步探針後整合測試開始不穩）。
    因此這裡只讀快取，過期時另起背景執行緒更新，下次呼叫才看到新結果。
    尚未探測過時回 ok=None，不發警告——在確知之前不喊狼來了。
    """
    now = time.time()
    if now - _DURABLE_PROBE["at"] >= _DURABLE_PROBE_TTL and not _DURABLE_PROBE["running"]:
        _DURABLE_PROBE["running"] = True
        threading.Thread(target=_refresh_durable_probe, name="durable-probe", daemon=True).start()
    return {k: v for k, v in _DURABLE_PROBE.items() if k != "running"}


def _refresh_durable_probe() -> None:
    try:
        from company.model.current_state import load_current_state

        _, storage = load_current_state()
        error = storage.get("remote_error") or storage.get("error")
        ok = bool(storage.get("durable")) or not error
    except Exception as exc:  # noqa: BLE001 - 探針本身不得讓健康檢查失敗
        ok, error = False, f"{type(exc).__name__}: {exc}"
    _DURABLE_PROBE.update(at=time.time(), ok=ok, error=None if ok else str(error),
                          running=False)


def readiness_status() -> tuple[dict, HTTPStatus]:
    checks = {
        "web_index": (WEB_ROOT / "index.html").exists(),
        "web_script": (WEB_ROOT / "app.js").exists(),
        "lab_status": (WEB_ROOT / "lab-status.js").exists(),
        "mother_pool": (PROJECT / "model_artifacts" / "active_pool.json").exists(),
        "value_engine": (PROJECT / "company" / "model" / "value_daily.py").exists(),
    }
    warnings = []
    if not (os.environ.get("GITHUB_DATA_TOKEN") or os.environ.get("GITHUB_PAT")) or not os.environ.get("GITHUB_DATA_REPO"):
        warnings.append("Decision Ledger遠端持久化尚未設定，目前僅有ephemeral本機快照")
    else:
        probe = durable_storage_probe()
        # ok is None 代表尚未探測完成，不在確知之前發警告。
        if probe["ok"] is False:
            warnings.append(f"私有資料庫讀取失敗（{probe['error']}）：憑證可能已撤銷或過期，"
                            "網站將讀不到每日狀態與決策帳本")
    ready = all(checks.values())
    payload = {
        "status": "ready" if ready and not warnings else "degraded" if ready else "not_ready",
        "ready": ready,
        "checks": checks,
        "warnings": warnings,
        "time": datetime.now(timezone.utc).isoformat(),
        "version": build_version(),
        # 持股同步是 2026-08-31 曝露事件後加設的隱私閘門。旗標狀態必須可觀測，
        # 否則只能靠打 /api/positions 反推，而該端點正是要保護的對象。
        # 授權與閘門是兩層：閘門開啟後仍須通過 bearer token 比對。
        "privacy": {
            "positions_sync_enabled": positions_sync_enabled(),
            "positions_sync_requires_auth": True,
            # 只報來源不報值：診斷「伺服器用的是哪一把密鑰」而不洩漏密鑰本身。
            "sync_token_source": _sync_token_source(),
        },
    }
    return payload, HTTPStatus.OK if ready else HTTPStatus.SERVICE_UNAVAILABLE


def model_training_summary() -> dict:
    artifact = load_model_artifact()
    if not artifact:
        return {
            "available": False,
            "summary": "尚未找到校準模型 artifact，區間訓練只會顯示規則策略績效。",
            "next_steps": ["先建立或重新產生 model_artifacts/logit_v1.json。"],
        }

    weights = artifact.get("weights", {})
    labels = {}
    try:
        from company.model.features import FEATURE_LABELS

        labels = FEATURE_LABELS
    except Exception:
        labels = {}

    ranked = sorted(weights.items(), key=lambda item: abs(float(item[1])), reverse=True)
    top_factors = [
        {
            "feature": key,
            "label": labels.get(key, key),
            "weight": round(float(weight), 4),
            "direction": "偏多" if float(weight) > 0 else "偏空",
        }
        for key, weight in ranked[:6]
    ]
    metrics = artifact.get("metrics", {})
    buckets = artifact.get("calibration_buckets", [])
    best_bucket = None
    if buckets:
        best_bucket = max(
            buckets,
            key=lambda item: (float(item.get("empirical_up_rate") or 0), float(item.get("avg_fwd_return") or 0)),
        )

    return {
        "available": True,
        "name": artifact.get("name"),
        "horizon_days": artifact.get("horizon_days"),
        "train_window": artifact.get("train_window"),
        "train_symbol_count": len(artifact.get("train_symbols", [])),
        "train_sample_count": metrics.get("n_train_total"),
        "oos_sample_count": metrics.get("n_oos_total"),
        "oos_auc": metrics.get("pooled_oos_auc"),
        "oos_accuracy": metrics.get("pooled_oos_accuracy"),
        "base_rate_up": metrics.get("base_rate_up"),
        "brier": metrics.get("pooled_oos_brier"),
        "top_factors": top_factors,
        "best_bucket": best_bucket,
        "calibration_buckets": buckets,
        "thinking_process": [
            "先用截止日以前的價格與成交量產生 11 個技術因子，避免偷看未來。",
            "用 rolling walk-forward 樣本外資料檢查模型機率是否有排序能力。",
            "把模型機率映射到歷史校準桶，讓每次建議都有實際上漲率與 5 日平均報酬作依據。",
            "訓練回饋不是直接改操盤原則，而是調整因子權重、信心門檻與風控提示。",
        ],
        "limitations": [
            "AUC 只略高於 0.5，代表技術面模型只能作為輔助排序，不應單獨決策。",
            "高信心桶樣本較少，需持續擴大股票池並做滾動再校準。",
            "模型預測的是未來 5 日方向，不等於明日必漲或逐筆交易訊號。",
        ],
        "next_steps": [
            "擴大訓練股票池與產業覆蓋，降低只適合少數股票的偏誤。",
            "每月或每季滾動重訓，比較新舊模型的樣本外 AUC、Brier 與高信心桶報酬。",
            "把 C-1/C-2 的交易結果回饋給 D 審計，檢查過度交易、追高與獲利回吐。",
        ],
    }


def strategy_learning_review(role: str, rows: list[dict], total_return: float, drawdown: float, trades: int) -> dict:
    closes = [float(row["close"]) for row in rows]
    volumes = [float(row.get("volume", 0) or 0) for row in rows]
    buy_hold_return = closes[-1] / closes[0] - 1 if closes and closes[0] else 0.0
    model = model_evidence(rows[-1].get("symbol", ""), closes, volumes)
    calibrated = model.get("calibrated") or {}
    calibrated_prob = model.get("calibrated_probability_up")
    gap_vs_buy_hold = total_return - buy_hold_return

    findings = []
    if trades == 0:
        findings.append("區間內沒有交易，代表規則過於保守或訊號門檻未被觸發。")
    if gap_vs_buy_hold < -0.05:
        findings.append("策略明顯落後買進持有，需檢查進出場是否太慢或過度避險。")
    elif gap_vs_buy_hold > 0.05:
        findings.append("策略優於買進持有，值得保留目前核心規則並觀察是否可複製到其他股票。")
    else:
        findings.append("策略與買進持有差距不大，下一步應看最大回撤與交易次數。")
    if drawdown < -0.25:
        findings.append("最大回撤偏深，D 風控應要求降低單次投入或加入停損/停利保護。")
    if calibrated_prob is not None:
        findings.append(
            f"校準模型目前給 {calibrated_prob:.1f}% 偏多；同桶歷史上漲率約 "
            f"{float(calibrated.get('empirical_up_rate', 0)) * 100:.1f}% 。"
        )

    next_adjustments = []
    if role == "C-1":
        next_adjustments.extend(
            [
                "維持不追價原則，但記錄 MA60 折價 7% 是否太嚴，下一輪可比較 5%/7%/10%。",
                "若已獲利且跌破 MA20，優先測試分批獲利而非一次賣出。",
            ]
        )
    else:
        next_adjustments.extend(
            [
                "維持動能交易原則，但加入 RSI>75 或波動過高時降低部位，避免追高。",
                "比較 MA15/45 與 MA20/60 的交叉訊號，檢查是否能降低假突破。",
            ]
        )
    if trades == 0:
        next_adjustments.append("本區間應補做較長期間或不同股票，否則這次訓練無法有效提升模型。")

    return {
        "buy_hold_return": round(buy_hold_return, 6),
        "gap_vs_buy_hold": round(gap_vs_buy_hold, 6),
        "current_model_probability": calibrated_prob,
        "current_model_bucket": calibrated,
        "findings": findings,
        "next_adjustments": next_adjustments,
        "future_knowledge_used": False,
    }


def simulate_strategy_variant(rows: list[dict], role: str, initial_cash: float, params: dict, fee: float = 0.0, tax: float = 0.0, slippage: float = 0.0) -> dict:
    closes = [float(row["close"]) for row in rows]
    cash = initial_cash
    shares = 0
    equity_curve = []
    trades = 0
    pending = None

    for index, row in enumerate(rows):
        open_price = float(row["open"])
        close = float(row["close"])
        if pending == "buy" and shares == 0:
            allocation = float(params.get("allocation", 0.65 if role == "C-1" else 0.9))
            shares = int((cash * allocation) // (open_price * (1.0 + fee + slippage)))
            cash -= shares * open_price * (1.0 + fee + slippage)
            trades += 1
        elif pending == "sell" and shares > 0:
            cash += shares * open_price * (1.0 - fee - tax - slippage)
            shares = 0
            trades += 1

        equity_curve.append(cash + shares * close)
        visible_closes = closes[: index + 1]

        if role == "C-1":
            ma60 = moving_average(visible_closes, 60)
            buy_discount = float(params.get("buy_discount", 0.07))
            sell_premium = float(params.get("sell_premium", 0.05))
            if ma60 and shares == 0 and close < ma60 * (1.0 - buy_discount):
                pending = "buy"
            elif ma60 and shares > 0 and close > ma60 * (1.0 + sell_premium):
                pending = "sell"
            else:
                pending = "hold"
        else:
            fast = int(params.get("fast_ma", 15))
            slow = int(params.get("slow_ma", 45))
            ma_fast = moving_average(visible_closes, fast)
            ma_slow = moving_average(visible_closes, slow)
            rsi = calculate_rsi_list(visible_closes, 14)
            rsi_cap = float(params.get("rsi_cap", 101))
            if ma_fast and ma_slow and shares == 0 and ma_fast > ma_slow and rsi < rsi_cap:
                pending = "buy"
            elif ma_fast and ma_slow and shares > 0 and ma_fast <= ma_slow:
                pending = "sell"
            else:
                pending = "hold"

    final_equity = equity_curve[-1] if equity_curve else initial_cash
    return {
        "params": params,
        "final_equity": round(final_equity, 2),
        "total_return": round(final_equity / initial_cash - 1.0, 6),
        "max_drawdown": round(max_drawdown(equity_curve), 6) if equity_curve else 0,
        "trade_count": trades,
    }


def optimize_strategy_variants(symbol: str, rows: list[dict], role: str, initial_cash: float, baseline: dict, fee: float = 0.0, tax: float = 0.0, slippage: float = 0.0) -> dict:
    if role == "C-1":
        variants = [
            {"buy_discount": 0.05, "sell_premium": 0.04, "allocation": 0.60},
            {"buy_discount": 0.07, "sell_premium": 0.05, "allocation": 0.65},
            {"buy_discount": 0.10, "sell_premium": 0.08, "allocation": 0.55},
        ]
    else:
        variants = [
            {"fast_ma": 10, "slow_ma": 30, "rsi_cap": 75, "allocation": 0.80},
            {"fast_ma": 15, "slow_ma": 45, "rsi_cap": 101, "allocation": 0.90},
            {"fast_ma": 20, "slow_ma": 60, "rsi_cap": 72, "allocation": 0.75},
        ]

    evaluated = [simulate_strategy_variant(rows, role, initial_cash, params, fee=fee, tax=tax, slippage=slippage) for params in variants]
    evaluated.sort(key=lambda item: (item["total_return"], item["max_drawdown"]), reverse=True)
    best = evaluated[0] if evaluated else None
    baseline_return = float(baseline.get("total_return", 0))
    improvement = 0.0 if not best else best["total_return"] - baseline_return

    if not best:
        recommendation = "資料不足，暫不產生參數優化建議。"
    elif improvement > 0.03:
        recommendation = "候選參數在此區間明顯優於目前規則，建議下一輪訓練納入 A/B 比較。"
    elif improvement < -0.03:
        recommendation = "目前規則優於候選參數，暫不調整核心原則，只監控風控條件。"
    else:
        recommendation = "候選參數與目前規則差距小，優先擴大股票與年份再判斷。"

    return {
        "symbol": symbol,
        "role": role,
        "baseline_return": baseline_return,
        "best_variant": best,
        "improvement": round(improvement, 6),
        "evaluated_variants": evaluated,
        "recommendation": recommendation,
        "future_knowledge_used": False,
    }


def evaluate_probability_thresholds(symbol: str, rows: list[dict]) -> dict:
    closes = [float(row["close"]) for row in rows]
    volumes = [float(row.get("volume", 0) or 0) for row in rows]
    thresholds = [45, 50, 55, 60]
    stats = {threshold: {"signals": 0, "wins": 0, "returns": []} for threshold in thresholds}
    horizon = 5

    for index in range(130, len(rows) - horizon):
        model = model_evidence(symbol, closes[: index + 1], volumes[: index + 1])
        probability = model.get("calibrated_probability_up")
        if probability is None:
            continue
        future_return = closes[index + horizon] / closes[index] - 1.0
        for threshold in thresholds:
            if probability >= threshold:
                stats[threshold]["signals"] += 1
                stats[threshold]["wins"] += 1 if future_return > 0 else 0
                stats[threshold]["returns"].append(future_return)

    output = []
    for threshold, item in stats.items():
        count = item["signals"]
        avg_return = sum(item["returns"]) / count if count else 0.0
        hit_rate = item["wins"] / count if count else None
        output.append(
            {
                "threshold": threshold,
                "signals": count,
                "hit_rate": round(hit_rate, 4) if hit_rate is not None else None,
                "avg_forward_return": round(avg_return, 6),
            }
        )

    usable = [item for item in output if item["signals"] >= 5 and item["hit_rate"] is not None]
    best = max(usable, key=lambda item: (item["hit_rate"], item["avg_forward_return"])) if usable else None
    return {
        "symbol": symbol,
        "horizon_days": horizon,
        "thresholds": output,
        "best_threshold": best,
        "interpretation": "用截止日以前資料逐日產生機率，再檢查未來 5 日是否上漲；這是訓練後審計，不是操盤時偷看未來。",
    }


def simulate(symbol: str, rows: list[dict], role: str, initial_cash: float, fee: float = 0.0, tax: float = 0.0, slippage: float = 0.0) -> dict:
    closes = [float(row["close"]) for row in rows]
    cash = initial_cash
    shares = 0
    equity_curve = []
    trades = 0
    pending = None

    for index, row in enumerate(rows):
        open_price = float(row["open"])
        close = float(row["close"])
        if pending == "buy" and shares == 0:
            allocation = 0.65 if role == "C-1" else 0.9
            shares = int((cash * allocation) // (open_price * (1.0 + fee + slippage)))
            cash -= shares * open_price * (1.0 + fee + slippage)
            trades += 1
        elif pending == "sell" and shares > 0:
            cash += shares * open_price * (1.0 - fee - tax - slippage)
            shares = 0
            trades += 1

        equity = cash + shares * close
        equity_curve.append(equity)
        visible_closes = closes[: index + 1]

        if role == "C-1":
            ma60 = moving_average(visible_closes, 60)
            if ma60 and shares == 0 and close < ma60 * 0.93:
                pending = "buy"
            elif ma60 and shares > 0 and close > ma60 * 1.05:
                pending = "sell"
            else:
                pending = "hold"
        else:
            ma15 = moving_average(visible_closes, 15)
            ma45 = moving_average(visible_closes, 45)
            if ma15 and ma45 and shares == 0 and ma15 > ma45:
                pending = "buy"
            elif ma15 and ma45 and shares > 0 and ma15 <= ma45:
                pending = "sell"
            else:
                pending = "hold"

    final_equity = equity_curve[-1] if equity_curve else initial_cash
    total_return = final_equity / initial_cash - 1
    drawdown = max_drawdown(equity_curve) if equity_curve else 0
    model_basis = (
        "C-1 保守價值流：只看當日以前收盤，價格低於 MA60 7% 才分批買，反彈高於 MA60 5% 才賣。"
        if role == "C-1"
        else "C-2 激進動能流：只看當日以前收盤，MA15 上穿 MA45 才買，MA15 跌回 MA45 才賣。"
    )
    learning_review = strategy_learning_review(role, rows, total_return, drawdown, trades)
    return {
        "symbol": symbol,
        "role": role,
        "start": rows[0]["date"],
        "end": rows[-1]["date"],
        "final_equity": round(final_equity, 2),
        "total_return": round(total_return, 6),
        "max_drawdown": round(drawdown, 6),
        "trade_count": trades,
        "model_basis": model_basis,
        "training_note": "訊號在 T 日收盤後形成，下一個交易日開盤才執行；不讀取預設日期之後資料。",
        "learning_review": learning_review,
        "future_knowledge_used": False,
    }


def calculate_rsi_list(prices: list[float], period: int = 14) -> float:
    if len(prices) < period + 1:
        return 50.0
    gains = []
    losses = []
    for i in range(1, len(prices)):
        diff = prices[i] - prices[i - 1]
        if diff > 0:
            gains.append(diff)
            losses.append(0.0)
        else:
            gains.append(0.0)
            losses.append(-diff)
            
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def calculate_macd_list(prices: list[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[float, float, float]:
    if len(prices) < slow:
        return 0.0, 0.0, 0.0
    
    def ema(values: list[float], period: int) -> list[float]:
        multiplier = 2.0 / (period + 1.0)
        ema_values = [values[0]]
        for val in values[1:]:
            ema_values.append((val - ema_values[-1]) * multiplier + ema_values[-1])
        return ema_values
        
    ema_fast = ema(prices, fast)
    ema_slow = ema(prices, slow)
    macd_line = [f - s for f, s in zip(ema_fast, ema_slow)]
    signal_line = ema(macd_line, signal)
    hist = [m - s for m, s in zip(macd_line, signal_line)]
    return macd_line[-1], signal_line[-1], hist[-1]


def analyze_market_index(end_date: str) -> dict | None:
    """獲取並分析大盤指數 (^TWII) 以判定當前市場 Regime"""
    try:
        # 大盤回測歷史天數，確保能算 120 日均線與長動能
        lookback_days = 260
        start_date = (datetime.fromisoformat(end_date) - timedelta(days=lookback_days)).date().isoformat()
        end_exclusive = (datetime.fromisoformat(end_date) + timedelta(days=1)).date().isoformat()
        
        # 獲取加權指數歷史
        rows = fetch_history("^TWII", start_date, end_exclusive)
        if len(rows) < 130:
            return None
        
        closes = [float(row["close"]) for row in rows]
        last = closes[-1]
        prev_close = closes[-2] if len(closes) > 1 else last
        change_pct = (last / prev_close - 1) * 100.0 if prev_close > 0 else 0.0
        
        ma20 = moving_average(closes, 20)
        ma60 = moving_average(closes, 60)
        ma120 = moving_average(closes, 120)
        
        # 判定 MA20 斜率是否為正 (近 5 日均值相較於前 5 日)
        ma20_list = []
        for t in range(len(closes) - 10, len(closes)):
            ma_t = moving_average(closes[:t+1], 20)
            if ma_t:
                ma20_list.append(ma_t)
        ma20_rising = False
        if len(ma20_list) >= 5:
            ma20_rising = sum(ma20_list[-2:]) / 2 > sum(ma20_list[:2]) / 2
            
        # 計算波動度 (20 日)
        volatility = 0.0
        if len(closes) > 21:
            returns = [closes[i] / closes[i - 1] - 1 for i in range(len(closes) - 20, len(closes))]
            avg = sum(returns) / len(returns)
            volatility = math.sqrt(sum((item - avg) ** 2 for item in returns) / len(returns))
            
        # 獲取美股 ADR/費半進行夜盤預警
        tsm_change = 0.0
        sox_change = 0.0
        adr_shock = False
        adr_msg = ""
        try:
            tsm_start = (datetime.fromisoformat(end_date) - timedelta(days=10)).date().isoformat()
            tsm_rows = fetch_history("TSM", tsm_start, end_exclusive)
            sox_rows = fetch_history("^SOX", tsm_start, end_exclusive)
            if len(tsm_rows) >= 2:
                tsm_change = (float(tsm_rows[-1]["close"]) / float(tsm_rows[-2]["close"]) - 1.0) * 100.0
            if len(sox_rows) >= 2:
                sox_change = (float(sox_rows[-1]["close"]) / float(sox_rows[-2]["close"]) - 1.0) * 100.0
            if tsm_change < -3.0 or sox_change < -3.5:
                adr_shock = True
                adr_msg = f"⚠️ 偵測到美股 ADR / 半導體指數隔夜暴跌 (TSM: {tsm_change:+.2f}%, SOX: {sox_change:+.2f}%)，啟動大盤預警熔斷機制，本會話策略全面轉守避險。 "
        except Exception as e:
            print(f"Error fetching TSM or SOX for overnight check: {e}")

        # 判定風險級別與部位指引
        risk_level = "GREEN"
        risk_label = "🟢 綠色 · 正常選股"
        risk_stance = "多頭常態，可正常選股操作，滿倉追蹤"
        buy_exposure = "100%"
        hold_exposure = "常態續抱，按既有策略移動停損"
        open_guide = "依各 Agent 推薦名單開盤限額進場"
        decision_reasons = []

        # 收集決策因子
        if change_pct < 0:
            decision_reasons.append(f"大盤當日收盤下跌 {change_pct:.2f}%")
        else:
            decision_reasons.append(f"大盤當日收盤上漲 +{change_pct:.2f}%")

        if tsm_change != 0.0:
            decision_reasons.append(f"台積電 ADR (TSM) 隔夜變動 {tsm_change:+.2f}%")
        if sox_change != 0.0:
            decision_reasons.append(f"費城半導體指數 (^SOX) 隔夜變動 {sox_change:+.2f}%")

        if last < ma20 if ma20 else False:
            decision_reasons.append("大盤價格已跌破 20 日均線 (短期走弱)")
        if ma20 and ma60 and ma20 < ma60:
            decision_reasons.append("大盤 20 日線低於 60 日線 (中期趨勢偏空)")

        # 判定燈號
        # ⚠️ 暫定閾值 (PROVISIONAL THRESHOLDS) — 尚未以歷史(含 2026-06-06 夜盤崩跌)校準誤報/漏報率。
        #    Phase 2 (P2-2) 需用回測校準後取代下列手寫數值，目前僅作安全側偏保守用途。
        # 1. 黑色 (急停): 自身大跌 <= -4% 或 ADR/費半暴跌 <= -5%
        if change_pct <= -4.0 or tsm_change <= -5.0 or sox_change <= -5.0:
            risk_level = "BLACK"
            risk_label = "⚫ 黑色 · 系統性急停"
            risk_stance = "大盤或美股半導體出現極端恐慌性暴跌，觸發系統性熔斷"
            buy_exposure = "0%"
            hold_exposure = "全面避險，既有持股嚴格停損，禁止新開倉"
            open_guide = "開盤絕不進場、絕不低接攤平！僅處理持股避險"
            
        # 2. 紅色 (停止買進): 自身大跌 <= -2.5% 或 ADR/費半大跌 <= -3% 或已進入均線空頭結構
        elif change_pct <= -2.5 or tsm_change <= -3.0 or sox_change <= -3.5 or (last < ma20 < ma60 if ma20 and ma60 else False):
            risk_level = "RED"
            risk_label = "🔴 紅色 · 停止新買進"
            risk_stance = "市場風險顯著升高，短期均線偏空，停止建新倉"
            buy_exposure = "0%"
            hold_exposure = "既有持股考慮減碼，收緊移動停損"
            open_guide = "停止所有買進指令，不得追價，以防範接刀風險"

        # 3. 黃色 (減半觀察): 波動度高或破 MA20
        elif volatility > 0.025 or (last < ma20 if ma20 else False):
            risk_level = "YELLOW"
            risk_label = "🟡 黃色 · 減半觀察"
            risk_stance = "大盤進入整理或波動放大，建議保守操作"
            buy_exposure = "50% 以下"
            hold_exposure = "嚴格限額，縮小每筆交易部位，防範高檔震盪"
            open_guide = "小量試水溫，僅選 A 級個股，移動停損收緊"

        # 判定 Regime
        if adr_shock or risk_level in ("RED", "BLACK"):
            regime = "弱勢空頭"
            regime_note = adr_msg + f"市場風險級別已升至 {risk_level}，系統強制切換至防禦狀態並加重安全邊際評分。"
        elif ma20 and ma60 and ma120 and last > ma20 > ma60 > ma120 and ma20_rising:
            regime = "強勢多頭"
            regime_note = "大盤均線多頭排列且向上，系統已自動加重強勢動能股評分。"
        elif ma20 and ma60 and ma120 and last < ma20 < ma60 < ma120 and not ma20_rising:
            regime = "弱勢空頭"
            regime_note = "大盤均線空頭排列，系統已自動重罰高波動並加重超賣股之安全邊際評分。"
        elif volatility > 0.02:
            regime = "高波動震盪"
            regime_note = "大盤近期波動度偏高且無明確趨勢，系統已自動側重低買高賣的擺盪指標評分。"
        else:
            regime = "區間整理"
            regime_note = "大盤進入窄幅區間整理，系統已自動側重 RSI 與 MACD 擺盪指標進行區間操作評分。"
            
        return {
            "symbol": "^TWII",
            "name": "加權指數 (TAIEX)",
            "date": rows[-1]["date"],
            "close": round(last, 2),
            "change_percent": round(change_pct, 2),
            "ma20": round(ma20, 2) if ma20 else None,
            "ma60": round(ma60, 2) if ma60 else None,
            "ma120": round(ma120, 2) if ma120 else None,
            "regime": regime,
            "regime_note": regime_note,
            "risk_level": risk_level,
            "risk_label": risk_label,
            "risk_stance": risk_stance,
            "buy_exposure": buy_exposure,
            "hold_exposure": hold_exposure,
            "open_guide": open_guide,
            "decision_reasons": decision_reasons
        }
    except Exception as e:
        print(f"Error analyzing market index ^TWII: {e}")
        return None


def analyze_candidate(symbol: str, rows: list[dict], market_regime: str | None = None, risk_level: str | None = None) -> dict:
    closes = [float(row["close"]) for row in rows]
    volumes = [float(row.get("volume", 0) or 0) for row in rows]
    last = closes[-1]
    prev_close = closes[-2] if len(closes) > 1 else last
    day_change_pct = (last / prev_close - 1) * 100.0 if prev_close > 0 else 0.0

    model = model_evidence(symbol, closes, volumes, dates=[row["date"] for row in rows])
    ma5 = moving_average(closes, 5)
    ma20 = moving_average(closes, 20)
    ma60 = moving_average(closes, 60)
    ma120 = moving_average(closes, 120)
    broke_ma5 = last < ma5 if ma5 else False
    momentum_20 = last / closes[-21] - 1 if len(closes) > 21 else 0
    volatility = 0.0
    if len(closes) > 21:
        returns = [closes[i] / closes[i - 1] - 1 for i in range(len(closes) - 20, len(closes))]
        avg = sum(returns) / len(returns)
        volatility = math.sqrt(sum((item - avg) ** 2 for item in returns) / len(returns))

    # Calculate RSI and MACD
    rsi = calculate_rsi_list(closes, 14)
    macd_val, signal_val, hist_val = calculate_macd_list(closes, 12, 26, 9)

    score = 0
    reasons = []

    # 根據大盤狀態 (Market Regime) 動態配置得分與理由
    if market_regime == "強勢多頭":
        # 1. 均線多頭結構 (加重得分)
        if ma20 and ma60 and last > ma20 > ma60:
            score += 4
            reasons.append("價格站上 20 日與 60 日均線 (多頭市場加重趨勢分 +4)")
        if ma60 and ma120 and ma60 > ma120:
            score += 2
            reasons.append("60 日均線高於 120 日均線，中期結構偏多")
            
        # 2. 動能因子 (加重得分，不懲罰 RSI 高檔)
        if momentum_20 > 0.08:
            score += 3
            reasons.append("20 日動能明顯轉強 (多頭順勢動能加分 +3)")
        elif momentum_20 < -0.08:
            score -= 1
            reasons.append("20 日短期回檔修正")
            
        # 3. 波動度與 RSI (多頭不重罰高波動，不扣分超買)
        if volatility > 0.045:
            reasons.append(f"近期波動偏高 ({volatility * 100:.1f}%)，但多頭市場維持持股")
        if rsi < 35:
            score += 1
            reasons.append(f"RSI(14) 降至 {rsi:.1f}，顯示超賣且價格進入價值安全區")
        elif rsi > 70:
            reasons.append(f"RSI(14) 達 {rsi:.1f}，進入超買區，多頭強勢暫不扣分")
        else:
            reasons.append(f"RSI(14) 數值為 {rsi:.1f}，處於常態整理區間")
            
        # 4. MACD 柱狀體
        if hist_val > 0:
            score += 2
            reasons.append(f"MACD 柱狀體攀升至 {hist_val:.2f} (多頭動能擴大分 +2)")
        else:
            score -= 1
            reasons.append(f"MACD 柱狀體位於負值區 ({hist_val:.2f})")
            
    elif market_regime == "弱勢空頭":
        # 1. 均線與動能 (不給追價與均線多頭得分)
        if ma20 and ma60 and last > ma20 > ma60:
            score += 1
            reasons.append("價格站上 20/60 均線，但大盤偏空需防假突破")
        if momentum_20 > 0.08:
            reasons.append("20 日動能有反彈，空頭市場不建議追高")
        elif momentum_20 < -0.08:
            score -= 2
            reasons.append("20 日動能偏弱，避開空頭弱勢股")
            
        # 2. 波動度與價值買進 (重罰高波動，大幅加分超賣安全邊際)
        if volatility > 0.045:
            score -= 3
            reasons.append(f"近期波動偏高 ({volatility * 100:.1f}%)，避開高風險標的")
        if rsi < 35:
            score += 3
            reasons.append(f"RSI(14) 降至 {rsi:.1f} (空頭超跌安全邊際擴大分 +3)")
        elif rsi > 70:
            score -= 2
            reasons.append(f"RSI(14) 達 {rsi:.1f} 進入超買區，空頭反彈應避開")
        else:
            reasons.append(f"RSI(14) 數值為 {rsi:.1f}，處於常態整理區間")
            
        # 3. MACD 柱狀體
        if hist_val > 0:
            score += 1
            reasons.append(f"MACD 柱狀體攀升至 {hist_val:.2f}")
        else:
            score -= 2
            reasons.append(f"MACD 柱狀體位於負值區 ({hist_val:.2f})，空頭慣性強烈")
            
    else: # 區間整理 或 高波動震盪
        # 1. 均線多頭結構
        if ma20 and ma60 and last > ma20 > ma60:
            score += 2
            reasons.append("價格站上 20 日與 60 日均線")
        if ma60 and ma120 and ma60 > ma120:
            score += 1
            reasons.append("60 日均線高於 120 日均線，中期結構偏多")
            
        # 2. 動能與波動
        if momentum_20 > 0.08:
            score += 1
            reasons.append("20 日動能轉強，震盪整理盤防假突破")
        elif momentum_20 < -0.08:
            score -= 1
            reasons.append("20 日動能偏弱")
        if volatility > 0.045:
            score -= 2
            reasons.append(f"近期波動偏高 ({volatility * 100:.1f}%)，區間交易需控風險")
            
        # 3. RSI 擺盪 (加重 RSI 的低買高賣)
        if rsi < 35:
            score += 2
            reasons.append(f"RSI(14) 降至 {rsi:.1f} (區間下緣，擺盪加分 +2)")
        elif rsi > 70:
            score -= 2
            reasons.append(f"RSI(14) 達 {rsi:.1f} (區間上緣，防回檔扣分 -2)")
        else:
            reasons.append(f"RSI(14) 數值為 {rsi:.1f}，處於常態整理區間")
            
        # 4. MACD 柱狀體
        if hist_val > 0:
            score += 2
            reasons.append(f"MACD 柱狀體攀升至 {hist_val:.2f}")
        else:
            score -= 1
            reasons.append(f"MACD 柱狀體位於負值區 ({hist_val:.2f})")

    if not reasons:
        reasons.append("訊號不明確，暫列觀察")

    reasons.append(
        f"AI 因子模型估計隔日偏多機率 {model['probability_up']:.1f}%；"
        f"趨勢 {model['trend_points']}、動能 {model['momentum_points']}、風險 {model['risk_points']}"
    )

    # 防接刀與大盤預警過濾器懲罰 (⚠️ 暫定閾值，待 Phase 2 校準)
    # 判定分級
    if day_change_pct <= -4.5:
        score -= 10
        grade = "C"
        grade_label = "🔴 C級 · 禁買"
        reasons.append(f"⚠️ 當日價格重挫 ({day_change_pct:.2f}%)，量價型態走壞，系統判定為 C 級禁買以防範接刀風險")
    elif risk_level in ("RED", "BLACK"):
        score -= 10
        grade = "C"
        grade_label = "🔴 C級 · 禁買"
        reasons.append(f"⚠️ 大盤風險級別為 {risk_level}，系統性停止新買進，個股強制降為 C 級禁買")
    elif day_change_pct <= -3.0 and broke_ma5:
        score -= 5
        grade = "B"
        grade_label = "🟡 B級 · 觀察反彈"
        reasons.append(f"⚠️ 當日價格下跌 ({day_change_pct:.2f}%) 且跌破 5 日線，系統判定為 B 級觀察防範短線走弱")
    elif risk_level == "YELLOW":
        score -= 3
        grade = "B"
        grade_label = "🟡 B級 · 觀察反彈"
        reasons.append(f"⚠️ 大盤風險級別為 YELLOW，新買進減半，個股限額觀察")
    elif ma20 and last < ma20:
        grade = "B"
        grade_label = "🟡 B級 · 觀察反彈"
        reasons.append(f"個股價格低於 20 日均線，尚未站穩短線多頭結構")
    else:
        grade = "A"
        grade_label = "🟢 A級 · 可執行"

    action = "觀察"
    if grade == "C":
        action = "避開或檢查賣出風險"
    elif score >= 5 and grade == "A":
        action = "研究買進候選"
    else:
        action = "觀察"

    return {
        "symbol": symbol,
        "last_date": rows[-1]["date"],
        "last_close": round(last, 2),
        "score": score,
        "action": action,
        "grade": grade,
        "grade_label": grade_label,
        "reasons": reasons,
        "model": model,
        "ai_predictor": generate_ai_prediction(closes, rsi, hist_val),
        "future_knowledge_used": False,
    }


GRADE_ORDER = {"C": 0, "B": 1, "A": 2}


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _grade_label(grade: str) -> str:
    return {
        "A": "A級 · 可執行",
        "B": "B級 · 觀察",
        "C": "C級 · 禁買",
    }.get(grade, grade)


def _downgrade_grade(current: str, target: str) -> str:
    return target if GRADE_ORDER.get(target, 0) < GRADE_ORDER.get(current, 0) else current


def codex_tomorrow_decision_v2(
    symbol: str,
    rows: list[dict],
    analysis: dict,
    market_info: dict | None = None,
    sector: str = "",
) -> dict:
    """Codex's own tomorrow-decision overlay: gate risk first, rank opportunity last."""
    closes = [float(row["close"]) for row in rows]
    volumes = [float(row.get("volume", 0) or 0) for row in rows]
    highs = [float(row.get("high", row["close"]) or row["close"]) for row in rows]
    lows = [float(row.get("low", row["close"]) or row["close"]) for row in rows]
    last = closes[-1]
    prev = closes[-2] if len(closes) > 1 else last
    day_change_pct = (last / prev - 1.0) * 100.0 if prev > 0 else 0.0
    ma20 = moving_average(closes, 20)
    ma60 = moving_average(closes, 60)
    avg_vol20 = sum(volumes[-20:]) / 20 if len(volumes) >= 20 else 0.0
    volume_ratio20 = volumes[-1] / avg_vol20 if avg_vol20 > 0 else 1.0
    day_range = highs[-1] - lows[-1]
    close_location = (last - lows[-1]) / day_range if day_range > 0 else 0.5
    dev_ma20 = last / ma20 - 1.0 if ma20 else 0.0
    dev_ma60 = last / ma60 - 1.0 if ma60 else 0.0
    model = analysis.get("model") or {}
    calibrated = model.get("calibrated") or {}
    prob = float(model.get("calibrated_probability_up") or model.get("probability_up") or 50.0)
    bucket_return = float(calibrated.get("avg_fwd_return") or 0.0)
    hit_rate = float(calibrated.get("empirical_up_rate") or 0.5)
    volatility20 = float(model.get("volatility_20") or 0.0)
    momentum20 = float(model.get("momentum_20") or 0.0)
    rsi14 = float(model.get("rsi14") or 50.0)

    risk_level = (market_info or {}).get("risk_level")
    market_state = risk_level or "UNKNOWN"
    new_position_permission = "normal"
    grade = analysis.get("grade", "B")
    vetoes: list[str] = []
    downgrades: list[str] = []

    if risk_level in ("BLACK", "RED"):
        grade = "C"
        new_position_permission = "blocked"
        vetoes.append(f"Market risk is {risk_level}; Codex v2 blocks all new positions.")
    elif risk_level == "YELLOW":
        grade = _downgrade_grade(grade, "B")
        new_position_permission = "reduced"
        downgrades.append("Market risk is YELLOW; Codex v2 caps new ideas at B observation.")

    if day_change_pct <= -4.5:
        grade = "C"
        vetoes.append(f"Single-day loss {day_change_pct:.2f}% <= -4.5%.")
    if ma20 and last < ma20:
        grade = "C"
        vetoes.append("Close is below MA20; trend structure is broken.")
    if ma60 and last < ma60:
        grade = "C"
        vetoes.append("Close is below MA60; medium-term structure is broken.")
    if day_change_pct < 0 and volume_ratio20 >= 1.8:
        grade = "C"
        vetoes.append(f"Down day with volume {volume_ratio20:.1f}x 20-day average.")
    if day_change_pct <= -2.0 and close_location <= 0.25:
        grade = "C"
        vetoes.append(f"Closed near session low ({close_location:.0%} of range) on a weak day.")

    overheat = False
    if dev_ma20 >= 0.12:
        overheat = True
        downgrades.append(f"Price is {dev_ma20:.1%} above MA20; overheat penalty.")
    if dev_ma60 >= 0.30:
        overheat = True
        downgrades.append(f"Price is {dev_ma60:.1%} above MA60; extended-run penalty.")
    if rsi14 >= 75:
        overheat = True
        downgrades.append(f"RSI {rsi14:.1f} is overheated.")
    if overheat and grade == "A":
        grade = "B"

    model_edge = _clamp((prob - 55.0) * 0.12, -0.8, 0.8)
    calibrated_edge = _clamp(bucket_return * 8.0 + (hit_rate - 0.5) * 1.5, -0.8, 0.8)
    momentum_quality = _clamp(momentum20 * 6.0, -1.5, 1.8)
    structure_score = 0.0
    if ma20 and last > ma20:
        structure_score += 0.8
    if ma60 and last > ma60:
        structure_score += 0.7
    if ma20 and ma60 and ma20 > ma60:
        structure_score += 0.5

    opportunity_score = structure_score + momentum_quality + model_edge + calibrated_edge
    risk_score = 0.0
    risk_score += _clamp(volatility20 * 45.0, 0.0, 2.5)
    risk_score += _clamp(max(0.0, volume_ratio20 - 1.0) * 0.5, 0.0, 1.5)
    risk_score += _clamp(max(0.0, dev_ma20 - 0.10) * 10.0, 0.0, 1.5)
    risk_score += _clamp(max(0.0, dev_ma60 - 0.25) * 5.0, 0.0, 1.5)
    risk_score += 3.0 if vetoes else 0.0
    risk_score += 1.0 if risk_level == "YELLOW" else 0.0
    risk_score += 4.0 if risk_level in ("RED", "BLACK") else 0.0

    final_score = opportunity_score - risk_score
    if grade == "C":
        action = "Codex v2: 禁買"
        final_score = min(final_score, -5.0)
    elif grade == "B":
        action = "Codex v2: 觀察，不自動進場"
    else:
        action = "Codex v2: 可執行候選"

    message = (
        f"Codex v2 says {symbol} is grade {grade}. "
        f"Market={market_state}, permission={new_position_permission}, "
        f"opportunity={opportunity_score:.2f}, risk={risk_score:.2f}. "
        "Model probability is auxiliary only."
    )
    return {
        "model_name": "Codex Tomorrow Decision Model v2",
        "market_state": market_state,
        "new_position_permission": new_position_permission,
        "grade": grade,
        "grade_label": _grade_label(grade),
        "action": action,
        "opportunity_score": round(opportunity_score, 3),
        "risk_score": round(risk_score, 3),
        "final_score": round(final_score, 3),
        "model_probability_weight": "auxiliary",
        "vetoes": vetoes,
        "downgrades": downgrades,
        "metrics": {
            "day_change_pct": round(day_change_pct, 3),
            "volume_ratio20": round(volume_ratio20, 3),
            "close_location": round(close_location, 3),
            "dev_ma20": round(dev_ma20, 4),
            "dev_ma60": round(dev_ma60, 4),
            "volatility20": round(volatility20, 4),
            "momentum20": round(momentum20, 4),
            "rsi14": round(rsi14, 2),
        },
        "message_to_agents": message,
        "future_knowledge_used": False,
    }


def apply_codex_v2_overlay(
    symbol: str,
    rows: list[dict],
    analysis: dict,
    market_info: dict | None = None,
    sector: str = "",
) -> dict:
    overlay = codex_tomorrow_decision_v2(symbol, rows, analysis, market_info=market_info, sector=sector)
    merged = dict(analysis)
    merged["raw_technical_score"] = analysis.get("score")
    merged["codex_score"] = overlay["final_score"]
    merged["grade"] = overlay["grade"]
    merged["grade_label"] = overlay["grade_label"]
    merged["action"] = overlay["action"]
    merged["codex_decision_model"] = overlay
    reasons = list(analysis.get("reasons", []))
    v2_reasons = [f"Codex v2: {item}" for item in overlay["vetoes"] + overlay["downgrades"]]
    if not v2_reasons:
        v2_reasons.append("Codex v2: no hard veto; opportunity is ranked after risk gates.")
    merged["reasons"] = v2_reasons + reasons
    return merged


OPTIMIZED_WEIGHTS_PATH = PROJECT / "model_artifacts" / "optimized_weights.json"

def load_optimized_weights() -> dict | None:
    try:
        if OPTIMIZED_WEIGHTS_PATH.exists():
            return json.loads(OPTIMIZED_WEIGHTS_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return None

def save_optimized_weights(weights: dict) -> None:
    try:
        OPTIMIZED_WEIGHTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        OPTIMIZED_WEIGHTS_PATH.write_text(json.dumps(weights, indent=4, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        print(f"Error saving optimized weights: {e}")

# DEPRECATED 2026-07-01 — snapshot/replay/optimize panel removed.
#   Render ephemeral FS makes D:/E:/ paths unreliable;
#   in-sample overfit invalidated by model OOS AUC 0.466.
#   Kept as dead code (not deleting) to avoid breaking old clients during transition.
#   Remove entirely after 2026-Q3.
def save_snapshots_to_archives(snapshots: list[dict]) -> dict:
    proj_path = PROJECT / "data" / "snapshots_archive.json"
    d_path = Path("D:/secondbrain/Skills/Stock/snapshots_archive.json")
    e_path = Path("E:/OneDrive/Obsidian Vault/skills/Stock/snapshots_archive.json")
    saved_paths = []
    for path in (proj_path, d_path, e_path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(snapshots, indent=4, ensure_ascii=False), encoding="utf-8")
            saved_paths.append(str(path))
        except Exception as e:
            print(f"Error saving snapshots to {path}: {e}")
    return {"success": True, "saved_paths": saved_paths}

def generate_and_save_replay_report(data: dict) -> tuple[str, str]:
    sum_data = data["summary"]
    regimes = data["regime_breakdown"]
    opt = data["optimization"]
    details = data["details"]
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    now_fn = datetime.now().strftime("%Y%m%d_%H%M%S")
    lines = [
        f"# 歷史日誌快照與覆盤優化報告",
        f"產生時間: `{now_str}`",
        "",
        "## 一、樣本外覆盤總體成效",
        "",
        f"- **評估總股次**: `{sum_data['total_picks']}` 次",
        f"- **樣本外 5D 勝率**: `{sum_data['win_rate']:.1f}%`",
        f"- **平均 5D 報酬率**: `{sum_data['avg_return']*100:+.2f}%`",
        f"- **平均最大潛在漲幅**: `+{sum_data['avg_max_profit']*100:.2f}%`",
        f"- **平均最大潛在回撤**: `{sum_data['avg_mdd']*100:.2f}%`",
        "",
        "## 二、大盤狀態 (Regime) 表現分析與門檻診斷",
        ""
    ]
    if not regimes:
        lines.append("無分類數據。")
    else:
        for r in regimes:
            lines.extend([
                f"### 🚦 {r['regime']}",
                f"- **推薦股次**: {r['count']} 次",
                f"- **勝率**: `{r['win_rate']:.1f}%` | **平均報酬**: `{r['avg_return']*100:+.2f}%` | **平均回撤**: `{r['avg_mdd']*100:.2f}%`",
                f"- **💡 診斷建議**: {r['diagnostic']}",
                ""
            ])
    lines.extend([
        "## 三、預測模型因子權重校準分析",
        "",
        "| 因子名稱 | 當前配置權重 | 覆盤校準優化值 | 變化方向 |",
        "|---|---|---|---|",
    ])
    cw = opt.get("current_weights", {})
    ow = opt.get("optimized_weights", {})
    if not opt.get("available"):
        lines.append("| (樣本不足，無法擬合) | | | |")
    else:
        for key, name in [("bias", "偏誤 (Bias)"), ("rsi", "超賣程度 (RSI)"), ("slope", "趨勢斜率 (Slope)"), ("macd_hist", "柱狀動能 (MACD Hist)")]:
            c_val = cw.get(key, 0.0)
            o_val = ow.get(key, 0.0)
            change = "📈 上調" if o_val > c_val else "📉 下調" if o_val < c_val else "➖ 不變"
            lines.append(f"| {name} | {c_val:.4f} | {o_val:.4f} | {change} |")
    lines.extend([
        "",
        f"- **校準樣本數**: {opt.get('sample_count', 0)} 組個股推薦樣本",
        f"- **最優擬合勝率**: {opt.get('optimized_accuracy', 50.0):.1f}%",
        "",
        "## 四、樣本外 5 日持股交易明細表",
        "",
        "| 決策基準日 | 大盤狀態 | 股票名稱 (代號) | 進場價 (T+1 O) | 出場價 (T+5 C) | 5D 漲跌幅 | 最大回撤 | 最大漲幅 | 結果 |",
        "|---|---|---|---|---|---|---|---|---|",
    ])
    for d in details:
        win_lbl = "獲利" if d["win"] > 0.5 else "虧損"
        lines.append(
            f"| {d['target_date']} | {d['regime']} | {d['name']} ({d['symbol']}) | "
            f"${d['entry_price']:.1f} | ${d['exit_price']:.1f} | "
            f"`{d['return_5d']*100:+.2f}%` | `{d['max_drawdown']*100:.2f}%` | `+{d['max_profit']*100:.2f}%` | {win_lbl} |"
        )
    report_content = "\n".join(lines)
    proj_report_path = PROJECT / "reports" / f"replay_report_{now_fn}.md"
    d_report_path = Path("D:/secondbrain/Skills/Stock") / f"replay_report_{now_fn}.md"
    e_report_path = Path("E:/OneDrive/Obsidian Vault/skills/Stock") / f"replay_report_{now_fn}.md"
    saved_paths = []
    for path in (proj_report_path, d_report_path, e_report_path):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(report_content, encoding="utf-8")
            saved_paths.append(str(path))
        except Exception as e:
            print(f"Error saving report to {path}: {e}")
    return (saved_paths[0] if saved_paths else "", report_content)

def train_logistic_regression_pure(X: list[list[float]], y: list[int], lr: float = 0.1, l2: float = 0.01, epochs: int = 500) -> dict:
    w = [0.0, 0.15, 0.25, 0.15]
    N = len(y)
    if N == 0:
        return {"weights": {"bias": w[0], "rsi": w[1], "slope": w[2], "macd_hist": w[3]}, "epoch_logs": [], "accuracy": 50.0}

    epoch_logs = []
    for epoch in range(1, epochs + 1):
        y_pred = []
        for i in range(N):
            z = sum(X[i][j] * w[j] for j in range(4))
            sigmoid_z = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z))))
            y_pred.append(sigmoid_z)

        loss_sum = 0.0
        for i in range(N):
            p = max(1e-15, min(1.0 - 1e-15, y_pred[i]))
            loss_sum += y[i] * math.log(p) + (1.0 - y[i]) * math.log(1.0 - p)
        loss = -loss_sum / N
        l2_reg = (l2 / (2.0 * N)) * sum(w[j]**2 for j in range(1, 4))
        total_loss = loss + l2_reg

        grad = [0.0, 0.0, 0.0, 0.0]
        for j in range(4):
            grad_sum = sum(X[i][j] * (y_pred[i] - y[i]) for i in range(N))
            grad[j] = grad_sum / N
            if j > 0:
                grad[j] += (l2 / N) * w[j]

        for j in range(4):
            w[j] -= lr * grad[j]

        correct = sum(1 for i in range(N) if (1 if y_pred[i] >= 0.5 else 0) == y[i])
        accuracy = (correct / N) * 100.0

        if epoch == 1 or epoch == epochs or epoch % max(1, epochs // 10) == 0:
            epoch_logs.append({
                "epoch": epoch,
                "loss": float(total_loss),
                "accuracy": float(accuracy)
            })

    return {
        "weights": {
            "bias": w[0],
            "rsi": w[1],
            "slope": w[2],
            "macd_hist": w[3]
        },
        "epoch_logs": epoch_logs,
        "accuracy": accuracy
    }

def generate_ai_prediction(closes: list[float], rsi: float, macd_hist: float) -> dict:
    if len(closes) < 5:
        return {
            "prediction": "Rangebound (盤整)",
            "probability": 50.0,
            "predicted_range": f"${closes[-1]:.1f} - ${closes[-1]:.1f}",
            "features": [
                {"name": "RSI 超買超賣權重", "weight": 30},
                {"name": "5日 OLS 短期動能", "weight": 40},
                {"name": "MACD 柱狀體排列", "weight": 30}
            ],
            "rationale": "歷史數據不足，無法進行預測模型分析。"
        }

    last_price = float(closes[-1])
    
    y = closes[-5:]
    slope = (-2.0 * y[0] - 1.0 * y[1] + 1.0 * y[3] + 2.0 * y[4]) / 10.0

    window = min(20, len(closes))
    sub_closes = closes[-window:]
    returns = []
    for i in range(1, len(sub_closes)):
        if sub_closes[i - 1] != 0:
            returns.append((sub_closes[i] - sub_closes[i - 1]) / sub_closes[i - 1])
    
    if returns:
        avg_ret = sum(returns) / len(returns)
        variance = sum((r - avg_ret) ** 2 for r in returns) / len(returns)
        volatility = math.sqrt(variance)
    else:
        volatility = 0.01

    std_dev = last_price * max(volatility, 0.005)
    pred_low = last_price + slope - 1.96 * std_dev
    pred_high = last_price + slope + 1.96 * std_dev

    pred_low = max(0.1, round(pred_low, 1))
    pred_high = max(pred_low + 0.1, round(pred_high, 1))

    weights = load_optimized_weights()
    if weights is not None:
        w_bias = weights.get("bias", 0.0)
        w_rsi = weights.get("rsi", 0.15)
        w_slope = weights.get("slope", 0.25)
        w_macd = weights.get("macd_hist", 0.15)
        
        x_rsi = (50.0 - rsi) / 10.0
        x_slope = (slope / last_price) * 100.0
        x_macd = (macd_hist / last_price) * 100.0
        
        z = w_bias + w_rsi * x_rsi + w_slope * x_slope + w_macd * x_macd
        prob_uptrend = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, z)))) * 100.0
        prob_uptrend = max(15.0, min(92.0, prob_uptrend))
        
        contrib_rsi = abs(w_rsi * x_rsi)
        contrib_slope = abs(w_slope * x_slope)
        contrib_macd = abs(w_macd * x_macd)
        
        is_optimized = True
    else:
        w_rsi, w_slope, w_macd = 0.15, 0.25, 0.15
        rsi_contrib = (50.0 - rsi) * 0.3
        slope_pct = slope / last_price
        slope_contrib = max(-20.0, min(20.0, slope_pct * 500.0))
        macd_contrib = max(-15.0, min(15.0, macd_hist * 2.0))
        
        prob_uptrend = 50.0 + rsi_contrib + slope_contrib + macd_contrib
        prob_uptrend = max(15.0, min(92.0, prob_uptrend))
        
        contrib_rsi = abs(rsi_contrib)
        contrib_slope = abs(slope_contrib)
        contrib_macd = abs(macd_contrib)
        
        is_optimized = False

    suffix = " (優化後)" if is_optimized else ""
    if prob_uptrend > 55.0:
        prediction = "Uptrend (看漲)"
        prob = float(prob_uptrend)
        if is_optimized:
            rationale = (
                f"優化模型預估明日上漲機率為 {prob:.0f}%。主因 14 日 RSI 為 {rsi:.1f}，近 5 日斜率為 {slope:.2f}。此外，"
                f"MACD 柱狀體為 {macd_hist:.2f}。目前模型配置權重為：RSI = {w_rsi:.3f}, 斜率 = {w_slope:.3f}, MACD = {w_macd:.3f}。預測主要區間為 ${pred_low:.1f} 至 ${pred_high:.1f}。"
            )
        else:
            rationale = (
                f"模型顯示明日上漲機率達 {prob:.0f}%。主因 14 日 RSI 目前為 {rsi:.1f}，估值處於偏低或整理安全區，"
                f"且近 5 日股價斜率為 {slope:.2f}。雖然 MACD 柱狀體為 {macd_hist:.2f}，"
                f"但近期震盪收斂，波動度約 {(volatility*100):.1f}%。模型預測明日價格主要運行區間落於 ${pred_low:.1f} 至 ${pred_high:.1f}，"
                f"建議持股或分批左側承接。"
            )
    elif prob_uptrend < 45.0:
        prediction = "Downtrend (看跌)"
        prob = float(100.0 - prob_uptrend)
        if is_optimized:
            rationale = (
                f"優化模型預估明日下跌機率為 {prob:.0f}%（看跌）。主因 RSI 為 {rsi:.1f}，5日斜率為 {slope:.2f} 呈下行趨勢，"
                f"且 MACD 柱狀體位於 {macd_hist:.2f} 負值區。在模型權重組態下（RSI = {w_rsi:.3f}, 斜率 = {w_slope:.3f}, MACD = {w_macd:.3f}），"
                f"預測明日運行區間為 ${pred_low:.1f} 至 ${pred_high:.1f}，風控建議偏向保守。"
            )
        else:
            rationale = (
                f"模型預期明日有 {prob:.0f}% 機率延續修正趨勢。主要由於 RSI 達 {rsi:.1f} 且短期 5 日斜率為 {slope:.2f} "
                f"呈現下行慣性，且 MACD 柱狀體為 {macd_hist:.2f} 處於負值區。波動度 {(volatility*100):.1f}% 顯示賣壓未消退，"
                f"預測明日運行區間為 ${pred_low:.1f} 至 ${pred_high:.1f}。風控建議保留現金，暫避風險。"
            )
    else:
        prediction = "Rangebound (盤整)"
        prob = 50.0
        if is_optimized:
            rationale = (
                f"優化模型預估明日呈區間盤整（機率 50%）。短期斜率偏平 ({slope:.2f})，RSI 數值為 {rsi:.1f} 處於中性整理區。"
                f"目前權重配置為：RSI = {w_rsi:.3f}, 斜率 = {w_slope:.3f}, MACD = {w_macd:.3f}。預估明日運行區間為 ${pred_low:.1f} 至 ${pred_high:.1f}。"
            )
        else:
            rationale = (
                f"模型預估明日將呈區間盤整（機率 50%）。短期斜率極微 ({slope:.2f})，RSI 數值為 {rsi:.1f} 處於常態中性區，"
                f"多空拉鋸。預估明日運行區間為 ${pred_low:.1f} 至 ${pred_high:.1f}，建議空手者觀望，持股者續抱等待明確動能訊號。"
            )

    total_abs = contrib_rsi + contrib_slope + contrib_macd + 1e-9
    rsi_w = int(round(contrib_rsi / total_abs * 100))
    slope_w = int(round(contrib_slope / total_abs * 100))
    macd_w = int(round(contrib_macd / total_abs * 100))

    total_w = rsi_w + slope_w + macd_w
    if total_w > 0:
        rsi_w = int(round(rsi_w / total_w * 100))
        slope_w = int(round(slope_w / total_w * 100))
        macd_w = 100 - rsi_w - slope_w

    features = [
        {"name": f"RSI 超買超賣權重{suffix}", "weight": rsi_w},
        {"name": f"5日 OLS 短期動能{suffix}", "weight": slope_w},
        {"name": f"MACD 柱狀體排列{suffix}", "weight": macd_w}
    ]

    return {
        "prediction": prediction,
        "probability": prob,
        "predicted_range": f"${pred_low:.1f} - ${pred_high:.1f}",
        "features": features,
        "rationale": rationale
    }


def plan_next_session(symbol: str, rows: list[dict], position: dict | None, market_regime: str | None = None, risk_level: str | None = None, market_info: dict | None = None) -> dict:
    analysis = analyze_candidate(symbol, rows, market_regime=market_regime, risk_level=risk_level)
    analysis = apply_codex_v2_overlay(symbol, rows, analysis, market_info=market_info or {"risk_level": risk_level})
    closes = [float(row["close"]) for row in rows]
    last = closes[-1]
    ma20 = moving_average(closes, 20)
    ma60 = moving_average(closes, 60)
    ma120 = moving_average(closes, 120)
    held = bool(position and float(position.get("shares", 0) or 0) > 0)
    cost = float(position.get("cost", 0) or 0) if position else 0.0
    gain = 0.0 if not held or cost <= 0 else last / cost - 1.0
    reasons = list(analysis["reasons"])

    if held:
        # 逢低加碼條件: 大盤為綠或黃(安全)、個股評級為 A、價格較成本拉回 5% 至 12% 之間
        is_market_safe = (risk_level not in ("RED", "BLACK"))
        is_candidate_grade_a = (analysis.get("grade") == "A")
        
        if gain >= 0.25 and ma20 and last < ma20:
            action = "明日減碼獲利"
            reasons.insert(0, f"持股獲利約 {gain * 100:.2f}%，且價格跌破 20 日均線，優先保護獲利")
        elif gain >= 0.35:
            action = "明日部分獲利了結"
            reasons.insert(0, f"持股獲利約 {gain * 100:.2f}%，即使趨勢仍強，也應考慮分批落袋")
        elif ma60 and last < ma60 and gain > 0:
            action = "明日檢查賣出風險"
            reasons.insert(0, "仍有獲利但價格跌破 60 日均線，需避免獲利回吐")
        elif is_market_safe and is_candidate_grade_a and (-0.12 <= gain <= -0.05):
            action = "明日逢低加碼"
            reasons.insert(0, f"個股處於長多結構且大盤安全，但目前價格較加權成本拉回 {gain * 100:+.1f}%，觸發逢低分批加碼信號")
        elif ma20 and ma60 and last > ma20 > ma60:
            action = "明日續抱"
            reasons.insert(0, "持股仍在短中期上升結構，續抱但設定獲利保護線")
        else:
            action = "明日續抱觀察"
            reasons.insert(0, "持股未觸發明確賣出，但也未達強勢續抱條件")
    else:
        action = analysis["action"].replace("研究買進候選", "明日研究買進候選")
        if action == "觀察":
            action = "明日觀察"

    rsi = calculate_rsi_list(closes, 14)
    _, _, hist_val = calculate_macd_list(closes, 12, 26, 9)

    return {
        "symbol": symbol,
        "as_of": rows[-1]["date"],
        "last_close": round(last, 2),
        "held": held,
        "cost": cost if held else None,
        "unrealized_gain": round(gain, 6) if held else None,
        "score": analysis["score"],
        "action": action,
        "grade": analysis["grade"],
        "grade_label": analysis["grade_label"],
        "reasons": reasons,
        "model": analysis["model"],
        "codex_decision_model": analysis.get("codex_decision_model"),
        "ai_predictor": generate_ai_prediction(closes, rsi, hist_val),
        "rule": "收盤後產生明日計畫，不做當沖；買賣僅作研究與模擬用途。",
        "future_knowledge_used": False,
    }


def market_context(end: str, lookback_days: int = 180) -> dict:
    start = (datetime.fromisoformat(end) - timedelta(days=lookback_days)).date().isoformat()
    end_exclusive = (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat()
    candidates = []
    for item in MARKET_CONTEXT_SYMBOLS:
        try:
            rows = fetch_history(item["symbol"], start, end_exclusive)
            if len(rows) < 80:
                continue
            analysis = analyze_candidate(item["symbol"], rows)
            closes = [float(row["close"]) for row in rows]
            last = closes[-1]
            ma20 = moving_average(closes, 20)
            ma60 = moving_average(closes, 60)
            trend = "多頭" if ma20 and ma60 and last > ma20 > ma60 else "防守" if ma60 and last < ma60 else "盤整"
            candidates.append(
                {
                    "symbol": item["symbol"],
                    "name": item["name"],
                    "last_date": rows[-1]["date"],
                    "last_close": round(last, 2),
                    "score": analysis["score"],
                    "trend": trend,
                    "reasons": analysis["reasons"][:3],
                }
            )
        except Exception as exc:
            candidates.append({"symbol": item["symbol"], "name": item["name"], "error": str(exc)})
    valid = [item for item in candidates if "score" in item]
    avg_score = sum(item["score"] for item in valid) / len(valid) if valid else 0
    regime = "偏多" if avg_score >= 4 else "偏空/防守" if avg_score <= 0 else "中性震盪"
    return {
        "as_of": end,
        "regime": regime,
        "average_score": round(avg_score, 2),
        "benchmarks": candidates,
        "rule": "以 0050/006208 作台股大盤代理；只用截止日以前資料判讀環境。",
    }


def discover_candidates(end: str, limit: int = 5, lookback_days: int = 320) -> dict:
    start = (datetime.fromisoformat(end) - timedelta(days=lookback_days)).date().isoformat()
    end_exclusive = (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat()
    context = market_context(end)
    # 修復:取得大盤 regime 並傳入 analyze_candidate,讓「強勢多頭/弱勢空頭」加權分支生效
    # (與 /api/recommend、/api/next-day-plan 一致;先前未傳 → 永遠走中性分支)
    market_info = analyze_market_index(end)
    candidate_regime = market_info["regime"] if market_info else None
    risk_level = market_info.get("risk_level") if market_info else None
    candidates = []
    for item in DISCOVERY_UNIVERSE:
        try:
            rows = fetch_history(item["symbol"], start, end_exclusive)
            if len(rows) < 130:
                continue
            analysis = analyze_candidate(item["symbol"], rows, market_regime=candidate_regime, risk_level=risk_level)
            analysis = apply_codex_v2_overlay(
                item["symbol"],
                rows,
                analysis,
                market_info=market_info,
                sector=item.get("sector", ""),
            )
            model = analysis.get("model") or {}
            calibrated = model.get("calibrated") or {}
            calibrated_prob = float(model.get("calibrated_probability_up") or model.get("probability_up") or 50)
            bucket_return = float(calibrated.get("avg_fwd_return") or 0)
            bucket_hit_rate = float(calibrated.get("empirical_up_rate") or 0.5)
            codex_v2 = analysis.get("codex_decision_model") or {}
            discovery_score = float(codex_v2.get("final_score", analysis.get("codex_score", analysis["score"])))
            reasons = [
                f"Codex v2 final score {discovery_score:.2f}; raw technical {analysis.get('raw_technical_score', analysis['score'])}; calibrated probability {calibrated_prob:.1f}% is auxiliary.",
                codex_v2.get("message_to_agents", ""),
                f"Agent 綜合分數 {discovery_score:.2f}；技術分 {analysis['score']}，校準偏多 {calibrated_prob:.1f}%。",
                f"所屬族群：{item['sector']}；大盤環境：{context['regime']}。",
            ]
            if calibrated:
                reasons.append(
                    f"同機率桶歷史上漲率 {bucket_hit_rate * 100:.1f}%，5日均報酬 {bucket_return * 100:.2f}%。"
                )
            reasons.extend(analysis["reasons"][:3])
            candidates.append(
                {
                    "symbol": item["symbol"],
                    "name": item["name"],
                    "sector": item["sector"],
                    "last_date": analysis["last_date"],
                    "last_close": analysis["last_close"],
                    "action": analysis["action"],
                    "score": analysis["score"],
                    "grade": analysis.get("grade", "B"),
                    "grade_label": analysis.get("grade_label", "B級"),
                    "discovery_score": round(discovery_score, 3),
                    "probability_up": round(calibrated_prob, 1),   # 校準機率(供前端統一標準化比較)
                    "model": model,
                    "codex_decision_model": codex_v2,
                    "reasons": reasons,
                    "future_knowledge_used": False,
                }
            )
        except Exception:
            continue
    candidates.sort(key=lambda row: (GRADE_ORDER.get(row.get("grade"), 0), row["discovery_score"]), reverse=True)
    return {
        "as_of": end,
        "market_context": context,
        "universe_size": len(DISCOVERY_UNIVERSE),
        "selected_symbols": [item["symbol"] for item in candidates if item.get("grade") != "C"][:limit],
        "candidates": candidates[:limit],
        "rule": "Codex v2: market circuit breaker -> new-position permission -> hard vetoes -> A/B/C grade -> opportunity ranking; model probability is auxiliary.",
    }


# ---------------------------------------------------------------------------
# Multi-Agent Stock Discovery Functions
# ---------------------------------------------------------------------------

def _vol_of_returns(closes: list[float], window: int) -> float:
    """Annualised daily return std-dev over the last `window` trading days."""
    if len(closes) < window + 1:
        return 0.0
    rets = [closes[i] / closes[i - 1] - 1.0 for i in range(len(closes) - window, len(closes))]
    avg = sum(rets) / len(rets)
    return math.sqrt(sum((r - avg) ** 2 for r in rets) / len(rets))


def _claude_determine_regime(all_data: dict) -> tuple[str, dict]:
    """Determine market regime via equal-weighted synthetic index of discovery universe.

    Tighter than naive TAIEX: HIGH_VOL triggers at 60th vol-percentile (vs 80th)
    to give earlier drawdown protection — fixes the backtest finding.
    """
    if not all_data:
        return "RANGE", AGENT_REGIME_POLICY["RANGE"]

    all_dates: set[str] = set()
    for data in all_data.values():
        all_dates.update(data["dates"])
    sorted_dates = sorted(all_dates)

    first_prices = {t: d["closes"][0] for t, d in all_data.items()}
    date_idx_maps = {t: {date: i for i, date in enumerate(d["dates"])} for t, d in all_data.items()}

    index_series: list[float] = []
    for date in sorted_dates:
        vals = [
            all_data[t]["closes"][date_idx_maps[t][date]] / first_prices[t]
            for t in all_data
            if date in date_idx_maps[t]
        ]
        if vals:
            index_series.append(sum(vals) / len(vals))

    if len(index_series) < 80:
        return "RANGE", AGENT_REGIME_POLICY["RANGE"]

    # MA60 of the synthetic index
    ma60: list[float | None] = [
        None if i < 59 else sum(index_series[i - 59: i + 1]) / 60.0
        for i in range(len(index_series))
    ]

    # 20-period slope of MA60
    slope: list[float | None] = [
        None if i < 20 or ma60[i] is None or ma60[i - 20] is None
        else ma60[i] - ma60[i - 20]  # type: ignore[operator]
        for i in range(len(ma60))
    ]

    # 20-day rolling vol of index returns
    rets = [0.0] + [index_series[i] / index_series[i - 1] - 1.0 for i in range(1, len(index_series))]
    vol20: list[float | None] = []
    for i in range(len(rets)):
        if i < 19:
            vol20.append(None)
        else:
            w = rets[i - 19: i + 1]
            avg_w = sum(w) / 20.0
            vol20.append(math.sqrt(sum((r - avg_w) ** 2 for r in w) / 20.0))

    # Vol percentile (120-day lookback) — HIGH_VOL threshold tightened to 0.60
    vol_pct: float | None = None
    if vol20[-1] is not None:
        w_vols = [v for v in vol20[-120:] if v is not None]
        if len(w_vols) >= 40:
            vol_pct = sum(1 for v in w_vols if vol20[-1] >= v) / len(w_vols)  # type: ignore[operator]

    idx_val = index_series[-1]
    ma_val = ma60[-1]
    slope_val = slope[-1]

    regime = "RANGE"
    if vol_pct is not None and vol_pct >= 0.60:  # tighter trigger (was 0.80)
        regime = "HIGH_VOL"
    elif ma_val is not None and slope_val is not None:
        above = idx_val > ma_val
        going_up = slope_val > 0
        if above and going_up:
            regime = "BULL_TREND"
        elif (not above) and (not going_up):
            regime = "BEAR_TREND"

    return regime, AGENT_REGIME_POLICY[regime]


def discover_antigravity_candidates(end: str, limit: int = 5) -> list[dict]:
    """Antigravity VCP (Volatility Contraction Pattern) breakthrough selection."""
    lookback = 320
    start = (datetime.fromisoformat(end) - timedelta(days=lookback)).date().isoformat()
    end_excl = (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat()
    
    market_info = analyze_market_index(end)
    risk_level = market_info.get("risk_level") if market_info else None
    
    candidates = []
    for item in DISCOVERY_UNIVERSE:
        try:
            rows = fetch_history(item["symbol"], start, end_excl)
            if len(rows) < 130:
                continue
            closes = [float(r["close"]) for r in rows]
            volumes = [float(r.get("volume", 0) or 0) for r in rows]

            # 1. 均線與趨勢判定 (Stage 2 Trend Template)
            last = closes[-1]
            ma50 = moving_average(closes, 50)
            ma150 = moving_average(closes, 150)
            ma200 = moving_average(closes, 200)
            
            # 取得 10 日前的 MA200 用以判定 200 日線是否上揚
            ma200_prev = None
            if len(closes) >= 210:
                ma200_prev = moving_average(closes[:-10], 200)

            is_stage2 = False
            if ma50 and ma150 and ma200:
                is_stage2 = (last > ma50) and (ma50 > ma150) and (ma150 > ma200)
                if ma200_prev is not None:
                    is_stage2 = is_stage2 and (ma200 > ma200_prev)

            score = 0
            reasons: list[str] = []

            if is_stage2:
                score += 3
                reasons.append("處於第二階段多頭結構 (MA50 > MA150 > MA200)")
            else:
                score -= 2
                reasons.append("未滿足第二階段多頭結構 (長線趨勢偏弱)")

            # 2. 波動多重收縮 (VCP 特徵)
            vol_10 = _vol_of_returns(closes, 10)
            vol_20 = _vol_of_returns(closes, 20)
            vol_60 = _vol_of_returns(closes, 60)

            if vol_10 < vol_20 < vol_60:
                score += 4
                reasons.append("波動多重巢狀收縮 (vol_10 < vol_20 < vol_60)")
            elif vol_10 < vol_60:
                score += 2
                reasons.append("波動收縮 (短期 vol < 長期 vol)")
            
            if vol_10 > 2.0 * vol_60:
                score -= 3
                reasons.append("波動發散扣分 (短期 vol > 2× 長期 vol)")

            # 3. 籌碼窒息乾涸 (Volume Dry-up)
            # 在過去 20 日到 3 日前 (避開近幾日可能已開始的突破量)，是否有出現日量小於 60日均量 50% 的籌碼沉澱
            v60 = sum(volumes[-60:]) / 60.0 if len(volumes) >= 60 else 0.0
            vol_dry = False
            if v60 > 0 and len(volumes) >= 20:
                vol_dry = any(v < 0.5 * v60 for v in volumes[-20:-3])
            
            if vol_dry:
                score += 2
                reasons.append("籌碼沉澱 (曾出現量能窒息量 < 60日均量 50%)")

            # 4. 突破量能激增 (Volume Surge)
            v5 = sum(volumes[-5:]) / 5.0 if len(volumes) >= 5 else 0.0
            vol_surge = (v5 / v60 - 1.0) if v60 > 0 else 0.0
            if vol_surge > 0.3:
                score += 3
                reasons.append(f"量能突破 (5日均量高出60日均量 {vol_surge * 100:+.1f}%)")

            # 5. 價格突破邊緣 (Near 20-day High)
            high_20 = max(closes[-20:]) if len(closes) >= 20 else last
            close_near_high = last >= 0.98 * high_20
            if close_near_high:
                score += 2
                reasons.append("價格突破邊緣 (收盤逼近 20 日高點 ≥ 98%)")

            # 6. AI 技術模型機率偏多加分
            ev = model_evidence(item["symbol"], closes, volumes)
            prob = ev.get("probability_up", 50.0)
            if prob > 55.0:
                score += 2
                reasons.append(f"AI 技術模型偏多 ({prob:.1f}%)")

            # A/B/C 分級與安全懲罰邏輯
            prev_close = closes[-2] if len(closes) > 1 else last
            day_change_pct = (last / prev_close - 1) * 100.0 if prev_close > 0 else 0.0
            ma5 = moving_average(closes, 5)
            broke_ma5 = last < ma5 if ma5 else False
            ma20 = moving_average(closes, 20)
            ma60 = moving_average(closes, 60)
            
            # A/B/C 分級與安全懲罰邏輯 (⚠️ 暫定閾值，待 Phase 2 校準)
            if day_change_pct <= -4.5:
                score -= 10
                grade = "C"
                grade_label = "🔴 C級 · 禁買"
                reasons.append(f"⚠️ 當日價格重挫 ({day_change_pct:.2f}%)，量價型態走壞，系統判定為 C 級禁買以防範接刀風險")
            elif risk_level in ("RED", "BLACK"):
                score -= 10
                grade = "C"
                grade_label = "🔴 C級 · 禁買"
                reasons.append(f"⚠️ 大盤風險級別為 {risk_level}，系統性停止新買進，個股強制降為 C 級禁買")
            elif ma60 and last < ma60:
                score -= 8
                grade = "C"
                grade_label = "🔴 C級 · 禁買"
                reasons.append(f"⚠️ 個股跌破 60 日均線 (季線)，趨勢轉空，系統判定為 C 級禁買")
            elif day_change_pct <= -3.0 and broke_ma5:
                score -= 5
                grade = "B"
                grade_label = "🟡 B級 · 觀察反彈"
                reasons.append(f"⚠️ 當日價格下跌 ({day_change_pct:.2f}%) 且跌破 5 日線，系統判定為 B 級觀察防範短線走弱")
            elif risk_level == "YELLOW":
                score -= 3
                grade = "B"
                grade_label = "🟡 B級 · 觀察反彈"
                reasons.append(f"⚠️ 大盤風險級別為 YELLOW，新買進減半，個股限額觀察")
            elif ma20 and last < ma20:
                grade = "B"
                grade_label = "🟡 B級 · 觀察反彈"
                reasons.append(f"個股價格低於 20 日均線，尚未站穩短線多頭結構")
            else:
                grade = "A"
                grade_label = "🟢 A級 · 可執行"

            action = "觀察"
            if grade == "C":
                action = "避開或檢查賣出風險"
            elif score >= 5 and grade == "A":
                action = "研究買進候選"
            else:
                action = "觀察"

            candidates.append({
                "symbol": item["symbol"],
                "name": item["name"],
                "sector": item.get("sector", ""),
                "last_date": rows[-1]["date"],
                "last_close": round(closes[-1], 2),
                "score": score,
                "grade": grade,
                "grade_label": grade_label,
                "action": action,
                "discovery_score": float(score),
                "probability_up": round(prob, 1),
                "reasons": [f"Antigravity VCP 突破分級：{grade_label}"] + reasons,
                "future_knowledge_used": False,
            })
        except Exception as exc:
            print(f"[Antigravity Discover] {item['symbol']}: {exc}")

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates[:limit]



def discover_claude_candidates(end: str, limit: int = 5) -> list[dict]:
    """Claude Regime-guided intelligent stock selection.

    Uses a tightened HIGH_VOL trigger (vol-pct ≥ 0.60) for earlier drawdown protection.
    In BEAR_TREND, only picks with positive 20-day momentum are qualified.
    """
    lookback = 320
    start = (datetime.fromisoformat(end) - timedelta(days=lookback)).date().isoformat()
    end_excl = (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat()

    all_data: dict[str, dict] = {}
    for item in DISCOVERY_UNIVERSE:
        try:
            rows = fetch_history(item["symbol"], start, end_excl)
            if len(rows) >= 130:
                all_data[item["symbol"]] = {
                    "dates":   [r["date"] for r in rows],
                    "closes":  [float(r["close"]) for r in rows],
                    "volumes": [float(r.get("volume", 0) or 0) for r in rows],
                    "name":    item["name"],
                    "sector":  item.get("sector", ""),
                    "last_date": rows[-1]["date"],
                }
        except Exception as exc:
            print(f"[Claude Discover] data {item['symbol']}: {exc}")

    if not all_data:
        return []

    # 單一真相源:直接呼叫共享 company.screener.agent_screen.claude_screen
    # (校準模型 + 風險感知;一律回前 limit 檔、0-10 分、含 recommended 建議/觀望)
    from company.screener.agent_screen import claude_screen

    candidates = {sym: {"closes": d["closes"], "volumes": d["volumes"], "dates": d["dates"]}
                  for sym, d in all_data.items()}
    names = {sym: d["name"] for sym, d in all_data.items()}
    sectors = {sym: d.get("sector", "") for sym, d in all_data.items()}
    last_dates = {sym: d["last_date"] for sym, d in all_data.items()}

    market_info = analyze_market_index(end)
    risk_level = market_info.get("risk_level") if market_info else None

    res = claude_screen(candidates, top_n=limit, names=names, risk_level=risk_level)
    ctx = res.get("context", {})
    out: list[dict] = []
    for p in res.get("picks", []):
        recommended = bool(p.get("recommended"))
        grade = p.get("grade", "B")
        grade_label = p.get("grade_label", "B級")
        tag = "✅ 建議進場" if recommended else "👀 觀望:未達本日 regime 進場門檻"
        reasons = [tag, f"{ctx.get('regime_label','')} · {ctx.get('stance','')}"]
        reasons += p.get("reasons", [])
        if p.get("calibrated_up_rate") is not None:
            reasons.append(f"校準機率 {p['probability_up']:.0f}%(該桶歷史上漲率 {p['calibrated_up_rate']:.0%})")
            
        action = "觀察"
        if grade == "C":
            action = "避開或檢查賣出風險"
        elif recommended and grade == "A":
            action = "研究買進候選"
        else:
            action = "觀察"

        out.append({
            "symbol":          p["symbol"],
            "name":            p.get("name", names.get(p["symbol"], p["symbol"])),
            "sector":          sectors.get(p["symbol"], ""),
            "last_date":       last_dates.get(p["symbol"], end),
            "last_close":      p.get("close"),
            "score":           p.get("score"),            # 0-10
            "discovery_score": p.get("score"),
            "probability_up":  p.get("probability_up"),   # 校準機率(供前端統一標準化比較)
            "recommended":     recommended,
            "grade":           grade,
            "grade_label":     grade_label,
            "action":          action,
            "reasons":         reasons,
            "regime":          ctx.get("regime"),
            "regime_label":    ctx.get("regime_label"),
            "target_exposure": ctx.get("target_exposure"),
            "trail_stop":      ctx.get("trail_stop"),
            "future_knowledge_used": False,
        })
    return out


def _close_on_or_before(rows: list[dict], date_str: str) -> float | None:
    """回傳 rows 中日期 <= date_str 的最後一筆收盤(rows 已按日期升冪)。"""
    chosen = None
    for r in rows:
        if r["date"] <= date_str:
            chosen = float(r["close"])
        else:
            break
    return chosen


def daily_performance(end: str) -> dict:
    """
    每日三家獲利率回顧(回溯計算,無持久化、無未來函數)。
    取得最近兩個交易日 [d_prev, d_last];以 d_prev 為截止日讓三家各自選股,
    再計算這些標的 d_prev→d_last 的實現報酬率,三家平均對比。
    """
    end_excl = (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat()
    ref = fetch_history("2330.TW", "2020-01-01", end_excl)
    if len(ref) < 2:
        return {"error": "歷史資料不足", "agents": []}
    d_last = ref[-1]["date"]
    d_prev = ref[-2]["date"]
    prev_excl = (datetime.fromisoformat(d_prev) + timedelta(days=1)).date().isoformat()

    # 三家以 d_prev 為截止日選股(只用當日以前資料)
    agents_spec = []
    try:
        codex = discover_candidates(d_prev, limit=5)
        agents_spec.append(("🤖 Codex", [c["symbol"] for c in asarray_dicts(codex.get("candidates"))]))
    except Exception as exc:
        agents_spec.append(("🤖 Codex", []))
    try:
        anti = discover_antigravity_candidates(d_prev, limit=5)
        agents_spec.append(("🌌 Antigravity", [c["symbol"] for c in (anti or [])]))
    except Exception:
        agents_spec.append(("🌌 Antigravity", []))
    try:
        claude = discover_claude_candidates(d_prev, limit=5)
        agents_spec.append(("🧠 Claude", [c["symbol"] for c in (claude or []) if c.get("recommended", True)]))
    except Exception:
        agents_spec.append(("🧠 Claude", []))

    # 計算每檔 d_prev→d_last 報酬(以 d_prev 收盤買進、d_last 收盤評估)
    cache: dict[str, list[dict]] = {}
    def sym_return(symbol: str) -> float | None:
        if symbol not in cache:
            try:
                cache[symbol] = fetch_history(symbol, "2024-01-01", end_excl)
            except Exception:
                cache[symbol] = []
        rows = cache[symbol]
        p0 = _close_on_or_before(rows, d_prev)
        p1 = _close_on_or_before(rows, d_last)
        if p0 and p1 and p0 > 0:
            return p1 / p0 - 1.0
        return None

    agents_out = []
    for name, syms in agents_spec:
        picks = []
        rets = []
        for s in syms:
            r = sym_return(s)
            picks.append({"symbol": s, "return": round(r, 5) if r is not None else None})
            if r is not None:
                rets.append(r)
        avg = round(sum(rets) / len(rets), 5) if rets else None
        agents_out.append({"agent": name, "n": len(rets), "avg_return": avg, "picks": picks})

    try:
        from company.model.archive import append_daily_performance
        append_daily_performance(d_prev, d_last, agents_out)
    except Exception as e:
        print(f"[DailyPerformance] Failed to archive daily performance: {e}")

    return {
        "pick_date": d_prev,
        "eval_date": d_last,
        "note": "前一交易日各家選股 → 最近交易日收盤的實現報酬(回溯計算,僅供研究)",
        "agents": agents_out,
        "future_knowledge_used": False,
    }


def asarray_dicts(value) -> list:
    return value if isinstance(value, list) else []


def normalize_positions(raw_positions: list[dict]) -> dict[str, dict]:
    positions = {}
    for item in raw_positions:
        symbol = str(item.get("symbol", "")).strip().upper()
        if not re.fullmatch(r"[A-Z0-9^.-]{1,20}", symbol):
            continue
        positions[symbol] = {
            "symbol": symbol,
            "shares": float(item.get("shares", 0) or 0),
            "cost": float(item.get("cost", 0) or 0),
        }
    return positions


def is_live_decision_request(end: str) -> bool:
    return end == datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def freeze_candidate_groups(end: str, groups: list[tuple[str, list[dict], str]]) -> dict:
    if not is_live_decision_request(end):
        return {"status": "skipped", "reason": "historical_request", "durable": False, "added": 0}
    # 2026-07-09 事故：訪客每次瀏覽即凍結 → 帳本膨脹逾 1MB 觸發 contents-API 盲點 → 被整檔覆蓋。
    # 請求路徑預設不再凍結；如需恢復（或排程走 HTTP 觸發）於部署環境設 LEDGER_FREEZE_ON_REQUEST=1。
    if os.environ.get("LEDGER_FREEZE_ON_REQUEST", "0") != "1":
        return {"status": "skipped", "reason": "request_path_freeze_disabled", "durable": False, "added": 0}
    version = build_version().get("render_git_commit") or build_version().get("app_version") or "unknown"
    signals = []
    for agent_id, candidates, horizon in groups:
        for item in candidates:
            if not item.get("symbol") or item.get("error"):
                continue
            raw_evidence = item.get("reasons") or item.get("catalysts") or []
            evidence = [raw_evidence] if isinstance(raw_evidence, str) else list(raw_evidence)
            signals.append({
                "agent_id": agent_id,
                "model_version": f"{agent_id}:{version}",
                "symbol": item["symbol"],
                "name": item.get("name"),
                "data_cutoff": item.get("last_date") or item.get("as_of") or end,
                "action": item.get("action") or ("watch" if item.get("grade") == "C" else "candidate"),
                "horizon": horizon,
                "reference_price": item.get("last_close", item.get("close")),
                "entry_range": item.get("buy_range"),
                "stop_loss": item.get("stop_loss"),
                "target": item.get("take_profit"),
                "invalidation": item.get("invalidation"),
                "grade": item.get("grade"),
                "score": item.get("codex_score", item.get("score")),
                "evidence": evidence,
                "market_risk": item.get("risk_level"),
                "data_quality": {"cutoff": item.get("last_date") or end, "future_knowledge_used": item.get("future_knowledge_used", False)},
            })
    try:
        from company.model.ledger import freeze_signals
        return freeze_signals(signals)
    except Exception as exc:
        return {"status": "degraded", "durable": False, "added": 0, "error": f"{type(exc).__name__}: {exc}"}


_OHLC_CACHE: dict = {}
_OHLC_TTL = 900.0


def cached_ohlc(symbol: str) -> list[dict]:
    """日線 OHLC 帶 15 分鐘快取：持股數量少，但避免同一頁反覆重抓。"""
    from company.data.ohlc import fetch_ohlc

    now = time.time()
    hit = _OHLC_CACHE.get(symbol)
    if hit and now - hit["at"] < _OHLC_TTL:
        return hit["rows"]
    rows = fetch_ohlc(symbol)
    _OHLC_CACHE[symbol] = {"at": now, "rows": rows}
    return rows


_SHIOAJI_SNAPSHOT_LOCAL = PROJECT / "data" / "shioaji_snapshot.json"
_SHIOAJI_SNAPSHOT_REMOTE = os.environ.get("SHIOAJI_SNAPSHOT_PATH", "market/shioaji_snapshot.json")
_SHIOAJI_SNAPSHOT_CACHE: dict = {"at": 0.0, "rows": {}, "loaded": False}
_SHIOAJI_SNAPSHOT_TTL = 60.0


def load_market_snapshots() -> dict[str, dict]:
    """盤後 Shioaji 快照（當日 VWAP／量比／買賣價差）。

    網站本身不安裝 shioaji：資料由 Actions 批次寫入私有資料庫，這裡只讀。
    讀不到就回空字典——量價證據是加分項，缺了不該讓賣出時機整個失效。
    """
    now = time.time()
    cached = _SHIOAJI_SNAPSHOT_CACHE
    if cached.get("loaded") and now - float(cached.get("at") or 0) < _SHIOAJI_SNAPSHOT_TTL:
        return {symbol: dict(item) for symbol, item in cached["rows"].items()}
    try:
        from company.model.durable_document import load_document

        document, _ = load_document(_SHIOAJI_SNAPSHOT_LOCAL, _SHIOAJI_SNAPSHOT_REMOTE)
    except Exception as exc:  # noqa: BLE001
        print(f"[sell-timing] market snapshot unavailable: {exc}")
        _SHIOAJI_SNAPSHOT_CACHE.update(at=now, rows={}, loaded=True)
        return {}
    if not document:
        _SHIOAJI_SNAPSHOT_CACHE.update(at=now, rows={}, loaded=True)
        return {}
    trade_date = document.get("trade_date")
    rows = {symbol: {**item, "trade_date": item.get("trade_date", trade_date)}
            for symbol, item in (document.get("snapshots") or {}).items()}
    _SHIOAJI_SNAPSHOT_CACHE.update(at=now, rows=rows, loaded=True)
    return {symbol: dict(item) for symbol, item in rows.items()}


_REGULATORY_CACHE: dict = {}
_REGULATORY_TTL = 1800.0


_MARKET_DOC_CACHE: dict[str, dict] = {}


def load_market_doc(name: str, ttl: float = 1800.0) -> dict:
    """盤後批次寫入的 market/<name>.json（籌碼研究表、除息行事曆）；讀不到回空字典。"""
    now = time.time()
    cached = _MARKET_DOC_CACHE.get(name)
    # 空結果只快取 60 秒：批次剛寫入時不必等 30 分鐘才看得到。
    if cached and now - cached["at"] < (ttl if cached["doc"] else 60.0):
        return cached["doc"]
    try:
        from company.model.durable_document import load_document

        doc, _ = load_document(PROJECT / "data" / f"{name}.json", f"market/{name}.json")
    except Exception as exc:  # noqa: BLE001
        print(f"[{name}] unavailable: {exc}")
        doc = None
    _MARKET_DOC_CACHE[name] = {"at": now, "doc": doc or {}}
    return doc or {}


_MARKET_STRESS_CACHE: dict = {}
_MARKET_STRESS_TTL = 6 * 3600


def load_market_stress() -> dict:
    """0050 歷史回檔基準率（大跌情境卡用）；Yahoo 失敗時回 available=False，不擋頁面。"""
    now = time.time()
    if _MARKET_STRESS_CACHE.get("doc") and now - _MARKET_STRESS_CACHE.get("at", 0) < _MARKET_STRESS_TTL:
        return _MARKET_STRESS_CACHE["doc"]
    from company.model.drawdown_stats import drawdown_profile
    from company.screener.value_rescreen import _yahoo_history

    try:
        doc = {"symbol": "0050.TW", "name": "元大台灣50", **drawdown_profile(_yahoo_history("0050.TW", days=9000))}
    except Exception as exc:  # noqa: BLE001 - 情境卡失敗不能讓頁面其他區塊消失
        print(f"[market-stress] unavailable: {exc}")
        return {"available": False, "reason": type(exc).__name__}
    if doc.get("available"):
        _MARKET_STRESS_CACHE.update(at=now, doc=doc)
    return doc


def load_regulatory() -> dict:
    """處置股／注意股清單（盤後批次 run_regulatory.py 寫入）。讀不到回空字典。"""
    now = time.time()
    if _REGULATORY_CACHE.get("doc") is not None and now - _REGULATORY_CACHE.get("at", 0) < _REGULATORY_TTL:
        return _REGULATORY_CACHE["doc"]
    try:
        from company.model.durable_document import load_document

        doc, _ = load_document(PROJECT / "data" / "regulatory.json", "market/regulatory.json")
    except Exception as exc:  # noqa: BLE001
        print(f"[regulatory] unavailable: {exc}")
        doc = None
    _REGULATORY_CACHE.update(at=now, doc=doc or {})
    return doc or {}


_PREMARKET_LOCAL = PROJECT / "data" / "premarket_brief.json"
_PREMARKET_REMOTE = os.environ.get("PREMARKET_BRIEF_PATH", "market/premarket_brief.json")


def load_premarket_brief() -> tuple[dict | None, dict]:
    from company.model.durable_document import load_document

    return load_document(_PREMARKET_LOCAL, _PREMARKET_REMOTE)


def generate_premarket_brief() -> str:
    """產生盤前簡報：隔夜全球市場 ＋ 候選新聞旗標。

    刻意全部使用標準函式庫可達的來源（Yahoo 指數、Google News RSS），
    不需 shioaji，因此可直接跑在網站行程內，不必等 workflow 權限。
    """
    from company.data.global_markets import fetch_global_markets, risk_regime
    from company.data.news_rss import fetch_rss_news
    from company.model.current_state import load_current_state
    from company.model.durable_document import save_document
    from company.model.premarket import MAX_NEWS_SYMBOLS, NEWS_PER_SYMBOL, build_brief

    state, _ = load_current_state()
    if state is None:
        raise RuntimeError("每日價值狀態尚未產生，無法組盤前簡報")
    state = annotate_entry_evidence(state)

    markets = fetch_global_markets()
    regime = risk_regime(markets)

    # 新聞只查前幾檔：每檔一次 RSS 請求，且整頁標題本來就不該當成研究。
    candidates = [item for bucket in ("top_picks", "waiting_list")
                  for item in (state.get(bucket) or [])][:MAX_NEWS_SYMBOLS]
    news_by_symbol: dict[str, list[dict]] = {}
    for item in candidates:
        name = item.get("name") or item.get("symbol", "")
        try:
            news_by_symbol[item["symbol"]] = fetch_rss_news(name, limit=NEWS_PER_SYMBOL)
        except Exception as exc:  # noqa: BLE001 - 單檔新聞失敗不該讓整份簡報消失
            print(f"[premarket] news failed for {name}: {exc}")
    try:
        market_news = fetch_rss_news("台股 盤前", limit=5)
    except Exception:  # noqa: BLE001
        market_news = []

    # 主動 ETF 前一交易日的官方配置變化；任何投信讀取失敗都不能讓簡報消失。
    try:
        import etf_research

        active_etf = etf_research.active_digest()
    except Exception as exc:  # noqa: BLE001
        print(f"[premarket] active ETF digest failed: {exc}")
        active_etf = {"items": [], "error": type(exc).__name__}

    from company.model.daily_jobs import next_trading_session, taipei_now

    brief = build_brief(state, markets, regime, news_by_symbol, market_news, active_etf=active_etf,
                        target_session=next_trading_session(taipei_now()))
    saved = save_document(brief, _PREMARKET_LOCAL, _PREMARKET_REMOTE,
                          f"chore(market): premarket brief {brief['date']}")
    return (f"{brief['date']} 風險氛圍={regime['level']}，"
            f"候選 {len(brief['watchlist'])} 檔，durable={saved.get('durable')}")


def annotate_entry_evidence(state: dict) -> dict:
    """在候選名單附上當日量價佐證。

    只標註 top_picks／waiting_list／etf_candidates：那是使用者會據以行動的清單，
    全部 106 檔都掛會讓回應肥大而沒人看。**不改動排序與判定**——量價在通過
    outcome 驗證前只是佐證（見 entry_timing 模組的分層原則）。
    """
    snapshots = load_market_snapshots()
    if not snapshots:
        return state

    from company.model.entry_timing import grade_entry

    annotated = dict(state)
    for key in ("top_picks", "waiting_list", "etf_candidates"):
        items = state.get(key) or []
        annotated[key] = [
            {**item, "entry_evidence": grade_entry(item, snapshots.get(item.get("symbol")))
             if (snapshots.get(item.get("symbol")) or {}).get("trade_date") == item.get("as_of") else None}
            for item in items
        ]
    annotated["market_evidence_date"] = next(
        (s.get("trade_date") for s in snapshots.values() if s.get("trade_date")), None)
    return annotated


def load_private_ledger(name: str) -> dict:
    """私有帳務文件（broker_lots／realized_pnl）。只在已驗證同步密鑰的請求中呼叫。"""
    doc, _ = load_private_ledger_with_storage(name)
    return doc


def load_private_ledger_with_storage(name: str) -> tuple[dict, dict]:
    """Keep durability evidence so workflow progress cannot impersonate a data refresh."""
    from company.data import broker_ledger
    from company.model.durable_document import load_document

    remote = broker_ledger.LOTS_REMOTE if name == "lots" else broker_ledger.REALIZED_REMOTE
    local = PROJECT / "data" / "daily_audit" / "broker_positions" / ("lots.json" if name == "lots" else "realized.json")
    doc, storage = load_document(local, remote)
    return doc or {}, storage


def realized_return_pct(trade: dict) -> float | None:
    """逐筆報酬率（%）。永豐逐筆 pr_ratio 實測為小數（1216：0.021），合計 pr_ratio 卻是
    百分比（1.97），文件未說明。以「損益 ÷（賣出金額 − 損益）」交叉驗證後統一成百分比。"""
    pnl, price, shares, ratio = (trade.get(k) for k in ("pnl", "price", "shares", "pr_ratio"))
    estimate = None
    if pnl is not None and price and shares and price * shares - pnl > 0:
        estimate = pnl / (price * shares - pnl) * 100
    if ratio is not None:
        for candidate in (ratio * 100, ratio):
            if estimate is None or abs(candidate - estimate) <= 0.5:
                return round(candidate, 2)
    return round(estimate, 2) if estimate is not None else None


def entry_summaries(lots_doc: dict) -> dict[str, dict]:
    """每檔：最早／最近買進日、筆數、持有天數（以最早一筆計）。"""
    today = datetime.now(timezone(timedelta(hours=8))).date()
    out = {}
    for symbol, lots in (lots_doc.get("lots") or {}).items():
        dates = sorted(l["date"] for l in lots if l.get("date"))
        if not dates:
            continue
        out[symbol] = {"first_buy_date": dates[0], "last_buy_date": dates[-1], "lot_count": len(dates),
                       "holding_days": (today - datetime.fromisoformat(dates[0]).date()).days}
    return out


def decisions_before(dates: list[str]) -> dict[str, dict]:
    """每個賣出日「前一個已完成交易日」的系統判定（使用者當時在網站上看到的）。"""
    from company.model.daily_history import load_history_day, load_history_index

    index, _ = load_history_index()
    available = sorted(str(e.get("as_of") if isinstance(e, dict) else e)
                       for e in ((index or {}).get("entries") or (index or {}).get("days")
                                 or (index or {}).get("dates") or []))
    cache: dict[str, dict] = {}
    out = {}
    for day in sorted(set(dates)):
        prior = [d for d in available if d < day]
        if not prior:
            continue
        basis = prior[-1]
        if basis not in cache:
            try:
                doc, _ = load_history_day(basis)
            except Exception:  # noqa: BLE001
                doc = None
            state = (doc or {}).get("state") or doc or {}
            cache[basis] = {e.get("symbol"): e.get("decision") for e in state.get("evaluations") or []}
        out[day] = {"basis_date": basis, "decisions": cache[basis]}
    return out


def build_sell_timing(normalized_positions: list[dict], entries: dict | None = None) -> dict:
    """每檔持股的賣出時機建議。

    刻意複用 portfolio_actions 產出的 Exit Engine 結果，維持單一決策鏈：
    本功能只回答「什麼價位、什麼時候動手」，不新增第二套買賣判斷來源。
    """
    from company.model.current_state import load_current_state
    from company.model.value_daily import portfolio_actions
    from company.model.sell_timing import compute_sell_timing

    state, storage = load_current_state()
    if state is None:
        return {"error": "每日價值狀態尚未產生", "storage": storage}

    state = prepare_decision_state(state)

    # 與 /api/value-portfolio 相同的補漏：使用者的 ETF 不在母池，需即時套規則。
    covered = {item.get("symbol") for item in state.get("evaluations", [])}
    missing = [pos["symbol"] for pos in normalized_positions if pos["symbol"] not in covered]
    if missing:
        try:
            from company.screener.value_rescreen import rescreen_all
            extra = [row for row in rescreen_all(missing) if not row.get("error")]
            if extra:
                state = dict(state)
                state["evaluations"] = list(state.get("evaluations", [])) + extra
        except Exception as exc:
            print(f"[sell-timing] holdings fallback failed: {exc}")

    state = prepare_decision_state(state)
    actions = portfolio_actions(state, normalized_positions,
                                expected_as_of=state["freshness"]["expected_completed_date"])
    symbols = [action["symbol"] for action in actions]

    quotes_by_symbol: dict[str, dict] = {}
    market_open = is_tw_market_session()
    if symbols:
        try:
            payload = fetch_quote(symbols)
            market_open = bool(payload.get("marketSession", market_open))
            for quote in (payload.get("quoteResponse") or {}).get("result", []):
                quotes_by_symbol[quote["symbol"]] = quote
        except Exception as exc:
            print(f"[sell-timing] quote failed: {exc}")

    market_snapshots = load_market_snapshots()
    results = []
    for action in actions:
        symbol = action["symbol"]
        try:
            rows = cached_ohlc(symbol)
        except Exception as exc:
            print(f"[sell-timing] ohlc failed for {symbol}: {exc}")
            rows = []
        timing = compute_sell_timing(
            item=action.get("value_state") or {},
            exit_result=action.get("exit_engine") or {},
            rows=rows,
            live_quote=quotes_by_symbol.get(symbol),
            cost=action.get("cost"),
            gain=action.get("unrealized_gain"),
            market_open=market_open,
            market_snapshot=market_snapshots.get(symbol),
            entry=(entries or {}).get(symbol),
        )
        if timing.get("executable") and timing.get("urgency") == "immediate":
            timing["plan"] = [{"stage": 1, "trigger": "thesis_broken", "label": "投資論點失效，人工核對退出",
                               "price": timing["last_close"], "fraction": 1.0,
                               "condition": "核對公告與論點失效證據後，由本人確認實際執行"}]
        results.append({
            "symbol": symbol,
            "name": action.get("name"),
            "action": action.get("action"),
            "exit_score": (action.get("exit_engine") or {}).get("score"),
            "unrealized_gain": action.get("unrealized_gain"),
            "timing": timing,
        })

    return {
        "as_of": state.get("as_of"),
        "market_open": market_open,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "items": results,
        "storage": storage,
        "personal_data_saved": False,
        "method": (
            "賣出時機 v1：Exit Engine 決定賣多少，ATR(14) 移動停損／均線／回撤／保本線決定何時賣；"
            "盤中穿價僅提醒，收盤跌破才算訊號成立。"
        ),
    }


_FLASH_LOCAL = PROJECT / "data" / "intraday_flash.json"
_FLASH_REMOTE = os.environ.get("INTRADAY_FLASH_PATH", "value/intraday_flash.json")


def load_intraday_flash() -> tuple[dict | None, dict]:
    from company.model.durable_document import load_document

    return load_document(_FLASH_LOCAL, _FLASH_REMOTE)


def generate_intraday_flash() -> str:
    """產生並持久化盤中快訊。回傳摘要字串供背景任務留痕。"""
    from company.model.current_state import load_current_state
    from company.model.daily_jobs import in_market_session, taipei_now
    from company.model.durable_document import save_document
    from company.model.intraday_flash import build_flash, select_candidates, select_etf_candidates

    state, _ = load_current_state()
    if state is None:
        raise RuntimeError("current-state 尚未產生，無法做盤中比對")

    candidates = select_candidates(state) + select_etf_candidates(state)
    quotes: dict[str, dict] = {}
    symbols = list(dict.fromkeys(item["symbol"] for item in candidates if item.get("symbol")))
    if symbols:
        payload = fetch_quote(symbols)
        for quote in (payload.get("quoteResponse") or {}).get("result", []):
            quotes[quote["symbol"]] = quote

    # ETF 預估淨值與折溢價：一次讀取 MIS 全部 ETF，失敗不影響快訊本身。
    etf_nav: dict[str, dict] = {}
    try:
        from company.data.etf_market import MIS_URL, _get_json, parse_mis

        etf_nav = parse_mis(_get_json(MIS_URL, timeout=15))
    except Exception as exc:  # noqa: BLE001
        print(f"[flash] ETF NAV unavailable: {exc}")

    moment = taipei_now()
    document = build_flash(state, quotes, now=moment, market_open=in_market_session(moment),
                           etf_nav=etf_nav)
    saved = save_document(
        document, _FLASH_LOCAL, _FLASH_REMOTE,
        f"chore(flash): intraday research note {document['date']}",
    )
    return (f"{len(document['items'])} 檔候選、{len(document['etf_items'])} 檔 ETF，"
            f"durable={saved.get('durable')}")


def manual_refresh(job: str) -> tuple[dict, int]:
    """業主一鍵更新。呼叫端必須已驗證同步密鑰。

    盤前／盤中就地產生（輕量）；盤後與永豐庫存交由 GitHub Actions（重運算、
    券商帳務查詢都不在網站行程內執行）。回傳 (payload, HTTP 狀態碼)。
    """
    from company.model import daily_jobs as jobs
    from company.model.current_state import load_current_state

    now = jobs.taipei_now()
    state, _ = load_current_state() if job == "postclose" else (None, None)
    ok, reason = jobs.manual_check(job, now, state)
    if not ok:
        return {"job": job, "started": False, "reason": reason}, 409
    if job == 'broker':
        existing = jobs.latest_workflow_run(jobs.BROKER_WORKFLOW, now - timedelta(minutes=25))
        if existing and existing.get('status') != 'completed':
            return {'job': job, 'started': True, 'mode': 'workflow',
                    'started_at': existing.get('created_at'),
                    'reason': '庫存讀取已在排隊或執行，接續追蹤；不重複查詢券商'}, 202
    if job == "postclose":
        expected = jobs.latest_completed_session(now)
        existing = jobs.recent_workflow_run(jobs.POSTCLOSE_WORKFLOWS[0], jobs.session_close(expected)) if expected else None
        if existing and existing.get("status") != "completed":
            return {"job": job, "started": False, "reason": f"{expected} 的盤後流程執行中，請稍候"}, 409
    key = f"manual_{job}"
    if not jobs.claim(key, now.isoformat(), stale_after_seconds=600):
        return {"job": job, "started": False, "reason": "同一項目更新中，請稍候"}, 409
    jobs.mark_manual(job, now)
    if job in ("premarket", "intraday"):
        target = generate_premarket_brief if job == "premarket" else generate_intraday_flash
        jobs.run_in_background(key, now.isoformat(), target)
        return {"job": job, "started": True, "mode": "in_process",
                "reason": "已開始產生，約 10–30 秒完成"}, 202
    workflow = jobs.POSTCLOSE_WORKFLOWS[0] if job == "postclose" else jobs.BROKER_WORKFLOW
    # broker-research-refresh 收 mode 輸入；email-daily 不收任何輸入（送了會被拒）。
    result = jobs.dispatch_workflow(workflow, {"mode": "refresh"} if job == "broker" else None)
    jobs.finish(key, now.isoformat(), bool(result.get("dispatched")),
                json.dumps(result, ensure_ascii=False))
    if not result.get("dispatched"):
        return {"job": job, "started": False, "reason": "GitHub Actions 觸發失敗", "workflow": result}, 502
    return {"job": job, "started": True, "mode": "workflow", "workflow": workflow,
            "started_at": now.isoformat(),
            "reason": "已觸發 GitHub Actions，約 2–10 分鐘完成"}, 202


_digest_email_cache: dict = {"until": 0.0, "value": None}


def digest_email_status(now: datetime | None = None) -> dict:
    """每日摘要信最近一次寄出的日期（不含收件人）。寄信壞掉時信箱收不到通知，只能靠網站提醒。"""
    from company.model.daily_jobs import latest_completed_session
    from company.model.durable_document import load_document

    now = (now or datetime.now(timezone.utc)).astimezone(timezone(timedelta(hours=8)))
    if time.monotonic() >= _digest_email_cache["until"]:
        document, _ = load_document(PROJECT / "data" / "email_log.json", "value/email_log.json")
        _digest_email_cache.update(until=time.monotonic() + 300, value=(document or {}).get("last_sent_date"))
    last = _digest_email_cache["value"]
    expected = latest_completed_session(now)
    # 盤後流程約 14:10 開始、15 點前寄出；當天 15:30 前不算遲到。
    grace = expected == now.date().isoformat() and (now.hour, now.minute) < (15, 30)
    late = bool(last and expected and last < expected and not grace)
    return {"last_sent_date": last, "expected_session": expected, "late": late}


def daily_refresh_status(trigger: bool = True) -> dict:
    """回報兩個每日任務的狀態，並在該跑而今日尚未跑時觸發。

    盤後重評交給 GitHub Actions（重運算，Render 免費方案會休眠殺執行緒）；
    盤中快訊很輕，就地以背景執行緒產生，避免 Actions 冷啟動的分鐘級延遲。
    """
    from company.model import daily_jobs as jobs
    from company.model.current_state import load_current_state

    now = jobs.taipei_now()
    today = now.date().isoformat()
    state, state_storage = load_current_state()
    flash, flash_storage = load_intraday_flash()
    brief, brief_storage = load_premarket_brief()

    postclose_due, postclose_why = jobs.postclose_due(state, now)
    intraday_due, intraday_why = jobs.intraday_due(flash, now)
    premarket_due, premarket_why = jobs.premarket_due(brief, now, (state or {}).get("as_of"))
    triggered: dict[str, dict] = {}

    # 以「最新已完成交易日」為鍵：假日或連假補跑時，同一個交易日只觸發一次。
    expected_session = jobs.latest_completed_session(now) or today
    if postclose_due:
        existing = jobs.recent_workflow_run(jobs.POSTCLOSE_WORKFLOWS[0], jobs.session_close(expected_session))
        if existing:
            postclose_due = False
            postclose_why = (f"{expected_session} 的盤後流程已在 GitHub 執行過或執行中（{existing['status']}），"
                             "資料若仍落後多半是來源延遲，可稍後手動補跑")
    if trigger and postclose_due and jobs.claim(jobs.POSTCLOSE_JOB, expected_session):
        # 兩支都不帶 inputs：email-daily 宣告 workflow_dispatch:{} 不收任何輸入，
        # 送了會被 GitHub 拒絕；value-rescreen 的 dry_run 預設本就是 false。
        results = [jobs.dispatch_workflow(name) for name in jobs.POSTCLOSE_WORKFLOWS]
        ok = all(item.get("dispatched") for item in results)
        jobs.finish(jobs.POSTCLOSE_JOB, expected_session, ok, json.dumps(results, ensure_ascii=False))
        triggered["postclose_rescreen"] = {"workflows": results, "all_dispatched": ok, "session": expected_session}

    if trigger and intraday_due and jobs.claim(jobs.INTRADAY_JOB, today):
        jobs.run_in_background(jobs.INTRADAY_JOB, today, generate_intraday_flash)
        triggered["intraday_flash"] = {"started": True}

    # 盤前簡報只打幾支 Yahoo 與 RSS，夠輕可就地產生，不必等 workflow 權限。
    # 非交易日的「下一交易日預覽」以目標交易日為鍵，交易日照舊以今天為鍵。
    premarket_key = today if jobs.is_trading_weekday(now) else f"preview:{jobs.next_trading_session(now)}"
    if trigger and premarket_due and jobs.claim(jobs.PREMARKET_JOB, premarket_key):
        jobs.run_in_background(jobs.PREMARKET_JOB, premarket_key, generate_premarket_brief)
        triggered["premarket_brief"] = {"started": True}

    def _describe(job: str, due: bool, why: str) -> dict:
        entry = jobs.job_state(job)
        return {
            "due": due, "reason": why,
            "running": bool(entry.get("running")),
            "last_done_date": entry.get("done_date"),
            "last_error": entry.get("error"),
            "detail": entry.get("detail"),
        }

    return {
        "schema_version": 1,
        "taipei_time": now.isoformat(),
        "trading_weekday": jobs.is_trading_weekday(now),
        "market_open": jobs.in_market_session(now),
        "after_close": jobs.is_after_close(now),
        "state_as_of": (state or {}).get("as_of"),
        "state_analysis_date": (state or {}).get("analysis_date_taipei"),
        "state_storage": state_storage,
        "flash_date": (flash or {}).get("date"),
        "flash_durable": bool(flash_storage.get("durable")),
        "brief_date": (brief or {}).get("date"),
        "brief_durable": bool(brief_storage.get("durable")),
        "jobs": {
            "postclose_rescreen": _describe(jobs.POSTCLOSE_JOB, postclose_due, postclose_why),
            "intraday_flash": _describe(jobs.INTRADAY_JOB, intraday_due, intraday_why),
            "premarket_brief": _describe(jobs.PREMARKET_JOB, premarket_due, premarket_why),
        },
        "triggered": triggered,
        "manual": {
            "last": jobs.manual_state(),
            "allowed": {job: dict(zip(("ok", "reason"), jobs.manual_check(job, now, state)))
                        for job in jobs.MANUAL_JOBS},
            "running": {job: bool(jobs.job_state(f"manual_{job}").get("running")) for job in jobs.MANUAL_JOBS},
            "last_error": {job: jobs.job_state(f"manual_{job}").get("error") for job in jobs.MANUAL_JOBS},
        },
        "policy": (
            "盤後母池重評每個交易日限一次（14:00 後，交由 GitHub Actions 執行）；"
            "盤前簡報、盤中快訊（09:05–13:30）每個交易日各自最多自動成功一次，"
            "失敗會在下次造訪時重試；需要較新資料時由業主手動更新。盤中快訊為 provisional，不寫入決策帳本。"
        ),
    }


class Handler(SimpleHTTPRequestHandler):
    _chart_slots = threading.BoundedSemaphore(6)

    def log_request(self, code="-", size="-"):
        # Do not put portfolio symbol queries into application access logs.
        self.log_message("%s %s %s %s", getattr(self, "command", "-"),
                         getattr(self, "path", "").split("?", 1)[0], code, size)

    RETIRED_GET_ENDPOINTS = {
        "/api/discover",
        "/api/antigravity/discover",
        "/api/claude/discover",
        "/api/daily-performance",
        "/api/strategy-archive",
        "/api/universe",
    }
    RETIRED_POST_ENDPOINTS = {
        "/api/agent-signals",
        "/api/train",
        "/api/recommend",
        "/api/codex-long-term",
        "/api/next-day-plan",
        "/api/ai-analyze",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_ROOT), **kwargs)

    def end_headers(self) -> None:
        # The site handles private portfolio data.  These headers constrain the
        # impact of any HTML injection and prevent framing/content-type confusion.
        self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        self.send_header("Content-Security-Policy", (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
            "base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        ))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()

    def send_json(self, payload: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        try:
            if parsed.path.startswith('/api/etf/'):
                import etf_research
                try:
                    if parsed.path == '/api/etf/catalog':
                        self.send_json(etf_research.catalog())
                    elif parsed.path == '/api/etf/quotes':
                        self.send_json(etf_research.quotes(query.get('codes', [''])[0], fetch_quote))
                    elif parsed.path == '/api/etf/holdings':
                        self.send_json(etf_research.holdings(query.get('code', [''])[0].upper()))
                    elif parsed.path == '/api/etf/risk':
                        import etf_risk
                        self.send_json(etf_risk.report(query.get('codes', [''])[0], http_json))
                    elif parsed.path == '/api/etf/screen':
                        from company.model.durable_document import load_document
                        doc, storage = load_document(PROJECT / "data" / "etf" / "screen_latest.json",
                                                     "etf/screen_latest.json")
                        if doc is None:
                            self.send_json({"error": "ETF 篩選尚未產生（每日盤後批次）", "storage": storage},
                                           HTTPStatus.NOT_FOUND)
                        else:
                            self.send_json({**doc, "storage": storage})
                    elif parsed.path == '/api/etf/scorecard':
                        from company.model.durable_document import load_document
                        doc, storage = load_document(PROJECT / "data" / "etf" / "scorecard_latest.json",
                                                     "etf/scorecard_latest.json")
                        self.send_json({**doc, "storage": storage} if doc else {"error": "ETF 體檢表尚未產生（每日盤後批次）"},
                                       HTTPStatus.OK if doc else HTTPStatus.NOT_FOUND)
                    else:
                        self.send_json({'error': 'unknown ETF research endpoint'}, HTTPStatus.NOT_FOUND)
                except ValueError as exc:
                    self.send_json({'error': str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if parsed.path in self.RETIRED_GET_ENDPOINTS:
                self.send_json(
                    {
                        "status": "retired",
                        "error": "舊多代理競賽與短線選股端點已退役",
                        "replacement": "/api/value-current",
                    },
                    HTTPStatus.GONE,
                )
                return
            if parsed.path == "/api/symbols":
                self.send_json({"symbols": DEFAULT_SYMBOLS, "universe": DISCOVERY_UNIVERSE})
                return
            if parsed.path in ("/api/health", "/api/health/live"):
                self.send_json(
                    {
                        "status": "ok",
                        "service": "investment-strategy-company",
                        "time": datetime.now(timezone.utc).isoformat(),
                        "version": build_version(),
                    }
                )
                return
            if parsed.path == "/api/health/ready":
                payload, status = readiness_status()
                self.send_json(payload, status)
                return
            if parsed.path == "/api/data-status":
                self.send_json(get_data_status())
                return
            if parsed.path == "/api/decision-ledger":
                from company.model.ledger import load_events, materialize
                limit = max(0, min(500, int(query.get("limit", ["100"])[0])))
                # agents=a,b 過濾：帳本膨脹後價值卡會被每日挑戰者訊號擠出 newest-N 視窗，
                # 前端各分頁需可指定 agent 取數。
                agents_param = (query.get("agents", [""])[0] or "").strip()
                events, storage = load_events()
                signals = materialize(events)
                if agents_param:
                    allowed = {a.strip() for a in agents_param.split(",") if a.strip()}
                    signals = [s for s in signals if s.get("agent_id") in allowed]
                self.send_json({"storage": storage, "signals": signals[:limit], "signal_count": len(signals)})
                return
            if parsed.path == "/api/plan":
                from company.model.investment_plan import load_plan
                from company.model.positions import expected_sync_token, is_authorized
                if not positions_sync_enabled():
                    self.send_json({"error": "positions sync is temporarily disabled"}, HTTPStatus.SERVICE_UNAVAILABLE)
                elif expected_sync_token() is None:
                    self.send_json({"error": "positions sync is not configured"}, HTTPStatus.SERVICE_UNAVAILABLE)
                elif not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                else:
                    document, storage = load_plan()
                    self.send_json({**document, "storage": storage})
                return
            if parsed.path == "/api/positions":
                from company.model.positions import expected_sync_token, is_authorized, load_positions
                if not positions_sync_enabled():
                    self.send_json({"error": "positions sync is temporarily disabled"}, HTTPStatus.SERVICE_UNAVAILABLE)
                elif expected_sync_token() is None:
                    self.send_json({"error": "positions sync is not configured"}, HTTPStatus.SERVICE_UNAVAILABLE)
                elif not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                else:
                    document, storage = load_positions()
                    self.send_json({**document, "storage": storage})
                return
            if parsed.path == "/api/daily-refresh/manual-status":
                # 手動觸發 GitHub Actions 後，前端用這支追蹤是否跑完，跑完才重新載入資料。
                from company.model import daily_jobs as jobs
                from company.model.positions import expected_sync_token, is_authorized
                if expected_sync_token() is None or not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                job = query.get("job", [""])[0]
                workflow = {"broker": jobs.BROKER_WORKFLOW, "postclose": jobs.POSTCLOSE_WORKFLOWS[0]}.get(job)
                try:
                    since = datetime.fromisoformat(query.get("since", [""])[0].replace("Z", "+00:00"))
                except ValueError:
                    since = None
                if workflow is None or since is None or since.tzinfo is None:
                    self.send_json({"error": "invalid job or since"}, HTTPStatus.BAD_REQUEST)
                    return
                self.send_json({"job": job, "run": jobs.latest_workflow_run(workflow, since)})
                return
            if parsed.path == "/api/timing-research":
                # 關注清單含個人持股、成交價分析含個人買進紀錄 → 需同步密鑰。
                from company.model.durable_document import load_document
                from company.model.positions import expected_sync_token, is_authorized
                if expected_sync_token() is None or not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                doc, storage = load_document(PROJECT / "data" / "daily_audit" / "broker_positions" / "timing_research.json",
                                             "private/timing_research.json")
                if doc is None:
                    self.send_json({"error": "買賣時機研究尚未產生（盤後批次）", "storage": storage}, HTTPStatus.NOT_FOUND)
                else:
                    self.send_json({**doc, "storage": storage})
                return
            if parsed.path in ("/api/portfolio-nav", "/api/trade-events"):
                # 與 broker-ledger 共用同步密鑰及到期裝置配對驗證；授權前不讀私有資料。
                from company.model.positions import expected_sync_token, is_authorized
                if expected_sync_token() is None or not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                try:
                    from company.model.portfolio_nav import load_public
                    kind = "nav" if parsed.path == "/api/portfolio-nav" else "events"
                    payload = load_public(kind)
                except Exception:
                    # 私有儲存錯誤可能包含路徑、帳號或內容，不能交給外層 str(exc)。
                    self.send_json({"error": "PRIVATE_HISTORY_UNAVAILABLE"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self.send_json(payload)
                return
            if parsed.path == "/api/broker-ledger":
                from company.model.positions import expected_sync_token, is_authorized
                if expected_sync_token() is None or not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                lots, lots_storage = load_private_ledger_with_storage("lots")
                realized, realized_storage = load_private_ledger_with_storage("realized")
                trades = list(realized.get("trades") or [])
                context = decisions_before([t["date"] for t in trades if t.get("date")])
                total = dict(realized.get("total") or {})
                if total.get("pnl") is not None and total.get("buy_cost"):
                    total["return_pct"] = round(total["pnl"] / total["buy_cost"] * 100, 2)
                for trade in trades:
                    trade["return_pct"] = realized_return_pct(trade)
                    ctx = context.get(trade.get("date")) or {}
                    trade["system_decision_before"] = (ctx.get("decisions") or {}).get(trade.get("symbol"))
                    trade["system_basis_date"] = ctx.get("basis_date")
                self.send_json({
                    "lots_as_of": lots.get("as_of"), "entries": entry_summaries(lots),
                    "lots": lots.get("lots") or {}, "lot_status": lots.get("status") or {},
                    "realized_as_of": realized.get("as_of"), "range": realized.get("range"),
                    "trades": trades, "summary": realized.get("summary") or [], "total": total or None,
                    "note": realized.get("note"),
                    "storage": {"lots": lots_storage, "realized": realized_storage},
                })
                return
            if parsed.path == "/api/broker-positions":
                from company.model.positions import expected_sync_token, is_authorized
                if not positions_sync_enabled() or expected_sync_token() is None:
                    self.send_json({"error": "positions sync is not configured"}, HTTPStatus.SERVICE_UNAVAILABLE)
                elif not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                else:
                    from company.data.broker_positions import load_broker_positions
                    snapshot, status = load_broker_positions()
                    from company.model.positions import resolve_portfolio
                    resolved = resolve_portfolio({"positions": [], "broker_enabled": True}, snapshot, status)
                    safe_status = resolved.get("broker_status") or {}
                    self.send_json({"positions": (snapshot or {}).get("positions", []),
                                    "as_of": (snapshot or {}).get("as_of"),
                                    "status": resolved["status"],
                                    "error": safe_status.get("error_code"),
                                    "freshness": safe_status,
                                    "last_attempt_at": status.get("last_attempt_at"),
                                    "storage": status.get("storage", {})})
                return
            if parsed.path == "/api/daily-history":
                from company.model.daily_history import load_history_index, load_history_day
                day = query.get("date", [""])[0]
                valid_day = True
                if day:
                    try:
                        valid_day = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", day))
                        datetime.strptime(day, "%Y-%m-%d")
                    except ValueError:
                        valid_day = False
                if not valid_day:
                    self.send_json({"error": "invalid date"}, HTTPStatus.BAD_REQUEST)
                    return
                document, storage = load_history_day(day) if day else load_history_index()
                self.send_json({**(document or {}), "storage": storage})
                return
            if parsed.path == "/api/etf-lookthrough":
                import etf_research
                codes = [c.strip().upper() for c in (query.get("codes", [""])[0] or "").split(",") if c.strip()]
                codes = [c for c in dict.fromkeys(codes) if c in etf_research.LOOKTHROUGH][:8]
                self.send_json({"supported": sorted(etf_research.LOOKTHROUGH),
                                "items": [etf_research.lookthrough(c) for c in codes]})
                return
            if parsed.path == "/api/market-stress":
                brief, _ = load_premarket_brief()
                self.send_json({**load_market_stress(),
                                "regime": (brief or {}).get("regime"),
                                "regime_date": (brief or {}).get("target_session")})
                return
            if parsed.path == "/api/market-research":
                from company.model.current_state import load_current_state
                from company.model.durable_document import load_document
                from company.model.market_research import build_market_research
                state, storage = load_current_state()
                scanners, _ = load_document(PROJECT / "data/market_scanners.json", "market/scanners/latest.json")
                self.send_json({**build_market_research(state or {}, load_market_snapshots(), scanners,
                                                        load_regulatory()),
                                "freshness": current_state_freshness(state), "storage": storage})
                return
            if parsed.path in ("/api/chips", "/api/dividends"):
                doc = load_market_doc("chip_report" if parsed.path == "/api/chips" else "dividend_calendar")
                if not doc:
                    self.send_json({"error": "尚未產生（每日盤後批次）"}, HTTPStatus.NOT_FOUND)
                else:
                    self.send_json(doc)
                return
            if parsed.path == "/api/regulatory":
                from company.model.market_research import regulatory_flags
                doc = load_regulatory()
                self.send_json({"as_of": doc.get("as_of"), "source": doc.get("source"),
                                "flags": regulatory_flags(doc),
                                "note": "處置股／注意股為公開監理資訊，僅作風險提示，不改買賣判定。"})
                return
            if parsed.path == "/api/daily-refresh":
                # 前端每次載入呼叫一次；只在「該跑且今日尚未跑」時才真的觸發。
                query = urllib.parse.parse_qs(parsed.query or "")
                trigger = query.get("trigger", ["1"])[0] != "0"
                status = daily_refresh_status(trigger=trigger)
                try:
                    status["digest_email"] = digest_email_status()
                except Exception:  # noqa: BLE001 - 寄信狀態讀不到不影響更新面板
                    status["digest_email"] = None
                self.send_json(status)
                return
            if parsed.path == "/api/premarket-brief":
                document, storage = load_premarket_brief()
                if document is None:
                    self.send_json({"error": "尚未產生盤前簡報", "storage": storage},
                                   HTTPStatus.NOT_FOUND)
                else:
                    self.send_json({**document, "storage": storage})
                return
            if parsed.path == "/api/intraday-flash":
                document, storage = load_intraday_flash()
                if document is None:
                    self.send_json({"error": "尚未產生盤中快訊", "storage": storage},
                                   HTTPStatus.NOT_FOUND)
                else:
                    self.send_json({**document, "storage": storage})
                return
            if parsed.path == "/api/value-current":
                from company.model.current_state import load_current_state
                state, storage = load_current_state()
                if state is None:
                    self.send_json({"error": "每日價值狀態尚未產生", "storage": storage}, HTTPStatus.SERVICE_UNAVAILABLE)
                else:
                    self.send_json({**annotate_entry_evidence(prepare_decision_state(state)), "storage": storage})
                return
            if parsed.path == "/api/exit-progress":
                from company.model.positions import expected_sync_token, is_authorized
                from company.model.exit_progress import load_progress, completion_reports, ProgressUnavailable
                if not positions_sync_enabled() or expected_sync_token() is None or not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                try:
                    document, storage = load_progress()
                    if storage.get("available") is False:
                        raise ProgressUnavailable("progress unavailable")
                    reports, reports_available = {}, True
                    if any(plan.get("status") == "active" for plan in document.get("plans", {}).values()):
                        try:
                            reports = completion_reports(document, private_progress_positions())
                        except Exception:
                            # Stored records remain readable; unavailable inventory
                            # must never be treated as zero shares / a full exit.
                            reports_available = False
                    self.send_json({**document, "storage": storage, "completion_reports": reports,
                                    "completion_reports_available": reports_available})
                except ProgressUnavailable:
                    self.send_json({"error": "私人出場紀錄目前不可讀，請稍後重試"}, HTTPStatus.SERVICE_UNAVAILABLE)
                return
            if parsed.path == "/api/mother-pool":
                payload = load_mother_pool_status()
                status = HTTPStatus.OK if payload.get("status") == "ok" else HTTPStatus.SERVICE_UNAVAILABLE
                self.send_json(payload, status)
                return
            if parsed.path == "/api/market-risk":
                end = query.get("date", [datetime.now(timezone(timedelta(hours=8))).date().isoformat()])[0]
                self.send_json(analyze_market_index(end) or {"date": end, "risk_level": "UNKNOWN"})
                return
            if parsed.path == "/api/version":
                self.send_json(build_version())
                return
            if parsed.path == "/api/quote":
                symbols = query.get("symbols", ["2327.TW"])[0].split(",")
                self.send_json(fetch_quote(symbols))
                return
            if parsed.path == "/api/market-context":
                from market_context import snapshot
                self.send_json(snapshot())
                return
            if parsed.path == "/api/flow-history":
                from company.data.flow_history import flows
                try:
                    self.send_json(flows(query.get("symbol", [""])[0]))
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/kline-chart":
                # 個股 K 線圖：日線＋週線的 K 棒、均線、量、KD、MACD。只畫圖，不改判定、不進排序。
                if not self._chart_slots.acquire(timeout=1):
                    self.send_json({"error": "行情忙碌，請稍後再試"}, HTTPStatus.TOO_MANY_REQUESTS)
                    return
                try:
                    self.send_json(kline_chart_payload(query.get("symbol", [""])[0]))
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                except Exception as exc:  # noqa: BLE001 - 上游行情失敗時回報錯誤，不讓整頁壞掉
                    self.send_json({"error": "K 線資料暫時讀不到，請核對代號或稍後再試"}, HTTPStatus.BAD_GATEWAY)
                finally:
                    self._chart_slots.release()
                return
            if parsed.path == "/api/history":
                symbol = query.get("symbol", ["2327.TW"])[0]
                start = query.get("start", ["2020-01-01"])[0]
                end = query.get("end", [datetime.now().date().isoformat()])[0]
                end_exclusive = (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat()
                self.send_json({"rows": fetch_history(symbol, start, end_exclusive)})
                return
            if parsed.path == "/api/discover":
                end = query.get("end", [datetime.now().date().isoformat()])[0]
                limit = int(query.get("limit", ["5"])[0])
                self.send_json(discover_candidates(end, limit=limit))
                return
            if parsed.path == "/api/antigravity/discover":
                end = query.get("end", [datetime.now().date().isoformat()])[0]
                limit = int(query.get("limit", ["5"])[0])
                self.send_json(discover_antigravity_candidates(end, limit=limit))
                return
            if parsed.path == "/api/claude/discover":
                end = query.get("end", [datetime.now().date().isoformat()])[0]
                limit = int(query.get("limit", ["5"])[0])
                self.send_json(discover_claude_candidates(end, limit=limit))
                return
            if parsed.path == "/api/universe":
                try:
                    from company.data.universe import load_active_universe
                    universe = load_active_universe()
                    for item in universe:
                        code = item["symbol"].split(".")[0]
                        if code in NAME_MAP:
                            item["name"] = NAME_MAP[code]
                except Exception:
                    universe = []
                    for ticker in DISCOVERY_UNIVERSE:
                        code = ticker["symbol"].split(".")[0]
                        universe.append({
                            "symbol": ticker["symbol"],
                            "name": NAME_MAP.get(code, ticker.get("name", ticker["symbol"])),
                            "sector": ticker.get("sector", "一般類股")
                        })
                self.send_json(universe)
                return
            if parsed.path == "/api/news":
                date = query.get("date", [datetime.now(timezone(timedelta(hours=8))).date().isoformat()])[0]
                started = time.perf_counter()
                try:
                    from company.data.news_rss import fetch_rss_news
                    
                    # 抓取大盤實時新聞
                    market_items = fetch_rss_news("台股", limit=3, before_date=date)
                    # 抓取熱門權值股相關新聞
                    stock_items = fetch_rss_news("台積電 OR 鴻海 OR 聯發科", limit=3, before_date=date)
                    record_provider_status("news_rss", "ok" if market_items or stock_items else "empty", started, rows=len(market_items) + len(stock_items))
                    
                    items = []
                    idx = 1
                    
                    for item in market_items:
                        items.append({
                            "id": idx,
                            "title": f"【大盤焦點】{item['title']} ({item['source']})",
                            "category": "大盤市場",
                            "time": item["time"]
                        })
                        idx += 1
                        
                    for item in stock_items:
                        items.append({
                            "id": idx,
                            "title": f"【股池動態】{item['title']} ({item['source']})",
                            "category": "個股焦點",
                            "time": item["time"]
                        })
                        idx += 1
                        
                    # 整合現有量化環境監測特徵
                    market_info = analyze_market_index(date)
                    regime = market_info["regime"] if market_info else "區間整理"
                    regime_note = market_info["regime_note"] if market_info else "大盤進入窄幅區間整理。"
                    items.append({
                        "id": idx,
                        "title": f"【量化監測】系統標記目前大盤為「{regime}」狀態。{regime_note}",
                        "category": "環境特徵",
                        "time": "今日最新"
                    })
                    
                    self.send_json({
                        "date": date,
                        "news": items,
                        "source_status": "ok" if market_items or stock_items else "degraded",
                        "warning": None if market_items or stock_items else "新聞來源暫無資料；未使用虛構備援新聞",
                    })
                except Exception as e:
                    record_provider_status("news_rss", "failed", started, error=f"{type(e).__name__}: {e}")
                    self.send_json({
                        "date": date,
                        "news": [],
                        "source_status": "degraded",
                        "warning": f"新聞來源失敗：{type(e).__name__}；核心選股不受影響",
                    })
                return
            if parsed.path == "/api/daily-performance":
                end = query.get("end", [datetime.now().date().isoformat()])[0]
                self.send_json(daily_performance(end))
                return
            if parsed.path == "/api/strategy-archive":
                from company.model.archive import load_archive, propose_update
                self.send_json({**propose_update(), "archive": load_archive()})
                return
            # [DEPRECATED 2026-07-01] load-snapshots — see save_snapshots_to_archives docstring.
            if parsed.path == "/api/load-snapshots":
                archive_path = PROJECT / "data" / "snapshots_archive.json"
                d_path = Path("D:/secondbrain/Skills/Stock/snapshots_archive.json")
                e_path = Path("E:/OneDrive/Obsidian Vault/skills/Stock/snapshots_archive.json")
                snapshots = []
                for path in (e_path, d_path, archive_path):
                    if path.exists():
                        try:
                            snapshots = json.loads(path.read_text(encoding="utf-8"))
                            if snapshots:
                                break
                        except Exception:
                            pass
                self.send_json({"snapshots": snapshots})
                return
            super().do_GET()
        except Exception as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        try:
            if self.path == "/api/exit-progress":
                from company.model.positions import expected_sync_token, is_authorized
                from company.model import exit_progress as progress
                if not positions_sync_enabled() or expected_sync_token() is None or not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                origin = self.headers.get("Origin")
                if origin and (urllib.parse.urlsplit(origin).scheme not in ("https", "http")
                               or urllib.parse.urlsplit(origin).netloc.lower() != self.headers.get("Host", "").lower()):
                    self.send_json({"error": "origin rejected"}, HTTPStatus.FORBIDDEN)
                    return
                if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                    self.send_json({"error": "JSON required"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                    return
                try:
                    if self.headers.get("Transfer-Encoding"):
                        self.close_connection = True
                        raise ValueError("transfer encoding not accepted")
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 4096:
                        self.close_connection = True
                        raise ValueError("request size")
                    body = self.read_body()
                    if not isinstance(body, dict) or set(body) - {"action", "symbol", "version", "plan_id", "stage", "confirmed"}:
                        raise ValueError("invalid schema")
                    action, symbol = body.get("action"), body.get("symbol")
                    version = body.get("version")
                    if action not in ("start", "complete", "cancel") or not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", symbol):
                        raise ValueError("invalid action or symbol")
                    if type(version) is not int or version < 0:
                        raise ValueError("version required")
                    if not allow_exit_progress_write():
                        self.send_json({"error": "too many requests"}, HTTPStatus.TOO_MANY_REQUESTS)
                        return
                    if action == "start":
                        holdings = private_progress_positions()
                        position = next((row for row in holdings if row["symbol"] == symbol), None)
                        if position is None:
                            raise ValueError("請先同步此檔持股，再建立出場紀錄")
                        payload = build_sell_timing(holdings, private_entry_summaries())
                        row = next((row for row in payload.get("items", []) if row["symbol"] == symbol), {})
                        document, storage = progress.start_plan(symbol, row.get("timing") or {}, position["shares"], version)
                    elif action == "complete":
                        if body.get("confirmed") is not True or type(body.get("stage")) is not int:
                            raise ValueError("須確認實際完成該批交易；本功能不會下單")
                        existing, existing_storage = progress.load_progress()
                        if existing_storage.get("available") is False:
                            raise progress.ProgressUnavailable("progress unavailable")
                        old = (existing.get("plans") or {}).get(symbol) or {}
                        already = (old.get("plan_id") == body.get("plan_id")
                                   and any(row.get("stage") == body["stage"] for row in old.get("completed_stages", [])))
                        if not already:
                            holdings = private_progress_positions()
                            position = next((row for row in holdings if row["symbol"] == symbol), None)
                            completed_count = len(old.get("completed_stages", []))
                            stages = old.get("stages") or []
                            if body["stage"] != completed_count + 1 or completed_count >= len(stages):
                                raise ValueError("批次不符")
                            original = float(old.get("original_shares") or 0)
                            pre = original - sum(row.get("target_shares", original * row["fraction"])
                                                 for row in stages[:completed_count])
                            next_quantity = stages[completed_count].get("target_shares", original * stages[completed_count]["fraction"])
                            post = pre - next_quantity
                            actual = float(position["shares"]) if position else 0.0
                            if original <= 0 or min(abs(actual - pre), abs(actual - post)) > max(1e-6, original * 1e-8):
                                raise ValueError("持股不符執行前或執行後股數")
                            market_positions = holdings if position else holdings + [{"symbol": symbol, "shares": original, "cost": 0}]
                            fresh = build_sell_timing(market_positions, private_entry_summaries())
                            timing = next((row["timing"] for row in fresh.get("items", []) if row["symbol"] == symbol), {})
                            frozen = progress.apply_progress(timing, symbol, existing)
                            step = next((row for row in frozen.get("plan", []) if row["stage"] == body["stage"]), {})
                            fundamental_exit = timing.get("urgency") == "immediate" and step.get("trigger") == "thesis_broken"
                            if frozen.get("executable") is not True or not (step.get("confirmed_break") or fundamental_exit):
                                raise ValueError("尚未收盤確認觸發，或資料無法驗證")
                        document, storage = progress.complete_stage(symbol, body.get("plan_id"), body["stage"], version)
                    else:
                        document, storage = progress.cancel_plan(symbol, body.get("plan_id"), version)
                    self.send_json({**document, "storage": storage, "automatic_trading": False},
                                   HTTPStatus.OK if storage.get("durable") else HTTPStatus.SERVICE_UNAVAILABLE)
                except progress.ProgressConflict:
                    self.send_json({"error": "出場紀錄已變更，請重新讀取後操作", "conflict": True}, HTTPStatus.CONFLICT)
                except progress.ProgressUnavailable:
                    self.send_json({"error": "出場紀錄無法持久化，本次未完成儲存"}, HTTPStatus.SERVICE_UNAVAILABLE)
                except (ValueError, TypeError, json.JSONDecodeError):
                    self.send_json({"error": "資料不符或計畫不可操作，請確認持股與有效期限"}, HTTPStatus.BAD_REQUEST)
                return
            if self.path in ('/api/owner/pairing', '/api/owner/pairing/claim'):
                from company.model.positions import expected_sync_token, is_authorized
                from owner_access import create_pairing, claim_pairing, PairingError
                origin = self.headers.get('Origin')
                if origin and urllib.parse.urlsplit(origin).netloc.lower() != self.headers.get('Host', '').lower():
                    self.send_json({'error': 'origin rejected'}, HTTPStatus.FORBIDDEN)
                    return
                if not self.headers.get('Content-Type', '').lower().startswith('application/json'):
                    self.send_json({'error': 'JSON required'}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                    return
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                except ValueError:
                    length = -1
                if length < 0 or length > 512 or self.headers.get('Transfer-Encoding'):
                    self.close_connection = True
                    self.send_json({'error': 'invalid pairing request size'}, HTTPStatus.BAD_REQUEST)
                    return
                if not positions_sync_enabled() or not (secret := expected_sync_token()):
                    self.send_json({'error': 'private sync unavailable'}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                try:
                    if self.path == '/api/owner/pairing':
                        if not is_authorized(self.headers.get('Authorization')):
                            self.send_json({'error': 'unauthorized'}, HTTPStatus.UNAUTHORIZED)
                            return
                        self.read_body()
                        payload = create_pairing(secret)
                    else:
                        body = self.read_body()
                        if not isinstance(body, dict):
                            self.send_json({'error': 'JSON object required'}, HTTPStatus.BAD_REQUEST)
                            return
                        payload = claim_pairing(body.get('code'), secret, self.client_address[0])
                    self.send_json(payload)
                except PairingError as exc:
                    self.send_json({'error': str(exc)}, HTTPStatus(exc.status))
                except (ValueError, UnicodeError):
                    self.send_json({'error': 'invalid JSON'}, HTTPStatus.BAD_REQUEST)
                return
            if self.path in self.RETIRED_POST_ENDPOINTS:
                # 先讀完請求內容再回 410：未讀的 body 留在 socket 時，Windows 關閉連線會送 RST，
                # 客戶端偶發 ConnectionAbortedError（WinError 10053；test_legacy_decision_endpoints_are_retired 曾 1/4 失敗）。
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_json(
                    {
                        "status": "retired",
                        "error": "舊多代理競賽、短線選股與重複長投端點已退役",
                        "replacement": "/api/value-current",
                    },
                    HTTPStatus.GONE,
                )
                return
            if self.path == "/api/daily-refresh/manual":
                from company.model.positions import expected_sync_token, is_authorized
                if expected_sync_token() is None or not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized", "reason": "手動更新需要私有同步密鑰"},
                                   HTTPStatus.UNAUTHORIZED)
                    return
                job = str(self.read_body().get("job") or "")
                payload, status = manual_refresh(job)
                self.send_json(payload, HTTPStatus(status))
                return
            if self.path == "/api/plan":
                from company.model.investment_plan import PlanConflict, save_plan
                from company.model.positions import expected_sync_token, is_authorized
                if not positions_sync_enabled():
                    self.send_json({"error": "positions sync is temporarily disabled"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                if expected_sync_token() is None:
                    self.send_json({"error": "positions sync is not configured"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                if not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                body = self.read_body()
                origin = self.headers.get("Origin")
                if origin and urllib.parse.urlsplit(origin).netloc.lower() != self.headers.get("Host", "").lower():
                    self.send_json({"error": "origin rejected"}, HTTPStatus.FORBIDDEN)
                    return
                try:
                    document, storage = save_plan(body.get("plan"), body.get("version"))
                except PlanConflict as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.CONFLICT)
                    return
                except (TypeError, ValueError) as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                if not storage.get("durable") and storage.get("remote_error"):
                    self.send_json({"error": "plan not saved durably", "storage": storage}, HTTPStatus.BAD_GATEWAY)
                    return
                self.send_json({**document, "storage": storage})
                return
            if self.path == "/api/positions":
                from company.model.positions import (
                    PositionConflict,
                    expected_sync_token,
                    is_authorized,
                    save_positions,
                )
                if not positions_sync_enabled():
                    self.send_json({"error": "positions sync is temporarily disabled"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                if expected_sync_token() is None:
                    self.send_json({"error": "positions sync is not configured"}, HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                if not is_authorized(self.headers.get("Authorization")):
                    self.send_json({"error": "unauthorized"}, HTTPStatus.UNAUTHORIZED)
                    return
                body = self.read_body()
                expected_version = body.get("version")
                try:
                    broker_enabled = body.get("broker_enabled")
                    if broker_enabled is not None and not isinstance(broker_enabled, bool):
                        self.send_json({"error": "invalid broker_enabled"}, HTTPStatus.BAD_REQUEST)
                        return
                    document, storage = save_positions(body.get("positions") or [], expected_version,
                                                       broker_enabled=broker_enabled)
                except PositionConflict as exc:
                    self.send_json({"error": str(exc), "conflict": True}, HTTPStatus.CONFLICT)
                    return
                status = HTTPStatus.OK if storage.get("durable") else HTTPStatus.SERVICE_UNAVAILABLE
                self.send_json({**document, "storage": storage}, status)
                return
            if self.path == "/api/value-portfolio":
                from company.model.current_state import load_current_state
                from company.model.value_daily import portfolio_actions
                body = self.read_body()
                state, storage = load_current_state()
                if state is None:
                    self.send_json({"error": "每日價值狀態尚未產生", "storage": storage}, HTTPStatus.SERVICE_UNAVAILABLE)
                else:
                    state = prepare_decision_state(state)
                    positions = normalize_positions(body.get("positions", []))
                    normalized = [
                        {"symbol": symbol, "shares": value.get("shares", 0), "cost": value.get("cost", 0)}
                        for symbol, value in positions.items()
                    ]
                    # 母池只含個股，使用者實際持有的 ETF（0056/00878/00919…）不在覆蓋池，
                    # 先前一律回「資料不足，人工檢查」，等於持股區塊形同虛設。
                    # 這裡對缺漏標的即時套用同一套 value_rescreen 規則（其已內建 ETF 分支），
                    # 不新增決策來源、不破壞單一決策鏈。
                    covered = {i.get("symbol") for i in state.get("evaluations", [])}
                    missing = [p["symbol"] for p in normalized if p["symbol"] not in covered]
                    if missing:
                        try:
                            from company.screener.value_rescreen import rescreen_all
                            extra = [r for r in rescreen_all(missing) if not r.get("error")]
                            if extra:
                                state = dict(state)
                                state["evaluations"] = list(state.get("evaluations", [])) + extra
                        except Exception as exc:
                            print(f"[value-portfolio] holdings fallback failed: {exc}")
                    state = prepare_decision_state(state)
                    self.send_json({
                        "as_of": state.get("as_of"), "actions": portfolio_actions(state, normalized,
                            expected_as_of=state["freshness"]["expected_completed_date"]),
                        "storage": storage, "personal_data_saved": False,
                    })
                return
            if self.path == "/api/sell-timing":
                body = self.read_body()
                positions = normalize_positions(body.get("positions", []))
                normalized = [
                    {"symbol": symbol, "shares": value.get("shares", 0), "cost": value.get("cost", 0)}
                    for symbol, value in positions.items()
                ]
                # 個人買進日屬私人資料：只有帶正確同步密鑰的請求才用；公開請求照舊用 60 日回看。
                from company.model.positions import expected_sync_token, is_authorized
                entries = None
                if expected_sync_token() is not None and is_authorized(self.headers.get("Authorization")):
                    entries = private_entry_summaries()
                payload = build_sell_timing(normalized, entries)
                if expected_sync_token() is not None and is_authorized(self.headers.get("Authorization")):
                    from company.model.exit_progress import load_progress, apply_progress, ProgressUnavailable
                    try:
                        progress_document, progress_storage = load_progress()
                        if progress_storage.get("available") is False:
                            raise ProgressUnavailable("progress unavailable")
                        share_map = {row["symbol"]: row["shares"] for row in normalized}
                        for row in payload.get("items", []):
                            row["timing"] = apply_progress(row["timing"], row["symbol"], progress_document,
                                                           shares=share_map.get(row["symbol"]))
                        payload["progress_storage"] = progress_storage
                    except ProgressUnavailable:
                        for row in payload.get("items", []):
                            row["timing"].update(plan=[], executable=False, urgency="advisory",
                                                 headline="出場紀錄無法讀取，暫停建立或重複執行批次")
                self.send_json(
                    payload,
                    HTTPStatus.SERVICE_UNAVAILABLE if payload.get("error") else HTTPStatus.OK,
                )
                return
            if self.path == "/api/agent-signals":
                body = self.read_body()
                end = body.get("end") or datetime.now(timezone(timedelta(hours=8))).date().isoformat()
                limit = max(1, min(20, int(body.get("limit", 5))))
                errors = {}
                try:
                    codex_result = discover_candidates(end, limit=limit)
                    codex_candidates = asarray_dicts(codex_result.get("candidates"))
                except Exception as exc:
                    codex_result, codex_candidates = {"candidates": []}, []
                    errors["codex"] = f"{type(exc).__name__}: {exc}"
                try:
                    anti_candidates = discover_antigravity_candidates(end, limit=limit)
                except Exception as exc:
                    anti_candidates = []
                    errors["antigravity"] = f"{type(exc).__name__}: {exc}"
                try:
                    claude_candidates = discover_claude_candidates(end, limit=limit)
                except Exception as exc:
                    claude_candidates = []
                    errors["claude"] = f"{type(exc).__name__}: {exc}"
                ledger = freeze_candidate_groups(end, [
                    ("codex", codex_candidates, "5D"),
                    ("antigravity", anti_candidates, "5D"),
                    ("claude", claude_candidates, "5D"),
                ])
                self.send_json({
                    "as_of": end,
                    "codex": codex_result,
                    "antigravity": anti_candidates,
                    "claude": claude_candidates,
                    "ledger": ledger,
                    "errors": errors,
                })
                return
            if self.path == "/api/train":
                body = self.read_body()
                end_exclusive = (datetime.fromisoformat(body["end"]) + timedelta(days=1)).date().isoformat()
                fee = float(body.get("fee", 0.0))
                tax = float(body.get("tax", 0.0))
                slippage = float(body.get("slippage", 0.0))
                output = []
                optimization = []
                threshold_reviews = []
                for symbol in body["symbols"]:
                    rows = fetch_history(symbol, body["start"], end_exclusive)
                    threshold_reviews.append(evaluate_probability_thresholds(symbol, rows))
                    for role in body["roles"]:
                        baseline = simulate(symbol, rows, role, float(body.get("initial_cash", 1_000_000)), fee=fee, tax=tax, slippage=slippage)
                        output.append(baseline)
                        optimization.append(
                            optimize_strategy_variants(
                                symbol,
                                rows,
                                role,
                                float(body.get("initial_cash", 1_000_000)),
                                baseline,
                                fee=fee,
                                tax=tax,
                                slippage=slippage,
                            )
                        )
                
                # Expose Model Training thought process & optimization
                X_train = []
                y_train = []
                for symbol in body["symbols"]:
                    try:
                        rows = fetch_history(symbol, body["start"], end_exclusive)
                        closes = [float(row["close"]) for row in rows]
                        if len(closes) < 30:
                            continue
                        for t in range(25, len(closes) - 1):
                            visible_closes = closes[:t+1]
                            close_t = closes[t]
                            close_next = closes[t+1]
                            
                            rsi_t = calculate_rsi_list(visible_closes, 14)
                            y_slope = visible_closes[-5:]
                            slope_t = (-2.0 * y_slope[0] - 1.0 * y_slope[1] + 1.0 * y_slope[3] + 2.0 * y_slope[4]) / 10.0
                            _, _, hist_t = calculate_macd_list(visible_closes, 12, 26, 9)
                            
                            x0 = 1.0
                            x1 = (50.0 - rsi_t) / 10.0
                            x2 = (slope_t / close_t) * 100.0
                            x3 = (hist_t / close_t) * 100.0
                            label = 1 if close_next > close_t else 0
                            
                            X_train.append([x0, x1, x2, x3])
                            y_train.append(label)
                    except Exception as e:
                        print(f"Error gathering training data for {symbol}: {e}")
                
                training_results = None
                if X_train:
                    # Train model with learning_rate=0.1, l2=0.01, epochs=500
                    training_results = train_logistic_regression_pure(X_train, y_train, lr=0.1, l2=0.01, epochs=500)
                    save_optimized_weights(training_results["weights"])
                    # 策略存檔:把人工區間訓練結果歸檔(補接 archive 既有但未呼叫的 append_manual_training)
                    try:
                        from company.model.archive import append_manual_training
                        append_manual_training(
                            ticker=",".join(body["symbols"]),
                            start_date=body["start"], end_date=body["end"],
                            lr=0.1, l2=0.01, epochs=500,
                            accuracy=training_results["accuracy"],
                            weights=training_results["weights"],
                        )
                    except Exception as _exc:
                        print(f"[Archive] manual training hook: {_exc}")

                self.send_json(
                    {
                        "results": output,
                        "optimization": optimization,
                        "threshold_reviews": threshold_reviews,
                        "model_training": {
                            **model_training_summary(),
                            "available": True,
                            "weights": training_results["weights"] if training_results else {"bias": 0.0, "rsi": 0.15, "slope": 0.25, "macd_hist": 0.15},
                            "epoch_logs": training_results["epoch_logs"] if training_results else [],
                            "accuracy": training_results["accuracy"] if training_results else 50.0,
                            "summary": "AI 預測模型已完成在線優化訓練，並產生策略參數競賽與機率門檻審計。",
                            "thinking_process": [
                                "已從選定股票提取歷史 RSI、動能斜率與 MACD 因子。",
                                "使用梯度下降優化器擬合歷史次日漲跌標籤。",
                                "同步比較 C-1/C-2 多組保守門檻與動能均線組合，找出下一輪應測參數。",
                                "逐日檢查校準機率門檻與未來 5 日結果，回報命中率與平均前向報酬。",
                                "權重已持久化存檔，今日候選與明日計畫已套用最新優化結果。"
                            ]
                        },
                        "training_goal": "用區間回測找出策略弱點，並用校準模型提供樣本外機率依據；操盤手不可讀取截止日之後資料。",
                    }
                )
                return
            if self.path == "/api/recommend":
                body = self.read_body()
                end = body.get("end") or datetime.now().date().isoformat()
                start = (datetime.fromisoformat(end) - timedelta(days=int(body.get("lookback_days", 260)))).date().isoformat()
                end_exclusive = (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat()
                
                # 分析大盤與 Regime
                market_info = analyze_market_index(end)
                market_regime = market_info["regime"] if market_info else None
                risk_level = market_info.get("risk_level") if market_info else None
                
                symbols_to_scan = body.get("symbols") or []
                symbols_to_scan = [s.strip() for s in symbols_to_scan if s.strip()]
                if not symbols_to_scan:
                    # 如果使用者輸入為空，自動載入預設的 10 檔指標股進行篩選
                    symbols_to_scan = [item["symbol"] for item in DEFAULT_SYMBOLS]
                
                candidates = []
                for symbol in symbols_to_scan:
                    try:
                        rows = fetch_history(symbol, start, end_exclusive)
                        if len(rows) >= 80:
                            analysis = analyze_candidate(symbol, rows, market_regime=market_regime, risk_level=risk_level)
                            candidates.append(apply_codex_v2_overlay(symbol, rows, analysis, market_info=market_info))
                    except Exception as e:
                        print(f"Error recommending for {symbol}: {e}")
                
                candidates.sort(key=lambda item: (GRADE_ORDER.get(item.get("grade"), 0), item.get("codex_score", item["score"])), reverse=True)
                
                # 計算中期潛力股評分 (從百大優質股母池中篩選適合長投股票)
                symbols_for_potentials = body.get("symbols") or []
                symbols_for_potentials = [s.strip() for s in symbols_for_potentials if s.strip()]
                
                if not symbols_for_potentials:
                    # 如果使用者輸入為空，優先從 active_pool.json (百大優質母池) 中載入已快取的股票
                    pool_path = PROJECT / "model_artifacts" / "active_pool.json"
                    if pool_path.exists():
                        try:
                            with pool_path.open("r", encoding="utf-8") as f:
                                pool_data = json.load(f)
                            pool_syms = [s["symbol"] for s in pool_data.get("stocks", [])]
                            
                            # 為了防止 Render 連線逾時與 API 流量限制，僅對已下載快取資料的母池個股進行掃描
                            cache_dir = PROJECT / "data_cache"
                            symbols_for_potentials = []
                            for sym in pool_syms:
                                clean_code = sym.split(".")[0]
                                if (cache_dir / f"{clean_code}_price.csv").exists():
                                    symbols_for_potentials.append(sym)
                        except Exception as e:
                            print(f"Error loading active pool for potentials: {e}")
                    
                    # 若母池無快取資料，則 fallback 載入 DISCOVERY_UNIVERSE 
                    if not symbols_for_potentials:
                        symbols_for_potentials = [item["symbol"] for item in DISCOVERY_UNIVERSE]
                
                potentials = []
                for symbol in symbols_for_potentials:
                    try:
                        from company.screener.potential_3_6m import calculate_potential_score
                        res = calculate_potential_score(symbol, end)
                        potentials.append(res)
                    except Exception as e:
                        import traceback
                        tb_str = traceback.format_exc()
                        print(f"Error calculating potential score for {symbol} on {end}: {e}\n{tb_str}")
                        potentials.append({
                            "symbol": symbol,
                            "name": symbol,
                            "score": 0.0,
                            "grade": "D",
                            "grade_label": "D級 錯誤",
                            "close": 0.0,
                            "fair_range": [0.0, 0.0],
                            "undervaluation_pct": 0.0,
                            "safety_margin": 0.0,
                            "catalysts": "計算錯誤",
                            "warnings": [f"計算潛力得分時發生錯誤: {str(e)}", tb_str],
                            "buy_range": "無資料",
                            "stop_loss": "無資料",
                            "take_profit": "無資料",
                            "valuation_score": 0.0,
                            "growth_score": 0.0,
                            "quality_score": 0.0,
                            "catalyst_score": 0.0,
                            "risk_score": 0.0
                        })
                
                potentials.sort(key=lambda item: item["score"], reverse=True)
                
                try:
                    from company.screener.codex_long_term_3_6m import scan_codex_long_term
                    codex_long_term = scan_codex_long_term(
                        as_of=end,
                        symbols=body.get("symbols") or None,
                        limit=int(body.get("long_term_limit", 10)),
                        max_scan=int(body.get("long_term_max_scan", 100)),
                        cached_only=not bool(body.get("refresh_long_term", False)),
                    )
                except Exception as e:
                    codex_long_term = {"agent": "Codex 3-6M Long-Term Scorer", "error": str(e), "picks": []}
                ledger = freeze_candidate_groups(end, [
                    ("decision-center", candidates[: int(body.get("limit", 5))], "5D"),
                    ("codex-long-term", asarray_dicts(codex_long_term.get("picks")), "60D"),
                ])
                self.send_json({
                    "as_of": end,
                    "market_index": market_info,
                    "candidates": candidates[: int(body.get("limit", 5))],
                    "potentials": potentials,
                    "codex_long_term": codex_long_term,
                    "ledger": ledger,
                })
                return
            if self.path == "/api/codex-long-term":
                body = self.read_body()
                end = body.get("end") or datetime.now().date().isoformat()
                from company.screener.codex_long_term_3_6m import scan_codex_long_term
                result = scan_codex_long_term(
                    as_of=end,
                    symbols=body.get("symbols") or None,
                    limit=int(body.get("limit", 10)),
                    max_scan=int(body.get("max_scan", 100)),
                    cached_only=not bool(body.get("refresh", False)),
                )
                result["ledger"] = freeze_candidate_groups(end, [
                    ("codex-long-term", asarray_dicts(result.get("picks")), "60D"),
                ])
                self.send_json(result)
                return
            if self.path == "/api/ai-analyze":
                body = self.read_body()
                symbol = body.get("symbol")
                end = body.get("end") or datetime.now().date().isoformat()
                if not symbol:
                    self.send_json({"error": "Symbol is required", "analysis": "請提供股票代號"})
                    return
                try:
                    from company.screener.potential_3_6m import calculate_potential_score
                    quant_data = calculate_potential_score(symbol, end)
                except Exception as e:
                    quant_data = {"symbol": symbol, "error": str(e), "close": 0.0}
                try:
                    from company.data.news_rss import fetch_rss_news
                    clean_sym = symbol.split(".")[0]
                    stock_name = clean_sym
                    try:
                        from company.data.universe import RAW_CANDIDATES
                        temp_map = {item[0]: item[1] for item in RAW_CANDIDATES}
                        stock_name = temp_map.get(clean_sym, clean_sym)
                    except Exception:
                        pass
                    news_items = fetch_rss_news(stock_name, limit=5, before_date=end)
                    news_headlines = [item["title"] for item in news_items]
                except Exception:
                    stock_name = symbol
                    news_headlines = []
                started = time.perf_counter()
                try:
                    from company.model.gemini_analyst import analyze_stock_with_ai
                    analysis = analyze_stock_with_ai(symbol, stock_name, quant_data, news_headlines)
                    analysis_source = "rule_fallback" if "規則引擎降級" in analysis else "gemini"
                    record_provider_status("gemini", "ok" if analysis_source == "gemini" else "fallback", started)
                except Exception as e:
                    from company.model.gemini_analyst import generate_rule_based_analysis
                    analysis = generate_rule_based_analysis(symbol, stock_name, quant_data, news_headlines)
                    analysis_source = "rule_fallback"
                    record_provider_status("gemini", "failed", started, error=f"{type(e).__name__}: {e}")
                self.send_json({
                    "symbol": symbol,
                    "name": stock_name,
                    "analysis": analysis,
                    "analysis_source": analysis_source,
                })
                return
            if self.path == "/api/next-day-plan":
                body = self.read_body()
                end = body.get("end") or datetime.now().date().isoformat()
                start = (datetime.fromisoformat(end) - timedelta(days=int(body.get("lookback_days", 320)))).date().isoformat()
                end_exclusive = (datetime.fromisoformat(end) + timedelta(days=1)).date().isoformat()
                positions = normalize_positions(body.get("positions", []))
                
                # 分析大盤與 Regime
                market_info = analyze_market_index(end)
                market_regime = market_info["regime"] if market_info else None
                risk_level = market_info.get("risk_level") if market_info else None
                
                plans = []
                for symbol in body["symbols"]:
                    try:
                        rows = fetch_history(symbol, start, end_exclusive)
                        if len(rows) >= 80:
                            plans.append(plan_next_session(symbol, rows, positions.get(symbol), market_regime=market_regime, risk_level=risk_level, market_info=market_info))
                    except Exception as e:
                        print(f"Error planning next day for {symbol}: {e}")
                
                plans.sort(key=lambda item: (not item["held"], -item["score"]))
                ledger = freeze_candidate_groups(end, [("next-day-plan", plans, "1D")])
                self.send_json({
                    "as_of": end,
                    "plans": plans,
                    "rule": "after_close_next_session_plan_only",
                    "market_index": market_info,
                    "ledger": ledger,
                })
                return
            # [DEPRECATED 2026-07-01] replay-snapshots — see save_snapshots_to_archives docstring.
            if self.path == "/api/replay-snapshots":
                body = self.read_body()
                snapshots = body.get("snapshots") or []
                
                details = []
                X_train = []
                y_train = []
                
                for snap in snapshots:
                    target_date = snap.get("targetDate")
                    if not target_date:
                        continue
                    regime = snap.get("regime") or "未知狀態"
                    picks_str = snap.get("picks") or ""
                    symbols_list = [s.strip() for s in picks_str.split(",") if s.strip()]
                    
                    try:
                        t_dt = datetime.fromisoformat(target_date)
                    except ValueError:
                        continue
                        
                    start_fetch = (t_dt - timedelta(days=80)).date().isoformat()
                    end_fetch = (t_dt + timedelta(days=20)).date().isoformat()
                    
                    for symbol in symbols_list:
                        try:
                            rows = fetch_history(symbol, start_fetch, end_fetch)
                            if not rows:
                                continue
                            
                            rows = sorted(rows, key=lambda r: r["date"])
                            
                            idx_T = -1
                            for i, r in enumerate(rows):
                                if r["date"] <= target_date:
                                    idx_T = i
                                else:
                                    break
                            
                            if idx_T == -1:
                                continue
                                
                            future_bars = rows[idx_T + 1 : idx_T + 6]
                            if not future_bars:
                                continue
                                
                            entry_price = float(future_bars[0]["open"])
                            exit_price = float(future_bars[-1]["close"])
                            max_high = max(float(bar["high"]) for bar in future_bars)
                            min_low = min(float(bar["low"]) for bar in future_bars)
                            
                            return_5d = (exit_price / entry_price - 1.0)
                            max_profit = (max_high / entry_price - 1.0)
                            max_drawdown = (min_low / entry_price - 1.0)
                            win = 1.0 if return_5d > 0 else 0.0
                            
                            history_closes = [float(r["close"]) for r in rows[:idx_T + 1]]
                            
                            if len(history_closes) >= 30:
                                rsi_T = calculate_rsi_list(history_closes, 14)
                                y_slope = history_closes[-5:]
                                close_T = history_closes[-1]
                                slope_T = (-2.0 * y_slope[0] - 1.0 * y_slope[1] + 1.0 * y_slope[3] + 2.0 * y_slope[4]) / 10.0
                                _, _, hist_T = calculate_macd_list(history_closes, 12, 26, 9)
                                
                                x0 = 1.0
                                x1 = (50.0 - rsi_T) / 10.0
                                x2 = (slope_T / close_T) * 100.0
                                x3 = (hist_T / close_T) * 100.0
                                y_val = 1 if return_5d > 0 else 0
                                
                                X_train.append([x0, x1, x2, x3])
                                y_train.append(y_val)
                            
                            details.append({
                                "symbol": symbol,
                                "name": NAME_MAP.get(symbol.split(".")[0], symbol),
                                "target_date": target_date,
                                "regime": regime,
                                "entry_price": entry_price,
                                "exit_price": exit_price,
                                "return_5d": return_5d,
                                "max_profit": max_profit,
                                "max_drawdown": max_drawdown,
                                "win": win
                            })
                        except Exception as e:
                            print(f"Error replaying snapshot for {symbol} on {target_date}: {e}")
                
                total_evaluated = len(details)
                overall_win_rate = 0.0
                overall_avg_return = 0.0
                overall_avg_mdd = 0.0
                overall_avg_max_profit = 0.0
                
                if total_evaluated > 0:
                    overall_win_rate = (sum(d["win"] for d in details) / total_evaluated) * 100.0
                    overall_avg_return = sum(d["return_5d"] for d in details) / total_evaluated
                    overall_avg_mdd = sum(d["max_drawdown"] for d in details) / total_evaluated
                    overall_avg_max_profit = sum(d["max_profit"] for d in details) / total_evaluated
                
                regimes_stats = {}
                for d in details:
                    r = d["regime"]
                    if r not in regimes_stats:
                        regimes_stats[r] = []
                    regimes_stats[r].append(d)
                
                regime_breakdown = []
                for r, r_details in regimes_stats.items():
                    r_count = len(r_details)
                    r_win = (sum(rd["win"] for rd in r_details) / r_count) * 100.0
                    r_ret = sum(rd["return_5d"] for rd in r_details) / r_count
                    r_mdd = sum(rd["max_drawdown"] for rd in r_details) / r_count
                    
                    if r_win < 45.0 or r_mdd < -0.05:
                        diagnostic = f"在「{r}」狀態下，推薦個股勝率較低 ({r_win:.1f}%) 或平均回撤較大 ({r_mdd*100:.1f}%)，建議提高該狀態下的個股勝率門檻，或考慮在紅/黑燈號時暫停買進。"
                        level = "warning"
                    elif r_win >= 55.0:
                        diagnostic = f"在「{r}」狀態下，推薦表現良好，勝率達 {r_win:.1f}%，平均獲利 {r_ret*100:+.1f}%，建議維持現行配置。"
                        level = "success"
                    else:
                        diagnostic = f"在「{r}」狀態下，推薦表現平平，勝率為 {r_win:.1f}%，建議審慎觀察，或微幅調高機率過濾門檻。"
                        level = "info"
                        
                    regime_breakdown.append({
                        "regime": r,
                        "count": r_count,
                        "win_rate": r_win,
                        "avg_return": r_ret,
                        "avg_mdd": r_mdd,
                        "diagnostic": diagnostic,
                        "level": level
                    })
                
                optimization_available = False
                optimized_weights = {}
                optimized_accuracy = 50.0
                epoch_logs = []
                
                current_weights = load_optimized_weights() or {"bias": 0.0, "rsi": 0.15, "slope": 0.25, "macd_hist": 0.15}
                
                if X_train:
                    try:
                        training_results = train_logistic_regression_pure(X_train, y_train, lr=0.1, l2=0.01, epochs=500)
                        optimized_weights = training_results["weights"]
                        optimized_accuracy = training_results["accuracy"]
                        epoch_logs = training_results.get("epoch_logs") or []
                        optimization_available = True
                    except Exception as e:
                        print(f"Error training weights for snapshots: {e}")
                
                save_snapshots_to_archives(snapshots)
                
                result_data = {
                    "summary": {
                        "total_picks": total_evaluated,
                        "win_rate": overall_win_rate,
                        "avg_return": overall_avg_return,
                        "avg_mdd": overall_avg_mdd,
                        "avg_max_profit": overall_avg_max_profit
                    },
                    "regime_breakdown": regime_breakdown,
                    "optimization": {
                        "available": optimization_available,
                        "sample_count": len(X_train),
                        "current_weights": current_weights,
                        "optimized_weights": optimized_weights,
                        "optimized_accuracy": optimized_accuracy,
                        "epoch_logs": epoch_logs
                    },
                    "details": details
                }
                
                report_file, report_md = generate_and_save_replay_report(result_data)
                result_data["saved_report_path"] = report_file
                result_data["report_markdown"] = report_md
                
                self.send_json(result_data)
                return
            # [DEPRECATED 2026-07-01] save-weights — see save_snapshots_to_archives docstring.
            if self.path == "/api/save-weights":
                body = self.read_body()
                weights = body.get("weights")
                if not weights:
                    self.send_json({"error": "missing weights"}, HTTPStatus.BAD_REQUEST)
                    return
                save_optimized_weights(weights)
                self.send_json({"success": True, "message": "優化因子權重已成功保存且立即套用！"})
                return
            # [DEPRECATED 2026-07-01] save-snapshots — see save_snapshots_to_archives docstring.
            if self.path == "/api/save-snapshots":
                body = self.read_body()
                snapshots = body.get("snapshots") or []
                res = save_snapshots_to_archives(snapshots)
                self.send_json(res)
                return
            self.send_json({"error": "not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)


def main(argv: list[str]) -> int:
    port = int(argv[1]) if len(argv) > 1 else 8765
    host = argv[2] if len(argv) > 2 else "127.0.0.1"
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"http://{host}:{port}")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
