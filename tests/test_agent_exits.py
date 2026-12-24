"""Exits that don't wait for an agent to wake up (broker/exits.py)."""
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import agent_runner
from agents.desk import Desk
from broker import exits, service
from broker.models import OrderRequest
from broker.risk import MarketState
from broker.venues import Fill
from storage import agent_journal as journal
from storage import agent_ledger as ledger
from storage import db as storage

TODAY = "2026-12-07"
ET = ZoneInfo("America/New_York")
CONFIG = {"market_hours": {"timezone": "America/New_York", "open": "09:30", "close": "16:00"}}
MOMENTUM = {"name": "momentum", "starting_balance": 5000}
GAMMA = {"name": "gamma", "starting_balance": 5000, "flat_by_minutes": 30}
WHY = "A written thesis that is long enough to pass the desk."


def market(minutes=200.0, is_open=True):
    return MarketState(open=is_open, today=TODAY, minutes_to_close=minutes)


class Venue:
    """One spot price, and one bid/ask for every option."""
    name = "sim"

    def __init__(self, spot=100.0, bid=1.9, ask=2.0):
        self.spot, self.bid, self.ask = spot, bid, ask

    def quote(self, o):
        if o.asset == "stock":
            return self.spot
        return self.ask if o.side == "buy" else self.bid

    def mark(self, p): return self.spot if p["asset"] == "stock" else self.bid
    def fees(self, o, qty=None): return 0.0
    def execute(self, o, price): return Fill(price=price, qty=o.qty, venue="sim")
    def context(self, o): return {"spot": self.spot, "spy": 700.0}


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "t.db")
    storage.init_db(p)
    return p


def open_position(path, venue, stop, cfg=MOMENTUM, legs=(None,), exp=TODAY, qty=1):
    """Buy through the desk, so the journal entry and its stop are the real
    ones. A leg of None is the share, else 'call' / 'put'."""
    run = journal.start_run(path, cfg["name"], "live")
    d = Desk(path, CONFIG, cfg, run, "live", market_data=object(), venue=venue, market=market())
    jid = d.write_journal("open", WHY, ticker="TSLA", stop=stop)["journal_id"]
    for leg in legs:
        extra = {} if leg is None else dict(asset="option", option_type=leg, strike=100, expiration=exp,
                                            limit_price=5.0)
        assert d.place_order(jid, "TSLA", "buy", qty, **extra)["status"] == "filled"
    return jid


def check(path, venue, cfg=MOMENTUM, **m):
    return exits.check_exits(path, CONFIG, [cfg], market=market(**m), venue=venue,
                             spot_of=lambda s: venue.spot)


def held(path, agent="momentum"):
    return sorted(p["instrument"] for p in ledger.open_positions(path, agent))


# --- shares -------------------------------------------------------------------

@pytest.mark.parametrize("price, sold", [(95.01, False), (95.0, True), (90.0, True)])
def test_a_share_is_sold_at_its_stop(path, price, sold):
    v = Venue(spot=100.0)
    open_position(path, v, stop=95)
    v.spot = price
    assert len(check(path, v)) == int(sold)
    assert held(path) == ([] if sold else ["TSLA"])


def test_the_exit_is_written_in_the_agents_journal_with_its_order(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=95)
    v.spot = 94.0
    check(path, v)
    entry = journal.recent_entries(path, "momentum", limit=1)[0]
    assert entry["action"] == "close" and entry["ticker"] == "TSLA" and "stop 95" in entry["thesis"]
    assert '"filled"' in entry["orders_json"]


def test_a_share_stop_above_the_entry_price_is_not_enforced(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=120)
    assert check(path, v) == [] and held(path) == ["TSLA"]


def test_a_later_buy_brings_its_own_stop(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=90)
    open_position(path, v, stop=95)
    v.spot = 94.0
    assert len(check(path, v)) == 1


# --- options: what the stop refers to ---------------------------------------------

@pytest.mark.parametrize("leg, stop, spot, sold", [
    ("call", 95, 95.5, False), ("call", 95, 94.0, True),        # share-price stop below, for a call
    ("put", 105, 104.5, False), ("put", 105, 106.0, True)])     # and above, for a put
def test_an_option_stop_near_the_share_price_is_a_share_price_stop(path, leg, stop, spot, sold):
    v = Venue(spot=100.0)
    open_position(path, v, stop=stop, legs=(leg,), exp="2027-01-15")
    v.spot = spot
    assert len(check(path, v)) == int(sold)


@pytest.mark.parametrize("bid, sold", [(1.3, False), (1.2, True)])
def test_an_option_stop_near_the_premium_is_a_premium_stop(path, bid, sold):
    v = Venue(spot=100.0, bid=1.9, ask=2.0)
    open_position(path, v, stop=1.2, legs=("call",), exp="2027-01-15")
    v.bid = bid
    assert len(check(path, v)) == int(sold)


def test_a_call_stop_above_the_share_price_is_not_enforced(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=105, legs=("call",), exp="2027-01-15")
    assert check(path, v) == []


@pytest.mark.parametrize("bid, sold", [(1.3, False), (1.2, True)])
def test_a_straddle_is_stopped_on_both_premiums_together_and_never_split(path, bid, sold):
    v = Venue(spot=100.0, bid=1.9, ask=2.0)                     # 4.00 for the pair
    open_position(path, v, stop=2.5, legs=("call", "put"), exp="2027-01-15")
    v.bid = bid
    assert len(check(path, v)) == (2 if sold else 0)


def test_a_straddle_has_no_share_price_stop(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=95, legs=("call", "put"), exp="2027-01-15")
    v.spot = 80.0
    assert check(path, v) == []


# --- flat before the bell --------------------------------------------------------

@pytest.mark.parametrize("minutes, sold", [(31, False), (30, True), (3, True)])
def test_gamma_is_flat_before_the_bell(path, minutes, sold):
    v = Venue(spot=100.0)
    open_position(path, v, stop=0.8, cfg=GAMMA, legs=("call",))
    assert len(check(path, v, GAMMA, minutes=minutes)) == int(sold)
    if sold:
        assert "flat" in journal.recent_entries(path, "gamma", limit=1)[0]["thesis"]


def test_agents_without_the_setting_hold_through_the_bell(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=0.8, legs=("call",), exp="2027-01-15")
    assert check(path, v, minutes=3) == []


# --- when something is wrong ------------------------------------------------------

def test_nothing_is_sold_while_the_market_is_closed(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=95)
    asked = []
    assert exits.check_exits(path, CONFIG, [MOMENTUM], market=market(is_open=False), venue=v,
                             spot_of=lambda s: asked.append(s) or 90.0) == []
    assert held(path) == ["TSLA"] and asked == []


def test_a_failed_exit_is_retried_without_filling_the_agents_rejections(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=0.8, cfg=GAMMA, legs=("call",))
    v.bid = None
    assert check(path, v, GAMMA, minutes=20) == []
    assert ledger.unseen_rejections(path, "gamma") == []
    assert [e["action"] for e in journal.recent_entries(path, "gamma")] == ["open"]
    v.bid = 1.0
    assert len(check(path, v, GAMMA, minutes=19)) == 1


def test_one_agents_failure_does_not_stop_the_next(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=95)
    open_position(path, v, stop=95, cfg={"name": "yolo", "starting_balance": 5000})
    v.spot = 90.0
    calls = []

    def spot_of(symbol):
        calls.append(symbol)
        if len(calls) == 1:
            raise RuntimeError("yahoo down")
        return 90.0
    done = exits.check_exits(path, CONFIG, [MOMENTUM, {"name": "yolo"}], market=market(), venue=v, spot_of=spot_of)
    assert [d["agent"] for d in done] == ["yolo"]


def test_an_agent_switched_off_still_has_its_stops(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=95)
    v.spot = 90.0
    assert len(check(path, v, {**MOMENTUM, "mode": "off"})) == 1


def test_two_orders_cannot_sell_the_same_shares(path):
    v = Venue(spot=100.0)
    open_position(path, v, stop=95)
    barrier, results = threading.Barrier(2), []

    def sell():
        barrier.wait()
        results.append(service.submit(path, CONFIG, OrderRequest("momentum", "TSLA", "sell", 1), {},
                                      venue=v, market=market())["status"])
    threads = [threading.Thread(target=sell) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["filled", "rejected"]


# --- the runner's watcher ------------------------------------------------------------

def watch(path, hh, mm, day=7, cfg=None, seen=None):
    seen = seen if seen is not None else []
    cfg = {**CONFIG, "market_half_days": ["2026-12-24"], "market_holidays": ["2026-12-25"],
           "llm_agents": [MOMENTUM], **(cfg or {})}
    agent_runner.watch_tick(path, cfg, datetime(2026, 12, day, hh, mm, tzinfo=ET),
                            check=lambda *a, **k: seen.append("exits") or [], spy_price=lambda: 700.0)
    return seen


def test_the_watcher_checks_exits_only_while_the_market_is_open(path):
    assert watch(path, 11, 0) == ["exits"]
    assert watch(path, 8, 0) == [] and watch(path, 18, 0) == [] and watch(path, 11, 0, day=25) == []


@pytest.mark.parametrize("day, hh, mm, recorded", [
    (7, 15, 54, False), (7, 15, 56, True), (7, 16, 0, True),
    (24, 12, 56, True), (24, 12, 50, False)])            # a half day closes at 13:00
def test_the_watcher_records_the_close_in_the_last_minutes(path, day, hh, mm, recorded):
    watch(path, hh, mm, day=day)
    assert len(ledger.closes(path, "momentum")) == int(recorded)


def test_a_failed_exit_check_still_records_the_close(path):
    def broken(*a, **k):
        raise RuntimeError("boom")
    agent_runner.watch_tick(path, {**CONFIG, "llm_agents": [MOMENTUM]},
                            datetime(2026, 12, 7, 15, 58, tzinfo=ET), check=broken, spy_price=lambda: 700.0)
    assert len(ledger.closes(path, "momentum")) == 1


def test_the_shipped_settings_carry_what_the_rules_need():
    from config import load_settings
    agents = {a["name"]: a for a in load_settings()["llm_agents"]}
    assert {n: a["control"] for n, a in agents.items()} == {
        "gamma": "coin", "event": "event", "momentum": "spy", "contrarian": "spy",
        "fundamentals": "spy", "yolo": "spy", "forum": "spy"}
    assert agents["gamma"]["flat_by_minutes"] == 30
    assert {a["model"] for a in agents.values()} == {"claude-sonnet-5-5"}       # a full id, not an alias


def test_a_run_records_the_model_that_really_answered(path, monkeypatch):
    from types import SimpleNamespace
    from agents.runner import run_agent

    async def drive(*a):
        return SimpleNamespace(is_error=False, result="Stood aside.", usage={}, total_cost_usd=0.0, duration_ms=1,
                               num_turns=1, subtype="success", model_usage={"claude-sonnet-5-5": {}}), []
    monkeypatch.setattr("agents.desk.Desk.portfolio", lambda self, remark=True: {"cash": 5000})
    run_agent(path, CONFIG, MOMENTUM, mode="dry_run", market=market(), drive=drive)
    assert journal.recent_runs(path, "momentum")[0]["model"] == "claude-sonnet-5-5"
