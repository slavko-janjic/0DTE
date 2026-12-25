"""The forum's quant: its counts are right, it can't correct anyone without a real
quote, it can't use a number it wasn't given, and it runs in the right order."""
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from agents import forum, prompts, quant
from analytics import quant as figures
from broker.risk import MarketState
from config import load_settings
from storage import agent_journal as journal
from storage import agent_ledger as ledger
from storage import db as storage
from storage import forum as store

NY = ZoneInfo("America/New_York")
DAY = date(2026, 12, 22)                       # a Tuesday
CONFIG = {
    "tickers": ["SPY"], "account": {"starting_balance": 10000},
    "market_hours": {"timezone": "America/New_York", "open": "09:30", "close": "16:00"},
    "market_holidays": ["2026-12-25"], "market_half_days": ["2026-12-24"],
    "forum": {"enabled": True, "minutes_after_close": 30, "members": ["momentum", "contrarian"], "max_posts": 2,
              "max_tokens_per_day": 1000, "quant": {"enabled": True, "label": "Quant"}},
    "agents": [{"name": "agent_morning", "label": "Morning", "follows": "trail"},
               {"name": "agent_coin", "label": "Coin flip", "follows": "null_coin"}],
    "llm_agents": [{"name": "momentum", "label": "Momentum swing", "mode": "live"},
                   {"name": "contrarian", "label": "Contrarian", "mode": "live"}],
}
no_prices = lambda *a: "symbol | price\nCCL | 30.42"                          # noqa: E731


@pytest.fixture(autouse=True)
def reports(monkeypatch):
    """What the earnings feed answers: nothing, unless a test fills it in."""
    dates = {}
    monkeypatch.setattr("data.market_data.get_next_earnings_date", dates.get)
    return dates


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "q.db")
    storage.init_db(p)
    return p


def answer(value, tokens=100):
    def complete(prompt, **kw):
        complete.prompts.append(prompt)
        return SimpleNamespace(text=value if isinstance(value, str) else json.dumps(value), usage={"input_tokens": tokens})
    complete.prompts = []
    return complete


def at(hour, minute=0, day=DAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY)


def option(path, bot, pnl, *, kind="call", strike=700.0, paid=1.0, sold=0.6, peak=1.0, buy=at(10, 30), sell=at(11), why="stop_loss"):
    with storage.connect(path) as conn:
        conn.execute("INSERT INTO shadow_positions (strategy, ticker, option_type, strike, expiration, contracts, entry_price, entry_time, "
                     "status, max_price, exit_price, exit_time, exit_reason, pnl, entry_reason_json) VALUES (?,'SPY',?,?,?,1,?,?,'closed',?,?,?,?,?,'{}')",
                     (bot, kind, strike, buy.date().isoformat(), paid, buy.astimezone(timezone.utc).isoformat(), peak, sold,
                      sell.astimezone(timezone.utc).isoformat(), why, pnl))


def spots(path, prices, day=DAY):
    """{(hour, minute): share price} as the worker's readings."""
    with storage.connect(path) as conn:
        for (h, m), price in prices.items():
            conn.execute("INSERT INTO signal_snapshots (ticker, timestamp, direction, confidence, composite_score, recommendation, "
                         "subscores_json, spot_price) VALUES ('SPY',?,'bullish',50,0,'x','{}',?)",
                         (at(h, m, day).astimezone(timezone.utc).isoformat(), price))


# --- why trades lost -----------------------------------------------------------------

@pytest.mark.parametrize("kind, peak, path_after, cause", [
    ("call", 1.0, {(13, 0): 701.5, (15, 59): 699.0}, "came_back"),       # worth 1.50 at 13:00, it had cost 1.00
    ("call", 1.0, {(13, 0): 700.9, (15, 59): 699.0}, "wrong_way"),       # 0.90 is not back
    ("call", 1.3, {(13, 0): 699.5, (15, 59): 699.0}, "gave_back"),
    ("call", 1.0, {(13, 0): 700.2, (15, 59): 700.4}, "too_small"),
    ("put", 1.0, {(13, 0): 700.5, (15, 59): 700.4}, "wrong_way"),
    ("put", 1.0, {(13, 0): 698.5, (15, 59): 700.4}, "came_back"),
])
def test_a_losing_trade_is_judged_by_what_the_share_did_next(path, kind, peak, path_after, cause):
    option(path, "agent_morning", -40, kind=kind, peak=peak)
    spots(path, {(10, 29): 700.0, (11, 0): 699.8, **path_after})
    causes = figures.losing_trades(path, CONFIG, DAY, DAY)["bots"]["causes"]
    assert causes == {**dict.fromkeys(figures.CAUSES, 0), cause: 1}


def test_a_price_from_before_the_sale_or_after_the_bell_is_not_a_comeback(path):
    option(path, "agent_morning", -40)
    spots(path, {(10, 29): 700.0, (10, 45): 705.0, (15, 59): 699.0, (16, 30): 705.0})
    assert figures.losing_trades(path, CONFIG, DAY, DAY)["bots"]["causes"]["wrong_way"] == 1


def test_missing_prices_count_as_unknown_not_as_a_cause(path):
    option(path, "agent_morning", -40)
    spots(path, {(10, 29): 700.0, (13, 0): 699.0})                       # the readings stop hours before the bell
    out = figures.losing_trades(path, CONFIG, DAY, DAY)["bots"]
    assert out["losers"] == out["unknown"] == 1 and sum(out["causes"].values()) == 0
    assert "1 × can't be judged" in quant.review_text({"bots": out, "random": out}, [])


def test_the_same_option_held_by_several_bots_counts_once_and_controls_apart(path):
    cfg = {**CONFIG, "agents": CONFIG["agents"] + [{"name": "agent_calm", "label": "Calm", "follows": "trail"},
                                                   {"name": "agent_fed", "label": "Fed", "follows": ["up", "down"]}]}
    for bot in ("agent_morning", "agent_calm", "agent_coin", "agent_fed.up"):
        option(path, bot, -40)
    option(path, "agent_morning", 50, strike=701.0, sold=1.5, why="profit_target")
    spots(path, {(10, 29): 700.0, (15, 59): 699.0})
    out = figures.losing_trades(path, cfg, DAY, DAY)
    assert (out["bots"]["trades"], out["bots"]["losers"]) == (2, 1) and (out["random"]["trades"], out["random"]["losers"]) == (1, 1)


def test_stops_are_compared_with_holding_to_the_close(path):
    option(path, "agent_morning", -40)                                    # sold at 0.60
    option(path, "agent_morning", -40, strike=690.0, paid=10, sold=6)     # worth 12 at the close
    spots(path, {(10, 29): 700.0, (15, 59): 702.0})
    s = figures.losing_trades(path, CONFIG, DAY, DAY)["bots"]["stops"]
    assert (s["n"], s["better"], s["worse"]) == (2, 2, 0) and s["avg_gain_pct"] == pytest.approx((140 + 60) / 2)


# --- the scoreboard --------------------------------------------------------------------

def bot_row(name, label, kind="Rule bot", day_pnl=0.0, vs_spy=1.0, trades=1):
    return {"name": name, "label": label, "kind": kind, "return_pct": 1.0, "vs_spy_pts": vs_spy, "day_pnl": day_pnl,
            "open": 0, "trades": trades}


def test_the_scoreboard_judges_nobody_before_twenty_days(path):
    for i in range(20):
        d = date(2026, 11, 2) + timedelta(days=i)
        option(path, "agent_morning", 50 + i % 3, buy=at(10, 30, d), sell=at(11, 0, d))
        if i != 5:                               # a day the coin sat out
            option(path, "agent_coin", (-1) ** i * 50, buy=at(10, 30, d), sell=at(11, 0, d))
    bots = [bot_row("agent_morning", "Morning", day_pnl=50), bot_row("agent_coin", "Coin flip", "Control", -50, -1.0)]
    morning, coin = figures.scoreboard(path, CONFIG, DAY, bots)
    assert (morning["n"], morning["verdict"], morning["vs_coin"]) == (20, "better than luck explains", "better than luck explains")
    assert coin["verdict"] == "too early, 19 of 20 trading days" and coin["vs_coin"] is None
    text = quant.scoreboard_text([morning, coin], DAY)
    assert "Tuesday, Dec 22: 1 up, 1 down, 0 unchanged. Best: Morning (+$50). Worst: Coin flip (−$50)." in text
    assert "1 of the 2 that have traded" in text and "Morning has done better than luck explains." in text
    # trades after the day asked about don't count
    assert figures.scoreboard(path, CONFIG, date(2026, 11, 10), bots)[0]["n"] == 9


def test_the_bar_rises_when_many_bots_are_compared():
    assert figures._verdict(30, "trading days", 2.1, 7) == "better than luck explains"
    assert figures._verdict(30, "trading days", 2.1, 14) == "luck could explain it"
    assert figures._verdict(30, "trading days", -3.0, 14) == "worse than luck explains"


# --- the fact check ----------------------------------------------------------------------

def talk(path, day=DAY):
    entry = journal.add_entry(path, "contrarian", None, "no_action", "QQQ sits between the 673 and 674 strikes.", ticker="QQQ")
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_journal SET at = ? WHERE id = ?", (at(13, 0, day).astimezone(timezone.utc).isoformat(), entry))
    return entry, store.add_post(path, "contrarian", day.isoformat(), "finding", "QQQ sat on a strike every time I looked.", ticker="QQQ")


def test_a_check_with_real_quotes_is_posted_under_the_claim(path):
    entry, post = talk(path)
    reply = [{"post": f"[P{post}]", "claim": "on a strike  every time I looked", "source": f"J{entry}",
              "quote": "Between the 673 and 674 strikes", "text": "Not every time: at 13:00 it was between two."}]
    complete = answer(reply)
    out = quant.take_step(path, CONFIG, DAY, quant.CHECK, at(17), complete, no_prices)
    assert (out["status"], out["posts"], out["tokens"]) == ("ok", 1, 100)
    check = store.posts(path, DAY.isoformat())[-1]
    assert (check["author"], check["kind"], check["reply_post"], check["ticker"]) == ("quant", "fact check", post, "QQQ")
    assert check["text"].splitlines()[1] == "Contrarian's journal, Dec 22 13:00: “Between the 673 and 674 strikes”"
    assert "CCL | 30.42" in complete.prompts[0]


@pytest.mark.parametrize("change", [
    {"claim": "QQQ never sat on a strike"},                  # words the post doesn't have
    {"quote": "QQQ sits on the 673 strike"},                 # words the record doesn't have
    {"claim": "QQQ"}, {"quote": "673"},                      # too short to prove anything
    {"post": "P999"}, {"post": None}, {"source": "J999"}, {"source": None}, {"text": ""},
    {"source": "SELF", "quote": "sat on a strike every time"},
])
def test_a_check_without_real_quotes_is_thrown_away(path, change):
    entry, post = talk(path)
    good = {"post": f"P{post}", "claim": "on a strike every time I looked", "source": f"J{entry}",
            "quote": "between the 673 and 674 strikes", "text": "Not so."}
    item = {**good, **change}
    if item["source"] == "SELF":
        item["source"] = f"P{post}"
    quant.take_step(path, CONFIG, DAY, quant.CHECK, at(17), answer([item, "junk"]), no_prices)
    assert [p["author"] for p in store.posts(path, DAY.isoformat())] == ["contrarian"]


def test_only_todays_posts_by_others_are_checked(path):
    entry, _ = talk(path)
    old = store.add_post(path, "momentum", "2026-12-21", "finding", "QQQ sat on a strike every time I looked.")
    own = store.add_post(path, "quant", DAY.isoformat(), "scoreboard", "QQQ sat on a strike every time I looked.")
    items = [{"post": f"P{p}", "claim": "on a strike every time I looked", "source": f"J{entry}",
              "quote": "between the 673 and 674 strikes", "text": "No."} for p in (old, own)]
    assert quant.take_step(path, CONFIG, DAY, quant.CHECK, at(17), answer(items), no_prices)["posts"] == 0


def held(path, agent, symbol, opened):
    ledger.ensure_account(path, agent, 5000)
    with storage.connect(path) as conn:
        conn.execute("INSERT INTO agent_positions (agent, instrument, asset, symbol, qty, avg_cost, multiplier, opened_at) "
                     "VALUES (?,?,'stock',?,2,460,1,?)", (agent, symbol, symbol, opened.astimezone(timezone.utc).isoformat()))


def note(path, agent, when, text, ticker=None):
    entry = journal.add_entry(path, agent, None, "note", text, ticker=ticker)
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_journal SET at = ? WHERE id = ?", (when.astimezone(timezone.utc).isoformat(), entry))
    return entry


def test_a_wrong_report_date_is_caught_by_the_feed_or_by_the_agents_own_earlier_note(path, reports):
    reports["MSFT"] = "2027-01-27"
    held(path, "momentum", "MSFT", at(10, 0, date(2026, 12, 9)))
    old = note(path, "momentum", at(12, 0, date(2026, 12, 7)), "MSFT reports in late Jan, so I size for that.")
    post = store.add_post(path, "momentum", DAY.isoformat(), "finding", "I hold MSFT until Feb 5, ahead of the Feb report.", ticker="MSFT")
    base = {"post": f"P{post}", "claim": "ahead of the Feb report", "already": None, "text": "It is expected around January 27."}
    for source, quote, line in (
            ("EARNINGS", "MSFT is expected to report next around 2027-01-27", "From the earnings dates: "),
            (f"J{old}", "MSFT reports in late Jan", "Momentum swing's journal, Dec 7 12:00: ")):
        complete = answer([{**base, "source": source, "quote": quote}])
        assert quant.take_step(path, CONFIG, DAY, quant.CHECK, at(17), complete, no_prices)["posts"] == 1
        assert store.posts(path, DAY.isoformat())[-1]["text"].splitlines()[1] == f"{line}“{quote}”"
    assert "around 2027-01-27 (Wednesday), an estimate" in complete.prompts[0]


def test_the_feed_is_asked_about_companies_only_and_old_or_broken_dates_are_left_out(path, reports):
    reports.update({"SPY": "2027-01-01", "OLD": "2026-10-28", "ODD": "NaT", "CCL": "2026-12-22"})
    held(path, "contrarian", "CCL", at(10))
    for t in ("SPY", "NONE", "OLD", "ODD", "NEW"):
        store.add_post(path, "momentum", DAY.isoformat(), "finding", f"About {t}.", ticker=t)
    _, sources, _ = quant.check_material(path, CONFIG, DAY, no_prices)
    assert sources["EARNINGS"] == "CCL is expected to report next around 2026-12-22 (Tuesday), an estimate."


def test_earlier_notes_cover_open_trades_only_and_keep_their_start_and_end(path):
    held(path, "momentum", "MSFT", at(10, 0, date(2026, 12, 9)))
    mine = [note(path, "momentum", at(9, i, date(2026, 12, 10)), f"MSFT note number {i} of many.") for i in range(20)]
    first = note(path, "momentum", at(12, 0, date(2026, 12, 7)), "Watching this one before buying.", "MSFT")
    left_out = [note(path, "momentum", at(12, 0, date(2026, 11, 20)), "MSFT, long before the trade."),
                note(path, "momentum", at(12, 0, date(2026, 12, 11)), "AMD is not something I hold.", "AMD"),
                note(path, "contrarian", at(12, 0, date(2026, 12, 11)), "MSFT is not my trade at all.", "MSFT")]
    today = note(path, "momentum", at(12), "MSFT still looks fine today.", "MSFT")
    prompt, sources, _ = quant.check_material(path, CONFIG, DAY, no_prices)
    earlier = prompt.split("EARLIER NOTES")[1].split("EARLIER POSTS")[0]
    assert earlier.count("[J") == quant.FIRST_NOTES + quant.LAST_NOTES - 1        # today's is under JOURNALS
    assert f"[J{mine[0]}]" in earlier and f"[J{mine[-1]}]" in earlier and f"[J{mine[8]}]" not in earlier
    assert not any(f"J{i}" in sources for i in left_out) and prompt.count(f"[J{today}]") == 1
    assert f"J{first}" in sources


def test_a_note_that_dates_the_report_survives_a_long_history(path):
    held(path, "momentum", "MSFT", at(10, 0, date(2026, 12, 9)))
    ids = [note(path, "momentum", at(9, i, date(2026, 12, 10)), f"MSFT note number {i}." + (
        " Next earnings in late Jan." if i == 8 else " Review at the next earnings report." if i == 9 else "")) for i in range(20)]
    kept = [e["id"] for e in quant.notes_on_open_trades(path, CONFIG)]
    assert ids[8] in kept and ids[9] not in kept and kept == sorted(set(kept))


@pytest.mark.parametrize("text, dates_it", [
    ("AI capex returns fall short at the next earnings report (late Jan), or", True),
    ("Azure guide is cut or missed in the Jan report, OpenAI's", True),
    ("Earnings are due around 2027-01-27.", True),
    ("Growth decelerates in this market. Review at the next earnings report.", False),
    ("Earnings beat, margins held and the report was read in December.", False),
])
def test_what_counts_as_dating_a_report(text, dates_it):
    assert bool(quant.REPORT_DATE.search(text)) == dates_it


def test_the_entry_that_opened_the_trade_is_always_kept(path):
    held(path, "momentum", "MSFT", at(10, 0, date(2026, 12, 9)))
    ids = [note(path, "momentum", at(9, i, date(2026, 12, 8)), f"MSFT note number {i}.") for i in range(20)]
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_journal SET action = 'open' WHERE id = ?", (ids[7],))
    assert ids[7] in [e["id"] for e in quant.notes_on_open_trades(path, CONFIG)]


def test_references_in_a_check_become_names():
    rows = {"P7": {"author": "momentum"}, "J3": {"agent": "contrarian"}}
    said = quant._named("P7 also said so, and [J3]. P99 is nobody.", rows, forum.agent_labels(CONFIG))
    assert said == "Momentum swing's post also said so, and Contrarian's journal. P99 is nobody."


def test_the_earnings_line_says_who_plans_to_hold_through_the_report(path, reports):
    reports.update({"MSFT": "2027-01-27", "CCL": "2027-03-29"})
    for symbol in ("MSFT", "CCL"):
        held(path, "momentum", symbol, at(10, 0, date(2026, 12, 9)))
        for until in ("2027-04-30", "2027-02-05"):                           # the latest plan counts
            journal.add_entry(path, "momentum", None, "note", f"{symbol}: still holding.", ticker=symbol, hold_until=until)
    msft, ccl = quant.check_material(path, CONFIG, DAY, no_prices)[1]["EARNINGS"].splitlines()
    assert msft.endswith("an estimate. Momentum swing plans to hold it until 2027-02-05, past that report.")
    assert ccl.endswith("an estimate.")


def test_a_correction_someone_already_made_is_not_repeated(path):
    entry, post = talk(path)
    reply = store.add_post(path, "momentum", DAY.isoformat(), "disagree", "It was between two strikes at 13:00.", reply_post=post)
    good = {"post": f"P{post}", "claim": "on a strike every time I looked", "source": f"J{entry}",
            "quote": "between the 673 and 674 strikes", "text": "Not every time."}
    says = lambda already: answer([{**good, "already": already}] * 5)     # noqa: E731
    assert quant.take_step(path, CONFIG, DAY, quant.CHECK, at(17), says(f"[P{reply}]"), no_prices)["posts"] == 0
    # a post that isn't there, or isn't later than the claim, answers nothing
    for already in (None, "P999", f"P{post}", f"J{entry}"):
        assert quant.take_step(path, CONFIG, DAY, quant.CHECK, at(17), says(already), no_prices)["posts"] == 1


def test_repeats_dont_use_up_the_places_for_new_checks(path):
    entry, post = talk(path)
    reply = store.add_post(path, "momentum", DAY.isoformat(), "disagree", "It was between two strikes at 13:00.", reply_post=post)
    item = {"post": f"P{post}", "claim": "on a strike every time I looked", "source": f"J{entry}",
            "quote": "between the 673 and 674 strikes", "text": "Not every time."}
    items = [{**item, "already": f"P{reply}"}] * quant.MAX_CHECKS + [item]
    assert quant.take_step(path, CONFIG, DAY, quant.CHECK, at(17), answer(items), no_prices)["posts"] == 1


# --- the weekly review ---------------------------------------------------------------------

def test_a_review_may_only_use_numbers_it_was_given():
    prompt = "Bots: 1,210 trades, 61 lost, +5% on average."
    ok = {"kind": "review", "text": "61 of 1210 lost, about 5% each."}
    assert quant.parse_review(json.dumps([ok]), prompt) == [ok]
    assert quant.parse_review('[{"kind": "review", "text": "62 lost."}]', prompt) == []
    idea = {"kind": "test idea", "text": "Try a stop at 45%."}                    # a proposal brings new numbers
    assert quant.parse_review(json.dumps([idea, idea, {"kind": "order", "text": "Buy."}]), prompt) == [idea]


def test_the_review_is_posted_even_when_the_model_fails(path):
    option(path, "agent_morning", -40)
    spots(path, {(10, 29): 700.0, (15, 59): 699.0})
    out = quant.take_step(path, CONFIG, DAY, quant.REVIEW, at(17), answer("sorry", tokens=70))
    assert (out["status"], out["posts"], out["tokens"]) == ("ok", 1, 70)
    post, = store.posts(path, DAY.isoformat())
    assert "made 1 different option trades and lost on 1" in post["text"] and "went the other way" in post["text"]


def test_comments_hang_under_the_counts_and_a_week_without_losses_is_silent(path):
    assert quant.take_step(path, CONFIG, DAY, quant.REVIEW, at(17), answer([]))["posts"] == 0
    option(path, "agent_morning", -40)
    spots(path, {(10, 29): 700.0, (15, 59): 699.0})
    quant.take_step(path, CONFIG, DAY, quant.REVIEW, at(17), answer([{"kind": "review", "text": "Too little to say."}]))
    root, comment = store.posts(path, DAY.isoformat())
    assert comment["reply_post"] == root["id"] and comment["text"] == "Too little to say."


def test_the_week_ends_on_its_last_session():
    last = lambda d: quant.is_last_session_of_week(CONFIG, date(2026, 12, d))     # noqa: E731
    assert last(24) and last(18)                                 # Christmas Eve, and an ordinary Friday
    assert not last(17) and not last(23)


# --- order, and who sees it -------------------------------------------------------------------

def run(path, now, complete, config=CONFIG):
    out = forum.run_due(path, config, now, complete, no_prices)
    return out and out["author"]


def test_the_quant_opens_and_closes_the_discussion(path, monkeypatch):
    monkeypatch.setattr(quant, "post_scoreboard", lambda *a: 1)
    says = answer([{"kind": "finding", "text": "Thin day."}])
    assert run(path, at(16, 29), says) is None
    order = [run(path, at(17), says) for _ in range(5)]
    assert order[0] == quant.SCOREBOARD and set(order[1:3]) == {"momentum", "contrarian"} and order[3:] == [quant.CHECK, None]
    eve = at(14, 0, date(2026, 12, 24))
    assert [run(path, eve, says) for _ in range(6)][3:] == [quant.CHECK, quant.REVIEW, None]


def test_no_posts_no_check_and_a_broken_scoreboard_holds_nobody_up(path, monkeypatch):
    def broken(*a):
        raise RuntimeError("no books")
    monkeypatch.setattr(quant, "post_scoreboard", broken)
    order = [run(path, at(17), answer([])) for _ in range(5)]
    assert order[:2] == [quant.SCOREBOARD] * 2 and set(order[2:4]) == {"momentum", "contrarian"} and order[4] is None


def test_the_quant_stays_under_the_token_cap_and_can_be_switched_off(path, monkeypatch):
    monkeypatch.setattr(quant, "post_scoreboard", lambda *a: 1)
    big = answer([{"kind": "finding", "text": "Thin day."}], tokens=600)
    assert [run(path, at(17), big) for _ in range(4)][3] is None              # two turns used 1,200 of 1,000
    off = {**CONFIG, "forum": {**CONFIG["forum"], "max_tokens_per_day": None, "quant": {"enabled": False}}}
    assert {run(path, at(17, 0, date(2026, 12, 23)), big, off) for _ in range(3)} == {"momentum", "contrarian", None}


def test_only_the_forum_trader_reads_the_quant(path):
    real, now = load_settings(), datetime.now(NY)
    store.add_post(path, "quant", now.date().isoformat(), "fact check", "ZEBRA fell, it did not rise.")
    market = MarketState(open=True, today="2026-12-23", minutes_to_close=200)
    for a in real["llm_agents"]:
        text = prompts.briefing(path, real, a, {"cash": 5000}, market, "dry_run", now)
        assert ("Quant, " in text and "ZEBRA fell" in text) == (a["name"] == "forum")
    assert "quant" not in [a["name"] for a in real["llm_agents"]] + real["forum"]["members"]


def test_the_page_shows_the_quant_with_a_face(path):
    from webapi.forum import forum_payload
    store.add_post(path, "quant", datetime.now(NY).date().isoformat(), "fact check", "Not so.")
    page = forum_payload(path, load_settings())
    assert page["threads"][0]["kind"] == "Fact check" and page["discussion"]["quant"]
    assert page["writers"]["quant"]["kind"] == "Quant" and page["writers"]["quant"]["avatar"]["accessory"] == "glasses"
