const test = require("node:test");
const assert = require("node:assert/strict");
const {openGaps, technicalAlert, technicalFrame} = require("../web/technical");
const date="2026-12-15";
function fixture() {
  const s={date:["1","2","3","4","5",date],high:[11,11,11,11,11,12],low:[9,9,9,9,9,10],
    close:[10,12],ma5:[10,11],ma10:[10,11],ma20:[10,10],volume:[10,10,10,10,10,11],
    k:[20,24],d:[20,21],dif:[1,1],dea:[0,0]};
  const chart={symbol:"1234.TW",daily:s,weekly:s,as_of:date};
  const ctx={fx:{date,rate:31,previous:32,base:32},market:{date,net:100},TW:{date,shares:{1234:200}}};
  return {s,chart,ctx};
}
test("partial fill, full fill and touching candles",()=>{
  const s={date:[1,2,3],high:[11,15,14],low:[9,13,12]};
  assert.deepEqual(openGaps(s).support,{up:true,date:2,from:1,lo:11,hi:12});
  s.low[2]=11;
  assert.equal(openGaps(s).filled.length,1);
  s.low[1]=11;
  assert.equal(openGaps(s).support,undefined);
  assert.equal(openGaps({date:[1,2,3],high:[16,11,12],low:[14,9,10]}).resistance.lo,12);
});
test("cross requires two observations and direction change",()=>{
  const {s}=fixture();
  assert.equal(technicalFrame(s).kd,1);
  s.k=[22,24];assert.equal(technicalFrame(s).kd,0);
  s.k=[22,19];assert.equal(technicalFrame(s).kd,-1);
  s.k=[null,19];assert.equal(technicalFrame(s).ready,false);
});
test("date, flow, weak currency and partial bar gates",()=>{
  const {chart,ctx}=fixture();
  const title=()=>technicalAlert(chart,ctx,date).title;
  assert.match(title(),/進場觀察/);
  ctx.fx.rate=33;ctx.market.net=-1;assert.doesNotMatch(title(),/進場觀察/);
  ctx.fx.rate=31;ctx.TW.date="older";assert.doesNotMatch(title(),/進場觀察/);
  ctx.TW.date=date;ctx.TW.shares={};assert.doesNotMatch(title(),/進場觀察/);
  chart.last_bar_partial=true;assert.match(title(),/暫定/);
  chart.as_of="older";assert.match(title(),/歷史/);
});

const {stockLights,signalUniverse}=require("../web/technical");
const item={symbol:"1234.TW",as_of:date,action:"accumulate",decision:"可分批研究",eligible_pool:true,
  quality_pass:true,fundamentals_complete:true,fundamental_assessment:{status:"clear"}};
const state={as_of:date,evaluations:[item],freshness:{status:"current"}};

test("separate fundamentals from price and reject incomplete data",()=>{
  const {chart,s}=fixture();
  const get=(i=item)=>stockLights(i,state,chart,date);
  assert.equal(get().fundamental[0],"green");
  assert.equal(get().technical[0],"green");
  assert.equal(get({...item,is_etf:true}).fundamental[0],"na");
  assert.equal(get({...item,fundamentals_complete:false}).fundamental[0],"gray");
  assert.equal(get({...item,fundamental_assessment:{status:"observe"}}).fundamental[0],"yellow");
  assert.equal(get({...item,quality_pass:false}).fundamental[0],"red");
  assert.equal(get({...item,quality_pass:false}).technical[0],"green");
  s.k=[24,19];                       // 單日 KD 死叉：黃燈提醒，不是紅燈
  assert.deepEqual([get().technical[0],/KD 死叉/.test(get().technical[1])],["yellow",true]);
  s.ma20=[13,13];                    // 月線下方且 K<D：結構性轉弱
  assert.equal(get().technical[0],"red");
  assert.equal(get().fundamental[0],"green");
  chart.as_of="2026-12-10";
  assert.equal(get().technical[0],"gray");
});
test("holdings are merged by code without passing position details",()=>{
  const list=signalUniverse("all",state,[{symbol:"1234",cost:123,shares:50}]);
  assert.equal(list.length,1);
  assert.deepEqual(list[0].groups,["持股","優質股","今日買進"]);
  assert.equal(list[0].cost,undefined);
  assert.equal(list[0].shares,undefined);
  assert.equal(signalUniverse("buy",{...state,freshness:{status:"stale"}},[]).length,0);
});

const {chipLight,priceEvents}=require("../web/technical");
test("chip direction only uses same-day observations",()=>{
 const ctx={TW:{date,shares:{1234:23000},trust:{1234:10}}};
 const color=()=>chipLight("1234.TW",ctx,date)[0];
 assert.equal(color(),"green");ctx.TW.trust[1234]=-1;assert.equal(color(),"yellow");
 ctx.TW.shares[1234]=-1;assert.equal(color(),"red");
 ctx.TW.date="2026-12-14";assert.equal(color(),"red");
 assert.match(chipLight("1234.TW",ctx,date)[1],/2026-12-14.*最近一次公布，非今日/);
 ctx.TW.date="2026-12-10";assert.equal(color(),"gray");
 ctx.TW.date="2026-12-16";assert.equal(color(),"red");
 assert.doesNotMatch(chipLight("1234.TW",ctx,date)[1],/非今日/);
});
test("fundamental gray names its reason and losses are not missing data",()=>{
  const {chart}=fixture(), f=i=>stockLights(i,state,chart,date).fundamental;
  assert.match(f({symbol:"9.TW",as_of:date})[1],/不在每日評估池/);
  assert.match(f({...item,fundamentals_complete:false,quality_missing:["毛利率資料不足"]})[1],/未補齊：毛利率資料不足/);
  assert.deepEqual(f({...item,roe_ttm:-10.4,fundamentals_complete:false})[0],"red");
  assert.equal(stockLights({...item,roe_ttm:-1},{...state,freshness:{status:"stale"}},chart,date).fundamental[0],"gray");
});
test("title never says stronger while the light is red, and weak alone is not an event",()=>{
  const {chart,ctx,s}=fixture();
  Object.assign(s,{ma20:[13,13],ma5:[11,11],ma10:[11,11],k:[19,18],d:[20,20]});
  const a=technicalAlert(chart,ctx,date);
  assert.equal(stockLights(item,state,chart,date).technical[0],"red");
  assert.match(a.title,/風險檢查/);
  assert.equal(a.risk,false);
});
test("plan follows the formal decision, not the light",()=>{
  const {chart,s}=fixture(), plan=(i=item)=>stockLights(i,state,chart,date).plan;
  assert.match(plan().buy,/可開始研究/);
  assert.match(plan({...item,decision:"等待止跌"}).buy,/不列為買進候選/);
  assert.match(plan({...item,is_etf:true}).buy,/定期定額/);
  assert.match(plan({symbol:"9.TW",as_of:date}).buy,/沒有當日正式評估/);
  assert.match(plan().watch,/月線（20日均） 10/);
  s.ma20=[13,13];
  assert.match(plan().hold,/還在月線 13 之下/); assert.match(plan().watch,/站回月線 13/);
  s.k=[24,19];
  assert.match(plan().buy,/先等/); assert.match(plan().hold,/先不加碼/); assert.match(plan().watch,/站回月線 13/);
});
test("only real prints on the same day can trigger price thresholds",()=>{
 const {chart}=fixture();
 chart.trade_confirmed=true;
 assert.equal(priceEvents(chart,date,12,9).length,1);
 assert.equal(priceEvents(chart,date,13,12).length,1);
 assert.equal(priceEvents(chart,"2026-12-16",12,9).length,0);
 chart.trade_confirmed=false;
 assert.deepEqual(priceEvents(chart,date,12,9),[]);
});

test("same-day watch keeps price and technical notices, deduplicates by threshold",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../web/app.js"),"utf8");
  const notice=source.slice(source.indexOf("const seenSignals="),source.indexOf('$("noticeToggle")?.addEventListener'));
  const ui={fastSymbol:{value:"0050"},fastWatch:{checked:true},watchUpper:{value:"10"},watchLower:{value:""},latestSignal:{}};
  const env={taipeiDateString:()=>date,$:id=>ui[id],priceEvents:require("../web/technical").priceEvents,browserStore:{getItem:()=>null}};
  require("node:vm").runInNewContext(notice,env);
  const chart={symbol:"0050.TW",daily:{close:[11]},trade_confirmed:true,as_of:date};
  env.emitMarketNotice(chart,{risk:true});
  assert.match(ui.latestSignal.textContent,/成交價 11 達上限 10、技術轉弱/);
  ui.latestSignal.textContent="";
  chart.daily.close.push(12);
  env.emitMarketNotice(chart,{risk:true});
  assert.equal(ui.latestSignal.textContent,"");
  assert.doesNotMatch(source,/emitMarketNotice\(chart\);/);
});

test("ETF payback uses percentage points and never treats missing costs as zero",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../web/etf.js"),"utf8");
  const ui={switchCost:{valueAsNumber:NaN,validity:{valid:true}},
            annualSaving:{valueAsNumber:0.1,validity:{valid:true}},payback:{}};
  const env={$:id=>ui[id],finite:Number.isFinite,fmt:n=>n.toFixed(2)};
  require("node:vm").runInNewContext(src.slice(src.indexOf("function showPayback"),src.indexOf("function compareFunds")),env);
  env.showPayback();
  assert.match(ui.payback.textContent,/待核對/);
  ui.switchCost.valueAsNumber=0.3;
  env.showPayback();
  assert.match(ui.payback.textContent,/3.00 年/);
  ui.annualSaving.valueAsNumber=-0.1;
  env.showPayback();
  assert.match(ui.payback.textContent,/無法/);
});

test("ETF switch cost reduces starting capital and overlap needs aligned holdings",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../web/etf.js"),"utf8");
  const env={datumDate:d=>d,finite:Number.isFinite};
  require("node:vm").runInNewContext(src.slice(src.indexOf("function switchTrial"),src.indexOf("function loadRisk")),env);
  const [r]=env.switchTrial([{end:"2025-12-31",funds:[{total:9},{total:10}]}],1);
  assert.ok(Math.abs(r.gap+0.1)<1e-8);
  const snap=(day,w)=>({as_of:day,holdings:[{code:"2330",asset_type:"stock",weight_pct:w}]});
  assert.equal(env.commonWeight([snap(date,55),snap(date,58)]),55);
  assert.equal(env.commonWeight([snap(date,55),snap("2024-12-31",58)]),null);
  assert.equal(env.commonWeight([snap(date,55),snap(date,null)]),null);
});

test("ETF adjusted history warns even if both feeds lag by the same day",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../web/etf.js"),"utf8");
  const env={};
  require("node:vm").runInNewContext(src.slice(src.indexOf("function riskCaution"),src.indexOf("function showRisk")),env);
  assert.match(env.riskCaution(date,[date,date],"2026-12-16",2),/尚未追上/);
  assert.equal(env.riskCaution(date,[date,date],date,2),"");
});
const {etfLight,gapZones,gapText}=require("../web/technical");
test("gap zones keep only visible open gaps and explain the bull side",()=>{
  const s={date:["a","b","c","d"],high:[10,14,15,14.5],low:[9,12,13,13],close:[10,13,14,14]};
  assert.deepEqual(gapZones(s).map(g=>[g.up,g.from,g.lo,g.hi]),[[true,1,10,12]]);
  assert.match(gapText(s),/多方缺口未補：10–12（b）/);
  s.low[3]=9.5; assert.deepEqual(gapZones(s),[]); assert.match(gapText(s),/沒有未補的多方缺口/);
});
test("ETF light uses fund health and never needs a pool row",()=>{
  const scr={trade_date:date,latest:{"0050":[24123,0.08],"009":[8,0],"00X":[300,1.4]},stop_checks:[{code:"00Y",flags:["規模過小"]}]};
  scr.latest["00Y"]=[60,0];
  assert.deepEqual(["0050","009","00X","00Y","00Z"].map(c=>etfLight(c,scr)[0]),["green","red","yellow","red","gray"]);
  const {s}=fixture(), chart={symbol:"0050.TW",daily:s,weekly:s,as_of:date};
  const l=stockLights(undefined,state,chart,date,{etf:scr});
  assert.equal(l.fundamental[0],"green"); assert.match(l.plan.buy,/定期定額/);
});
test("chip streak adds today when the evening table lags one day",()=>{
  const ctx={TW:{date,shares:{1234:5000},trust:{1234:-1000}},chips:{flow_window:{to:"2026-12-14"},
    rows:[{code:"1234",flow_days:19,foreign5:0.1,trust5:0.1,foreign_streak:2,trust_streak:3}]}};
  assert.match(chipLight("1234.TW",ctx,date)[1],/外資連 3 日買超、投信連 1 日賣超/);
  ctx.chips.flow_window.to=date;
  assert.match(chipLight("1234.TW",ctx,date)[1],/外資連 2 日買超、投信連 3 日買超/);
});
const {flowBars,flowText,flowAmount}=require("../web/technical");
test("flow bars align by date, sum weeks and accumulate from the first bar",()=>{
  const rows=[{date:"2026-12-18",foreign:9},{date:"2026-12-21",foreign:1},{date:"2026-12-22",foreign:-3},{date:"2026-12-24",foreign:5},{date:"2026-12-29",foreign:2}];
  const day={date:["2026-12-21","2026-12-22","2026-12-23","2026-12-24"]};
  assert.deepEqual(flowBars(day,rows),{bars:[1,-3,null,5],total:[1,-2,-2,3]});
  const week={date:["2026-12-18","2026-12-24","2026-12-29"]};
  assert.deepEqual(flowBars(week,rows).bars,[9,3,2]);
  assert.deepEqual(flowBars(day,[],"trust").bars,[null,null,null,null]);
});
test("flow text states direction, unit and divergence without predicting",()=>{
  const rows=Array.from({length:25},()=>({foreign:-1e6,trust:2e6})), close=Array.from({length:30},(_,i)=>100+i);
  const t=flowText(rows,"shares",close);
  assert.match(t,/外資近 5 日合計賣超 1?5?,?.*張（0 日買、5 日賣）/); assert.match(t,/投信近 5 日合計買超 10,000 張/); assert.match(t,/上漲但外資是賣超/);
  assert.equal(flowText(rows.slice(0,3),"shares",close),"");
  assert.equal(flowAmount(-1.5e9,"twd"),"-15 億元");
});
const {lastBars}=require("../web/technical");
test("short view keeps older gaps, drawn from the left edge",()=>{
  const s={date:["a","b","c","d"],high:[10,14,15,14.5],low:[9,12,13,13],close:[10,13,14,14],bars:4};
  const v=lastBars(s,2);
  assert.deepEqual(v.date,["c","d"]); assert.deepEqual(v.gaps.map(g=>[g.from,g.lo,g.hi]),[[0,10,12]]);
  assert.equal(lastBars(s,9).gaps[0].from,1);
});
