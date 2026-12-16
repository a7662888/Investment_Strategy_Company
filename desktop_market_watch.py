"""Owner's interactive Windows session only. Facts about prints, no orders or mail."""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

TZ=timezone(timedelta(hours=8))
BASE="https://investment-strategy-company.onrender.com/api/"
ROOT=Path(__file__).resolve().parent


def request(path):
    with urllib.request.urlopen(BASE+path,timeout=30) as response:
        return json.load(response)


def levels(symbol,day):
    try:
        daily=request("kline-chart?symbol="+symbol)["daily"]
        indexes=[i for i,d in enumerate(daily["date"]) if d<day][-20:]
        if len(indexes)!=20:
            return None
        return (min(daily["low"][i] for i in indexes),max(daily["high"][i] for i in indexes))
    except Exception:
        return None


def event(price, bounds):
    if bounds and price>0:
        if price<bounds[0]:
            return "跌破前20日低點"
        if price>bounds[1]:
            return "突破前20日高點"
    return None


def notify(lines):
    # Static script receives the display text through stdin, never a shell argument.
    script="""Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$n=New-Object System.Windows.Forms.NotifyIcon
$n.Icon=[System.Drawing.SystemIcons]::Information
$n.Visible=$true
try {
 $text=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String([Console]::ReadLine()))
 $n.ShowBalloonTip(7000,'TW Market',$text,[System.Windows.Forms.ToolTipIcon]::Info)
 Start-Sleep -Seconds 9
} finally {$n.Dispose()}"""
    import base64
    shell=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    data=base64.b64encode(("盤中成交提醒（僅供核對）\n"+"\n".join(lines[:6])).encode())+b"\n"
    subprocess.run([str(shell),"-NoProfile","-NonInteractive","-WindowStyle","Hidden","-Command",script],
                   input=data,timeout=20,check=True,creationflags=subprocess.CREATE_NO_WINDOW,
                   env={k:v for k,v in os.environ.items() if not k.startswith(("GITHUB_","SHIOAJI_"))})


def main():
    now=datetime.now(TZ)
    day=now.date().isoformat()
    if now.weekday()>4 or not 535<=now.hour*60+now.minute<=810:
        return
    os.chdir(ROOT)
    os.environ["APP_SKIP_DOTENV"]="1"
    import app
    from company.model.daily_jobs import is_trading_weekday
    if not is_trading_weekday(now):
        return
    cfg=Path(sys.argv[1])
    for line in cfg.read_text(encoding="utf-8-sig").splitlines():
        key,_,value=line.partition("=")
        if key in {"GITHUB_DATA_TOKEN","GITHUB_DATA_REPO","GITHUB_DATA_BRANCH","SHIOAJI_API_KEY","SHIOAJI_SECRET_KEY"}:
            os.environ[key]=value.strip()
    symbols=["0050.TW"]
    if os.environ.get("GITHUB_DATA_REPO")=="a7662888/investment-strategy-data":
        try:
            symbols.extend(p["symbol"] for p in app.private_progress_positions())
        except Exception:
            pass
    try:
        state=request("value-current")
        if state.get("freshness",{}).get("status")=="current":
            symbols.extend(i["symbol"] for i in state.get("top_picks",[])+state.get("waiting_list",[]))
    except Exception:
        pass
    symbols=list(dict.fromkeys(s for s in symbols if re.fullmatch(r"[0-9]{4,6}[A-Z]?(?:\.TWO?)?",s)))[:100]
    with ThreadPoolExecutor(max_workers=2) as pool:
        bounds=dict(zip(symbols,pool.map(lambda s:levels(s,day),symbols)))
    if not any(bounds.values()):
        raise RuntimeError("market history unavailable")
    import queue
    events=queue.SimpleQueue()
    seen=set()
    def observe(symbol,stamp,price,*_):
        if stamp.tzinfo is None:
            stamp=stamp.replace(tzinfo=TZ)
        if stamp.date().isoformat()!=day or not -10<=(datetime.now(TZ)-stamp).total_seconds()<=150:
            return
        direction=event(price,bounds.get(symbol))
        if direction:
            events.put((symbol,direction,price))
    stop=None
    try:
        from shioaji_watch import subscribe
        stop=subscribe(symbols,observe)
    except Exception:
        pass
    try:
        while True:
            now=datetime.now(TZ)
            if now.date().isoformat()!=day or now.hour*60+now.minute>810:
                break
            if not stop:
                for i in range(0,len(symbols),30):
                    try:
                        quotes=app.fetch_twse_mis_quotes(symbols[i:i+30])
                        for q in quotes:
                            if q["priceKind"]!="trade" or not q["marketTime"]:
                                continue
                            stamp=datetime.strptime(q["marketDate"]+q["marketTime"],"%Y%m%d%H:%M:%S")
                            observe(q["symbol"],stamp,q["regularMarketPrice"])
                    except Exception:
                        continue
            lines=[]
            while not events.empty():
                sym,direction,price=events.get()
                if (sym,direction) not in seen:
                    lines.append(f"{sym} {price:g} 元 · {direction}")
                    seen.add((sym,direction))
            if lines:
                notify(lines)
            time.sleep(2 if stop else 60)
    finally:
        if stop:
            stop()


if __name__=="__main__":
    main()
