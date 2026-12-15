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
  assert.deepEqual(openGaps(s).support,{up:true,date:2,lo:11,hi:12});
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
