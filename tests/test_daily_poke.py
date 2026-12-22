from datetime import datetime
from urllib.error import HTTPError
import pytest

import verify_daily_poke as poke
import run_stock_lights as lights


def snapshot():
    return {
        "taipei_time": "2026-12-22T11:27:00+08:00", "trading_weekday": True,
        "state_storage": {"durable": True}, "state_as_of": "2026-12-21",
        "brief_date": "2026-12-22", "brief_durable": True,
        "flash_date": "2026-12-22", "flash_durable": True,
        "jobs": {job: {"running": False, "due": False}
                 for job in ("premarket_brief", "intraday_flash")},
        "triggered": {},
    }


def test_probe_rechecks_without_retriggering(monkeypatch):
    initial = snapshot()
    initial["flash_date"] = "2026-12-21"
    initial["triggered"]["intraday_flash"] = {"started": True}
    calls = []

    def probe(trigger=False):
        calls.append(trigger)
        return initial if trigger else snapshot()

    monkeypatch.setattr(poke, "fetch", probe)
    monkeypatch.setattr(poke.time, "sleep", lambda _: None)
    poke.main()
    assert calls == [True, False]


def test_probe_does_not_hide_missed_flash_after_close(monkeypatch):
    status = snapshot()
    status.update(taipei_time="2026-12-22T15:40:00+08:00", flash_date="2026-12-21")
    monkeypatch.setattr(poke, "fetch", lambda trigger: status)
    with pytest.raises(RuntimeError, match="intraday_flash"):
        poke.main()


def test_market_window_and_durability():
    status = snapshot()
    status.update(flash_date="2026-12-21", brief_durable=False)
    before = datetime.fromisoformat("2026-12-22T07:40:00+08:00")
    assert poke.missing(status, before, True) == ["premarket_brief"]
    assert not poke.missing(status, before, False)
    status["state_storage"]["durable"] = False
    assert poke.missing(status, before, False) == ["value_state"]


def test_scan_reports_only_stage_and_code(monkeypatch, capsys):
    def fail(path):
        raise HTTPError(path, 503, "private details", {}, None)

    monkeypatch.setattr(lights, "api", fail)
    with pytest.raises(HTTPError):
        lights.read_value_state()
    assert capsys.readouterr().err.strip() == "Value state unavailable (HTTP 503)"
