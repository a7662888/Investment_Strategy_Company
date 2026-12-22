import base64
import io
import json
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.error import HTTPError

from company.model import current_state
from company.screener import value_rescreen


def response(payload):
    return io.BytesIO(json.dumps(payload).encode())


def save(tmp_path, doc, responses):
    with patch.object(current_state, "LOCAL_PATH", tmp_path / "state.json"), \
         patch.object(current_state, "_remote_config", return_value=("test", "org/repo", "main")), \
         patch("urllib.request.urlopen", side_effect=responses) as opened:
        return current_state.save_current_state(doc), opened


def test_large_snapshot_uses_blob_then_sha_on_write(tmp_path):
    old = {"as_of": "2026-12-21", "padding": "x" * 1051234}
    new = {"as_of": "2026-12-22"}
    result, opened = save(tmp_path, new, [
        response({"sha": "old", "encoding": "none", "content": ""}),
        response({"encoding": "base64", "content": base64.b64encode(json.dumps(old).encode()).decode()}),
        response({}),
    ])
    assert result["durable"]
    assert opened.call_args_list[1].args[0].full_url.endswith("/git/blobs/old")
    put = opened.call_args_list[2].args[0]
    body = json.loads(put.data)
    assert put.method == "PUT" and body["sha"] == "old"
    assert json.loads(base64.b64decode(body["content"])) == new


def test_missing_blob_does_not_create_replacement(tmp_path):
    result, opened = save(tmp_path, {"as_of": "2026-12-22"}, [
        response({"sha": "old", "encoding": "none", "content": ""}),
        HTTPError("test", 404, "Not Found", {}, None),
    ])
    assert result["remote_error"] == "remote_blob_http_404"
    assert opened.call_count == 2 and not result["durable"]


def test_racing_newer_remote_is_not_overwritten(tmp_path):
    result, opened = save(tmp_path, {"as_of": "2026-12-21"}, [
        response({"sha": "new", "encoding": "base64",
                  "content": base64.b64encode(b'{"as_of":"2026-12-22"}').decode()}),
    ])
    assert result["remote_error"] == "remote_date_regression"
    assert opened.call_count == 1 and not result["durable"]


def prices(official_date):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 19, 9, tzinfo=tz)

    stamp = datetime(2026, 12, 17, 1, tzinfo=timezone.utc).timestamp()
    chart = {"timestamp": [stamp], "indicators": {"quote": [{"close": [21]}]}}
    official = {"TEST.TW": {"date": official_date, "source": "TWSE", "close": 22}}
    with patch.object(value_rescreen, "datetime", Clock), \
         patch.object(value_rescreen, "_official_closes", return_value=official), \
         patch("urllib.request.urlopen", return_value=response({"chart": {"result": [chart]}})):
        return value_rescreen._yahoo_history("TEST.TW")


def test_saturday_morning_uses_completed_friday_close():
    last = prices("2026-12-18")[-1]
    assert last["date"] == "2026-12-18" and last["close"] == 22


def test_morning_never_uses_same_day_or_future_official_data():
    for date in ("2026-12-19", "2026-12-21"):
        assert prices(date)[-1]["date"] == "2026-12-17"
