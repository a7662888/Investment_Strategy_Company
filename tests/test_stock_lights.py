import run_stock_lights as lights


def test_private_receipts_are_opaque_and_daily():
    rows = [{"symbol":"1234.TW","important":["technical-red"],"text":"reason"}]
    chosen, keys = lights.choose(rows,set(),"2026-12-15",b"test",False)
    assert chosen == ["reason"] and len(keys) == 1
    assert "1234.TW" not in str(keys)
    assert not lights.choose(rows,keys,"2026-12-15",b"test",False)[0]
    assert lights.choose(rows,keys,"2026-12-16",b"test",False)[0]
    assert lights.choose(rows,keys,"2026-12-15",b"test",True)[0]
    assert not lights.choose(rows,{"close"},"2026-12-15",b"test",True)[0]


def test_message_goes_only_to_owner(monkeypatch):
    from unittest.mock import MagicMock
    smtp = MagicMock()
    monkeypatch.setattr(lights.smtplib,"SMTP_SSL",smtp)
    monkeypatch.setenv("EMAIL_ADDRESS","owner@example.invalid")
    monkeypatch.setenv("SMTP_APP_PASSWORD","mock")
    lights.notify("test","test")
    call=smtp.return_value.__enter__.return_value.send_message.call_args
    assert call.kwargs["to_addrs"] == ["owner@example.invalid"]


def test_missing_chart_keeps_fundamentals_and_suppresses_technical_alert():
    state={"as_of":"2026-12-15","freshness":{"status":"current"},"evaluations":[]}
    rows=lights.render(dict(state=state,holdings=[{"symbol":"1234.TW"}],charts={},
                            today=state["as_of"],context={},weekly=False))
    assert rows[0]["important"]==[]
    assert "技術面 灰燈" in rows[0]["text"]
