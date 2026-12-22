function tenPeriodMA(closes) {
  return closes.map((_,i) => {
    if (i < 9) return null;
    const window = closes.slice(i-9,i+1);
    return window.every(Number.isFinite) ? +(window.reduce((a,b)=>a+b,0)/10).toFixed(4) : null;
  });
}

// 純計算，日週各用自己的高低價。只看圖上可見期間，保留部分回補後的剩餘區間。
function openGaps(s) {
  let gaps = [], filled = [];
  for (let i = 1; i < s.date.length; i++) {
    const h = s.high[i], l = s.low[i], ph = s.high[i-1], pl = s.low[i-1];
    if (![h,l,ph,pl].every(Number.isFinite)) return null;
    filled = [];
    gaps = gaps.filter(g => {
      if (g.up) g.hi = Math.min(g.hi, l);
      else g.lo = Math.max(g.lo, h);
      if (g.lo < g.hi) return true;
      filled.push(g);
      return false;
    });
    if (l > ph || h < pl) gaps.push({up:l > ph, date:s.date[i], lo:l > ph ? ph : h, hi:l > ph ? l : pl});
  }
  return {support:gaps.filter(g=>g.up).at(-1), resistance:gaps.filter(g=>!g.up).at(-1), filled};
}

function technicalFrame(s) {
  if (!s?.date || s.date.length < 2) return {text:"資料不足"};
  if (!s.ma10) s = {...s, ma10:tenPeriodMA(s.close)};
  const last = key => s[key]?.at(-1);
  const cross = (a,b) => {
    const [x,y,u,v] = [s[a]?.at(-2),last(a),s[b]?.at(-2),last(b)];
    if (![x,y,u,v].every(Number.isFinite)) return null;
    return x <= u && y > v ? 1 : x >= u && y < v ? -1 : 0;
  };
  const kd = cross("k","d"), ma = cross("ma5","ma20"), macd = cross("dif","dea");
  const c = last("close"), m = last("ma20"), fast = last("ma5");
  const dir = (v,a,b) => v === null ? "不足" : v ? (v > 0 ? "黃金交叉" : "死亡交叉")
    : last(a) > last(b) ? "偏多" : last(a) < last(b) ? "偏空" : "持平";
  const mid = last("ma10");
  const fmt = n => Number.isFinite(n) ? Math.round((n+Number.EPSILON)*100)/100 : "—";
  const gaps = openGaps(s);
  const lines = [`收 ${fmt(c)}，MA5 / 10 / 20 / 60 為 ${fmt(fast)} / ${fmt(mid)} / ${fmt(m)} / ${fmt(last("ma60"))}`,
    `5/20 ${dir(ma,"ma5","ma20")}，KD ${dir(kd,"k","d")}（${fmt(last("k"))}/${fmt(last("d"))}），MACD ${dir(macd,"dif","dea")}`];
  const vols = s.volume?.slice(-6,-1) || [];
  const ratio = vols.length === 5 && vols.every(v=>Number.isFinite(v) && v>0) && Number.isFinite(last("volume"))
    ? last("volume") * 5 / vols.reduce((a,b)=>a+b) : null;
  if (ratio === null) lines.push("量能資料不足");
  if (ratio !== null) lines.push(`量為前五期均量 ${fmt(ratio)} 倍`);
  if (!gaps) lines.push("缺口資料不足");
  else {
    for (const g of [gaps.support,gaps.resistance].filter(Boolean))
      lines.push(`${g.date} 向${g.up?"上":"下"}缺口未補 ${fmt(g.lo)}–${fmt(g.hi)}`);
    if (!gaps.support && !gaps.resistance) lines.push("圖內無未補缺口");
    for (const g of gaps.filled) lines.push(`本期補完 ${g.date} 向${g.up?"上":"下"}缺口`);
  }
  const recentGap = !!gaps?.resistance && s.date.slice(-20).includes(gaps.resistance.date);
  const prior = s.low.slice(-21,-1);
  const floor = prior.length === 20 && prior.every(Number.isFinite) ? Math.min(...prior) : null;
  if (floor !== null) lines.push(`前 20 期低點 ${fmt(floor)}${last("low") < floor ? (c < floor ? "（收破）" : "（跌破後收回）") : ""}`);
  return {text:lines.join("；"), mid, recentGap, floor, support:gaps?.support, broke:floor !== null && c < floor,
    regained:cross("close","ma10")===1 || cross("close","ma5")===1 || gaps?.filled.some(g=>!g.up),
    lostShort:cross("close","ma10")===-1 && c<fast, kd, ma, macd, ratio, c, m, fast,
    lost:cross("close","ma20") === -1, recovered:cross("close","ma20") === 1,
    gapDown:gaps?.resistance?.date === last("date"), lostGap:gaps?.filled.some(g=>g.up),
    bullish:last("k") > last("d"), weak:last("k") < last("d") && c < m,
    ready:!!gaps && [kd,ma,macd,c,m,fast,mid].every(Number.isFinite)};
}

function technicalAlert(chart, context, today) {
  const d = technicalFrame(chart.daily), w = technicalFrame(chart.weekly);
  const [code,board] = chart.symbol.split(".");
  const {fx,market} = context || {}, stock = context?.[board], net = stock?.shares?.[code];
  const signed = n => (n>0?"+":"") + n.toLocaleString("zh-TW",{maximumFractionDigits:3});
  const same = [fx,market,stock].every(v=>v?.date === chart.as_of);
  const known = same && [fx?.rate,fx?.previous,fx?.base,market?.net,net].every(Number.isFinite);
  const pressure = known && fx.rate > fx.previous && market.net < 0;
  const flow = [
    fx ? `${fx.date} 美元兌台幣 ${fx.rate.toFixed(3)}，台幣${fx.rate>fx.previous?"貶":fx.rate<fx.previous?"升":"平"}，美元五期變動 ${signed((fx.rate/fx.base-1)*100)}%` : "匯率缺資料",
    Number.isFinite(market?.net) ? `${market.date} 上市外資 ${signed(market.net/1e8)} 億` : "上市外資待公布",
    Number.isFinite(net) ? `${stock.date} 個股外資 ${signed(net/1000)} 張` : "個股外資待確認",
    !known ? "資料不足或日期不齊，不合併判讀" : pressure ? "台幣貶、上市外資賣超，降低追價意願" : ""
  ].filter(Boolean).join("；");
  const risk = d.broke || d.lostShort || d.kd === -1 || d.ma === -1 || d.lost || d.gapDown || d.lostGap;
  const rebound = d.regained || d.kd === 1 || d.ma === 1 || d.recovered;
  let title = "觀察｜等待新的交叉或突破";
  if (!d.ready) title = "資料不足";
  // weak（月線下方且 K<D）是紅燈狀態：標題也列風險，免得「轉強」與紅燈並存；它不是新事件，不觸發通知。
  else if (risk || d.weak) title = "風險檢查｜" + [d.broke && "收破前20日低點",d.lostShort && "跌破十日線且低於五日線",d.lost && "跌破月線",d.gapDown && "跳空下跌",d.lostGap && "上升缺口補完",d.kd===-1 && "KD 死叉",d.ma===-1 && "均線死叉",d.weak && "月線下方且 K 低於 D"].filter(Boolean).join("、");
  else if (rebound) {
    const confirmed = !d.recentGap && d.c>Math.max(d.m,d.mid,d.fast) && d.bullish && d.ratio>=1 && d.macd!==-1 &&
      w.ready && w.c>w.m && !w.weak && w.kd!==-1 && known && net>0 && !pressure;
    title = confirmed ? "進場觀察｜量價與個股外資支持，仍須通過原選股條件" : "轉強待確認｜核對均線、量能、週線與外資";
  } else if (d.c <= d.fast) title = "觀察｜等待收盤站上五日線";
  if (d.ready) {
    const checks = [d.recentGap && "補近20日空方缺口", !d.bullish && "KD 金叉",
      d.c<=d.fast && "站上五日線", d.c<=d.mid && "站上十日線", d.c<=d.m && "站上月線",
      w.ready && w.c<=w.m && "站上20週線", known && net<0 && "個股外資轉買"];
    if (checks.some(Boolean)) d.text += "。待確認：" + checks.filter(Boolean).join("、");
  }
  if (d.ready && w.kd) title += w.kd > 0 ? " · 週 KD 暫金叉" : " · 週 KD 暫死叉";
  if (chart.trade_confirmed===false) title="無最新成交｜等候實際成交價";
  else if (chart.as_of !== today) title = "歷史資料｜" + chart.as_of;
  else if (chart.last_bar_partial) title = "盤中暫定｜" + (risk || d.weak ? "可能轉弱" : rebound ? "可能轉強" : "等待收盤");
  return {title,flow,day:d.text,week:w.text,risk,rebound,pressure,known,net};
}


function fundamentalLight(item, valid) {
  const assessment = item?.fundamental_assessment;
  const why = assessment?.reasons?.[0];
  if (item?.is_etf) return ["na","ETF 不看個股財報，依配置與折溢價評估"];
  if (valid && item && !item.fundamental_assessment) return ["gray","不在每日評估池，沒有財報判定"];
  // 近四季合計虧損時現金轉換率無法計算，舊版因此顯示「資料不足」；虧損本身就是明確結論。
  if (valid && Number.isFinite(item?.roe_ttm) && item.roe_ttm < 0)
    return ["red",`近四季合計虧損（ROE ${item.roe_ttm.toFixed(1)}%）`];
  if (!valid || !item || !assessment || assessment.status === "insufficient" ||
      item.fundamentals_complete !== true || item.quality_missing?.length)
    return ["gray",!valid ? "評估日期未更新" : !item ? "不在每日評估池，沒有財報判定" :
      "財報資料未補齊" + (item.quality_missing?.length ? `：${item.quality_missing[0]}` : "")];
  if (assessment.status === "thesis_review" || item.quality_pass === false)
    return ["red",why || "未通過品質篩選，複核持有理由"];
  if (assessment.status === "pause_new") return ["red",why || "基本面警示，暫緩新增"];
  if (assessment.status === "observe" || item.quality_tier === "B" || assessment.allow_new === false)
    return ["yellow",why || "品質或財務趨勢待確認"];
  if (assessment.status !== "clear" || item.quality_pass !== true) return ["gray","缺少品質判定"];
  const roe = Number.isFinite(item.roe_ttm) ? `，近四季 ROE ${item.roe_ttm.toFixed(1)}%` : "";
  return ["green","品質通過"+roe];
}

function technicalLight(chart,valid) {
  if (!valid || !chart || chart.trade_confirmed===false) return ["gray","缺少有效交易日行情"];
  const d = technicalFrame(chart.daily), w = technicalFrame(chart.weekly);
  if (!d.ready) return ["gray","日線資料不足"];
  // 紅燈只留結構性跌破。2017–2026 母池回測（docs/lights_backtest_20261223.md）：KD 死叉、跌破十日線、
  // 向下跳空、補完向上缺口這些單日訊號之後的平均表現並不差，改列黃燈提醒。
  const reasons = [d.broke && "跌破前20日低點",d.lost && "跌破月線",d.ma===-1 && "均線死叉",
    d.weak && "月線下方且 K 低於 D"];
  if (reasons.some(Boolean)) return ["red",reasons.filter(Boolean).join("、")];
  if (!w.ready || d.ratio == null) return ["gray","週線或成交量不足"];
  const checks = [d.gapDown && "向下跳空",d.lostGap && "向上缺口補完",d.lostShort && "跌破十日線",
    d.kd===-1 && "KD 死叉",d.recentGap && !d.gapDown && "空方缺口未補",d.c<=Math.max(d.fast,d.mid,d.m) && "未站穩短均線",
    !d.bullish && d.kd!==-1 && "KD 待轉強",d.macd===-1 && "MACD 死叉",d.ratio<1 && "量低於前五日均量",
    (w.c<=w.m || w.kd===-1) && "週線待確認"];
  return checks.some(Boolean) ? ["yellow",checks.filter(Boolean).join("、")] :
    ["green","站上5、10、20日及20週線，KD、量能支持"];
}

const signalColors = {green:"綠燈",yellow:"黃燈",red:"紅燈",gray:"灰燈",na:"不適用"};
function stockLights(item,state,chart,today) {
  const valid = state?.freshness?.status === "current" && state.market_data_complete !== false;
  const current = !!chart?.as_of && (chart.as_of === today ||
    (valid && chart.as_of === state.as_of && chart.as_of < today));
  const fundamental = fundamentalLight(item, valid && item?.as_of === state?.as_of);
  const technical = technicalLight(chart,current);
  const [f,t] = [fundamental[0],technical[0]];
  const advice = f==="red" ? "先複核財務風險，暫緩加碼" :
    t==="red" ? "技術轉弱，檢查防守價位" :
    t==="gray" || (f==="gray" && !item?.is_etf) ? "資料不足，暫不合併判斷" :
    item?.is_etf ? "依 ETF 原定策略評估" :
    f==="green" && t==="green" ? "列入觀察，另核對估值與籌碼" :
    f==="yellow" ? "先釐清財報警示" : "等待技術面確認";
  return {fundamental,technical,advice,plan:positionPlan(item,valid && item?.as_of===state?.as_of,technical,current ? chart : null)};
}

// 白話建議：買不買由價值引擎的正式判定決定，技術面只影響「現在動手還是再等」；籌碼不參與。
// 價位都是圖上算得出來的事實（均線、前低、缺口），不是預測。
function positionPlan(item,valid,technical,chart) {
  const d = chart ? technicalFrame(chart.daily) : {}, color = technical[0];
  const num = n => String(Math.round((n+Number.EPSILON)*100)/100);
  const decision = valid ? item?.decision || "" : "";
  const buy = item?.is_etf ? "依原定的定期定額，不因燈號加減碼。"
    : !valid || !item?.fundamental_assessment ? "沒有當日正式評估，不列為買進候選。"
    : decision === "可分批研究" ? (color==="red" ? "正式判定為可分批研究，但技術面轉弱：先等，不急著進場。"
      : color==="gray" ? "正式判定為可分批研究，行情資料不足，先不動手。" : "正式判定為可分批研究：可開始研究，分批而不是一次買。")
    : `正式判定為「${decision || "—"}」，不列為買進候選。`;
  const hold = item?.is_etf ? "看目標配置比重，短線燈號僅供參考。"
    : color==="red" ? "先不加碼，回頭檢查當初買進的理由；是否減碼看「我的持股」的建議。"
    : color==="gray" ? "行情資料不足，先看「我的持股」的建議。"
    : d.ready && d.c < d.m ? `還在月線 ${num(d.m)} 之下，站回前先不加碼；是否減碼看「我的持股」的建議。`
    : "技術面沒有結構性跌破；是否加減碼看「我的持股」的建議。";
  const levels = [], c = d.c;
  const add = (label,value) => { if (Number.isFinite(value) && value>0) levels.push([label,value]); };
  if (d.ready) {
    add("月線（20日均）",d.m); add("前20日低點",d.floor);
    if (d.support) add(`${d.support.date} 向上缺口下緣`,d.support.lo);
  }
  const below = levels.filter(([,v])=>v<=c).sort((a,b)=>b[1]-a[1]);
  const watch = !d.ready ? "" : below.length ? `往下先看：${below.map(([k,v])=>`${k} ${num(v)}`).join("、")}${c<d.m ? `；往上先看：站回月線 ${num(d.m)}` : ""}`
    : `已低於月線與前低；站回月線 ${num(d.m)} 前視為偏弱`;
  return {buy,hold,watch};
}

function evaluationDecisionKind(cur) {
  if (!cur) return null;
  const action = String(cur.action || "").toLowerCase();
  const decision = String(cur.decision || "");
  if (action.includes("avoid") || cur.quality_pass === false || /排除|賣出檢查|未過品質篩/.test(decision)) return "avoid";
  if (/等待|高檔|高風險|資料不足/.test(decision)) return "watch";
  if (action.includes("hold")) return "hold";
  if (action.includes("accumulate") || action.includes("buy_zone") || action.includes("buy")) return "accumulate";
  return "watch";
}

function signalUniverse(group,state,holdings,kind=evaluationDecisionKind) {
  const map = new Map(), list = Array.isArray(state?.evaluations) ? state.evaluations : [];
  const current = state?.freshness?.status==="current" && state.market_data_complete!==false;
  const add = (item,label) => {
    const symbol = String(item?.symbol||"").trim().toUpperCase();
    if (!/^[0-9A-Z]{2,10}(\.(TW|TWO))?$/.test(symbol)) return;
    const key = symbol.split(".")[0];
    const row = list.find(i=>i.symbol===symbol || (!symbol.includes(".") && i.symbol?.split(".")[0]===key));
    if (!map.has(key)) map.set(key,{...(row||{}),symbol:row?.symbol||symbol,groups:[]});
    const labels=map.get(key).groups;
    if (!labels.includes(label)) labels.push(label);
  };
  if (group==="all" || group==="holding") holdings.forEach(i=>add(i,"持股"));
  if (current) {
    for (const i of list) {
      if (i.as_of!==state.as_of || i.decision_context?.executable===false) continue;
      if ((group==="quality" || group==="all") && i.decision==="可分批研究" && i.eligible_pool && !i.is_etf) add(i,"優質股");
      if ((group==="buy" || group==="all") && kind(i)==="accumulate") add(i,"今日買進");
    }
    if (group==="quality" || group==="all")
      for (const i of state.waiting_list||[]) if (i.as_of===state.as_of) add(i,"等待");
  }
  return [...map.values()];
}


function chipLight(symbol,ctx,day) {
  const [code,board]=String(symbol).split(".");
  const market=ctx?.[board], net=market?.shares?.[code], fund=market?.trust?.[code];
  const hist=ctx?.chips, end=hist?.flow_window?.to;
  const r=hist?.rows?.find(i=>i.code===code || i.symbol===symbol);
  const num=x=>Number.isFinite(x)?(x>0?"+":"")+(x/1000).toLocaleString("zh-TW",{maximumFractionDigits:3}):"待公布";
  const base=`${market?.date||"—"} 外資 ${num(net)}、投信 ${num(fund)} 張`;
  const enough=end && end<=day && r?.flow_days>=5 && [r.foreign5,r.trust5].every(Number.isFinite);
  const tail=enough?`。截至 ${end} 近5期占股本：外資 ${r.foreign5}%，投信 ${r.trust5}%`:"";
  // 法人買賣超盤後才公布：盤中沿用最近一次並標明日期；超過四天（跨週末）沒更新才視為缺資料。
  const age=day && market?.date ? (Date.parse(day)-Date.parse(market.date))/864e5 : NaN;
  // K 線來源偶爾落後法人資料一兩天（實例 0050），法人資料本身仍有效。
  if (!(Math.abs(age)<=4) || ![net,fund].every(Number.isFinite))
    return ["gray",base+"，沒有近期可用資料"+tail];
  const label=net>0 && fund>0?"同買":net<0 && fund<0?"同賣":"分歧或持平";
  return [label==="同買"?"green":label==="同賣"?"red":"yellow",label+" · "+base+(age>0?"（最近一次公布，非今日）":"")+tail];
}

function priceEvents(chart,today,upper,lower) {
  const c=chart?.daily?.close?.at(-1);
  if (!Number.isFinite(c) || chart.as_of!==today || chart.trade_confirmed!==true) return [];
  const events=[];
  if (upper>0 && c>=upper) events.push(`成交價 ${c} 達上限 ${upper}`);
  if (lower>0 && c<=lower) events.push(`成交價 ${c} 達下限 ${lower}`);
  return events;
}

if (typeof module !== "undefined") module.exports = {chipLight,positionPlan,priceEvents,technicalAlert,technicalFrame,openGaps,stockLights,signalUniverse,signalColors};
