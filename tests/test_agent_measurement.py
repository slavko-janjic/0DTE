"""What LLM_AGENT_RULES.md needs recorded: the daily close, the control data at
each fill, and expiries that wait for a real closing price."""
import json
import sqlite3
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from broker import service
from broker.models import OrderRequest
from broker.risk import MarketState
from broker.venues import AlpacaVenue, Fill, SimVenue
from storage import agent_ledger as ledger
from storage import db as storage

TODAY = "2026-12-07"
FAR = (date.today() + timedelta(days=45)).isoformat()      # delta needs time left
ET = ZoneInfo("America/New_York")
OPEN = MarketState(open=True, today=TODAY, minutes_to_close=200)
CONFIG = {"market_hours": {"timezone": "America/New_York", "open": "09:30", "close": "16:00"},
          "market_half_days": ["2026-12-24"]}


class Venue:
    """Prices and control data set by the test."""
    name = "sim"

    def __init__(self, bid=99.0, ask=100.0, context=None):
        self.bid, self.ask, self.ctx = bid, ask, context

    def quote(self, o): return self.ask if o.side == "buy" else self.bid
    def mark(self, p): return self.bid
    def fees(self, o, qty=None): return 0.0
    def execute(self, o, price): return Fill(price=price, qty=o.qty, venue="sim")

    def context(self, o):
        if isinstance(self.ctx, Exception):
            raise self.ctx
        return self.ctx


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "t.db")
    storage.init_db(p)
    return p


def stock(side="buy", qty=5, **kw):
    return OrderRequest("momentum", "TSLA", side, qty, **kw)


def option(side="buy", option_type="call", **kw):
    kw.setdefault("limit_price", 2.5 if side == "buy" else 0.01)
    return OrderRequest("gamma", "QQQ", side, 1, asset="option", option_type=option_type, strike=600,
                        expiration=TODAY, **kw)


def fills(path, agent):
    return list(reversed(ledger.fills(path, agent)))


# --- the daily close ----------------------------------------------------------

def test_the_last_snapshot_of_the_day_is_the_close(path):
    ledger.ensure_account(path, "momentum", 5000)
    service.submit(path, CONFIG, stock(), venue=Venue(), market=OPEN)
    service.snapshot_close(path, CONFIG, "momentum", TODAY, spy=700.0, venue=Venue(bid=101.0))
    service.snapshot_close(path, CONFIG, "momentum", TODAY, spy=701.0, venue=Venue(bid=104.0))
    rows = ledger.closes(path, "momentum")
    assert [(r["date"], r["equity"], r["spy"], r["stale_marks"]) for r in rows] == [(TODAY, 5020.0, 701.0, 0)]


def test_a_close_says_how_many_marks_were_stale(path):
    ledger.ensure_account(path, "momentum", 5000)
    service.submit(path, CONFIG, stock(), venue=Venue(), market=OPEN)
    service.snapshot_close(path, CONFIG, "momentum", TODAY, spy=700.0, venue=Venue(bid=None))
    assert ledger.closes(path, "momentum")[0]["stale_marks"] == 1


def test_the_day_starts_from_the_last_close_whoever_asks_first(path):
    ledger.ensure_account(path, "momentum", 5000)
    ledger.record_close(path, "momentum", "2026-12-04", equity=5100.0, cash=5100.0, stale_marks=0, spy=700.0)
    assert ledger.day_start_equity(path, "momentum", TODAY, 4800.0) == 5100.0


def test_the_first_day_starts_from_what_the_agent_has(path):
    ledger.ensure_account(path, "momentum", 5000)
    assert ledger.day_start_equity(path, "momentum", TODAY, 5000.0) == 5000.0


def test_a_close_never_becomes_its_own_days_start(path):
    ledger.ensure_account(path, "momentum", 5000)
    ledger.record_close(path, "momentum", TODAY, equity=5200.0, cash=5200.0, stale_marks=0, spy=700.0)
    assert ledger.day_start_equity(path, "momentum", TODAY, 5000.0) == 5000.0


# --- control data at each fill --------------------------------------------------

def test_a_fill_keeps_its_control_data_and_journal(path):
    ctx = {"spot": 100.0, "spy": 700.0}
    service.submit(path, CONFIG, stock(journal_id=7), {"control": "spy"}, venue=Venue(context=ctx), market=OPEN)
    row = fills(path, "momentum")[0]
    saved = json.loads(row["context_json"])
    assert row["journal_id"] == 7
    assert saved["spot"] == 100.0 and saved["spy"] == 700.0 and saved["equity"] == 5000.0


@pytest.mark.parametrize("control, missing", [("spy", "spy"), ("spy", "spot"), ("spy", "delta"),
                                              ("event", "delta"), ("coin", "other_ask")])
def test_a_buy_that_could_not_be_judged_later_is_refused(path, control, missing):
    ctx = {"spot": 600.0, "spy": 700.0, "delta": 0.5, "own_ask": 2.0, "own_bid": 1.9, "other_ask": 2.1, "other_bid": 2.0}
    ctx[missing] = None
    r = service.submit(path, CONFIG, option(), {"control": control}, venue=Venue(1.9, 2.0, ctx), market=OPEN)
    assert (r["status"], r["rule"]) == ("rejected", "no_control_data") and missing in r["detail"]


def test_a_failed_control_lookup_refuses_the_buy(path):
    r = service.submit(path, CONFIG, stock(), {"control": "spy"}, venue=Venue(context=RuntimeError("yahoo")),
                       market=OPEN)
    assert r["rule"] == "no_control_data"


def test_a_sell_is_never_blocked_by_missing_control_data(path):
    good = Venue(context={"spot": 100.0, "spy": 700.0})
    service.submit(path, CONFIG, stock(), {"control": "spy"}, venue=good, market=OPEN)
    r = service.submit(path, CONFIG, stock("sell"), {"control": "spy"}, venue=Venue(context=RuntimeError("x")),
                       market=OPEN)
    assert r["status"] == "filled"


def test_an_agent_without_a_control_trades_as_before(path):
    assert service.submit(path, CONFIG, stock(), {}, venue=Venue(context=None), market=OPEN)["status"] == "filled"


def chain(exp=TODAY, spot=600.0):
    row = {"strike": 600.0, "impliedVolatility": 0.2, "lastPrice": 1.0}
    return SimpleNamespace(expiration=exp, spot=spot, calls=pd.DataFrame([{**row, "bid": 1.9, "ask": 2.0}]),
                           puts=pd.DataFrame([{**row, "bid": 2.4, "ask": 2.5}]))


def test_the_venue_reads_both_sides_of_the_strike_from_one_chain():
    sim = SimVenue({}, stock_price=lambda s: {"SPY": 700.0, "QQQ": 600.0}[s], option_chain=lambda s, e: chain(e))
    ctx = sim.context(option(option_type="call", ))
    assert (ctx["own_bid"], ctx["own_ask"], ctx["other_bid"], ctx["other_ask"]) == (1.9, 2.0, 2.4, 2.5)
    assert ctx["spot"] == 600.0 and ctx["spy"] == 700.0


def test_put_delta_is_negative_and_call_delta_positive():
    quoted = {"strike": 600.0, "bid": 20.0, "ask": 20.4, "lastPrice": 20.0}
    both = SimpleNamespace(expiration=FAR, spot=600.0, calls=pd.DataFrame([quoted]), puts=pd.DataFrame([quoted]))
    sim = SimVenue({}, stock_price=lambda s: 700.0, option_chain=lambda s, e: both)
    make = lambda t: OrderRequest("a", "QQQ", "buy", 1, asset="option", option_type=t, strike=600,  # noqa: E731
                                  expiration=FAR, limit_price=30)
    assert sim.context(make("call"))["delta"] > 0 > sim.context(make("put"))["delta"]


def test_a_stocks_context_is_its_price_and_spys(monkeypatch):
    sim = SimVenue({}, stock_price=lambda s: {"SPY": 700.0, "TSLA": 100.0}[s], option_chain=None)
    assert sim.context(stock()) == {"spot": 100.0, "spy": 700.0}


def test_alpaca_orders_use_the_same_context(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "s")
    sim = SimVenue({}, stock_price=lambda s: 100.0)
    v = AlpacaVenue({}, sim=sim, session=SimpleNamespace(headers={}))
    assert v.context(stock()) == {"spot": 100.0, "spy": 100.0}


def test_an_old_database_gains_the_new_fill_columns(tmp_path):
    p = str(tmp_path / "old.db")
    conn = sqlite3.connect(p)
    conn.execute("CREATE TABLE agent_fills (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL, "
                 "position_id INTEGER NOT NULL, at TEXT NOT NULL, side TEXT NOT NULL, qty INTEGER NOT NULL, "
                 "price REAL NOT NULL, fees REAL NOT NULL, venue TEXT NOT NULL, venue_order_id TEXT, "
                 "reason TEXT, realized REAL)")
    conn.commit()
    ledger.create_tables(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_fills)")}
    conn.close()
    assert {"journal_id", "context_json"} <= cols


# --- quotes that aren't there (Yahoo outside market hours, thin options) -------------

def thin_chain(exp=FAR, iv=0.2, **call):
    put = {"strike": 600.0, "bid": 20.0, "ask": 20.4, "lastPrice": 20.2, "impliedVolatility": iv}
    return SimpleNamespace(expiration=exp, spot=600.0, puts=pd.DataFrame([put]),
                           calls=pd.DataFrame([{**put, **call}]))


def far_call(side="buy"):
    return OrderRequest("a", "QQQ", side, 1, asset="option", option_type="call", strike=600,
                        expiration=FAR, limit_price=3)


def sim(**call):
    return SimVenue({}, stock_price=lambda s: 700.0, option_chain=lambda s, e: thin_chain(**call))


@pytest.mark.parametrize("empty", [0.0, float("nan")])
def test_an_option_never_fills_at_its_last_trade(empty):
    v = sim(bid=empty, ask=empty)                             # lastPrice is 20.2
    assert v.quote(far_call()) is None and v.quote(far_call("sell")) is None


def test_an_option_without_a_bid_has_no_mark():
    pos = {"asset": "option", "symbol": "QQQ", "option_type": "call", "strike": 600, "expiration": FAR}
    assert sim(bid=0.0).mark(pos) is None and sim().mark(pos) == 20.0


def test_delta_comes_from_the_quotes_not_from_yahoos_volatility():
    sane, bogus = sim().context(far_call()), sim(iv=0.00001).context(far_call())
    assert 0.3 < sane["delta"] < 0.8
    assert bogus["delta"] == pytest.approx(sane["delta"], rel=1e-5)      # computed a moment apart


def test_no_two_sided_quote_means_no_delta():
    assert sim(bid=0.0, ask=0.0).context(far_call())["delta"] is None
    assert sim(bid=0.0).context(far_call())["delta"] is None


def test_a_worthless_other_side_is_worth_zero_not_unknown():
    v = SimVenue({}, stock_price=lambda s: 700.0, option_chain=lambda s, e: SimpleNamespace(
        expiration=e, spot=700.0, calls=thin_chain().calls,
        puts=pd.DataFrame([{"strike": 600.0, "bid": 0.0, "ask": 0.01, "lastPrice": 0.3, "impliedVolatility": 0.2}])))
    ctx = v.context(far_call("sell"))
    assert ctx["other_bid"] == 0.0 and ctx["other_ask"] == 0.01


def test_an_unquoted_other_side_is_unknown():
    ctx = sim(bid=0.0, ask=0.0).context(OrderRequest("a", "QQQ", "buy", 1, asset="option", option_type="put",
                                                    strike=600, expiration=FAR, limit_price=3))
    assert ctx["other_ask"] is None and ctx["other_bid"] is None


# --- expiries -------------------------------------------------------------------

def held_option(path):
    service.submit(path, CONFIG, option(), venue=Venue(1.9, 2.0), market=OPEN)


def at(h, m, day=7):
    return datetime(2026, 12, day, h, m, tzinfo=ET)


def test_an_expiry_without_a_closing_price_waits_instead_of_booking_zero(path):
    held_option(path)
    assert service.settle_expired(path, CONFIG, spot_on=lambda s, d: None, now=at(17, 0)) == 0
    assert len(ledger.open_positions(path, "gamma")) == 1
    assert service.settle_expired(path, CONFIG, spot_on=lambda s, d: 605.0, now=at(9, 0, day=8)) == 1
    assert ledger.closed_positions(path, "gamma")[0]["realized_pnl"] == 300.0


def test_an_expiry_waits_until_the_close_is_final(path):
    held_option(path)
    assert service.settle_expired(path, CONFIG, spot_on=lambda s, d: 605.0, now=at(16, 5)) == 0
    assert service.settle_expired(path, CONFIG, spot_on=lambda s, d: 605.0, now=at(16, 20)) == 1


def test_one_failed_price_lookup_does_not_stop_the_others(path):
    held_option(path)
    service.submit(path, CONFIG, OrderRequest("gamma", "SPY", "buy", 1, asset="option", option_type="call",
                                              strike=600, expiration=TODAY, limit_price=2.5),
                   venue=Venue(1.9, 2.0), market=OPEN)

    def spot(symbol, day):
        if symbol == "QQQ":
            raise RuntimeError("yahoo down")
        return 605.0
    assert service.settle_expired(path, CONFIG, spot_on=spot, now=at(17, 0)) == 1


def test_an_expiry_fill_keeps_spot_and_spy_for_its_control(path):
    held_option(path)
    service.settle_expired(path, CONFIG, spot_on=lambda s, d: {"QQQ": 605.0, "SPY": 701.0}[s], now=at(17, 0))
    ctx = json.loads(fills(path, "gamma")[-1]["context_json"])
    assert ctx["spot"] == 605.0 and ctx["spy"] == 701.0
