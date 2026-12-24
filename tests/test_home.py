"""The Home page: the account, everything open, and every bot in one list."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from paper_trading import engine
from storage import agent_ledger as ledger
from storage import db as storage
from storage import shares as share_book
from webapi import home, names, payloads

ET = ZoneInfo("America/New_York")
WED, THU = date(2026, 12, 23), date(2026, 12, 24)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr("webapi.benchmarks.benchmarks", lambda since: {"spy_pct": 1.0, "vwce_pct": None})
    monkeypatch.setattr("webapi.llm_agents.benchmarks", lambda since: {"spy_pct": 1.0, "vwce_pct": None})


@pytest.fixture()
def config(tmp_path):
    return {
        "tickers": ["QQQ", "SPY"], "poll_interval_seconds": 300,
        "account": {"starting_balance": 10000, "risk_per_trade_pct": 5},
        "market_hours": {"open": "09:30", "close": "16:00", "timezone": "America/New_York"},
        "market_holidays": ["2026-12-25"], "market_half_days": ["2026-12-24"], "market_catalysts": [],
        "autopilot": {"tickers": ["QQQ"]},
        "agents": [{"name": "agent_morning", "label": "Morning 10:30", "follows": "morning_trail_1030",
                    "starting_balance": 10000},
                   {"name": "agent_coin", "label": "Coin flip", "follows": "null_coin",
                    "starting_balance": 10000}],
        "share_bots": [{"name": "shares_trend", "label": "All-day trend", "tickers": ["SPY"],
                        "starting_balance": 20000}],
        "llm_agents": [{"name": "momentum", "label": "Momentum swing", "mode": "live",
                        "starting_balance": 5000}],
    }


@pytest.fixture()
def db(tmp_path):
    path = str(tmp_path / "home.db")
    storage.init_db(path)
    storage.ensure_account(path, 10000)
    storage.ensure_worker_settings(path, 300)
    storage.ensure_autopilot(path)
    return path


def shadow_trade(db, strategy, pnl, day=WED, status="closed"):
    at = datetime(day.year, day.month, day.day, 11, 0, tzinfo=ET).isoformat()
    row = {"strategy": strategy, "ticker": "QQQ", "option_type": "call", "strike": 600.0,
           "expiration": day.isoformat(), "contracts": 2, "entry_price": 1.0, "entry_time": at,
           "status": status, "current_price": 1.5}
    if status == "closed":
        row.update(exit_time=at, exit_price=1.0, exit_reason="time", pnl=pnl, pnl_pct=0.0)
    with storage.connect(db) as conn:
        required = {c["name"] for c in conn.execute("PRAGMA table_info(shadow_positions)")
                    if c["notnull"] and c["dflt_value"] is None and not c["pk"]}
        for name in required - set(row):
            row[name] = 0
        conn.execute(f"INSERT INTO shadow_positions ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     list(row.values()))


def at(day, hour, minute=0):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ET)


# --- which day the page is about -------------------------------------------

@pytest.mark.parametrize("now, day, today", [
    (at(THU, 3), WED, False),                    # before the open: yesterday's result, not "+$0"
    (at(THU, 9, 30), THU, True),
    (at(THU, 20), THU, True),                    # stays until midnight
    (at(date(2026, 12, 26), 12), THU, False),    # Saturday after a Friday holiday
])
def test_the_day_shown_is_the_last_one_that_started(config, now, day, today):
    shown = home.shown_day(config, now)
    assert (shown["date"], shown["is_today"]) == (day.isoformat(), today)


def test_a_closed_market_says_when_it_opens_next(config):
    clock = payloads.market_clock(config, at(THU, 3))
    assert clock["next_open"] == at(THU, 9, 30).isoformat()
    assert clock["next_close"] == at(THU, 13).isoformat()                     # early close
    assert payloads.market_clock(config, at(THU, 14))["next_open"] == at(date(2026, 12, 28), 9, 30).isoformat()
    assert payloads.market_clock(config, at(THU, 10))["next_open"] is None    # open now


# --- the ranked list --------------------------------------------------------

def test_every_bot_is_in_one_list_ranked_by_return(db, config):
    shadow_trade(db, "agent_morning", 500.0)
    shadow_trade(db, "agent_coin", 900.0)
    ledger.ensure_account(db, "momentum", 5000)
    page = home.home_payload(db, config, at(WED, 17))
    assert [(b["label"], b["kind"]) for b in page["bots"]] == [
        ("Coin flip", "Control"), ("Morning 10:30", "Rule bot"),
        ("All-day trend", "Rule bot"), ("Momentum swing", "AI agent")]
    coin = page["bots"][0]
    assert coin["return_pct"] == pytest.approx(9.0)
    assert coin["vs_spy_pts"] == pytest.approx(8.0)
    assert coin["day_pnl"] == pytest.approx(900.0)


def test_before_the_open_the_list_still_shows_the_last_day(db, config):
    shadow_trade(db, "agent_morning", 500.0)
    page = home.home_payload(db, config, at(THU, 3))
    morning = next(b for b in page["bots"] if b["name"] == "agent_morning")
    assert page["day"]["label"] == "Wed Dec 23"
    assert morning["day_pnl"] == pytest.approx(500.0)


def test_an_ai_agents_day_is_the_change_between_closes(db, config):
    ledger.ensure_account(db, "momentum", 5000)
    ledger.record_close(db, "momentum", "2026-12-22", equity=5000.0, cash=5000.0, stale_marks=0, spy=None)
    ledger.record_close(db, "momentum", "2026-12-23", equity=4950.0, cash=4950.0, stale_marks=0, spy=None)
    page = home.home_payload(db, config, at(THU, 3))
    agent = next(b for b in page["bots"] if b["name"] == "momentum")
    assert agent["day_pnl"] == pytest.approx(-50.0)


def test_an_ai_agent_with_no_close_that_day_shows_no_number(db, config):
    ledger.ensure_account(db, "momentum", 5000)
    page = home.home_payload(db, config, at(THU, 3))
    assert next(b for b in page["bots"] if b["name"] == "momentum")["day_pnl"] is None


# --- what is open -------------------------------------------------------------

def test_open_trades_from_every_book_are_listed_together(db, config):
    engine.buy(db, "SPY", "put", 700.0, "2026-12-23", 2.0, 1, 0.1)
    shadow_trade(db, "agent_coin", None, status="open")
    share_book.record_check(db, "shares_trend", "SPY", WED, 30, {
        "price": 700, "vwap": 700, "upper": 701, "lower": 699, "normal": 0.01, "wanted": -1},
        0, 700.0, opening={"side": -1, "shares": 14, "price": 700.0})
    rows = home.home_payload(db, config, at(WED, 11, 5))["open"]
    assert [(r["owner"], r["what"]) for r in rows] == [
        ("You", "SPY 700 put × 1"), ("Coin flip", "QQQ 600 call × 2"), ("All-day trend", "Short 14 SPY shares")]
    assert rows[1]["pnl"] == pytest.approx(100.0)            # (1.50 - 1.00) x 2 x 100


# --- names --------------------------------------------------------------------

def test_strategies_have_plain_names():
    assert names.strategy_name("null_coin") == "Coin flip"
    assert names.strategy_name("inv_quick_scalp") == "Quick scalp, inverted"


def test_every_running_strategy_has_a_written_name():
    import yaml
    from pathlib import Path
    text = (Path(__file__).parent.parent / "config" / "settings.yaml").read_text(encoding="utf-8")
    running = {s["name"] for s in yaml.safe_load(text)["shadow_strategies"]}
    assert running <= set(names.STRATEGY_NAMES)


# --- the lines ------------------------------------------------------------------

def test_every_line_ends_at_the_number_beside_it(db, config):
    shadow_trade(db, "agent_morning", 500.0)
    ledger.ensure_account(db, "momentum", 5000)
    ledger.record_close(db, "momentum", "2026-12-22", equity=5000.0, cash=5000.0, stale_marks=0, spy=None)
    ledger.record_close(db, "momentum", "2026-12-23", equity=4950.0, cash=4950.0, stale_marks=0, spy=None)
    page = home.home_payload(db, config, at(WED, 17))
    lines = {b["name"]: b["trend"] for b in page["bots"]}
    assert lines["agent_morning"] == [["2026-12-22", 0.0], ["2026-12-23", 5.0]]
    assert lines["momentum"][-1][0] == "2026-12-23"
    for bot in page["bots"]:
        if bot["trend"]:
            assert bot["trend"][-1][1] == pytest.approx(bot["return_pct"], abs=0.01)
    assert lines["agent_coin"] == []                           # no trades, no line


def test_an_ai_agents_practice_days_are_not_on_its_line(db, config):
    config["llm_agents"][0]["paper_from"] = "2026-12-23"
    ledger.ensure_account(db, "momentum", 5000)
    for day in ("2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23"):
        ledger.record_close(db, "momentum", day, equity=5000.0, cash=5000.0, stale_marks=0, spy=None)
    page = home.home_payload(db, config, at(WED, 17))
    agent = next(b for b in page["bots"] if b["name"] == "momentum")
    assert [day for day, _ in agent["trend"]] == ["2026-12-22", "2026-12-23"]


def test_the_account_line_adds_up_closed_trades(db, config):
    assert home.home_payload(db, config, at(WED, 17))["account"]["trend"] == []
    engine.buy(db, "SPY", "put", 700.0, "2026-12-23", 2.0, 1, 0.1)
    with storage.connect(db) as conn:
        conn.execute("UPDATE positions SET status='closed', pnl=75.0, exit_time=?", (at(WED, 11).isoformat(),))
    assert home.home_payload(db, config, at(WED, 17))["account"]["trend"] == [
        ["2026-12-22", 0.0], ["2026-12-23", 75.0]]
