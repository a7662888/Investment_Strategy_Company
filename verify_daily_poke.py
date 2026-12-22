"""Wake Render once and verify snapshots without dispatching follow-up jobs."""
from datetime import datetime
import json
import time
import urllib.request

URL = "https://investment-strategy-company.onrender.com/api/daily-refresh"


def fetch(trigger=False):
    with urllib.request.urlopen(URL if trigger else URL + "?trigger=0", timeout=90) as response:
        return json.load(response)


def missing(status, when, trading):
    """Use the first observation's window even if jobs finish after market close."""
    day = when.date().isoformat()
    minute = when.hour * 60 + when.minute
    problems = []
    if not status["state_storage"].get("durable") or not status.get("state_as_of"):
        problems.append("value_state")
    for job, key, start in (("premarket_brief", "brief", 360), ("intraday_flash", "flash", 545)):
        info = status["jobs"][job]
        if trading and minute >= start:
            if status.get(key + "_date") != day or not status.get(key + "_durable"):
                problems.append(job)
        elif info["due"] or info["running"]:
            problems.append(job)
    return problems


def main():
    for attempt in range(3):
        try:
            status = fetch(trigger=True)
            break
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(15)
    when = datetime.fromisoformat(status["taipei_time"])
    trading = status["trading_weekday"]
    print("Taipei", when.isoformat(), "trading", trading)
    post = status["triggered"].get("postclose_rescreen")
    if post and not post.get("all_dispatched"):
        raise RuntimeError("Post-close dispatch failed")
    if post:
        print("Post-close dispatched. Completion is tracked by the downstream workflow.")
    deadline = time.monotonic() + 180
    while True:
        problems = missing(status, when, trading)
        if not problems:
            print("Required snapshots verified")
            return
        print("Missing or not durable:", ", ".join(problems))
        running = any(status["jobs"][job]["running"] for job in ("premarket_brief", "intraday_flash"))
        if time.monotonic() >= deadline or (not running and not status["triggered"]):
            raise RuntimeError("Daily snapshot verification failed: " + ", ".join(problems))
        time.sleep(15)
        status = fetch()


if __name__ == "__main__":
    main()
