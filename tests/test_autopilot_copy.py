"""The autopilot copy on another ticker (docs/superpowers/specs/2026-12-26-tqqq-autopilot-design.md)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import worker
from config import load_settings
from paper_trading import autopilot_copy
from storage import db as storage
from webapi import home, live, payloads

ET = ZoneInfo("America/New_York")
NAME = "autopilot_tqqq"
FEES = {"commission_per_contract": 0.65, "min_per_order": 1.0, "exchange_fee_per_contract": 0.05}


@pytest.fixture
def config():
    cfg = load_settings()
    return {**cfg, "tickers": ["QQQ"], "market_catalysts": [], "market_holidays": [], "market_half_days": [],
            "costs": FEES, "agents": autopilot_copy.copies(cfg), "share_bots": [], "llm_agents": []}


def _chain(ask=0.30, bid=0.27, expiration=None):
    side = pd.DataFrame([{"strike": 54.0, "bid": bid, "ask": ask, "lastPrice": ask, "volume": 10,
                          "openInterest": 10, "impliedVolatility": 0.5}])
    return SimpleNamespace(ticker="TQQQ", calls=side, puts=side.copy(), spot=54.2,
                           expiration=expiration or datetime.now(ET).date().isoformat())


@pytest.fixture
def market(tmp_path, monkeypatch, config):
    path = str(tmp_path / "copy.db")
    storage.init_db(path)
    storage.ensure_account(path, 4269.73)
    storage.ensure_autopilot(path, default_enabled=True)
    state = SimpleNamespace(db=path, chain=_chain(), fetched=[], since=45.0, to_close=345.0)
    monkeypatch.setattr(worker, "is_market_open", lambda cfg, now=None: True)
    monkeypatch.setattr(worker, "minutes_since_market_open", lambda cfg, now=None: state.since)
    monkeypatch.setattr(worker, "minutes_to_market_close", lambda cfg, now=None: state.to_close)
    monkeypatch.setattr(worker, "is_expired", lambda cfg, exp, now=None: False)
    monkeypatch.setattr(worker, "_day_open", lambda *a: None)
    monkeypatch.setattr(worker.day_setup_mod, "calendar_blocker", lambda *a: None)
    monkeypatch.setattr(payloads.day_setup_mod, "calendar_blocker", lambda *a: None)
    monkeypatch.setattr(worker.market_data, "get_option_chain",
                        lambda t, *a, **k: state.fetched.append(t) or state.chain)
    return state


def _snapshot(path, confidence=70.0, direction="bullish"):
    storage.insert_signal_snapshot(path, "QQQ", direction, confidence, 0.7, "x", {}, spot_price=678.0,
                                   gamma_regime="negative")


def _signal(confidence=70.0, direction="bullish"):
    return SimpleNamespace(direction=direction, confidence_pct=confidence, gate_confidence_pct=confidence,
                           composite_score=0.7)


def _cycle(m, config, **signal):
    _snapshot(m.db, **signal)
    worker.run_autopilot_copies([("QQQ", _signal(**signal), None)], config, m.db)
    return storage.get_strategy_shadow_positions(m.db, NAME)


def test_it_buys_tqqq_on_the_qqq_signal_with_its_own_money(market, config):
    (row,) = _cycle(market, config)
    assert (row["ticker"], row["option_type"], row["strike"], row["entry_price"]) == ("TQQQ", "call", 54.0, 0.30)
    assert row["contracts"] == 8                        # 5% of $5,000 is $250; a contract costs $30
    assert storage.get_open_positions(market.db) == [] and storage.get_balance(market.db) == 4269.73


def test_a_bearish_signal_buys_a_put(market, config):
    assert _cycle(market, config, direction="bearish")[0]["option_type"] == "put"


def test_it_sits_out_a_day_without_a_tqqq_expiry(market, config, capsys):
    market.chain = _chain(expiration="2099-01-02")
    assert _cycle(market, config) == []
    assert "no TQQQ options expire today" in capsys.readouterr().out
    assert storage.get_latest_quote(market.db, "TQQQ") is None      # so the app won't call it ready


def test_it_keeps_the_autopilots_gate_and_window(market, config):
    assert _cycle(market, config, confidence=54.0) == []
    market.since = 95.0
    assert _cycle(market, config) == []


def test_one_trade_a_day(market, config):
    (row,) = _cycle(market, config)
    storage.close_shadow_position(market.db, row["id"], 0.5, "profit_target", FEES)
    market.fetched.clear()
    assert len(_cycle(market, config)) == 1 and market.fetched == []        # nothing left to look at


@pytest.mark.parametrize("bid, to_close, reason", [
    (0.46, 300, "profit_target"), (0.19, 300, "stop_loss"), (0.29, 29, "time_cutoff"), (0.29, 300, None)])
def test_its_exits_are_the_autopilots(market, config, bid, to_close, reason):
    _cycle(market, config)
    market.chain, market.to_close, market.since = _chain(ask=bid + 0.02, bid=bid), to_close, 390 - to_close
    (row,) = _cycle(market, config)
    assert row["exit_reason"] == reason
    if reason:
        assert row["pnl"] == pytest.approx((bid - 0.30) * 800 - 2 * 8 * 0.70)


def test_switched_off_it_opens_nothing_but_still_sells(market, config):
    live.set_bot_enabled(market.db, config, NAME, False)
    assert _cycle(market, config) == []
    live.set_bot_enabled(market.db, config, NAME, True)
    assert len(_cycle(market, config)) == 1
    live.set_bot_enabled(market.db, config, NAME, False)
    market.chain = _chain(bid=0.10)
    assert _cycle(market, config)[0]["exit_reason"] == "stop_loss"
    assert storage.get_autopilot_enabled(market.db)                 # the autopilot's switch is its own


def test_only_a_copy_has_a_switch(market, config):
    assert not live.set_bot_enabled(market.db, config, "autopilot", False)["ok"]


def test_the_autopilots_switch_does_not_stop_the_copy(market, config):
    storage.set_autopilot_state(market.db, "off")
    assert len(_cycle(market, config)) == 1


def test_the_lab_never_touches_its_trade(market, config):
    _cycle(market, config)
    market.fetched.clear()
    worker.manage_untracked_shadow_positions(config, market.db)
    assert market.fetched == []


def test_a_failure_stays_in_the_copy(market, config, monkeypatch, capsys):
    monkeypatch.setattr(worker.market_data, "get_option_chain", lambda *a, **k: 1 / 0)
    assert _cycle(market, config) == []
    assert "failed" in capsys.readouterr().out


def test_a_trade_left_open_settles_on_the_last_share_price_seen(market, config, monkeypatch):
    (row,) = _cycle(market, config)
    monkeypatch.setattr(worker, "is_expired", lambda cfg, exp, now=None: True)
    monkeypatch.setattr(worker, "session_bounds", lambda cfg, day: (
        datetime.now(ET) - timedelta(hours=1), datetime.now(ET) + timedelta(hours=1)))
    worker.settle_autopilot_copies(config, market.db)
    (row,) = storage.get_strategy_shadow_positions(market.db, NAME)
    assert row["exit_reason"] == "expired" and row["exit_price"] == pytest.approx(0.2)


def test_the_app_says_ready_only_when_the_worker_would_buy(market, config, monkeypatch):
    clock = {"open": True, "minutes_since_open": 45.0, "minutes_to_close": 345.0}
    monkeypatch.setattr(payloads, "market_clock", lambda cfg, now=None: clock)
    _snapshot(market.db)
    assert payloads.copy_intents(market.db, config) == []           # no quote today: not an expiry day
    storage.insert_quote_snapshot(market.db, "TQQQ", "call", 54.0, 54.2, 0.27, 0.30, 0.285, 10.5, 45.0)
    (intent,) = payloads.copy_intents(market.db, config)
    assert intent["would_enter"] and intent["lean"] == "call"
    storage.set_bot_enabled(market.db, NAME, False)
    (intent,) = payloads.copy_intents(market.db, config)
    assert not intent["would_enter"] and intent["blocker"] == "switched off"


def test_its_alerts_are_named_and_fire_once(market, config, monkeypatch):
    push = pytest.importorskip("webapi.push")
    clock = {"open": True, "minutes_since_open": 45.0, "minutes_to_close": 345.0}
    monkeypatch.setattr(payloads, "market_clock", lambda cfg, now=None: clock)
    before = push.alert_state(market.db, config)
    _cycle(market, config)
    after = push.alert_state(market.db, config)
    (event,) = [e for e in push.new_events(before, after, config) if "TQQQ" in e["title"]]
    assert event["title"] == "TQQQ autopilot OPENED" and "8 × call 54" in event["body"]
    assert [e for e in push.new_events(after, after, config) if "TQQQ" in e["title"]] == []
    ready = {**before, "copies": {NAME: {"label": "TQQQ autopilot", "ticker": "TQQQ", "lean": "put",
                                         "confidence_pct": 61.0}}}
    (event,) = push.new_events(before, ready, config)
    assert event["title"] == "TQQQ autopilot ARMED" and "TQQQ puts" in event["body"]


def test_it_shows_with_the_other_bots(market, config, monkeypatch):
    monkeypatch.setattr("webapi.benchmarks.benchmarks", lambda start: {})
    _cycle(market, config)
    (row,) = payloads.agents_payload(market.db, config)["agents"]
    assert (row["label"], row["starting_balance"], row["enabled"]) == ("TQQQ autopilot", 5000, True)
    assert row["cash"] == pytest.approx(5000 - 240) and row["open"][0]["ticker"] == "TQQQ"
    assert [t["owner"] for t in home._open_trades(market.db, config)] == ["TQQQ autopilot"]


def test_the_shipped_copy_uses_the_autopilots_settings():
    cfg = load_settings()
    (copy,) = autopilot_copy.copies(cfg)
    assert (copy["ticker"], copy["signal_from"], copy["starting_balance"]) == ("TQQQ", "QQQ", 5000)
    assert autopilot_copy.rules(cfg, copy) == cfg["autopilot"]
    assert "TQQQ" not in cfg["tickers"] and "TQQQ" not in cfg["autopilot"]["tickers"]
