"use strict";
const {chipLight,stockLights,technicalAlert,signalUniverse,signalColors} = require("./web/technical.js");
const input = JSON.parse(require("node:fs").readFileSync(0,"utf8"));
const {state,holdings,charts,context,today,weekly}=input;
const items=signalUniverse("all",state,holdings);
if (!charts) {
  process.stdout.write(JSON.stringify(items.map(i=>i.symbol)));
} else {
  const rows=items.map(i=>{
    const chart=charts[i.symbol];
    const lights=stockLights(i,state,chart,today,context);
    const {fundamental:[f,fr],technical:[t,tr]}=lights;
    const current=chart?.as_of===today && chart.trade_confirmed!==false;
    const a=chart && technicalAlert(chart,context,today);
    const [color,reason]=chipLight(i.symbol,context,chart?.as_of);
    const important=[];
    if (f==="red" && i.as_of===today) important.push("fundamental-red");
    if (current && t==="red" && a.risk) important.push("technical-red");
    if (current && t==="green" && a.rebound && f==="green") {
      if (chart.last_bar_partial) important.push("provisional-green");
      else if (a.known && a.net>0 && !a.pressure) important.push("confirmed-green");
    }
    const clean=v=>String(v||"").replace(/[\r\n\t]/g," ").slice(0,90);
    const text=[`${i.symbol} ${clean(i.name)}　${clean(i.decision)}`,
      `${/^00/.test(i.symbol)?"ETF 體質":"基本面"} ${signalColors[f]}（${i.as_of||"—"}）${clean(fr)}`,
      `技術面 ${signalColors[t]}（${chart?.as_of||"—"}${chart?.last_bar_partial?" 暫定":""}）${clean(tr)}`,
      `籌碼面 ${signalColors[color]}（僅描述法人方向）　${reason}`,`還沒買｜${lights.plan.buy}`,`已經持有｜${lights.plan.hold}`,lights.plan.watch && `關鍵價位｜${lights.plan.watch}`,chart?.trend && `趨勢｜${clean(chart.trend.title+"："+chart.trend.text)}`,lights.plan.long && `長線支撐｜${lights.plan.long}`,a?.day,weekly && a?.week && "週線｜"+a.week,a?.flow].filter(Boolean).join("\n");
    return {symbol:i.symbol,important,text,current};
  });
  process.stdout.write(JSON.stringify(rows));
}
