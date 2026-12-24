"""The agents' forum: what a member reads and may answer, when the discussion is
held, and - the one that matters most - that nothing said there reaches the
members when they trade."""
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import agent_runner
from agents import forum, prompts
from broker.risk import MarketState
from config import load_settings
from storage import agent_journal as journal
from storage import agent_ledger as ledger
from storage import db as storage
from storage import forum as store

NY = ZoneInfo("America/New_York")
DAY = date(2026, 12, 22)                       # a Tuesday
HOURS = {"timezone": "America/New_York", "open": "09:30", "close": "16:00"}
CONFIG = {
    "market_hours": HOURS, "market_holidays": ["2026-12-25"], "market_half_days": ["2026-12-24"],
    "forum": {"enabled": True, "minutes_after_close": 30, "members": ["momentum", "contrarian"], "max_posts": 2,
              "max_tokens_per_day": 1000},
    "llm_agents": [{"name": "momentum", "label": "Momentum swing", "mode": "live"},
                   {"name": "contrarian", "label": "Contrarian", "mode": "live"},
                   {"name": "forum", "label": "Forum trader", "mode": "dry_run", "briefing_extras": ["forum"]}],
}
no_prices = lambda *a: ""                                                     # noqa: E731


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "f.db")
    storage.init_db(p)
    return p


def answer(text, tokens=100):
    """A stand-in for the model that remembers what it was asked."""
    def complete(prompt, **kw):
        complete.prompts.append(prompt)
        complete.kw = kw
        return SimpleNamespace(text=text, usage={"input_tokens": tokens})
    complete.prompts = []
    return complete


def today():
    return datetime.now(NY).date()


# --- the members' test stays clean ----------------------------------------------

def test_the_forum_never_reaches_a_members_trading_briefing(path):
    market = MarketState(open=True, today="2026-12-23", minutes_to_close=200)
    now = datetime.now(NY)
    real = load_settings()
    members = forum.members(real)
    assert len(members) == 6 and "forum" not in [a["name"] for a in members]
    before = {a["name"]: prompts.briefing(path, real, a, {"cash": 5000}, market, "live", now) for a in members}
    store.add_post(path, "yolo", today().isoformat(), "idea", "ZEBRA is about to crash", ticker="ZEBRA")
    run = store.start_run(path, "momentum", today().isoformat())
    store.finish_run(path, run, "ok", posts=1, tokens=99_999)
    for a in members:
        assert prompts.briefing(path, real, a, {"cash": 5000}, market, "live", now) == before[a["name"]]
        assert "forum" not in prompts.system_prompt(real, a).lower()
    trader = next(a for a in real["llm_agents"] if a["name"] == "forum")
    assert "ZEBRA is about to crash" in prompts.briefing(path, real, trader, {"cash": 5000}, market, "dry_run", now)


def test_a_discussion_turn_leaves_the_wake_up_schedule_and_token_cap_alone(path):
    forum.take_turn(path, CONFIG, CONFIG["llm_agents"][0], DAY, answer("[]", tokens=500_000), no_prices)
    assert journal.last_run_started(path, "momentum") is None
    assert journal.tokens_today(path, "momentum", "2000-01-01") == 0
    assert journal.recent_entries(path, "momentum") == []


def test_the_forum_trader_starts_in_practice():
    trader = next(a for a in load_settings()["llm_agents"] if a["name"] == "forum")
    assert trader["mode"] == "dry_run" and trader["briefing_extras"] == ["forum"]


# --- a turn ---------------------------------------------------------------------

def test_a_turn_reads_the_journals_and_answers_them(path):
    entry = journal.add_entry(path, "contrarian", None, "no_action", "Nothing overdone today, standing aside.", ticker="SPCX")
    complete = answer(f'Here you go: [{{"reply_to": "J{entry}", "kind": "question", "ticker": "$spcx", "text": "What  would\\nchange that?"}}]')
    out = forum.take_turn(path, CONFIG, CONFIG["llm_agents"][0], today(), complete, no_prices)
    assert out["status"] == "ok" and out["posts"] == 1
    assert f"[J{entry}] Contrarian" in complete.prompts[0] and "standing aside" in complete.prompts[0]
    post, = store.posts(path, today().isoformat())
    assert (post["author"], post["kind"], post["ticker"], post["text"]) == ("momentum", "question", "SPCX", "What would change that?")
    assert post["reply_journal"] == entry and post["reply_post"] is None
    # the next speaker sees it, and can answer it
    second = answer(f'[{{"reply_to": "[P{post["id"]}]", "kind": "answer", "ticker": null, "text": "A failed gap."}}]')
    forum.take_turn(path, CONFIG, CONFIG["llm_agents"][1], today(), second, no_prices)
    assert "What would change that?" in second.prompts[0]
    assert store.posts(path, today().isoformat())[1]["reply_post"] == post["id"]


def test_posts_are_checked_before_they_are_stored():
    text = ('[{"reply_to": "J999", "kind": "answer", "text": "to nothing"}, {"kind": "idea", "text": "  "},'
            ' {"reply_to": null, "kind": "rant", "ticker": "NOTATICKER", "text": "kept"}, "junk"]')
    assert forum.parse_posts(text, {"J1"}, 9) == [
        {"kind": "finding", "ticker": None, "text": "kept", "reply_post": None, "reply_journal": None}]
    assert len(forum.parse_posts('[{"text":"a"},{"text":"b"},{"text":"c"}]', set(), 2)) == 2
    assert forum.parse_posts("[]", set(), 3) == []
    for bad in ("I have nothing to say.", "[{oops]"):
        with pytest.raises(ValueError):
            forum.parse_posts(bad, set(), 3)


def test_a_failed_turn_posts_nothing_and_is_recorded(path):
    out = forum.take_turn(path, CONFIG, CONFIG["llm_agents"][0], DAY, answer("no json here"), no_prices)
    assert out["status"] == "error" and store.posts(path, "2026-01-01") == []
    run, = store.runs(path, DAY.isoformat())
    assert run["status"] == "error" and run["tokens"] == 100 and "JSON" in run["error"]


# --- when it is held --------------------------------------------------------------

def at(hour, minute, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY)


def names(path, now, config=CONFIG):
    return [a["name"] for a in forum.turns_due(path, config, now)]


def test_it_is_held_after_the_close_on_trading_days_only(path):
    assert names(path, at(16, 29)) == []
    assert sorted(names(path, at(16, 30))) == ["contrarian", "momentum"]
    assert len(names(path, at(13, 30, date(2026, 12, 24)))) == 2        # a half day closes at 13:00
    assert names(path, at(17, 0, date(2026, 12, 25))) == [] and names(path, at(17, 0, date(2026, 12, 26))) == []
    assert names(path, at(17, 0), {**CONFIG, "forum": {**CONFIG["forum"], "enabled": False}}) == []
    assert names(path, at(17, 0), {**CONFIG, "forum": None}) == []


def test_a_different_member_opens_each_day():
    first = [forum.speaking_order(CONFIG, DAY + timedelta(days=i))[0]["name"] for i in range(4)]
    assert first[0] != first[1] and first[:2] == first[2:]


def test_everyone_speaks_once_and_a_failure_gets_one_more_try(path):
    good, bad = answer("[]"), answer("nonsense")
    first = forum.run_due(path, CONFIG, at(17, 0), good, no_prices)["author"]
    other = names(path, at(17, 0))
    assert len(other) == 1 and first not in other
    for _ in range(2):
        assert forum.run_due(path, CONFIG, at(17, 0), bad, no_prices)["status"] == "error"
    assert forum.run_due(path, CONFIG, at(17, 0), bad, no_prices) is None


def test_no_turn_starts_past_the_daily_token_cap(path):
    assert forum.run_due(path, CONFIG, at(17, 0), answer("[]", tokens=1000), no_prices)["status"] == "ok"
    assert forum.run_due(path, CONFIG, at(17, 0), answer("[]"), no_prices) is None


def test_the_forum_traders_wake_ups_clash_with_nobody():
    agents = agent_runner.llm_agents(load_settings())
    trader = next(a for a in agents if a["name"] == "forum")
    assert not set(trader["at"]) & {t for a in agents if a is not trader for t in a["at"]}


# --- the page ----------------------------------------------------------------------

def test_the_page_threads_replies_and_hides_only_unanswered_no_trades(path):
    from webapi.forum import forum_payload
    quiet = journal.add_entry(path, "momentum", None, "no_action", "Nothing meets the trend rules.")
    talked = journal.add_entry(path, "contrarian", None, "no_action", "No crowd to fade today.", ticker="AMZN")
    tried = journal.add_entry(path, "momentum", None, "open", "CCL breaks out on volume.", ticker="CCL", stop=29.2)
    journal.attach_order(path, tried, {"status": "rejected", "rule": "limit_not_reached", "instrument": "CCL"})
    day = today().isoformat()
    one = store.add_post(path, "momentum", day, "question", "Not even AMZN?", reply_journal=talked)
    store.add_post(path, "contrarian", day, "answer", "Volume was too thin.", reply_post=one)
    store.add_post(path, "contrarian", day, "finding", "Thin days fool me.")
    page = forum_payload(path, CONFIG)
    by_id = {t["id"]: t for t in page["threads"]}
    assert [r["text"] for r in by_id[f"J{talked}"]["replies"]] == ["Not even AMZN?", "Volume was too thin."]
    assert [r["to"] for r in by_id[f"J{talked}"]["replies"]] == ["contrarian", "momentum"]
    assert by_id[f"J{quiet}"]["quiet"] and not by_id[f"J{talked}"]["quiet"]
    assert by_id[f"J{tried}"]["kind"] == "Tried to buy"        # it bought nothing, so it doesn't say "Bought"
    assert page["threads"][0]["text"] == "Thin days fool me."
    assert page["discussion"]["last"] == {"day": day, "posts": 3}
    assert set(page["writers"]) == {"momentum", "contrarian", "forum"}


def test_a_reply_keeps_its_old_journal_entry_in_view(path):
    from webapi.forum import forum_payload
    old = journal.add_entry(path, "momentum", None, "no_action", "An entry from weeks ago.")
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_journal SET at = '2026-10-01T15:00:00+00:00' WHERE id = ?", (old,))
    assert forum_payload(path, CONFIG)["threads"] == []
    store.add_post(path, "contrarian", today().isoformat(), "answer", "This aged well.", reply_journal=old)
    thread, = forum_payload(path, CONFIG)["threads"]
    assert thread["id"] == f"J{old}" and len(thread["replies"]) == 1


def test_rule_bot_trades_show_as_posts(path):
    from webapi.forum import forum_payload
    now = datetime.now(timezone.utc).isoformat()
    cfg = {**CONFIG, "share_bots": [{"name": "shares_trend", "label": "All-day trend"}]}
    with storage.connect(path) as conn:
        conn.execute("INSERT INTO share_trades (bot, ticker, day, side, shares, entry_check, entry_time, entry_price, "
                     "status, exit_time, exit_price, pnl) VALUES ('shares_trend','SPY','2026-12-23',-1,10,30,?,700,'closed',?,698,20)",
                     (now, now))
    trade, = forum_payload(path, cfg)["threads"]
    assert trade["text"] == "10 SPY shares short at 700.00, out at 698.00." and trade["pnl"] == 20
    assert trade["kind"] == "Closed trade" and not trade["quiet"]


def test_an_expired_option_shows_though_it_has_no_journal_entry(path):
    from webapi.forum import forum_payload
    now = datetime.now(timezone.utc).isoformat()
    with storage.connect(path) as conn:
        pos = conn.execute("INSERT INTO agent_positions (agent, instrument, asset, symbol, option_type, strike, expiration, qty, "
                           "avg_cost, multiplier, opened_at, realized_pnl, status, closed_at) VALUES ('momentum','NKE 2026-12-18 34C',"
                           "'option','NKE','call',34,'2026-12-18',1,1.33,100,?,-133,'closed',?)", (now, now)).lastrowid
        conn.execute("INSERT INTO agent_fills (agent, position_id, at, side, qty, price, fees, venue, realized) "
                     "VALUES ('momentum',?,?,'expire',1,0,0,'sim',-133)", (pos, now))
    item, = forum_payload(path, CONFIG)["threads"]
    assert (item["kind"], item["ticker"], item["pnl"]) == ("Expired", "NKE", -133)


def test_accounts_are_quoted_from_the_first_paper_day(path):
    ledger.ensure_account(path, "momentum", 5000)
    with storage.connect(path) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(agent_close)")]
        for d, equity in (("2026-12-08", 4000), ("2026-12-09", 4400)):
            row = {"agent": "momentum", "date": d, "at": d, "equity": equity, "cash": equity, "stale_marks": 0, "spy": 700}
            conn.execute(f"INSERT INTO agent_close ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})", [row[c] for c in cols])
    cfg = {**CONFIG, "llm_agents": [{"name": "momentum", "label": "Momentum swing", "paper_from": "2026-12-09"}]}
    assert "+10.0% on paper" in forum._books(path, cfg)[0]
