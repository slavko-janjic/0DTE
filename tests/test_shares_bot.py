"""The paper shares bot (docs/superpowers/specs/2026-12-23-shares-bot-design.md)."""
from datetime import date, datetime, timedelta, timezone

import pytest

import shares_bot
from analytics import all_day_shares as ads
from analytics.session_lab import Bar, Session
from paper_trading import shares
from storage import db as storage
from storage import shares as book
from webapi import payloads

TODAY = date(2025, 1, 31)                       # winter: ET = UTC - 5
BOT = {"name": "shares_trend", "label": "All-day trend", "tickers": ["SPY"], "starting_balance": 20000,
       "position_dollars": 10000, "fee_per_order": 1.0, "slippage_bps": 0.25}


def _weekdays(n, before=TODAY):
    days, d = [], before
    while len(days) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            days.append(d)
    return days[::-1]


def _bar30(day, minute, open_, close):
    ts = datetime(day.year, day.month, day.day, 14, 30, tzinfo=timezone.utc) + timedelta(minutes=minute)
    return (ts, open_, max(open_, close), min(open_, close), close, 1.0)


def _history(days, close=100.0, wiggle=1.01):
    """30-minute bars: open 100, 1% higher all day, closing at `close`."""
    return [_bar30(d, m, 100.0 if m == 0 else 100 * wiggle, close if m == 360 else 100 * wiggle)
            for d in days for m in range(0, 390, 30)]


def _session(price_at, upto=390, day=TODAY):
    s = Session(day)
    for m in range(upto):
        p = price_at(m)
        s.bars[m] = Bar(p, p, p, p, 100.0)
    return s


# --- when to look -------------------------------------------------------------------

@pytest.mark.parametrize("minutes, done, expected", [
    (29.9, None, None), (30.4, None, 30), (30.4, 30, None), (39.9, None, 30), (41, None, None),
    (61, 30, 60), (360.5, 330, 360), (389, 360, None), (365, None, 360)])
def test_a_check_is_due_once_and_never_long_after_its_time(minutes, done, expected):
    assert shares.due_check(minutes, done) == expected


# --- the normal range -----------------------------------------------------------------

def test_levels_come_from_the_last_fourteen_full_sessions():
    days = _weekdays(16)
    levels = shares.levels(_history(days), days[-1], set())
    assert levels["previous_close"] == 100.0
    assert levels["normal"][60] == pytest.approx(0.01)
    assert set(levels["normal"]) == set(range(30, 361, 30))


def test_no_levels_without_fourteen_sessions_or_with_yesterday_missing():
    days = _weekdays(16)
    assert shares.levels(_history(days[-13:]), days[-1], set()) is None
    assert shares.levels(_history(days[:-1]), days[-1], set()) is None


def test_a_half_day_gives_only_its_1300_close():
    # shares trade on after an early close, so the bars alone look like a full day
    days = _weekdays(16)
    rows = _history(days[:-1]) + [_bar30(days[-1], m, 100, 107 if m == 180 else 150) for m in range(0, 390, 30)]
    levels = shares.levels(rows, days[-1], {days[-1]})
    assert levels["previous_close"] == 107
    assert levels["normal"][60] == pytest.approx(0.01)


# --- the decision ----------------------------------------------------------------------

LEVELS = {"previous_close": 100.0, "normal": {m: 0.01 for m in range(30, 361, 30)}}


def test_the_decision_ignores_the_bar_that_has_just_started():
    s = _session(lambda m: 100.0 if m < 60 else 105.0, upto=61)
    assert shares.decide(s, 60, LEVELS)["wanted"] == 0
    assert shares.latest_price(s) == 105.0                 # but the fill is what it costs now


def test_stale_or_headless_data_gives_no_decision():
    assert shares.decide(_session(lambda m: 100.0, upto=50), 60, LEVELS) is None
    s = _session(lambda m: 100.0, upto=61)
    del s.bars[0]
    assert shares.decide(s, 60, LEVELS) is None


@pytest.mark.parametrize("shape", [
    lambda m: 100.0 if m < 45 else 102.0 + m / 1000 if m < 100 else 97.0,
    lambda m: 100.0 + m / 100,
    lambda m: 100.0 - m / 60 if m < 200 else 96.0 + (m - 200) / 30,
    lambda m: 100.0])
def test_it_wants_exactly_what_the_tested_rule_held(shape):
    days = _weekdays(15)
    past = [_session(lambda m: 100.0 if m in (0, 389) else 101.0, day=d) for d in days]
    today = _session(shape)
    tested = ads.replay(past + [today])[-1].trades
    levels = shares.levels(_history(days), days[-1], set())
    for m in range(30, 361, 30):
        held = next((t.side for t in tested if t.entry_minute <= m < t.exit_minute), 0)
        assert shares.decide(today, m, levels)["wanted"] == held


# --- money -------------------------------------------------------------------------------

def test_fills_are_worse_than_the_quote_and_whole_shares():
    assert shares.fill(100.0, 1, 0.25) == pytest.approx(100.0025)
    assert shares.fill(100.0, -1, 0.25) == pytest.approx(99.9975)
    assert shares.size(700.0, 10000) == 14
    assert shares.pnl(-1, 14, 700.0, 690.0, 2.0) == pytest.approx(138.0)


# --- one step of the bot ------------------------------------------------------------------

class Feed:
    def __init__(self, session, history):
        self.session, self.history, self.asked = session, history, 0

    def past(self, ticker, today):
        self.asked += 1
        return self.history

    def live(self, ticker):
        return [self.session] if self.session else []


def _clock(minutes, **kw):
    days = _weekdays(1)
    return shares_bot.Clock(**{"today": TODAY, "minutes": minutes, "trading_day": True, "half_day": False,
                               "previous_session": days[-1], "half_days": frozenset(), **kw})


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "t.db"
    storage.init_db(path)
    return str(path)


def _config(**kw):
    return {"share_bots": [{**BOT, **kw}]}


UP = lambda m: 100.0 if m < 45 else 102.0 + m / 1000            # noqa: E731
UP_THEN_DOWN = lambda m: UP(m) if m < 100 else 97.0             # noqa: E731


def test_it_buys_flips_and_closes_with_every_cost_counted(db):
    past = _history(_weekdays(15))
    for minutes in (30, 60, 61, 90, 120, 150):
        shares_bot.step(_config(), db, _clock(minutes + .5), Feed(_session(UP_THEN_DOWN, minutes + 1), past))
    shares_bot.step(_config(), db, _clock(393), Feed(_session(UP_THEN_DOWN), past))
    long, short = book.trades(db, "shares_trend")
    assert (long["side"], long["shares"], long["exit_reason"]) == (1, 97, "flip")
    assert long["entry_price"] == pytest.approx(102.06 * 1.000025)
    assert long["fees"] == 2.0
    assert long["pnl"] == pytest.approx(97 * (97.0 * 0.999975 - 102.06 * 1.000025) - 2)
    assert (short["side"], short["status"], short["exit_reason"]) == (-1, "closed", "close")
    assert [c["minute"] for c in book.checks(db, "shares_trend", "SPY", TODAY)] == [30, 60, 90, 120, 150]


def test_a_check_acts_once_even_if_the_worker_polls_again(db):
    feed = Feed(_session(UP, 61), _history(_weekdays(15)))
    for _ in range(3):
        shares_bot.step(_config(), db, _clock(60.5), feed)
    assert len(book.trades(db, "shares_trend")) == 1


def test_missing_data_is_retried_not_recorded(db):
    past = _history(_weekdays(15))
    shares_bot.step(_config(), db, _clock(60.5), Feed(None, past))
    assert book.checks(db, "shares_trend", "SPY", TODAY) == []
    shares_bot.step(_config(), db, _clock(62.5), Feed(_session(UP, 63), past))
    assert len(book.trades(db, "shares_trend")) == 1


@pytest.mark.parametrize("kw", [{"half_day": True}, {"trading_day": False}])
def test_it_sits_out_half_days_and_holidays(db, kw):
    shares_bot.step(_config(), db, _clock(60.5, **kw), Feed(_session(UP, 61), _history(_weekdays(15))))
    assert book.trades(db, "shares_trend") == []


def test_a_position_left_open_by_an_outage_closes_at_its_own_days_last_price(db):
    past = _history(_weekdays(15))
    shares_bot.step(_config(), db, _clock(60.5), Feed(_session(UP, 61), past))
    shares_bot.step(_config(), db, _clock(5, today=TODAY + timedelta(days=3)), Feed(_session(UP), past))
    (t,) = book.trades(db, "shares_trend")
    assert (t["status"], t["exit_reason"]) == ("closed", "close")
    assert t["exit_price"] == pytest.approx(UP(389) * 0.999975)


def test_it_does_not_close_on_a_day_that_is_still_missing_its_last_bars(db):
    past = _history(_weekdays(15))
    shares_bot.step(_config(), db, _clock(60.5), Feed(_session(UP, 61), past))
    shares_bot.step(_config(), db, _clock(393), Feed(_session(UP, 380), past))
    assert book.trades(db, "shares_trend")[0]["status"] == "open"


def test_one_broken_ticker_does_not_stop_the_other_or_the_worker(db, capsys):
    class Broken(Feed):
        def live(self, ticker):
            if ticker == "SPY":
                raise RuntimeError("no network")
            return super().live(ticker)
    shares_bot.step(_config(tickers=["SPY", "QQQ"]), db, _clock(60.5), Broken(_session(UP, 61), _history(_weekdays(15))))
    assert [t["ticker"] for t in book.trades(db, "shares_trend")] == ["QQQ"]
    assert "no network" in capsys.readouterr().out


# --- wiring ---------------------------------------------------------------------------------

def test_the_worker_clock_knows_half_days_and_the_previous_session():
    import worker
    config = {"market_hours": {"open": "09:30", "close": "16:00", "timezone": "America/New_York"},
              "market_holidays": ["2026-12-25"], "market_half_days": ["2026-12-24"]}
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    half = worker.share_clock(config, datetime(2026, 12, 24, 10, 0, 30, tzinfo=et))
    assert half.half_day and half.minutes == pytest.approx(30.5)
    after = worker.share_clock(config, datetime(2026, 12, 28, 10, 0, tzinfo=et))
    assert after.previous_session == date(2026, 12, 24) and date(2026, 12, 24) in after.half_days
    assert not worker.share_clock(config, datetime(2026, 12, 25, 10, 0, tzinfo=et)).trading_day


def test_the_agents_table_shows_the_book(db, monkeypatch):
    monkeypatch.setattr("webapi.benchmarks.benchmarks", lambda start: {"spy_pct": None, "vwce_pct": None})
    past = _history(_weekdays(15))
    for minutes in (60, 120):
        shares_bot.step(_config(), db, _clock(minutes + .5), Feed(_session(UP_THEN_DOWN, minutes + 1), past))
    config = {**_config(), "market_hours": {"timezone": "America/New_York"}}
    (row,) = payloads.agents_payload(db, config)["agents"]
    closed = book.trades(db, "shares_trend")[0]
    assert row["trades"] == 1 and row["realized"] == pytest.approx(closed["pnl"], abs=0.01)
    assert row["open"] == [{"ticker": "SPY", "shares": 103, "side": "short"}]


def test_the_shipped_config_is_the_tested_rule():
    from config import load_settings
    (bot,) = load_settings()["share_bots"]
    assert bot["tickers"] == ["SPY", "QQQ"] and bot["position_dollars"] == 10000
    per_side = bot["fee_per_order"] / bot["position_dollars"] * 10_000 + bot["slippage_bps"]
    assert per_side == pytest.approx(ads.COST_BPS)
