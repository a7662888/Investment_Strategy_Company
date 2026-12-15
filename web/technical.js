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
  return {text:lines.join("；"), mid, recentGap, broke:floor !== null && c < floor,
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
  else if (risk) title = "風險檢查｜" + [d.broke && "收破前20日低點",d.lostShort && "跌破十日線且低於五日線",d.lost && "跌破月線",d.gapDown && "跳空下跌",d.lostGap && "上升缺口補完",d.kd===-1 && "KD 死叉",d.ma===-1 && "均線死叉"].filter(Boolean).join("、");
  else if (rebound) {
    const confirmed = !d.recentGap && d.c>Math.max(d.m,d.mid,d.fast) && d.bullish && d.ratio>=1 && d.macd!==-1 &&
      w.ready && w.c>w.m && !w.weak && w.kd!==-1 && known && net>0 && !pressure;
    title = confirmed ? "進場觀察｜量價與個股外資支持，仍須通過原選股條件" : "轉強待確認｜核對均線、量能、週線與外資";
  } else if (d.weak) title = "偏弱｜等待收復月線及 KD 轉強";
  else if (d.c <= d.fast) title = "觀察｜等待收盤站上五日線";
  if (d.ready) {
    const checks = [d.recentGap && "補近20日空方缺口", !d.bullish && "KD 金叉",
      d.c<=d.fast && "站上五日線", d.c<=d.mid && "站上十日線", d.c<=d.m && "站上月線",
      w.ready && w.c<=w.m && "站上20週線", known && net<0 && "個股外資轉買"];
    if (checks.some(Boolean)) d.text += "。待確認：" + checks.filter(Boolean).join("、");
  }
  if (d.ready && w.kd) title += w.kd > 0 ? " · 週 KD 暫金叉" : " · 週 KD 暫死叉";
  if (chart.as_of !== today) title = "歷史資料｜" + chart.as_of;
  else if (chart.last_bar_partial) title = "盤中暫定｜" + (risk ? "可能轉弱" : rebound ? "可能轉強" : "等待收盤");
  return {title,flow,day:d.text,week:w.text};
}

if (typeof module !== "undefined") module.exports = {technicalAlert,technicalFrame,openGaps};
