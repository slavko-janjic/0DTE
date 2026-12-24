"""Routing-level checks for api.py: the wiring around the payload helpers
(validation, 404s, static serving). Runs against an empty temp database via
ZERODTE_DB_PATH, and touches no market data - every endpoint exercised here
reads SQLite only.
"""
import importlib
import os

import pytest

pytest.importorskip("httpx", reason="httpx backs fastapi's TestClient")
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    previous = os.environ.get("ZERODTE_DB_PATH")
    os.environ["ZERODTE_DB_PATH"] = str(tmp_path_factory.mktemp("api") / "api.db")
    import api
    importlib.reload(api)          # pick up the env var on a fresh import
    try:
        yield TestClient(api.app)
    finally:
        if previous is None:
            os.environ.pop("ZERODTE_DB_PATH", None)
        else:
            os.environ["ZERODTE_DB_PATH"] = previous


def test_overview_has_everything_the_header_needs(client):
    body = client.get("/api/overview").json()
    assert set(body) >= {"tickers", "wallet", "worker", "autopilot", "market"}
    assert body["worker"]["status"] == "never"      # no worker has run against this DB
    assert body["wallet"]["balance"] > 0


def test_unknown_ticker_is_a_404(client):
    assert client.get("/api/signal/NOTATICKER").status_code == 404
    assert client.get("/api/cost/NOTATICKER").status_code == 404


def test_history_range_is_validated(client):
    assert client.get("/api/signal/QQQ/history?range=session").status_code == 200
    assert client.get("/api/signal/QQQ/history?range=decade").status_code == 422


def test_calendar_rejects_an_impossible_month(client):
    assert client.get("/api/calendar?year=2026&month=13").status_code == 400


def test_autopilot_mode_round_trips(client):
    assert client.post("/api/autopilot/mode", json={"mode": "turbo"}).status_code == 422
    body = client.post("/api/autopilot/mode", json={"mode": "continuous"}).json()
    assert body["mode"] == "continuous"
    assert client.get("/api/autopilot").json()["mode"] == "continuous"


def test_targets_on_a_missing_position_is_a_400(client):
    response = client.post("/api/position/999/targets",
                           json={"profit_target_pct": 50, "stop_loss_pct": 35})
    assert response.status_code == 400


def test_targets_only_touch_the_field_that_was_sent(client, monkeypatch):
    import api
    seen = {}

    def fake(_db, _position_id, **sent):
        seen.update(sent)
        return {"ok": False, "message": "stop here"}

    monkeypatch.setattr(api.live, "set_targets", fake)
    client.post("/api/position/1/targets", json={"profit_target_pct": 50})
    assert seen == {"profit_target_pct": 50}
    seen.clear()
    client.post("/api/position/1/targets", json={"stop_loss_pct": None})   # "Off" is a choice
    assert seen == {"stop_loss_pct": None}


def test_frontend_is_served_from_the_same_origin(client):
    assert "0DTE Console" in client.get("/").text
    assert client.get("/app.js").status_code == 200
    assert client.get("/api.js").status_code == 200
    assert client.get("/styles.css").status_code == 200


def test_calibration_endpoint_serves_the_tuning_page(client):
    body = client.get("/api/calibration/QQQ").json()
    assert body["ticker"] == "QQQ"
    assert body["enabled"] is True
    assert set(body["context"]) == {"time_of_day", "volatility", "streak"}
    assert client.get("/api/calibration/NOTATICKER").status_code == 404


def test_calibration_toggle_and_revert(client):
    assert client.post("/api/calibration/enabled", json={"enabled": False}).json()["enabled"] is False
    assert client.get("/api/calibration/QQQ").json()["enabled"] is False
    client.post("/api/calibration/enabled", json={"enabled": True})
    assert client.post("/api/calibration/revert", json={}).json() == {"ok": True}


def test_weights_action_is_validated(client):
    assert client.post("/api/weights/QQQ", json={"action": "sideways"}).status_code == 422
    # no graded history in this empty DB, so applying is refused with a reason
    response = client.post("/api/weights/QQQ", json={"action": "apply"})
    assert response.status_code == 400
    assert "graded history" in response.json()["detail"]
    assert client.post("/api/weights/QQQ", json={"action": "revert"}).status_code == 200


def test_overview_carries_the_alert_state(client):
    autopilot = client.get("/api/overview").json()["autopilot"]
    assert autopilot["armed"] == []
    assert autopilot["auto_open"] == []


def test_stream_route_is_registered(client):
    """The SSE stream itself is exercised against a real server (a never-ending
    response deadlocks TestClient's portal on teardown); here we only assert the
    route exists, so a rename can't silently drop it."""
    import api
    assert any(getattr(route, "path", "") == "/api/stream" for route in api.app.routes)


def test_startup_seeds_the_cadence_from_config_but_never_overrides_the_worker(client):
    """A fresh database gets config's poll_interval_seconds. After that the
    worker owns the value (it records the interval it runs at) - the API used
    to force 60 s on every start, which left settings.yaml's value dead."""
    import api
    from config import poll_interval_seconds
    from storage import db as storage
    assert storage.get_poll_interval_seconds(api.db_path) == poll_interval_seconds(api.config)

    storage.set_poll_interval_seconds(api.db_path, 120)       # a worker running at 2 min
    try:
        importlib.reload(api)                                 # the API restarts
        assert storage.get_poll_interval_seconds(api.db_path) == 120
    finally:
        storage.set_poll_interval_seconds(api.db_path, poll_interval_seconds(api.config))


def test_push_key_and_subscription_lifecycle(client):
    pytest.importorskip("pywebpush")
    info = client.get("/api/push/key").json()
    assert info["available"] is True and info["public_key"]

    assert client.post("/api/push/test", json={}).status_code == 400   # no devices yet
    bad = {"subscription": {"endpoint": "http://insecure", "keys": {}}}
    assert client.post("/api/push/subscribe", json=bad).status_code == 400

    good = {"subscription": {"endpoint": "https://push.example.test/device-1",
                             "keys": {"p256dh": "key", "auth": "secret"}}}
    response = client.post("/api/push/subscribe", json=good,
                           headers={"Origin": "https://phobos.tail7974af.ts.net"})
    assert response.json()["devices"] == 1
    from webapi import push
    import api
    assert push._subscription_rows(api.db_path)[0][1] == "https://phobos.tail7974af.ts.net"
    assert client.get("/api/push/key").json()["devices"] == 1
    response = client.post("/api/push/unsubscribe",
                           json={"endpoint": "https://push.example.test/device-1"})
    assert response.json()["devices"] == 0


def test_ticker_filter_is_optional_and_validated(client):
    for route in ("/api/history", "/api/lab", "/api/autopilot"):
        assert client.get(route).status_code == 200                      # all tickers
        assert client.get(route + "?ticker=qqq").status_code == 200      # case-insensitive
        assert client.get(route + "?ticker=NOTATICKER").status_code == 404
    assert client.get("/api/autopilot?ticker=QQQ").json()["record_ticker"] == "QQQ"


def test_lab_era_is_validated(client):
    assert client.get("/api/lab?era=honest").json()["era"] in ("honest", "all")
    assert client.get("/api/lab?era=delayed&ticker=QQQ").status_code == 200
    assert client.get("/api/lab?era=yesterday").status_code == 404


def test_home_endpoint(client, monkeypatch):
    nothing = lambda since: {"spy_pct": None, "vwce_pct": None}          # noqa: E731
    monkeypatch.setattr("webapi.benchmarks.benchmarks", nothing)
    monkeypatch.setattr("webapi.llm_agents.benchmarks", nothing)
    page = client.get("/api/home").json()
    assert page["open"] == []
    assert {"Control", "Rule bot", "AI agent"} == {bot["kind"] for bot in page["bots"]}


def test_market_page_endpoint(client):
    body = client.get("/api/market").json()
    assert set(body) >= {"cards", "feeds", "crowd", "usage_24h", "schedule"}


def test_forum_endpoint(client):
    body = client.get("/api/forum").json()
    assert body["threads"] == [] and body["discussion"]["enabled"] and "forum" in body["writers"]
    assert client.get("/api/forum?days=0").status_code == 422


def test_llm_agents_endpoint(client):
    body = client.get("/api/llm-agents").json()
    assert "agents" in body
