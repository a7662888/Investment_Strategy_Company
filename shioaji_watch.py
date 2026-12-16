"""Read-only Shioaji stream. No trading, no credential or price logging."""
from datetime import datetime
import time
from company.data.shioaji_source import connect_best_effort


def subscribe(symbols, receive):
    import shioaji as sj
    api, simulation = connect_best_effort()
    codes = {s.split(".")[0]:s for s in symbols}
    contracts = []

    def tick(*args):
        t = args[-1]
        if t.simtrade or t.intraday_odd or t.suspend or t.code not in codes:
            return
        receive(codes[t.code],t.datetime,float(t.close),float(t.low),float(t.high),int(t.total_volume)*1000)

    try:
        api.set_on_tick_stk_v1_callback(tick)
        for code in list(codes)[:100]:
            contract = api.contracts.get(code)
            if contract is not None:
                api.subscribe(contract, quote_type=sj.constant.QuoteType.Tick,version=sj.constant.QuoteVersion.v1)
                contracts.append(contract)
        if not contracts:
            raise RuntimeError("no contracts")
    except Exception:
        api.logout()
        raise

    def stop():
        try:
            for contract in contracts:
                api.unsubscribe(contract,quote_type=sj.constant.QuoteType.Tick,version=sj.constant.QuoteVersion.v1)
        finally:
            api.logout()
    return stop


if __name__ == "__main__":
    import os,sys
    # Suppress SDK console messages that can include identifiers.
    with open(os.devnull,"w") as sink:
        original=os.dup(1)
        os.dup2(sink.fileno(),1)
        os.dup2(sink.fileno(),2)
        seen=[]
        try:
            stop=subscribe(["0050.TW"],lambda *args:seen.append(True))
            time.sleep(6)
            stop()
        except Exception as exc:
            os.write(original,("Subscription test incomplete: "+type(exc).__name__+"\n").encode())
            sys.exit(1)
        os.write(original,b"Subscription request completed. Live tick received.\n" if seen else
                 b"Subscription request completed. No live trade observed.\n")
