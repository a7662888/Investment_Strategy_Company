"""Public ETF research: attributable data, bounded reads, no portfolio inputs.

Uses only Python's standard library. Reported chart returns are never promoted
to official returns; daily portfolio changes are never called executed trades.
"""
from __future__ import annotations

import copy
import html
import contextvars
import io
import http.cookiejar
import json
import math
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TAIPEI = timezone(timedelta(hours=8))
BASIC_URL = 'https://openapi.twse.com.tw/v1/opendata/t187ap47_L'
HOLDERS_URL = 'https://openapi.tdcc.com.tw/v1/opendata/1-5'
TPEX_URL = 'https://info.tpex.org.tw/api/etfFilter'
TPEX_ACTIVE_URL = 'https://www.tpex.org.tw/www/zh-tw/ETF/list?type=active&response=json'
OFFICIAL_PAGE = 'https://www.twse.com.tw/zh/ETFortune/etfInfo/'
_CACHE: dict[str, tuple[float, object]] = {}
_LOCK = threading.RLock()
_KEY_LOCKS: dict[str, threading.Lock] = {}
_QUOTE_LOCK = threading.Lock()
_OUTBOUND = threading.BoundedSemaphore(4)
_DEADLINE = contextvars.ContextVar('etf_deadline', default=None)
MAX_BYTES = 24_000_000
EZMONEY = {'00981A': '49YTW', '00403A': '63YTW', '00988A': '61YTW', '00411A': '64YTW', '00987D': '65YTW'}
FH = {'00991A': 'ETF23', '00409A': 'ETF26', '00986D': 'ETF25', '00998A': 'ETF24'}
AB = {'00404A': 'TW00000404A5', '00980D': 'TW00000980D8', '00984D': 'TW00000984D0'}
AB_URL = 'https://webapi.alliancebernstein.com/v2/funds/tw/zh-tw/investor/'
YUANTA = {'00990A'}
# 群益投信：官方「申購買回清單」頁面使用的 JSON 端點（2026-10-14 由頁面網路請求確認）。
# fundId 是群益內部基金編號（同站 /CFWeb/api/etf/items 的 fundNo），date 為 PCF 生效日；
# 回應 pcf.date2 為持股／淨值基準日、date1 為生效日，nav 為基金淨資產、pUnit 為每單位淨值。
CAPITAL = {'00982A': '399', '00992A': '500', '00997A': '502', '00415A': '504'}
CAPITAL_URL = 'https://www.capitalfund.com.tw/CFWeb/api/etf/buyback'
# 野村投信：官方「申購買回清單 PCF」頁面使用的 JSON 端點（2026-10-14 確認）；FundNo 即股票代號，
# Date 為 PCF 日。Entries.CNavDt 為持股／淨值基準日、CPcfdate 為 PCF 日；Stocks 為完整持股
# （以 2330 股數 × 價格對照基金淨資產驗算），Futures 另列。
NOMURA = {'00980A', '00985A', '00999A'}
NOMURA_URL = 'https://www.nomurafunds.com.tw/API/ETFAPI/api/Fund/GetFundTradeInfo'
# 國泰投信：商品頁 GetIndexStockWeights 提供官方權重（僅最新一天）；申購買回清單
# GetBuySale／GetStocksList 提供發行單位數、每申購單位股數（可指定 PCF 日）。前一期權重
# 無法向投信查詢，改用每日批次存下的前一天快照（stored_pair）。
CATHAY = {'00400A': 'EA'}
CATHAY_API = 'https://cwapi.cathaysite.com.tw/api'
# 富邦投信：官方「基金資產」頁 Assets.aspx（由申購買回清單頁連結）是完整持股 HTML 表，
# 股票／債券／期貨／基金分表，ddate 可指定日期，頁面「資料日期」為實際持股日。
# 規模、單位數、淨值取自 Pcf.aspx。
FUBON = {'00405A', '00982D', '00983D'}
FUBON_BASE = 'https://websys.fsit.com.tw/FubonETF/Trade'
# 凱基投信：申購買回清單頁以 POST /Fund/RedemptionVC {fundID, queryDate} 載入 HTML 片段
# （中文為 HTML 實體編碼）；queryDate 為 PCF 日，「(日期)每受益權單位淨資產價值」為持股日。
KGI = {'00407A': 'J024'}
KGI_URL = 'https://www.kgifund.com.tw/Fund/RedemptionVC'
# 被動式 ETF 的凱基基金編號（只供持股透視用，不進主動式 ETF 研究流程）；J023 已核對頁面代號 (009816)。
PASSIVE_KGI = {'009816': 'J023'}
# 安聯投信：交易資訊頁（list-trade）POST /webapi/api/Fund/GetFundTradeInfo {FundNo, Date}；
# Angular 標準 XSRF：先 GET AntiForgery/GetAntiForgeryToken 取 Cookie，再以 X-XSRF-TOKEN 標頭送出。
# FundNo 為內部編號（回應 CSecuritiesCode 為股票代號，用來核對）；Date 為 PCF 日。
ALLIANZ = {'00984A': 'E0001', '00993A': 'E0002', '00402A': 'E0003', '00412A': 'E0004'}
ALLIANZ_API = 'https://etf.allianzgi.com.tw/webapi/api'
MEGA = {'00996A': '23'}
MEGA_URL = 'https://www.megafunds.com.tw/MEGA/etf/trade_pcf.aspx'
FSITC = {'00994A': '182', '00408A': '183'}
FSITC_API = 'https://www.fsitc.com.tw/WebAPI.aspx'
SINOPAC = {'00410A'}
SINOPAC_URL = 'https://sitc.sinopac.com/SinopacEtfs/Etfs/Pcf'
TAISHIN = {'00986A', '00987A', '00416A'}
TAISHIN_URL = 'https://www.tsit.com.tw/ETF/Home/Pcf'
JPM = {'00401A': 'TW00000401A1', '00989A': 'TW00000989A5'}
JPM_URL = 'https://am.jpmorgan.com/FundsMarketingHandler/product-data'
BLACKROCK = {'00985D': ('349339', '1480664180144')}
YUANTA_URL = 'https://etfapi.yuantaetfs.com/ectranslation/api/bridge?APIType=ETFAPI&CompanyName=YUANTAFUNDS&PageName=%2FtradeInfo%2Fpcf%2F00990A&DeviceId=null&FuncId=PCF%2FDaily&ticker=00990A&AppName=ETF&Platform=ETF&Device=3'


def now_iso() -> str:
    return datetime.now(TAIPEI).isoformat(timespec='seconds')


def number(value):
    try:
        n = float(str(value).replace(',', '').replace('%', '').strip())
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def date_iso(value) -> str | None:
    s = str(value or '').strip()
    match = re.fullmatch(r'(\d{3,4})[/.-]?(\d{2})[/.-]?(\d{2})', s)
    if not match:
        return None
    year, month, day = map(int, match.groups())
    if year < 1911:
        year += 1911
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def read_public(url: str, body: dict | None = None) -> bytes:
    data = json.dumps(body).encode('utf-8') if body is not None else None
    headers = {'User-Agent': 'ETFResearch/1.0', 'Accept': '*/*'}
    if data is not None:
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(url, data=data, headers=headers, method='POST' if data is not None else 'GET')
    # Some public issuer downloads establish an anonymous session by redirecting
    # to the same URL. Retain those cookies only for this single public read.
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    deadline = _DEADLINE.get()
    remaining = deadline - time.monotonic() if deadline is not None else 8
    if remaining <= 0:
        raise TimeoutError('public read deadline exceeded')
    if not _OUTBOUND.acquire(timeout=min(2, remaining)):
        raise TimeoutError('public upstream busy')
    try:
        with opener.open(request, timeout=min(8, remaining)) as response:
            chunks, size = [], 0
            while True:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError('public read deadline exceeded')
                chunk = response.read1(min(65536, MAX_BYTES + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError('public response exceeds size limit')
            body = b''.join(chunks)
    finally:
        _OUTBOUND.release()
    if len(body) > MAX_BYTES:
        raise ValueError('public response exceeds size limit')
    return body


def cached(key, seconds, producer):
    with _LOCK:
        key_lock = _KEY_LOCKS.setdefault(key, threading.Lock())
    with key_lock:
        value = _CACHE.get(key)
        if value and time.monotonic() - value[0] < seconds:
            return copy.deepcopy(value[1])
        result = producer()
        with _LOCK:
            if len(_CACHE) >= 256:
                oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
                _CACHE.pop(oldest, None)
            _CACHE[key] = (time.monotonic(), result)
        return copy.deepcopy(result)


BENCHMARK_PLACEHOLDERS = {'', '不適用', '無', 'N/A', 'NA', '-', '—'}


def clean_name(value, fallback: str) -> str:
    """官方資料偶有 HTML 轉義的名稱（例：元大S&amp;P500），統一還原成一般文字。"""
    text = html.unescape(str(value or '')).strip()
    return text or fallback


def pick_benchmark(row: dict) -> str:
    """績效指標欄對指數型 ETF 常填「不適用」；那不是答案，要改看追蹤指數欄。"""
    keys = ['績效指標中文名稱', '標的指數/追蹤指數名稱', '標的指數名稱', '追蹤指數名稱', 'indexName']
    keys += [k for k in row if '指數' in str(k) and k not in keys]
    for key in keys:
        value = html.unescape(str(row.get(key) or '')).strip()
        if value not in BENCHMARK_PLACEHOLDERS:
            return value
    return '未揭露'


def normalize_basic(row: dict) -> dict | None:
    code = str(row.get('基金代號', '')).strip()
    if not re.fullmatch(r'00\d{2,4}[ABD]?', code):
        return None
    fund_type = str(row.get('基金類型') or '')
    return {
        'code': code, 'name': clean_name(row.get('基金簡稱'), code),
        'fund_type': fund_type, 'active': '主動式' in fund_type,
        'market': 'bond' if '債券' in fund_type or code.endswith(('B', 'D')) else ('global' if '國外' in fund_type or '境外' in fund_type or row.get('是否包含國外成分股') == '是' else 'tw'),
        'benchmark': pick_benchmark(row),
        'listing_date': date_iso(row.get('上市日期')),
        'units': number(row.get('發行單位數/轉換數')),
        'basic_as_of': date_iso(row.get('出表日期')),
        'basic_source': BASIC_URL,
        # This official dataset does not contain fund fees or NAV.
        'management_fee': None, 'custody_fee': None,
        'fee_status': '此官方資料表未提供，請核對投信公開說明書',
        'official_url': OFFICIAL_PAGE + code,
        'plain': not any(s in fund_type for s in ['槓桿', '反向', '期貨']),
    }


def basic_document() -> dict:
    def load():
        try:
            raw = json.loads(read_public(BASIC_URL))
            if not isinstance(raw, list):
                raise ValueError('unexpected official basic schema')
            rows = [item for row in raw if isinstance(row, dict) and (item := normalize_basic(row))]
            if len(rows) < 20:
                raise ValueError('incomplete official basic response')
            return {'rows': rows, 'status': 'live_official', 'fetched_at': now_iso(), 'source': BASIC_URL}
        except Exception as exc:
            baseline = json.loads((ROOT / 'web/etf-basics.json').read_text(encoding='utf-8'))
            return {**baseline, 'status': 'baseline_fallback', 'error': type(exc).__name__}
    return cached('basics', 1800, load)


def normalize_holders(raw: list) -> dict:
    by_code = {}
    for raw_row in raw:
        row = {k.lstrip('\ufeff').strip(): v for k, v in raw_row.items()}
        if str(row.get('持股分級', '')).strip() != '17':
            continue
        code = str(row.get('證券代號', '')).strip()
        date = date_iso(row.get('資料日期'))
        count = number(row.get('人數'))
        if date and count is not None and count >= 0 and date <= datetime.now(TAIPEI).date().isoformat():
            if code not in by_code or date > by_code[code]['as_of']:
                by_code[code] = {'code': code, 'holders': int(count), 'as_of': date}
    if not by_code:
        raise ValueError('no dated official holder totals')
    # One comparable date; never rank rows from mixed reporting weeks.
    latest = max(r['as_of'] for r in by_code.values())
    return {'rows': [r for r in by_code.values() if r['as_of'] == latest], 'as_of': latest, 'source': HOLDERS_URL, 'fetched_at': now_iso()}


def normalize_tpex(raw: dict, active_codes: set[str]) -> list[dict]:
    rows = []
    for item in raw.get('data', []):
        code = str(item.get('stockNo') or '').strip()
        if not re.fullmatch(r'00\d{2,4}[ABD]?', code):
            continue
        name = clean_name(item.get('stockName'), code)
        rows.append({'code': code, 'name': name, 'active': code in active_codes, 'market': 'bond' if code.endswith(('B', 'D')) else 'global', 'fund_type': '上櫃主動式ETF' if code in active_codes else '上櫃原型ETF', 'listing_date': date_iso(item.get('listingDate')), 'benchmark': pick_benchmark({'indexName': item.get('indexName')}), 'units': None, 'basic_as_of': None, 'basic_source': TPEX_URL, 'basic_fetched_at': now_iso(), 'official_url': 'https://www.tpex.org.tw/www/zh-tw/ETF/detail?type=active&code=' + code + '&response=json' if code in active_codes else 'https://info.tpex.org.tw/zh-tw/etf', 'plain': True, 'trading_market': 'TPEx', 'quote_symbol': code + '.TWO', 'yahoo_url': 'https://tw.stock.yahoo.com/quote/' + code + '.TWO', 'issuer': str(item.get('issuer') or '')})
    if len(rows) < 20:
        raise ValueError('incomplete TPEx ETF catalog')
    return rows


def tpex_document() -> dict:
    def load():
        try:
            active = json.loads(read_public(TPEX_ACTIVE_URL))
            if active.get('stat') != 'ok':
                raise ValueError('invalid TPEx active list')
            active_codes = {r[0] for r in active['tables'][0]['data']}
            rows = normalize_tpex(json.loads(read_public(TPEX_URL)), active_codes)
            return {'rows': rows, 'status': 'live_official', 'fetched_at': now_iso(), 'source': TPEX_URL}
        except Exception as exc:
            baseline = json.loads((ROOT / 'web/etf-tpex.json').read_text(encoding='utf8'))
            return {**baseline, 'status': 'baseline_official', 'error': type(exc).__name__}
    return cached('tpex', 1800, load)


def holder_document() -> dict:
    def load():
        try:
            data = normalize_holders(json.loads(read_public(HOLDERS_URL)))
            return {**data, 'status': 'live_official_weekly'}
        except Exception as exc:
            baseline_path = ROOT / 'web/etf-holders.json'
            if baseline_path.exists():
                return {**json.loads(baseline_path.read_text(encoding='utf8')), 'status': 'baseline_official_weekly', 'error': type(exc).__name__}
            return {'rows': [], 'status': 'unavailable', 'error': type(exc).__name__}
    return cached('holders', 21600, load)


def category(row: dict) -> str:
    name = row.get('name', '')
    if row.get('market') == 'bond':
        if '非投' in name:
            return '非投資等級債'
        if any(s in name for s in ['1-3', '0-5', '短期']):
            return '短天期債'
        if any(s in name for s in ['美債20', '20年美', '公債20']):
            return '長天期公債'
        return '投資級債'
    if row.get('active'):
        return '主動股票'
    # 名稱明寫台灣、成分在國內的基金，資料源偶爾標成海外（實例 00888 永豐台灣ESG）。
    if row.get('market') == 'global' and not any(s in name for s in ['台灣', '臺灣']):
        return '全球與海外股票'
    if any(s in name for s in ['股息', '高息', '優息', '填息']):
        return '股息策略'
    if any(s in name for s in ['半導體', '科技', '電子', 'IC', '電動車', '綠能', '5G', '生技', '金融']):
        return '產業主題'
    return '核心市值'


GUIDES = [
    ('核心市值', '長期累積與台股核心配置', '比較總費用、追蹤差異、成交流動性與台積電集中度；以分批研究為主。', '市值加權仍集中台灣與大型科技股。'),
    ('股息策略', '規律現金流需求', '同時比較近一年實際配息、含息總報酬、配息來源及填息；最新一期乘配息次數只是年化試算。', '配息會自淨值扣除，高配息不代表高總報酬。'),
    ('產業主題', '可承擔波動的衛星配置', '檢視產業集中、成分重疊及估值；人氣與短期冠軍不足以決定買點。', '單一產業回撤可能大於大盤。'),
    ('全球與海外股票', '分散地區與產業', '先區分廣泛市場、單一國家與窄主題，檢視匯率、交易時差、費用與折溢價。', '海外題材仍可能高度重疊；台幣價格受匯率影響。'),
    ('短天期債', '較低利率敏感度的債券配置', '核對存續期間、信用品質、匯率及實際總報酬。', '短債仍有匯率與信用風險，並非存款。'),
    ('長天期公債', '可承受利率波動的配置', '比較存續期間與利率情境，避免把固定配息當成保本。', '利率上升時長債價格可能大幅下跌。'),
    ('投資級債', '票息與信用品質平衡', '核對平均信評、存續期間、信用利差、產業分布與匯率。', '投資級債仍有信用利差及價格損失風險。'),
    ('非投資等級債', '承擔信用風險的收益配置', '檢視違約風險、信用利差與股票風險相關性。', '不能當作低風險避險部位。'),
    ('主動股票', '可持續追蹤經理人策略的配置', '核對費用、完整持股、集中度及相同起訖日含息績效。', '新基金成立以來報酬不能直接與完整年度報酬排名。'),
]


def catalog() -> dict:
    seed = json.loads((ROOT / 'web/etf-seed.json').read_text(encoding='utf-8'))
    basics = basic_document()
    tpex = tpex_document()
    holder_data = holder_document()
    holder_by_code = {r['code']: r for r in holder_data['rows']}
    official = {r['code']: r for r in basics['rows']}
    for row in tpex['rows']:
        official[row['code']] = row
    rows = []
    seeds = {r['code']: r for r in seed['rows']}
    fee_path = ROOT / 'web/etf-fees.json'
    fees = json.loads(fee_path.read_text(encoding='utf8')) if fee_path.exists() else {}
    codes = list(seeds) + [r['code'] for r in official.values() if (r.get('active') or r.get('plain', not any(s in r.get('fund_type', '') for s in ['槓桿', '反向', '期貨']))) and r['code'] not in seeds]
    for code in codes:
        chart = seeds.get(code, {})
        row = {**official.get(code, {}), **chart, 'code': code}
        # The official name and product classification take priority.
        if code in official:
            row.update({k: official[code][k] for k in ['name', 'fund_type', 'active']})
        if code in fees:
            row.update(fees[code])
        else:
            row.setdefault('name', code)
            row.setdefault('active', code.endswith(('A', 'D')))
            row.setdefault('official_url', OFFICIAL_PAGE + code)
            row.setdefault('basic_as_of', None)
            row.setdefault('basic_source', None)
        row.setdefault('market', 'bond' if code.endswith(('B', 'D')) else 'tw')
        row.setdefault('trading_market', 'TWSE')
        row.setdefault('quote_symbol', code + ('.TWO' if row['trading_market'] == 'TPEx' else '.TW'))
        row.setdefault('yahoo_url', 'https://tw.stock.yahoo.com/quote/' + row['quote_symbol'])
        row['chart_snapshot'] = copy.deepcopy(chart) if chart.get('ranking_as_of') else None
        holder = holder_by_code.get(code)
        if holder:
            row.update(holders=holder['holders'], ranking_as_of=holder['as_of'], ranking_status='official_weekly', holder_source=HOLDERS_URL, popularity_rank=None)
            # A chart month change must not be applied to a later weekly count.
            row['holders_month_change'] = chart.get('holders_month_change') if holder['as_of'] == chart.get('ranking_as_of') else None
        elif holder_data['rows']:
            row.update(holders=None, ranking_as_of=None, ranking_status='missing_official_total', popularity_rank=None)
        row['category'] = category(row)
        row['holdings_supported'] = supported_issuer(code)
        row['ranking_age_days'] = (datetime.now(TAIPEI).date() - datetime.fromisoformat(row['ranking_as_of']).date()).days if row.get('ranking_as_of') else None
        row['recommendation_status'] = '分類研究候選；尚未完成費用與同期間含息績效比較，無買賣判定'
        rows.append(row)
    if holder_data['rows']:
        for market in ['tw', 'global', 'bond']:
            group = sorted([r for r in rows if r['market'] == market and r.get('holders') is not None and r.get('ranking_status') == 'official_weekly'], key=lambda r: (-r['holders'], r['code']))
            for rank, row in enumerate(group, 1):
                row['popularity_rank'] = rank
    guides = []
    for label, purpose, criteria, risk in GUIDES:
        candidates = sorted([r for r in rows if r['category'] == label and r.get('holders') is not None and r.get('ranking_status') == 'official_weekly'], key=lambda r: (-r['holders'], r['code']))[:4]
        guides.append({'category': label, 'purpose': purpose, 'criteria': criteria, 'risk': risk, 'codes': [r['code'] for r in candidates], 'selection_basis': '最新同一週集保受益人數的同類排序，不是預期報酬排序'})
    return {
        'generated_at': now_iso(), 'rows': rows, 'guides': guides,
        'basic_status': {k: v for k, v in basics.items() if k != 'rows'},
        'tpex_status': {k: v for k, v in tpex.items() if k != 'rows'},
        'holder_status': {k: v for k, v in holder_data.items() if k != 'rows'},
        'active_count': sum(r['active'] for r in rows),
        'holdings_supported_count': sum(r['holdings_supported'] for r in rows),
        'sources': seed['sources'], 'video': seed['video'],
        'ranking_basis': '各類集保受益人數前20大；取分級17總計，不重複加總各分級。集保週資料，不是盤中即時人氣。',
        'scope': 'TWSE及TPEx官方清單中的原型及主動ETF；槓桿／反向／商品期貨不列分類候選。未取得同週集保總計人數的基金不進人氣排名。',
        'disclosure': '分類候選供研究；尚未取得的費用、即時淨值、官方含息報酬與交易紀錄顯示NA，不推測補值。',
    }


def validate_codes(raw: str) -> list[str]:
    codes = list(dict.fromkeys(raw.upper().split(',')))
    if not codes or len(codes) > 20 or any(not re.fullmatch(r'00\d{2,4}[ABD]?', c) for c in codes):
        raise ValueError('每次限1至20個ETF代碼')
    allowed = {r['code'] for r in catalog()['rows']}
    if any(c not in allowed for c in codes):
        raise ValueError('只接受研究中心已收錄的ETF')
    return codes


def quotes(raw: str, fetch_quote) -> dict:
    codes = validate_codes(raw)
    # Cache each public security once, rather than every arbitrary combination.
    # Serializing refreshes prevents overlapping requests from duplicating reads.
    with _QUOTE_LOCK:
        missing = [c for c in codes if ('quote:' + c not in _CACHE or time.monotonic() - _CACHE['quote:' + c][0] >= 60)]
        if missing:
            rows = {r['code']: r for r in catalog()['rows']}
            mapping = {c + '.TW': rows[c].get('quote_symbol', c + '.TW') for c in missing}
            import inspect
            if 'yahoo_symbol_map' in inspect.signature(fetch_quote).parameters:
                payload = fetch_quote([c + '.TW' for c in missing], yahoo_symbol_map=mapping)
            else:
                payload = fetch_quote([c + '.TW' for c in missing])
            results = {r['symbol'].split('.')[0]: r for r in payload.get('quoteResponse', {}).get('result', [])}
            with _LOCK:
                for c in missing:
                    _CACHE['quote:' + c] = (time.monotonic(), results.get(c))
        from app import is_tw_market_session
        return {'quoteResponse': {'result': [copy.deepcopy(_CACHE['quote:' + c][1]) for c in codes if _CACHE.get('quote:' + c, (0, None))[1] is not None], 'error': None}, 'updated_at': now_iso(), 'fetchedAt': now_iso(), 'marketSession': is_tw_market_session(), 'research_only': True}


def xlsx_rows(body: bytes) -> list[list[str]]:
    """Read a small issuer workbook without a runtime dependency."""
    ns = {'m': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        if sum(i.file_size for i in archive.infolist()) > 20_000_000:
            raise ValueError('oversized workbook')
        shared = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            root = ET.fromstring(archive.read('xl/sharedStrings.xml'))
            shared = [''.join(si.itertext()) for si in root]
        sheet = ET.fromstring(archive.read('xl/worksheets/sheet1.xml'))
        result = []
        for row in sheet.findall('.//m:sheetData/m:row', ns):
            cells = {}
            for cell in row.findall('m:c', ns):
                ref = re.match(r'([A-Z]+)', cell.get('r', 'A1'))[1]
                col = 0
                for ch in ref:
                    col = col * 26 + ord(ch) - 64
                v = cell.find('m:v', ns)
                text = v.text if v is not None and v.text is not None else ''
                if cell.get('t') == 's':
                    text = shared[int(text)]
                elif cell.get('t') == 'inlineStr':
                    text = ''.join(cell.find('m:is', ns).itertext())
                cells[col - 1] = text
            if cells:
                result.append([cells.get(i, '') for i in range(max(cells) + 1)])
        return result


def parse_ezmoney(body: bytes, code: str, source: str) -> dict:
    rows = xlsx_rows(body)
    effective_date = as_of = units = nav = aum_twd = None
    stocks = []
    derivatives = []
    columns = None
    asset_type = None
    for row in rows:
        joined = ' '.join(row)
        dates = re.findall(r'\d{3,4}/\d{2}/\d{2}', joined)
        if dates and effective_date is None:
            effective_date = date_iso(dates[0])
        if '每受益權單位淨資產價值' in joined and dates:
            as_of = date_iso(dates[0])
            nav = number(re.sub(r'^NTD\s*', '', row[-1]))
        if '基金淨資產價值(元)' in joined:
            aum_twd = number(re.sub(r'^NTD\s*', '', row[-1]))
        if '已發行受益權單位總數' in joined:
            units = number(row[-1])
        if '期貨代號' in row:
            asset_type = 'futures'
            columns = {'code': row.index('期貨代號'), 'name': row.index('期貨名稱'), 'shares': row.index('口數'), 'weight_pct': row.index('持股權重')}
            continue
        if '持股權重' in row and any(k in row for k in ['股票代號', '債券代號', '基金代號']):
            asset_type = 'stock' if '股票代號' in row else 'bond' if '債券代號' in row else 'fund'
            columns = {'code': 0, 'name': 1, 'shares': 2, 'weight_pct': row.index('持股權重')}
            continue
        if columns:
            values = {k: row[v] if v < len(row) else '' for k, v in columns.items()}
            if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 ._-]{1,30}', values['code']) and number(values['weight_pct']) is not None:
                weight = number(values['weight_pct'])
                # Excel stores percentage-formatted numeric cells as fractions.
                if weight is not None and '%' not in values['weight_pct']:
                    weight *= 100
                (derivatives if asset_type == 'futures' else stocks).append({'code': values['code'], 'name': values['name'], 'shares': number(values['shares']), 'weight_pct': weight, 'asset_type': asset_type, 'quantity_unit': '口數' if asset_type == 'futures' else '面額' if asset_type == 'bond' else '股數' if asset_type == 'stock' else '單位數'})
    if not as_of or not effective_date or not stocks or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('issuer workbook lacks dated stock holdings')
    if len({s['code'] for s in stocks}) != len(stocks):
        raise ValueError('duplicate stock codes in workbook')
    weights = [s['weight_pct'] for s in stocks if s['weight_pct'] is not None]
    if any(w < 0 or w > 100 for w in weights) or sum(weights) > 101:
        raise ValueError('invalid holding weights')
    return {'code': code, 'as_of': as_of, 'effective_date': effective_date, 'units': units, 'aum_twd': aum_twd, 'nav': nav, 'holdings': stocks, 'derivatives': derivatives, 'source': source, 'fetched_at': now_iso(), 'scope': '官方PCF現貨證券部位（股票／債券／基金）；期貨另列；現金及其他資產未列入表內'}


def ezmoney_snapshot(code: str, effective: str | None = None) -> dict:
    today = datetime.now(TAIPEI)
    params = {'fundCode': EZMONEY[code], 'specificDate': 'true' if effective else 'false', 'date': f'{today.year - 1911:03d}/{today.month:02d}/{today.day:02d}'}
    if effective:
        day = datetime.fromisoformat(effective)
        params['date'] = f'{day.year - 1911:03d}/{day.month:02d}/{day.day:02d}'
    url = 'https://www.ezmoney.com.tw/ETF/Transaction/PCFExcelNPOI?' + urllib.parse.urlencode(params)
    result = parse_ezmoney(read_public(url), code, url)
    if effective and result['effective_date'] != effective:
        raise ValueError('issuer returned a different historical date')
    return result


def parse_fh(body: bytes, code: str, source: str) -> dict:
    rows = xlsx_rows(body)
    metadata = {}
    positions, derivatives = [], []
    columns = None
    asset_type = None
    as_of = None
    pending = None
    for row in rows:
        if pending:
            metadata[pending] = number(row[0])
            pending = None
        for label, key in [('基金資產淨值', 'aum_twd'), ('基金在外流通單位數', 'units'), ('基金每單位淨值', 'nav')]:
            if row[0] == label:
                pending = key
        if row[0].startswith('日期:'):
            as_of = date_iso(row[0].split(':', 1)[1].strip())
        if any('權重' in c for c in row) and any(k in row[0] for k in ['代號', '代碼']):
            asset_type = 'futures' if '期貨' in row[0] else 'fund' if '基金' in row[0] else 'bond' if '面額' in row else 'stock'
            columns = {'code': 0, 'name': 1, 'shares': 2, 'weight_pct': next(i for i,c in enumerate(row) if '權重' in c)}
            continue
        if columns and len(row) > columns['weight_pct']:
            weight = number(row[columns['weight_pct']])
            if weight is None:
                continue
            qty = re.sub(r'^\([A-Z]{3}\)', '', row[2])
            item = {'code': row[0], 'name': row[1], 'shares': number(qty), 'quantity_unit': '面額' if asset_type == 'bond' else '口數' if asset_type == 'futures' else '股數' if asset_type == 'stock' else '單位數', 'asset_type': asset_type, 'weight_pct': weight if '%' in row[columns['weight_pct']] else weight * 100}
            (derivatives if asset_type == 'futures' else positions).append(item)
    if not as_of or not positions or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('no dated issuer holdings')
    if len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holding weights')
    return {'code': code, 'as_of': as_of, 'effective_date': as_of, **metadata, 'holdings': positions, 'derivatives': derivatives, 'source': source, 'fetched_at': now_iso(), 'scope': '官方完整現貨證券部位（股票／債券／基金）；期貨另列；其餘權重為現金及其他資產'}


def fh_snapshot(code: str, date: str) -> dict:
    url = 'https://www.fhtrust.com.tw/api/assetsExcel/' + FH[code] + '/' + date.replace('-', '')
    result = parse_fh(read_public(url), code, url)
    if result['as_of'] != date:
        raise ValueError('issuer returned a different date')
    return result


def fh_pair(code: str) -> tuple[dict, dict | None]:
    snapshots = []
    today = datetime.now(TAIPEI).date()
    for days in range(8):
        day = today - timedelta(days=days)
        if day.weekday() >= 5:
            continue
        try:
            snapshots.append(fh_snapshot(code, day.isoformat()))
        except Exception:
            continue
        if len(snapshots) == 2:
            break
    if not snapshots:
        raise ValueError('no recent dated issuer holdings')
    return snapshots[0], snapshots[1] if len(snapshots) > 1 else None


def parse_ab(raw: dict, code: str, source: str, basket: dict | None = None) -> dict:
    positions, derivatives, dates = [], [], set()
    for group in raw.get('domesticHoldings', []):
        date = datetime.strptime(group['asOfDate'], '%m/%d/%Y').date().isoformat()
        dates.add(date)
        label = group.get('holdingCategory', '')
        asset_type = 'stock' if 'equity' in label else 'bond' if 'bond' in label else 'options' if 'options' in label else 'futures' if 'futures' in label else 'other'
        if asset_type == 'other':
            continue
        for item in group.get('holdings', []):
            weight = number(item.get('holdingPerc'))
            if weight is None:
                raise ValueError('missing official weight')
            row = {'code': str(item.get('holdingCode') or item.get('holding') or '').strip(), 'name': str(item.get('holding') or ''), 'shares': number(item.get('holdingShares')), 'weight_pct': weight, 'asset_type': asset_type, 'quantity_unit': '股數' if asset_type == 'stock' else '面額' if asset_type == 'bond' else '口數'}
            (positions if asset_type in ('stock', 'bond') else derivatives).append(row)
    if len(dates) != 1 or not positions:
        raise ValueError('no complete dated holdings')
    as_of = dates.pop()
    if as_of > datetime.now(TAIPEI).date().isoformat() or len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    matched = basket if basket and basket.get('navAsOfDate') == as_of and basket.get('asOfDate') == as_of else {}
    return {'code': code, 'as_of': as_of, 'effective_date': matched.get('announcementDate'), 'units': number(matched.get('shares')), 'aum_twd': number(matched.get('aum')) if matched.get('currency') == 'TWD' else None, 'nav': number(matched.get('nav')), 'holdings': positions, 'derivatives': derivatives, 'source': source, 'fetched_at': now_iso(), 'scope': '官方現貨股票／債券部位；選擇權與期貨另列；未推定成分市值幣別'}


def ab_snapshot(code: str, date: str | None = None) -> dict:
    base = AB_URL + AB[code]
    suffix = '?date=' + date if date else ''
    url = base + '/holdings' + suffix
    raw = json.loads(read_public(url))
    try:
        basket = json.loads(read_public(base + '/basket' + suffix))
        if date and basket.get('asOfDate') != date:
            # Issuer basket dates are announcement dates (T+1), whereas holdings
            # dates are valuation dates. Require a matching date before units.
            for gap in range(1, 5):
                effective = (datetime.fromisoformat(date) + timedelta(days=gap)).date().isoformat()
                candidate = json.loads(read_public(base + '/basket?date=' + effective))
                if candidate.get('asOfDate') == date and candidate.get('navAsOfDate') == date:
                    basket = candidate
                    break
    except Exception:
        basket = None
    result = parse_ab(raw, code, url, basket)
    if date and result['as_of'] != date:
        raise ValueError('issuer ignored historical date')
    return result


def ab_pair(code: str) -> tuple[dict, dict | None]:
    current = ab_snapshot(code)
    for gap in range(1, 5):
        day = datetime.fromisoformat(current['as_of']) - timedelta(days=gap)
        if day.weekday() >= 5:
            continue
        try:
            return current, ab_snapshot(code, day.date().isoformat())
        except Exception:
            continue
    return current, None


def parse_yuanta(raw: dict, code: str, source: str) -> dict:
    meta = raw.get('PCF') or {}
    date = date_iso(meta.get('trandate'))
    if meta.get('markcd') != code or not date or date > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('invalid issuer product or date')
    positions, derivatives = [], []
    for key, asset, unit in [('StockWeights', 'stock', '股數'), ('ETFWeights', 'fund', '單位數'), ('BondWeights', 'bond', '面額'), ('FutureWeights', 'futures', '口數')]:
        for item in raw.get('FundWeights', {}).get(key) or []:
            weight = number(item.get('weights'))
            if weight is None:
                raise ValueError('missing official weight')
            row = {'code': str(item.get('code') or '').strip(), 'name': str(item.get('name') or ''), 'weight_pct': weight, 'shares': number(item.get('qty')), 'quantity_unit': unit, 'asset_type': asset}
            (derivatives if asset == 'futures' else positions).append(row)
    if not positions or len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    return {'code': code, 'as_of': date, 'effective_date': date_iso(meta.get('anndate')), 'units': number(meta.get('osunit')), 'aum_twd': number(meta.get('totalav')), 'nav': number(meta.get('nav')), 'holdings': positions, 'derivatives': derivatives, 'source': source, 'fetched_at': now_iso(), 'scope': '官方PCF現貨股票／債券／ETF部位；期貨另列；現金未列入本表'}


def yuanta_url(code: str) -> str:
    return YUANTA_URL.replace('00990A', code)


def yuanta_pair(code: str) -> tuple[dict, dict | None]:
    url = yuanta_url(code)
    current = parse_yuanta(json.loads(read_public(url)), code, url)
    for gap in range(1, 5):
        day = datetime.fromisoformat(current['effective_date']) - timedelta(days=gap)
        if day.weekday() >= 5:
            continue
        source = url + '&date=' + day.strftime('%Y%m%d')
        try:
            previous = parse_yuanta(json.loads(read_public(source)), code, source)
            if previous['as_of'] < current['as_of']:
                return current, previous
        except Exception:
            continue
    return current, None


def parse_capital(raw: dict, code: str, fund_id: str) -> dict:
    data = (raw or {}).get('data') or {}
    meta = data.get('pcf') or {}
    as_of, effective = date_iso(meta.get('date2')), date_iso(meta.get('date1'))
    if raw.get('code') != 200 or not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('invalid issuer response or date')
    positions, derivatives = [], []
    for key, asset, unit in [('stocks', 'stock', '股數'), ('bonds', 'bond', '面額'), ('futures', 'futures', '口數')]:
        for item in data.get(key) or []:
            code_key = next((k for k in item if k.lower().endswith('no')), None)
            name_key = next((k for k in item if k.lower().endswith('name') and not k.lower().endswith('ename')), None)
            weight = number(item.get('weight'))
            if weight is None or not code_key:
                raise ValueError('missing official weight')
            row = {'code': str(item.get(code_key) or '').strip(), 'name': str(item.get(name_key) or ''), 'weight_pct': weight,
                   'shares': number(item.get('share')), 'quantity_unit': unit, 'asset_type': asset}
            (derivatives if asset == 'futures' else positions).append(row)
    if not positions or len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    return {'code': code, 'as_of': as_of, 'effective_date': effective, 'units': number(meta.get('totUnit')),
            'aum_twd': number(meta.get('nav')), 'nav': number(meta.get('pUnit')), 'holdings': positions,
            'derivatives': derivatives, 'source': f'{CAPITAL_URL} (fundId={fund_id})', 'fetched_at': now_iso(),
            'scope': '官方PCF現貨股票／債券部位；期貨另列；現金、應收付款與附買回未列入本表'}


def capital_pair(code: str) -> tuple[dict, dict | None]:
    fund_id = CAPITAL[code]
    current = parse_capital(json.loads(read_public(CAPITAL_URL, {'fundId': fund_id, 'date': None})), code, fund_id)
    for gap in range(1, 6):
        day = datetime.fromisoformat(current['effective_date']) - timedelta(days=gap)
        if day.weekday() >= 5:
            continue
        try:
            previous = parse_capital(json.loads(read_public(CAPITAL_URL, {'fundId': fund_id, 'date': day.date().isoformat()})), code, fund_id)
            if previous['as_of'] < current['as_of']:
                return current, previous
        except Exception:
            continue
    return current, None


def parse_nomura(raw: dict, code: str) -> dict:
    entries = (raw or {}).get('Entries') or {}
    if raw.get('StatusCode') != 0 or entries.get('CFundId') != code:
        raise ValueError('invalid issuer product')
    as_of, effective = (date_iso(str(entries.get(k) or '')[:10]) for k in ('CNavDt', 'CPcfdate'))
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('invalid issuer date')
    positions, derivatives = [], []
    for key, asset, unit in [('Stocks', 'stock', '股數'), ('Bonds', 'bond', '面額'), ('Etfs', 'fund', '單位數'), ('Futures', 'futures', '口數')]:
        for item in entries.get(key) or []:
            code_key = next((k for k in item if k.endswith('Code')), None)
            name_key = next((k for k in item if k.endswith('Name')), None)
            weight = number(item.get('CWeightsPct'))
            if weight is None or not code_key:
                raise ValueError('missing official weight')
            row = {'code': str(item.get(code_key) or '').strip(), 'name': str(item.get(name_key) or ''), 'weight_pct': weight,
                   'shares': number(item.get('CQuantity')), 'quantity_unit': unit, 'asset_type': asset}
            (derivatives if asset == 'futures' else positions).append(row)
    if not positions or len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    return {'code': code, 'as_of': as_of, 'effective_date': effective, 'units': number(entries.get('CAnceTotalIssues')),
            'aum_twd': number(entries.get('CAnceTotalAv')), 'nav': number(entries.get('CAnceNav')), 'holdings': positions,
            'derivatives': derivatives, 'source': f'{NOMURA_URL} (FundNo={code})', 'fetched_at': now_iso(),
            'scope': '官方PCF現貨股票／債券／ETF部位；期貨另列；現金未列入本表'}


def nomura_pair(code: str) -> tuple[dict, dict | None]:
    def fetch(day: str) -> dict:
        body = {'Type': 1, 'Keyword': '', 'FundNo': code, 'Date': day}
        return parse_nomura(json.loads(read_public(NOMURA_URL, body)), code)
    current = fetch(datetime.now(TAIPEI).date().isoformat())
    for gap in range(1, 6):
        day = datetime.fromisoformat(current['effective_date']) - timedelta(days=gap)
        if day.weekday() >= 5:
            continue
        try:
            previous = fetch(day.date().isoformat())
            if previous['as_of'] < current['as_of']:
                return current, previous
        except Exception:
            continue
    return current, None


def cathay_snapshot(code: str) -> dict:
    fund = CATHAY[code]
    weights = json.loads(read_public(f'{CATHAY_API}/ETF/GetIndexStockWeights?FundCode={fund}')).get('result') or {}
    as_of = date_iso(str(weights.get('date') or '').replace('/', '-'))
    if not as_of:
        raise ValueError('missing weights date')
    # PCF 以「生效日」查詢，其 preDateC 才是持股日：從權重日往後找對應的那一份（盤後已公布次一交易日 PCF）。
    meta = {}
    day = datetime.fromisoformat(as_of)
    for _ in range(6):
        day += timedelta(days=1)
        if day.weekday() >= 5:
            continue
        candidate = json.loads(read_public(f"{CATHAY_API}/BuySale/GetBuySale?FundCode={fund}&SearchDate={day:%Y/%m/%d}&IsTest=false&status=1")).get('result') or {}
        if date_iso(str(candidate.get('preDateC') or '').replace('/', '-')) == as_of:
            meta = candidate
            break
    if meta.get('stockCode') != code:
        raise ValueError('no PCF matching the weights date')
    basket = json.loads(read_public(f"{CATHAY_API}/BuySale/GetStocksList?FundCode={fund}&SearchDate={meta.get('date')}&IsTest=false&status=1")).get('result') or []
    units, basket_unit = number(meta.get('totUnit')), number(meta.get('basketUnit'))
    per_basket = {str(b.get('prod')): number(b.get('basketShares')) for b in basket}
    positions = []
    for item in weights.get('stockWeights') or []:
        weight = number(item.get('weights'))
        if weight is None:
            raise ValueError('missing official weight')
        shares = per_basket.get(str(item.get('stockCode')))
        positions.append({'code': str(item.get('stockCode') or '').strip(), 'name': str(item.get('stockName') or ''),
                          'weight_pct': weight,
                          'shares': round(shares * units / basket_unit) if shares and units and basket_unit else None,
                          'quantity_unit': '股數', 'asset_type': 'stock'})
    if not positions or len({p['code'] for p in positions}) != len(positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    return {'code': code, 'as_of': as_of, 'effective_date': date_iso(str(meta.get('date') or '').replace('/', '-')),
            'units': units, 'aum_twd': number(meta.get('aum')), 'nav': number(meta.get('nav')), 'holdings': positions,
            'derivatives': [], 'source': f'{CATHAY_API}/ETF/GetIndexStockWeights?FundCode={fund}', 'fetched_at': now_iso(),
            'scope': '官方權重（商品頁）＋申購買回清單股數（每申購單位股數 × 發行單位數 ÷ 申購單位）；期貨、現金未列入'}


def cathay_pair(code: str) -> tuple[dict, dict | None]:
    current = cathay_snapshot(code)
    stored = stored_pair(code) or {}
    for candidate in (stored.get('current'), stored.get('previous')):
        if candidate and candidate.get('as_of') and candidate['as_of'] < current['as_of']:
            return current, candidate
    return current, None


def _html_cells(fragment: str) -> list[list[str]]:
    rows = re.findall(r'<tr[^>]*>(.*?)</tr>', fragment, re.S)
    out = [[re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', c)).strip() for c in re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', r, re.S)] for r in rows]
    return [r for r in out if any(r)]


def parse_fubon_assets(page: str, code: str, source: str) -> dict:
    match = re.search(r'資料日期[^0-9]{0,200}?(20\d\d/\d\d/\d\d)', page, re.S)
    as_of = date_iso(match.group(1).replace('/', '-')) if match else None
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('missing issuer date')
    kinds = {'股票代碼': ('stock', '股數'), '債券代碼': ('bond', '面額'), '期貨代碼': ('futures', '口數'), '基金代碼': ('fund', '單位數')}
    positions, derivatives = [], []
    for table in re.findall(r'<table[^>]*>(.*?)</table>', page, re.S):
        rows = _html_cells(table)
        if not rows or rows[0][0] not in kinds or not any('權重' in h for h in rows[0]):
            continue
        asset, unit = kinds[rows[0][0]]
        weight_col = next(i for i, h in enumerate(rows[0]) if '權重' in h)
        for row in rows[1:]:
            # 表尾有「合計」列（權重約 95%），不排除會讓權重加總變成兩倍（實測 191.55%）。
            if len(row) <= weight_col or not row[1] or re.match(r'(合計|總計|小計)', row[0] + row[1]):
                continue
            weight = number(row[weight_col])
            if weight is None:
                raise ValueError('missing official weight')
            item = {'code': row[0], 'name': row[1], 'weight_pct': weight, 'shares': number(row[2]),
                    'quantity_unit': unit, 'asset_type': asset}
            (derivatives if asset == 'futures' else positions).append(item)
    if not positions or len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    return {'code': code, 'as_of': as_of, 'effective_date': None, 'units': None, 'aum_twd': None, 'nav': None,
            'holdings': positions, 'derivatives': derivatives, 'source': source, 'fetched_at': now_iso(),
            'scope': '官方基金資產頁現貨股票／債券／基金部位；期貨另列；現金與保證金未列入本表'}


def fubon_meta(code: str) -> dict:
    text = re.sub(r'<[^>]+>', ' ', read_public(f'{FUBON_BASE}/Pcf.aspx?stkId={code}&lan=TW').decode('utf-8', 'replace'))
    def grab(label):
        m = re.search(label + r'\s*(?:NT\$|US\$)?\s*([0-9,.\-]+)', text)
        return number(m.group(1)) if m else None
    pcf = re.search(r'申購買回清單\s*(20\d\d/\d\d/\d\d)', text)
    return {'aum_twd': grab('基金淨資產價值'), 'units': grab('已發行受益權單位總數'), 'nav': grab('每受益權單位淨資產價值'),
            'effective_date': date_iso(pcf.group(1).replace('/', '-')) if pcf else None}


def fubon_pair(code: str) -> tuple[dict, dict | None]:
    today = datetime.now(TAIPEI).date()
    def fetch(day) -> dict:
        source = f'{FUBON_BASE}/Assets.aspx?stkId={code}&ddate={day:%Y/%m/%d}&lan=TW'
        return parse_fubon_assets(read_public(source).decode('utf-8', 'replace'), code, source)
    current = fetch(today)
    try:
        meta = fubon_meta(code)
        # 申購買回清單頁的淨值對應「前一營業日」＝本期持股日；只有在日期對得上時才採用。
        if meta.get('effective_date') and meta['effective_date'] > current['as_of']:
            current.update({k: v for k, v in meta.items() if v is not None})
    except Exception:
        pass
    day = datetime.fromisoformat(current['as_of'])
    for _ in range(6):
        day -= timedelta(days=1)
        if day.weekday() >= 5:
            continue
        try:
            previous = fetch(day)
            if previous['as_of'] < current['as_of']:
                return current, previous
        except Exception:
            continue
    return current, None


def parse_kgi(fragment: str, code: str, source: str) -> dict:
    import html as _html

    page = _html.unescape(fragment)
    text = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', page))
    if f'({code})' not in text:
        raise ValueError('invalid issuer product')
    pcf = re.search(r'(20\d\d/\d\d/\d\d)\s*\S*申購買回清單公告', text)
    held = re.search(r'\((20\d\d/\d\d/\d\d)\)\s*每受益權單位淨資產價值', text)
    as_of = date_iso(held.group(1).replace('/', '-')) if held else None
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('missing issuer date')
    def grab(label):
        m = re.search(label + r'[^0-9\-]{0,30}([0-9,.\-]+)', text)
        return number(m.group(1)) if m else None
    kinds = {'股票代號': ('stock', '股數'), '債券代號': ('bond', '面額'), '期貨代號': ('futures', '口數'), '基金代號': ('fund', '單位數')}
    positions, derivatives = [], []
    for table in re.findall(r'<table[^>]*>(.*?)</table>', page, re.S):
        rows = _html_cells(table)
        if not rows or rows[0][0] not in kinds or not any('權重' in h for h in rows[0]):
            continue
        asset, unit = kinds[rows[0][0]]
        weight_col = next(i for i, h in enumerate(rows[0]) if '權重' in h)
        for row in rows[1:]:
            if len(row) <= weight_col or not row[1] or re.match(r'(合計|總計|小計)', row[0] + row[1]):
                continue
            weight = number(row[weight_col])
            if weight is None:
                raise ValueError('missing official weight')
            item = {'code': row[0], 'name': row[1], 'weight_pct': weight, 'shares': number(row[2]),
                    'quantity_unit': unit, 'asset_type': asset}
            (derivatives if asset == 'futures' else positions).append(item)
    if not positions or len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    return {'code': code, 'as_of': as_of, 'effective_date': date_iso(pcf.group(1).replace('/', '-')) if pcf else None,
            'units': grab('已發行受益權單位總數'), 'aum_twd': grab('基金淨資產價值'), 'nav': grab('每受益權單位淨資產價值'),
            'holdings': positions, 'derivatives': derivatives, 'source': source, 'fetched_at': now_iso(),
            'scope': '官方申購買回清單現貨部位；期貨另列；現金未列入本表'}


def kgi_pair(code: str) -> tuple[dict, dict | None]:
    fund = KGI.get(code) or PASSIVE_KGI[code]
    def fetch(day: str | None) -> dict:
        body = urllib.parse.urlencode({'fundID': fund, **({'queryDate': day} if day else {})}).encode()
        request = urllib.request.Request(KGI_URL, data=body, method='POST', headers={
            'User-Agent': 'ETFResearch/1.0', 'Content-Type': 'application/x-www-form-urlencoded'})
        with urllib.request.urlopen(request, timeout=15) as response:
            page = response.read(MAX_BYTES + 1).decode('utf-8', 'replace')
        return parse_kgi(page, code, f'{KGI_URL} (fundID={fund}, queryDate={day or "latest"})')
    current = fetch(None)
    day = datetime.fromisoformat(current['effective_date'] or current['as_of'])
    for _ in range(6):
        day -= timedelta(days=1)
        if day.weekday() >= 5:
            continue
        try:
            previous = fetch(f'{day:%Y/%m/%d}')
            if previous['as_of'] < current['as_of']:
                return current, previous
        except Exception:
            continue
    return current, None


def parse_allianz(raw: dict, code: str, source: str) -> dict:
    entries = (raw or {}).get('Entries') or {}
    if raw.get('StatusCode') != 0 or entries.get('CSecuritiesCode') != code:
        raise ValueError('invalid issuer product')
    as_of, effective = (date_iso(str(entries.get(k) or '')[:10]) for k in ('CNavDt', 'CPcfdate'))
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('invalid issuer date')
    kinds = [('股票', 'stock'), ('債券', 'bond'), ('期貨', 'futures'), ('基金', 'fund'), ('ETF', 'fund')]
    positions, derivatives = [], []
    for table in entries.get('DynamicTableData') or []:
        asset = next((a for prefix, a in kinds if str(table.get('TableTitle') or '').startswith(prefix)), None)
        names = [c.get('Name') or '' for c in table.get('Columns') or []]
        idx = lambda *keys: next((i for i, n in enumerate(names) if any(k in n for k in keys)), None)
        code_i, name_i, qty_i, weight_i = idx('代號'), idx('名稱'), idx('股數', '口數', '面額', '單位數'), idx('權重')
        if asset is None or None in (code_i, name_i, weight_i):
            continue
        unit = names[qty_i] if qty_i is not None else ''
        for row in table.get('Rows') or []:
            weight = number(str(row[weight_i]).replace('%', ''))
            if weight is None:
                raise ValueError('missing official weight')
            item = {'code': str(row[code_i]).strip(), 'name': str(row[name_i]), 'weight_pct': weight,
                    'shares': number(row[qty_i]) if qty_i is not None else None, 'quantity_unit': unit, 'asset_type': asset}
            (derivatives if asset == 'futures' else positions).append(item)
    if not positions or len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    return {'code': code, 'as_of': as_of, 'effective_date': effective, 'units': number(entries.get('CAnceTotalIssues')),
            'aum_twd': number(entries.get('CAnceTotalAv')), 'nav': number(entries.get('CAnceNav')), 'holdings': positions,
            'derivatives': derivatives, 'source': source, 'fetched_at': now_iso(),
            'scope': '官方交易資訊頁現貨部位；期貨另列；現金未列入本表'}


def allianz_pair(code: str) -> tuple[dict, dict | None]:
    fund = ALLIANZ[code]
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    agent = {'User-Agent': 'ETFResearch/1.0'}
    with opener.open(urllib.request.Request(f'{ALLIANZ_API}/AntiForgery/GetAntiForgeryToken', headers=agent), timeout=15) as response:
        issued = json.loads(response.read(65536).decode('utf-8') or '{}')
    # 回應本身附 token；Cookie 名稱實測為 X-XSRF-TOKEN（瀏覽器端為 XSRF-TOKEN），兩者都當備援。
    token = issued.get('token') or next((urllib.parse.unquote(c.value) for c in jar if c.name in ('X-XSRF-TOKEN', 'XSRF-TOKEN')), None)
    if not token:
        raise ValueError('issuer anti-forgery token unavailable')
    def fetch(day: str | None) -> dict:
        body = json.dumps({'FundNo': fund, **({'Date': day} if day else {})}).encode()
        request = urllib.request.Request(f'{ALLIANZ_API}/Fund/GetFundTradeInfo', data=body, method='POST',
                                         headers={**agent, 'Content-Type': 'application/json', 'X-XSRF-TOKEN': token})
        with opener.open(request, timeout=15) as response:
            raw = json.loads(response.read(MAX_BYTES + 1).decode('utf-8'))
        return parse_allianz(raw, code, f'{ALLIANZ_API}/Fund/GetFundTradeInfo (FundNo={fund}, Date={day or "latest"})')
    current = fetch(None)
    day = datetime.fromisoformat(current['effective_date'] or current['as_of'])
    for _ in range(6):
        day -= timedelta(days=1)
        if day.weekday() >= 5:
            continue
        try:
            previous = fetch(day.date().isoformat())
            if previous['as_of'] < current['as_of']:
                return current, previous
        except Exception:
            continue
    return current, None


def _checked(positions: list[dict]) -> list[dict]:
    if not positions or len({p['code'] for p in positions}) != len(positions) or any(p['weight_pct'] < 0 or p['weight_pct'] > 100 for p in positions) or sum(p['weight_pct'] for p in positions) > 102:
        raise ValueError('invalid issuer holdings')
    return positions


def _previous_by_date(fetch, current: dict, fmt: str, use_effective: bool = True) -> dict | None:
    """往前找前一期：以 PCF 生效日（或持股日）逐日回推，跳過週末，找到持股日較早的一份即停。"""
    day = datetime.fromisoformat((current.get('effective_date') if use_effective else None) or current['as_of'])
    for _ in range(6):
        day -= timedelta(days=1)
        if day.weekday() >= 5:
            continue
        try:
            previous = fetch(day.strftime(fmt))
            if previous['as_of'] < current['as_of']:
                return previous
        except Exception:
            continue
    return None


def _post_form(url: str, fields: dict, opener=None) -> str:
    request = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method='POST', headers={
        'User-Agent': 'Mozilla/5.0 ETFResearch/1.0', 'Content-Type': 'application/x-www-form-urlencoded'})
    with (opener or urllib.request.build_opener()).open(request, timeout=15) as response:
        return response.read(MAX_BYTES + 1).decode('utf-8', 'replace')


def _text(page: str) -> str:
    import html as _html
    return re.sub(r'\s+', ' ', _html.unescape(re.sub(r'<[^>]+>', ' ', page)))


def _table_positions(page: str, kinds: dict) -> tuple[list[dict], list[dict]]:
    """HTML 表格 → 部位。kinds = {表頭第一欄: (asset_type, 數量欄名)}；跳過合計列。"""
    import html as _html
    positions, derivatives = [], []
    for table in re.findall(r'<table[^>]*>(.*?)</table>', page, re.S):
        rows = [[_html.unescape(c).strip() for c in r] for r in _html_cells(table)]
        if len(rows) < 2 or rows[0][0] not in kinds or len(rows[0]) < 3 or rows[0][1] not in ('股票名稱', '證券名稱', '名稱', '期貨名稱'):
            continue
        weight_col = next((i for i, h in enumerate(rows[0]) if '權重' in h), None)
        if weight_col is None:
            continue
        asset, unit = kinds[rows[0][0]]
        qty_col = next((i for i, h in enumerate(rows[0]) if h in ('股數', '口數', '面額', '單位數')), None)
        for row in rows[1:]:
            if len(row) <= weight_col or re.search(r'(合計|總計|小計)', ''.join(row[:2])):
                continue
            weight = number(row[weight_col])
            if weight is None:
                raise ValueError('missing official weight')
            item = {'code': re.sub(r'\s+TT$', '', row[0]), 'name': row[1], 'weight_pct': weight,
                    'shares': number(row[qty_col]) if qty_col is not None else None, 'quantity_unit': unit, 'asset_type': asset}
            (derivatives if asset == 'futures' else positions).append(item)
    return positions, derivatives


def _grab(text: str, label: str):
    match = re.search(re.escape(label) + r'[^0-9\-(]{0,20}\(?([0-9,.\-]+)', text)
    return number(match.group(1)) if match else None


# ---------- 兆豐（ASP.NET postback；查詢日期 = PCF 公告日） ----------
def parse_mega(page: str, code: str, source: str) -> dict:
    text = _text(page)
    if f'股票代號：{code}' not in text:
        raise ValueError('invalid issuer product')
    held = re.search(r'(20\d\d/\d\d/\d\d)\s*每基數實際申購總價金', text)
    pcf = re.search(r'(20\d\d/\d\d/\d\d)\s*\S*\s*申購買回清單公告', text)
    as_of = date_iso(held.group(1).replace('/', '-')) if held else None
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('missing issuer date')
    positions, derivatives = _table_positions(page, {'股票代號': ('stock', '股數'), '期貨代號': ('futures', '口數')})
    return {'code': code, 'as_of': as_of, 'effective_date': date_iso(pcf.group(1).replace('/', '-')) if pcf else None,
            'units': _grab(text, '已發行受益權單位總數'), 'aum_twd': _grab(text, '基金淨資產價值(元)'),
            'nav': _grab(text, '每受益權單位淨資產價值(元)'), 'holdings': _checked(positions), 'derivatives': derivatives,
            'source': source, 'fetched_at': now_iso(), 'scope': '官方申購買回清單現貨部位；期貨另列；現金未列入本表'}


def mega_pair(code: str) -> tuple[dict, dict | None]:
    fund = MEGA[code]
    def fetch(day: str) -> dict:
        import html as _html
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        with opener.open(urllib.request.Request(MEGA_URL, headers={'User-Agent': 'Mozilla/5.0 ETFResearch/1.0'}), timeout=15) as response:
            first = response.read(MAX_BYTES + 1).decode('utf-8', 'replace')
        form = {m.group(1): _html.unescape(m.group(2)) for m in re.finditer(r'<input[^>]*name="(__[A-Z]+)"[^>]*value="([^"]*)"', first)}
        form.update({'ctl00$ContentPlaceHolder1$category_id': '', 'ctl00$ContentPlaceHolder1$fund_id': fund,
                     'ctl00$ContentPlaceHolder1$qdt': day, 'ctl00$ContentPlaceHolder1$button1': '查詢'})
        return parse_mega(_post_form(MEGA_URL, form, opener), code, f'{MEGA_URL} (fund_id={fund}, qdt={day or "latest"})')
    current = fetch('')
    return current, _previous_by_date(fetch, current, '%Y/%m/%d')


# ---------- 第一金（WebAPI JSON；pStrDate = PCF 公告日，sdate = 持股日） ----------
def parse_fsitc(meta_rows: list, holding_rows: list, code: str, fund: str, source: str) -> dict:
    if not holding_rows or any(str(r.get('fundid')) != fund for r in holding_rows):
        raise ValueError('invalid issuer product')
    as_of = date_iso(str(holding_rows[0].get('sdate') or ''))
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('invalid issuer date')
    meta = {str(r.get('A') or ''): r.get('B') for r in meta_rows or []}
    pick = lambda prefix: next((number(re.sub(r'[A-Z$ ]', '', str(v))) for k, v in meta.items() if k.startswith(prefix)), None)  # noqa: E731
    positions = []
    for row in holding_rows:
        if str(row.get('group')) != '1':        # 1 = 股票；4 = 現金、5 = 資產配置摘要
            continue
        weight = number(row.get('C'))
        if weight is None:
            raise ValueError('missing official weight')
        positions.append({'code': str(row.get('A') or '').strip(), 'name': str(row.get('B') or ''), 'weight_pct': weight,
                          'shares': number(row.get('D')), 'quantity_unit': '股數', 'asset_type': 'stock'})
    return {'code': code, 'as_of': as_of, 'effective_date': date_iso(str((meta_rows or [{}])[0].get('sdate') or '')),
            'units': pick('已發行受益權單位總數'), 'aum_twd': pick('基金淨資產價值'), 'nav': pick('每受益權單位淨資產價值'),
            'holdings': _checked(positions), 'derivatives': [], 'source': source, 'fetched_at': now_iso(),
            'scope': '官方申購買回清單股票部位；現金未列入本表'}


def fsitc_pair(code: str) -> tuple[dict, dict | None]:
    fund = FSITC[code]
    def call(name: str, day: str) -> list:
        raw = json.loads(read_public(f'{FSITC_API}/{name}', {'pStrFundID': fund, 'pStrDate': day})).get('d')
        return json.loads(raw) if raw else []
    def fetch(day: str) -> dict:
        return parse_fsitc(call('Get_BuySellA', day), call('Get_hd', day), code, fund,
                           f'{FSITC_API}/Get_hd (pStrFundID={fund}, pStrDate={day or "latest"})')
    current = fetch('')
    return current, _previous_by_date(fetch, current, '%Y-%m-%d')


# ---------- 永豐（表單 POST；hDate = PCF 公告日） ----------
def parse_sinopac(page: str, code: str, source: str) -> dict:
    text = _text(page)
    head = re.search(r'證[劵券]代碼：' + re.escape(code) + r'）\s*(20\d\d/\d\d/\d\d)', text)
    held = re.search(r'(20\d\d/\d\d/\d\d)\s*基金淨資產價值', text)
    if not head:
        raise ValueError('invalid issuer product')
    as_of = date_iso(held.group(1).replace('/', '-')) if held else None
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('missing issuer date')
    positions, derivatives = _table_positions(page, {'證券代碼': ('stock', '股數'), '期貨代碼': ('futures', '口數')})
    return {'code': code, 'as_of': as_of, 'effective_date': date_iso(head.group(1).replace('/', '-')),
            'units': _grab(text, '已發行受益權單位總數'), 'aum_twd': _grab(text, '基金淨資產價值(元)'),
            'nav': _grab(text, '每受益權單位淨資產價值(元)'), 'holdings': _checked(positions), 'derivatives': derivatives,
            'source': source, 'fetched_at': now_iso(), 'scope': '官方現金申購買回清單現貨部位；期貨另列；現金未列入本表'}


def sinopac_pair(code: str) -> tuple[dict, dict | None]:
    def fetch(day: str) -> dict:
        return parse_sinopac(_post_form(SINOPAC_URL, {'fundId': code, 'hDate': day, 'op': ''}), code,
                             f'{SINOPAC_URL} (fundId={code}, hDate={day or "latest"})')
    current = fetch('')
    return current, _previous_by_date(fetch, current, '%Y-%m-%d')


# ---------- 台新（GET；DataDate = PCF 公告日；台股代號帶 " TT"） ----------
def parse_taishin(page: str, code: str, source: str) -> dict:
    text = _text(page)
    if f'({code})' not in text:
        raise ValueError('invalid issuer product')
    held = re.search(r'(20\d\d/\d\d/\d\d)\s*每基數實際申購總價金', text)
    as_of = date_iso(held.group(1).replace('/', '-')) if held else None
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('missing issuer date')
    pcf = re.search(r'id="PUB_DATE"[^>]*value="(20\d\d-\d\d-\d\d)"', page)
    positions, derivatives = _table_positions(page, {'代號': ('stock', '股數'), '期貨代號': ('futures', '口數')})
    return {'code': code, 'as_of': as_of, 'effective_date': date_iso(pcf.group(1)) if pcf else None,
            'units': _grab(text, '已發行受益權單位總數'), 'aum_twd': _grab(text, '基金淨資產價值(元)'),
            'nav': _grab(text, '每受益權單位淨資產價值(元)'), 'holdings': _checked(positions), 'derivatives': derivatives,
            'source': source, 'fetched_at': now_iso(), 'scope': '官方申購買回清單現貨部位；期貨另列；現金未列入本表'}


def taishin_pair(code: str) -> tuple[dict, dict | None]:
    def fetch(day: str) -> dict:
        url = f'{TAISHIN_URL}/{code}?FundType=&DataDate={day}'
        return parse_taishin(read_public(url).decode('utf-8', 'replace'), code, url)
    current = fetch('')
    # 公告日不一定寫在頁面上：以持股日的次一個平日為起點回推。
    if not current.get('effective_date'):
        nxt = datetime.fromisoformat(current['as_of']) + timedelta(days=1)
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
        current['effective_date'] = nxt.date().isoformat()
    return current, _previous_by_date(fetch, current, '%Y-%m-%d')


# ---------- 摩根（product-data JSON，只有最新一期；前一期取自存檔） ----------
def parse_jpm(raw: dict, code: str, cusip: str) -> dict:
    holdings = ((raw or {}).get('fundData') or {}).get('holdings') or {}
    equity = holdings.get('pcfEquityHoldings') or {}
    as_of = date_iso(equity.get('effectiveDate'))
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('invalid issuer date')
    positions, derivatives = [], []
    for key, asset, unit in (('pcfEquityHoldings', 'stock', '股數'), ('pcfBondHoldings', 'bond', '面額'),
                             ('pcfFutureHoldings', 'futures', '口數'), ('pcfOptionsHoldings', 'futures', '口數')):
        for item in (holdings.get(key) or {}).get('data') or []:
            weight = number(item.get('marketValuePercent'))
            if weight is None:
                raise ValueError('missing official weight')
            row = {'code': str(item.get('securityTicker') or item.get('securityIsin') or '').strip(),
                   'name': str(item.get('securityDescription') or ''), 'weight_pct': weight,
                   'shares': number(item.get('shares')), 'quantity_unit': unit, 'asset_type': asset}
            (derivatives if asset == 'futures' else positions).append(row)
    total = sum(number(i.get('marketValue')) or 0 for k in ('pcfEquityHoldings', 'pcfBondHoldings', 'pcfCashHoldings', 'pcfFutureHoldings', 'pcfOptionsHoldings')
                for i in (holdings.get(k) or {}).get('data') or [])
    return {'code': code, 'as_of': as_of, 'effective_date': None, 'units': None, 'aum_twd': round(total) if total else None,
            'nav': None, 'holdings': _checked(positions), 'derivatives': derivatives,
            'source': f'{JPM_URL}?cusip={cusip}', 'fetched_at': now_iso(),
            'scope': '官方申購買回清單（市值占比）現貨部位；期貨與選擇權另列；現金未列入本表'}


def jpm_pair(code: str) -> tuple[dict, dict | None]:
    cusip = JPM[code]
    url = f'{JPM_URL}?cusip={cusip}&country=tw&role=twetf&language=zh&userLoggedIn=false'
    current = parse_jpm(json.loads(read_public(url)), code, cusip)
    stored = stored_pair(code) or {}
    for candidate in (stored.get('current'), stored.get('previous')):
        if candidate and candidate.get('as_of') and candidate['as_of'] < current['as_of']:
            return current, candidate
    return current, None


# ---------- 貝萊德（持股 CSV；asOfDate = 持股日；債券以 代號＋到期日＋票息 區分） ----------
def parse_blackrock(body: bytes, code: str, source: str) -> dict:
    import csv as _csv
    lines = body.decode('utf-8-sig', 'replace').splitlines()
    head = re.search(r'(\d{4})年(\d{1,2})月(\d{1,2})日', lines[0] if lines else '')
    as_of = datetime(*map(int, head.groups())).date().isoformat() if head else None
    if not as_of or as_of > datetime.now(TAIPEI).date().isoformat():
        raise ValueError('invalid issuer date')
    start = next((i for i, line in enumerate(lines) if line.startswith('Ticker,')), None)
    if start is None:
        raise ValueError('invalid issuer holdings')
    positions, derivatives, seen = [], [], set()
    for row in _csv.DictReader(lines[start:]):
        cls = row.get('Asset Class') or ''
        weight = number(row.get('Weight (%)'))
        if weight is None or not row.get('Ticker'):
            continue
        if cls in ('Futures', 'Other Derivatives'):
            derivatives.append({'code': row['Ticker'], 'name': row.get('Name') or '', 'weight_pct': weight,
                                'shares': number(row.get('Shares')), 'quantity_unit': '口數', 'asset_type': 'futures'})
            continue
        if cls not in ('Fixed Income', 'Equity'):
            continue                                  # 現金、保證金不列入
        key = row['Ticker'] if row.get('Maturity') in (None, '', '-') else f"{row['Ticker']} {row['Maturity']} {row.get('Coupon (%)') or ''}%".strip()
        while key in seen:
            key += '*'
        seen.add(key)
        positions.append({'code': key, 'name': row.get('Name') or '', 'weight_pct': weight, 'shares': number(row.get('Par Value')),
                          'quantity_unit': '面額' if row.get('Sector') != 'ETF(指數股票型基金)' else '股數',
                          'asset_type': 'fund' if row.get('Sector') == 'ETF(指數股票型基金)' else 'bond'})
    return {'code': code, 'as_of': as_of, 'effective_date': None, 'units': None, 'aum_twd': None, 'nav': None,
            'holdings': _checked(positions), 'derivatives': derivatives, 'source': source, 'fetched_at': now_iso(),
            'scope': '官方每日持股檔債券與 ETF 部位；期貨與其他衍生性商品另列；現金與保證金未列入本表'}


def blackrock_pair(code: str) -> tuple[dict, dict | None]:
    product, handler = BLACKROCK[code]
    def fetch(day: str) -> dict:
        url = (f'https://www.blackrock.com/tw/products/{product}/fund/{handler}.ajax?fileType=csv'
               f'&fileName={code}_holdings&dataType=fund' + (f'&asOfDate={day}' if day else ''))
        return parse_blackrock(read_public(url), code, url)
    current = fetch('')
    return current, _previous_by_date(fetch, current, '%Y%m%d', use_effective=False)


def compare_holdings(previous: dict | None, current: dict) -> dict:
    """Weight changes and raw shares; never infer trade notional from weights."""
    if not previous:
        return {'status': 'no_previous_snapshot', 'rows': [], 'increases_share_pct': None, 'decreases_share_pct': None, 'note': '未取得前一期完整快照，無法判定新進／出清或買賣比例。'}
    gap = (datetime.fromisoformat(current['as_of']) - datetime.fromisoformat(previous['as_of'])).days
    if gap <= 0 or gap > 7 or previous.get('scope') != current.get('scope'):
        return {'status': 'incomparable', 'rows': [], 'increases_share_pct': None, 'decreases_share_pct': None, 'note': '日期或揭露範圍不一致，不計算異動。'}
    before = {r['code']: r for r in previous['holdings']}
    after = {r['code']: r for r in current['holdings']}
    rows = []
    for code in sorted(before.keys() | after.keys()):
        old, new = before.get(code), after.get(code)
        p, n = (old or {}).get('weight_pct', 0), (new or {}).get('weight_pct', 0)
        delta = n - p if n is not None and p is not None else None
        shares_p, shares_n = (old or {}).get('shares', 0), (new or {}).get('shares', 0)
        units_p, units_n = previous.get('units'), current.get('units')
        adjusted = ((shares_n / units_n) / (shares_p / units_p) - 1) * 100 if shares_n is not None and shares_p and units_p and units_n else None
        rows.append({'code': code, 'name': (new or old)['name'], 'quantity_unit': (new or old).get('quantity_unit', '股數'), 'previous_weight_pct': p, 'weight_pct': n, 'weight_change_pp': round(delta, 5) if delta is not None else None, 'shares_change': shares_n - shares_p if shares_n is not None and shares_p is not None else None, 'quantity_per_unit_change_pct': round(adjusted, 5) if adjusted is not None else None, 'change': '新進揭露' if old is None else '不再揭露' if new is None else '持續持有'})
    increases = sum(max(r['weight_change_pp'] or 0, 0) for r in rows)
    decreases = -sum(min(r['weight_change_pp'] or 0, 0) for r in rows)
    total = increases + decreases
    return {'status': 'comparable', 'previous_as_of': previous['as_of'], 'as_of': current['as_of'], 'rows': rows, 'increases_share_pct': round(increases / total * 100, 2) if total else None, 'decreases_share_pct': round(decreases / total * 100, 2) if total else None, 'increases_pp': round(increases, 5), 'decreases_pp': round(decreases, 5), 'denominator': '現貨證券權重增加百分點合計＋減少百分點絕對值合計', 'executed_buy_ratio_pct': None, 'executed_sell_ratio_pct': None, 'note': '增加／減少權重占異動比例，不是實際買賣比例或週轉率。股數變化可能含申贖、分割及其他公司行動；官方未揭露逐筆交易，不據此宣稱經理人買賣。'}


def active_digest(top: int = 3, min_move_pp: float = 0.05) -> dict:
    """盤前摘要：已串接主動 ETF 的最新官方持股權重異動。

    投信於收盤後公告當日 PCF，開盤前看得到的就是前一交易日的配置變化。
    權重變動含股價漲跌效果，不等於經理人買賣；這裡只摘要，判讀留給人。
    """
    from concurrent.futures import ThreadPoolExecutor

    supported = {r['code']: r for r in catalog()['rows'] if r.get('active') and r.get('holdings_supported')}

    def slim(row: dict) -> dict:
        return {k: row.get(k) for k in ('code', 'name', 'weight_pct', 'previous_weight_pct', 'weight_change_pp')}

    def one(code: str) -> dict:
        base = {'code': code, 'name': supported[code].get('name')}
        try:
            data = holdings(code)
        except Exception as exc:
            return {**base, 'status': 'unavailable', 'error': type(exc).__name__}
        comparison = data.get('comparison') or {}
        rows = comparison.get('rows') or []
        # 債券型多為 ±0.01 百分點的面額／價格漂移，列出來只是雜訊。
        moved = [r for r in rows if abs(r.get('weight_change_pp') or 0) >= min_move_pp]
        return {
            **base, 'status': data.get('status'), 'as_of': data.get('as_of'),
            'freshness': data.get('freshness'), 'comparison_status': comparison.get('status'),
            'previous_as_of': comparison.get('previous_as_of'),
            'increases': [slim(r) for r in sorted((r for r in moved if r['weight_change_pp'] > 0), key=lambda r: -r['weight_change_pp'])[:top]],
            'decreases': [slim(r) for r in sorted((r for r in moved if r['weight_change_pp'] < 0), key=lambda r: r['weight_change_pp'])[:top]],
            'new': [r['name'] for r in rows if r.get('change') == '新進揭露'][:5],
            'dropped': [r['name'] for r in rows if r.get('change') == '不再揭露'][:5],
        }

    with ThreadPoolExecutor(max_workers=4) as pool:
        items = list(pool.map(one, sorted(supported)))
    return {
        'generated_at': now_iso(), 'items': items,
        'note': f'投信官方 PCF 前後兩期權重差（僅列變動 ≥ {min_move_pp} 百分點）；含股價漲跌效果，不等於實際買賣，也不是買賣建議。',
    }


def supported_issuer(code: str) -> bool:
    return any(code in group for group in (EZMONEY, FH, AB, YUANTA, CAPITAL, NOMURA, CATHAY, FUBON, KGI, ALLIANZ,
                                                 MEGA, FSITC, SINOPAC, TAISHIN, JPM, BLACKROCK))


def fetch_pair(code: str) -> tuple[dict, dict | None]:
    """依投信分派到各自的官方 PCF 讀取；回傳（本期, 前一期）。"""
    if code in FH:
        return fh_pair(code)
    if code in AB:
        return ab_pair(code)
    if code in YUANTA:
        return yuanta_pair(code)
    if code in CAPITAL:
        return capital_pair(code)
    if code in NOMURA:
        return nomura_pair(code)
    if code in CATHAY:
        return cathay_pair(code)
    if code in FUBON:
        return fubon_pair(code)
    if code in KGI:
        return kgi_pair(code)
    if code in ALLIANZ:
        return allianz_pair(code)
    for group, pair in ((MEGA, mega_pair), (FSITC, fsitc_pair), (SINOPAC, sinopac_pair), (TAISHIN, taishin_pair),
                        (JPM, jpm_pair), (BLACKROCK, blackrock_pair)):
        if code in group:
            return pair(code)
    current = ezmoney_snapshot(code)
    previous = None
    # PCF effective date follows the underlying holdings/NAV date.
    for gap in range(1, 5):
        day = datetime.fromisoformat(current['effective_date']) - timedelta(days=gap)
        if day.weekday() >= 5:
            continue
        try:
            candidate = ezmoney_snapshot(code, day.date().isoformat())
            if candidate['as_of'] < current['as_of']:
                previous = candidate
                break
        except Exception:
            continue
    return current, previous


STORED_REMOTE = 'etf/holdings/{code}.json'


def stored_pair(code: str) -> dict | None:
    """每日批次（run_etf_holdings.py，GitHub Actions）存下的官方快照。
    部分投信 API 擋國外主機（實測 2026-10-14 野村：本機 0.2 秒、Render 連線失敗），
    網站即時讀取失敗時以此為備援，並標明存檔時間。"""
    try:
        from company.model.durable_document import load_document

        doc, _ = load_document(ROOT / 'data' / 'etf' / 'holdings' / f'{code}.json', STORED_REMOTE.format(code=code))
    except Exception:
        return None
    return doc if doc and doc.get('current') else None


def _summarise(current: dict, previous: dict | None, status: str, **extra) -> dict:
    age = (datetime.now(TAIPEI).date() - datetime.fromisoformat(current['as_of']).date()).days
    return {**current, 'status': status, 'age_days': age, 'freshness': 'recent' if 0 <= age <= 4 else 'stale',
            'comparison': compare_holdings(previous, current), **extra,
            'top10_weight_pct': round(sum(s['weight_pct'] or 0 for s in sorted(current['holdings'], key=lambda s: s['weight_pct'] or 0, reverse=True)[:10]), 2)}


def holdings(code: str) -> dict:
    allowed = {r['code']: r for r in catalog()['rows']}
    if code not in allowed or not allowed[code]['active']:
        raise ValueError('只接受已收錄的主動式ETF')
    if not supported_issuer(code):
        return {'code': code, 'status': 'not_connected', 'source': allowed[code]['official_url'], 'holdings': [], 'note': '此投信官方持股資料尚未串接；請前往官方商品頁查詢，不以其他基金成分代填。'}
    def load():
        token = _DEADLINE.set(time.monotonic() + 35)
        try:
            current, previous = fetch_pair(code)
            return _summarise(current, previous, 'official_snapshot')
        except Exception as exc:
            stored = stored_pair(code)
            if stored:
                return _summarise(stored['current'], stored.get('previous'), 'stored_official', error=type(exc).__name__,
                                  stored_at=stored.get('saved_at'),
                                  note='網站即時讀取投信失敗，顯示每日批次存下的官方快照；請注意資料日期。')
            baseline_path = ROOT / 'web/etf-holdings.json'
            if baseline_path.exists():
                baseline = json.loads(baseline_path.read_text(encoding='utf8')).get(code)
                if baseline:
                    return _summarise(baseline['current'], baseline.get('previous'), 'baseline_official', error=type(exc).__name__,
                                      note='官方即時讀取失敗，顯示已核對的官方快照；請注意資料日期。')
            return {'code': code, 'status': 'unavailable', 'holdings': [], 'note': '官方持股讀取失敗；無有效快照，不推測補值。', 'error': type(exc).__name__}
        finally:
            _DEADLINE.reset(token)
    return cached('holdings:' + code, 1800, load)


# ---- 持股透視（被動式 ETF 官方成分股）----
# 使用者持有市值型／高股息 ETF 時，用投信官方 PCF 權重把 ETF 拆回成分股，
# 算出「透過幾檔 ETF 加總後」實際持有多少台積電等個股。只收錄已核對過的投信 API。
LOOKTHROUGH = {'0050': 'yuanta', '0056': 'yuanta', '00713': 'yuanta', '006208': 'fubon', '009816': 'kgi'}


def passive_pair(code: str) -> tuple[dict, dict | None]:
    issuer = LOOKTHROUGH[code]
    return (yuanta_pair if issuer == 'yuanta' else fubon_pair if issuer == 'fubon' else kgi_pair)(code)


def _lookthrough_doc(code: str, current: dict, status: str, **extra) -> dict:
    rows = [{'code': h['code'], 'name': h['name'], 'weight_pct': h['weight_pct'], 'asset_type': h['asset_type']}
            for h in current['holdings']]
    return {'code': code, 'status': status, 'as_of': current['as_of'], 'source': current['source'],
            'holdings': rows, 'weight_total_pct': round(sum(r['weight_pct'] for r in rows), 2),
            'scope': current.get('scope'), **extra}


def lookthrough(code: str) -> dict:
    if code not in LOOKTHROUGH:
        raise ValueError('此 ETF 尚未串接官方成分股')

    def load():
        token = _DEADLINE.set(time.monotonic() + 35)
        try:
            return _lookthrough_doc(code, passive_pair(code)[0], 'official_snapshot')
        except Exception as exc:  # noqa: BLE001 - 單檔讀不到就標明，不以其他基金代填
            # 元大、凱基 API 擋國外主機（Render 實測 2026-11-01 URLError），改用每日批次存下的官方快照。
            stored = stored_pair(code)
            if stored:
                return _lookthrough_doc(code, stored['current'], 'stored_official', stored_at=stored.get('saved_at'),
                                        error=type(exc).__name__)
            return {'code': code, 'status': 'unavailable', 'holdings': [], 'error': type(exc).__name__}
        finally:
            _DEADLINE.reset(token)
    result = cached('lookthrough:' + code, 12 * 3600, load)
    if result['status'] != 'official_snapshot':
        with _LOCK:
            _CACHE.pop('lookthrough:' + code, None)  # 失敗不快取，下次重試
    return result
