"""Offline EP86 research. Only public market bars and institutional aggregates."""
from pathlib import Path
import sys
import pandas as pd
import numpy as np

def panel(root):
    stocks=[]
    for file in sorted(root.glob("*_price.csv")):
        code=file.stem.split("_")[0]
        if code=="9999" or not (root/f"{code}_chips.csv").exists():continue
        p=pd.read_csv(file,index_col="date").sort_index()
        p=p.loc["2020-01-01":"2026-05-28"]
        if len(p)<250:continue
        x=pd.read_csv(root/f"{code}_chips.csv")
        x["net"]=x.buy-x.sell
        flow=x.pivot_table(index="date",columns="name",values="net",aggfunc="sum").reindex(p.index)
        f,t=flow.Foreign_Investor,flow.Investment_Trust
        ratio=p.close/(p.close-p.spread)
        ratio=ratio.where((ratio>0)&np.isfinite(ratio))
        close=ratio.cumprod()
        op=close*p.open.where(p.open>0)/p.close
        low=close*p["min"]/p.close
        vol=p.Trading_Volume
        ma=close.rolling(20).mean()
        width=2*close.rolling(20).std(ddof=0)
        top,bot=ma+width,ma-width
        expand=(top>top.shift())&(bot<bot.shift())
        vr=vol/vol.shift().rolling(20).mean()
        flow5=f.rolling(5).sum()
        trust5=t.rolling(5).sum()
        floor=(low/ma<=.9511)&(low/close.shift()>.905)
        signals={"floor":floor&(vr>=2),"recover":(close.shift()<bot.shift())&(close>=bot)&(close>close.shift()),
                 "upper":expand&(close>top)&(close.shift()<=top.shift())&(vr>=1.5),
                 "lower":expand&(close<bot)&(close.shift()>=bot.shift()),
                 "foreign":f>0,"joint":(f>0)&(t>=0)&(flow5>0)&(trust5>=0),
                 "sell":(f<0)&(t<=0)&(flow5<0)&(trust5<=0)}
        out=pd.DataFrame(signals)
        out["code"]=code
        for h in (5,20):
            out[f"r{h}"]=(close.shift(-h)/op.shift(-1)-1)*100
        stocks.append(out)
    df=pd.concat(stocks)
    for h in (5,20):
        col=f"r{h}"
        df[f"ex{h}"]=df[col]-df.groupby(level=0)[col].transform("mean")
    print(len(stocks),df.index.min(),df.index.max(),df.r20.min(),df.r20.max())
    for k in signals:
        event=df.groupby("code")[k].transform(lambda x:x&~x.shift(1,fill_value=False).rolling(20,min_periods=20).max().fillna(1).astype(bool))
        q=df[event].dropna(subset=["ex5","ex20"])
        for label,r in (("all",q),("early",q[q.index<"2023-12"]),("late",q[q.index>="2024"])):
            print(k,label,len(r),*(round(a,2) for a in (r.ex5.mean(),r.ex20.mean(),r.ex20.median(),(r.ex20>0).mean()*100)))

def etf(path):
    """0050 daily OHLCV JSON, oldest first, split adjusted, not dividend adjusted."""
    import json, statistics
    bars = [b for b in json.loads(Path(path).read_text(encoding="utf8"))
            if b["date"] <= "2026-12-16" and all(b.get(k) and b[k]>0 for k in ("open","low","close","volume"))]
    for cut,vol in [(-4.89,2),(-5.38,2),(-4.89,0),(None,0)]:
        results=[]
        last=-100
        for i in range(20,len(bars)-20):
            if bars[i]["date"]<"2020-01-01" or i<=last+20:continue
            avg=statistics.mean(x["close"] for x in bars[i-19:i+1])
            bias=100*(bars[i]["low"]/avg-1)
            vr=bars[i]["volume"]/statistics.mean(x["volume"] for x in bars[i-20:i])
            loss=bars[i]["low"]/bars[i-1]["close"]-1
            if cut is not None and (bias>cut or vr<vol or loss<=-.095):continue
            last=i
            results.append(100*(bars[i+20]["close"]/bars[i+1]["open"]-1))
        print(cut,vol,len(results),sum(x>0 for x in results),round(statistics.mean(results),2),round(min(results),2))


if __name__=="__main__":
    panel(Path(sys.argv[1]))
    if len(sys.argv)>2:
        etf(sys.argv[2])
