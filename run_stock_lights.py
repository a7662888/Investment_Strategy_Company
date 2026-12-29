"""Scheduled read-only market scan. SMTP is restricted to the existing owner's inbox."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from urllib.parse import quote

from company.mailer import MailAuthError, connect
from company.model.daily_jobs import is_trading_weekday, TAIPEI
from company.model.durable_document import load_document, save_document
from run_daily_email import api, resolve_positions

REMOTE = "private/alerts/sent-v1.json"


def render(data):
    proc = subprocess.run(["node", "signal_digest.cjs"], input=json.dumps(data).encode(),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, check=True,
                          env={k: os.environ[k] for k in ("PATH","SystemRoot","SYSTEMROOT") if k in os.environ})
    return json.loads(proc.stdout)


def chart(symbol):
    try:
        data = api("/api/kline-chart?symbol=" + quote(symbol, safe=""))
        if data.get("symbol","").split(".")[0] == symbol.split(".")[0]:
            return data
    except Exception:
        pass
    return None


def choose(rows, sent, day, secret, final):
    selected, markers = [], set()
    if final and "close" in sent:
        return [], set()
    for row in rows:
        tags = {hmac.new(secret, f"{day}|{row['symbol']}|{event}".encode(), hashlib.sha256).hexdigest()
                for event in row["important"]} - sent
        if tags or final:
            selected.append(row["text"])
            markers.update(tags)
    if final and selected:
        markers.add("close")
    return selected, markers


def notify(subject, body):
    address, password = os.environ["EMAIL_ADDRESS"].strip(), os.environ["SMTP_APP_PASSWORD"].strip()
    if not address or not password or address.count("@") != 1 or any(c in address for c in ",;\r\n"):
        raise ValueError("invalid mailbox")
    msg = EmailMessage()
    msg["From"] = msg["To"] = address
    msg["Subject"] = subject
    msg.set_content(body)
    with connect(address,password,wait=10) as smtp:
        smtp.send_message(msg,from_addr=address,to_addrs=[address])


def read_value_state():
    try:
        return api("/api/value-current")
    except urllib.error.HTTPError as exc:
        # Never print response bodies or URLs from authenticated requests.
        print(f"Value state unavailable (HTTP {exc.code})", file=sys.stderr)
        raise


def main():
    now = datetime.now(TAIPEI)
    day = now.date().isoformat()
    minute = now.hour*60+now.minute
    dry = os.environ.get("GITHUB_EVENT_NAME") != "schedule"
    if not dry and (not is_trading_weekday(now) or minute < 545 or minute > 1260):
        print("Outside session")
        return
    final = minute >= 1020
    if not dry and not (545 <= minute <= 810 or minute >= 825):
        return
    weekly = final and now.weekday()==4
    repo = os.environ["GITHUB_DATA_REPO"]
    if repo != "a7662888/investment-strategy-data":
        raise RuntimeError("unrecognized data store")
    request = urllib.request.Request("https://api.github.com/repos/"+repo,
        headers={"Authorization":"Bearer "+os.environ["GITHUB_DATA_TOKEN"]})
    with urllib.request.urlopen(request,timeout=20) as response:
        if json.load(response).get("private") is not True:
            raise RuntimeError("private storage required")
    state = read_value_state()
    try:
        symbols = [{"symbol":i["symbol"]} for i in resolve_positions()]
        degraded = not symbols
    except Exception:
        symbols, degraded = [], True
    data = dict(state=state,holdings=symbols,today=day,weekly=weekly)
    universe = render(data)
    if not universe:
        raise RuntimeError("empty scan")
    try:
        context = api("/api/market-context")
    except Exception:
        context = {}
    try:
        context["chips"] = api("/api/chips")
    except Exception:
        context["chips"] = {}
    try:
        context["etf"] = api("/api/etf/screen")
    except Exception:
        context["etf"] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        charts = dict(zip(universe,pool.map(chart,universe)))
    rows = render(dict(data,charts=charts,context=context))
    if not any(r["current"] for r in rows) and not dry:
        raise RuntimeError("no current data")
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp)/"sent.json"
        previous, meta = load_document(local, REMOTE)
        if meta.get("remote_error") or (previous and not meta.get("durable")):
            raise RuntimeError("cannot verify delivery history")
        sent = set(previous["sent"]) if previous and previous.get("day")==day else set()
        selected, markers = choose(rows,sent,day,os.environ["SMTP_APP_PASSWORD"].encode(),final)
        if dry:
            if not any(charts.values()) or not rows or not context:
                raise RuntimeError("no usable market data")
            print("Dry run OK. Market scan and rendering completed. No email or state write.")
            if degraded:
                print("Private inventory not verified. Only public lists were evaluated.")
            return
        if not selected:
            print("No new alerts")
            return
        title = "週五收盤與週線複核" if weekly else "收盤雙燈號" if final else "盤中暫定提醒" if minute<870 else "盤後訊號變化"
        note = "通知僅供複核。個股燈號不改變原選股判斷。台幣與外資採公布日期。"
        if degraded:
            note += " 持股未驗證，這次僅列公開名單。"
        if any(not r["current"] for r in rows):
            note += " 部分行情未更新，請按各檔日期判讀。"
        notify(f"台股｜{title} {day} {now:%H:%M}",note+"\nhttps://investment-strategy-company.onrender.com/#klineLookupSection\n\n"+"\n\n".join(selected))
        result = save_document({"day":day,"sent":sorted(sent|markers)},local,REMOTE,"Update daily alert receipts")
        if not result.get("durable"):
            raise RuntimeError("cannot save receipt")
        print("Delivery recorded")


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("Scan incomplete:",str(exc) if isinstance(exc,MailAuthError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
