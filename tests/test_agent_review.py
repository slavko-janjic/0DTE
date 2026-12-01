"""The review arithmetic of LLM_AGENT_RULES.md, on made-up trades whose numbers
are worked out by hand in the comments."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from analytics import agent_review as review
from storage import agent_journal as journal
from storage import agent_ledger as ledger
from storage import db as storage

START = date(2026, 12, 7)
FIRST, FINAL = date(2027, 3, 8), date(2027, 6, 7)


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "t.db")
    storage.init_db(p)
    for agent in ("momentum", "gamma", "event"):
        ledger.ensure_account(p, agent, 5000)
    return p


def fill(path, agent, side, price, qty=1, at="2026-12-07T16:00:00+00:00", jid=1, symbol="TSLA", kind=None,
         fees=0.0, **ctx):
    """Book one fill at a chosen moment. kind None = the share, else call/put."""
    ctx.setdefault("equity", 5000.0)
    asset = "option" if kind else "stock"
    r = ledger.record_fill(path, agent=agent, instrument=f"{symbol} {kind}" if kind else symbol, asset=asset,
                           symbol=symbol, option_type=kind, strike=600 if kind else None,
                           expiration="2026-12-07" if kind else None, multiplier=100 if kind else 1, side=side,
                           qty=qty, price=price, fees=fees, venue="sim", journal_id=jid, context=ctx)
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_fills SET at = ? WHERE id = (SELECT MAX(id) FROM agent_fills)", (at,))
        if side == "buy":
            n = conn.execute("SELECT COUNT(*) FROM agent_fills WHERE position_id = ?", (r["position_id"],)).fetchone()[0]
            if n == 1:
                conn.execute("UPDATE agent_positions SET opened_at = ? WHERE id = ?", (at, r["position_id"]))
        else:
            conn.execute("UPDATE agent_positions SET closed_at = ? WHERE id = ? AND status = 'closed'",
                         (at, r["position_id"]))


def only(path, agent, control, **kw):
    trades = review.load_trades(path, agent, control, **kw)
    assert len(trades) == 1
    return trades[0]


# --- one trade at a time -------------------------------------------------------

def test_a_share_trade_against_the_same_dollars_of_spy(path):
    # 10 TSLA 100 -> 110 = +100 = +2.0%. 1,000 dollars of SPY 500 -> 510 = 2 shares = +20 = +0.4%.
    fill(path, "momentum", "buy", 100.0, 10, spot=100.0, spy=500.0)
    fill(path, "momentum", "sell", 110.0, 10, spot=110.0, spy=510.0)
    t = only(path, "momentum", "spy")
    assert (t["pnl_pct"], t["control_pct"], t["excess_pct"]) == pytest.approx((2.0, 0.4, 1.6))


def test_partial_sells_shrink_the_spy_position_in_step(path):
    # 10 at 100 (2 SPY at 500). Half out: 1 SPY at 510 = +10. Rest: 1 SPY at 490 = -10. Control 0.
    fill(path, "momentum", "buy", 100.0, 10, spot=100.0, spy=500.0)
    fill(path, "momentum", "sell", 110.0, 5, spot=110.0, spy=510.0)
    fill(path, "momentum", "sell", 100.0, 5, spot=100.0, spy=490.0)
    t = only(path, "momentum", "spy")
    assert (t["pnl_pct"], t["control_pct"]) == pytest.approx((1.0, 0.0))


def test_a_calls_spy_exposure_is_its_delta_dollars(path):
    # 1 call, delta 0.5, share 600: 0.5 x 100 x 600 = 30,000 = 60 SPY at 500; SPY +1 = +60 = +1.2%.
    fill(path, "momentum", "buy", 2.0, kind="call", spot=600.0, spy=500.0, delta=0.5, fees=1.0)
    fill(path, "momentum", "sell", 3.0, kind="call", spot=610.0, spy=501.0, delta=0.6, fees=1.0)
    t = only(path, "momentum", "spy")
    assert (t["pnl_pct"], t["control_pct"]) == pytest.approx((1.96, 1.2))      # 100 - 2 fees = 98


def test_a_puts_spy_exposure_is_short(path):
    fill(path, "momentum", "buy", 2.0, kind="put", spot=600.0, spy=500.0, delta=-0.5)
    fill(path, "momentum", "sell", 2.0, kind="put", spot=600.0, spy=499.0, delta=-0.5)
    assert only(path, "momentum", "spy")["control_pct"] == pytest.approx(1.2)  # short 60 SPY, -1 = +60


def test_the_coin_control_is_the_average_of_both_sides(path):
    # Call 2.00 -> 3.00 = +100. Put 2.20 -> 1.20 = -100. Average 0, so all +100 = +2% is skill.
    fill(path, "gamma", "buy", 2.0, kind="call", spot=600.0, spy=500.0, own_ask=2.0, other_ask=2.2)
    fill(path, "gamma", "sell", 3.0, kind="call", spot=601.0, spy=500.0, own_bid=3.0, other_bid=1.2)
    t = only(path, "gamma", "coin")
    assert (t["pnl_pct"], t["control_pct"], t["excess_pct"]) == pytest.approx((2.0, 0.0, 2.0))


def test_the_coin_pays_the_same_fees(path):
    # Both sides lose nothing but 2 dollars of fees: no skill either way.
    fill(path, "gamma", "buy", 2.0, kind="call", spot=600.0, spy=500.0, own_ask=2.0, other_ask=2.0, fees=1.0)
    fill(path, "gamma", "sell", 2.0, kind="call", spot=600.0, spy=500.0, own_bid=2.0, other_bid=2.0, fees=1.0)
    t = only(path, "gamma", "coin")
    assert t["pnl_pct"] == pytest.approx(-0.04) and t["excess_pct"] == pytest.approx(0.0)


def test_the_coin_holds_to_expiry_when_the_agent_does(path):
    # Call expires at 605 worth 5; the 600 put is worth 0. (300 + -200) / 2 = 50 control.
    fill(path, "gamma", "buy", 2.0, kind="call", spot=600.0, spy=500.0, own_ask=2.0, other_ask=2.0)
    fill(path, "gamma", "expire", 5.0, kind="call", spot=605.0, spy=500.0)
    t = only(path, "gamma", "coin")
    assert (t["pnl_pct"], t["control_pct"]) == pytest.approx((6.0, 1.0))


def test_a_straddle_is_one_trade_against_zero(path):
    fill(path, "event", "buy", 2.0, kind="call", spot=600.0, spy=500.0, delta=0.5)
    fill(path, "event", "buy", 2.0, kind="put", spot=600.0, spy=500.0, delta=-0.5)
    fill(path, "event", "sell", 5.0, kind="call", spot=610.0, spy=505.0, delta=0.9)
    fill(path, "event", "sell", 0.5, kind="put", spot=610.0, spy=505.0, delta=-0.1)
    t = only(path, "event", "event")
    assert (t["pnl_pct"], t["control_pct"]) == pytest.approx((3.0, 0.0))       # +300 - 150


def test_a_directional_event_trade_uses_spy(path):
    fill(path, "event", "buy", 100.0, 10, spot=100.0, spy=500.0)
    fill(path, "event", "sell", 100.0, 10, spot=100.0, spy=510.0)
    assert only(path, "event", "event")["control_pct"] == pytest.approx(0.4)


def test_a_call_and_a_put_from_different_decisions_are_two_trades(path):
    for jid, kind, delta in ((1, "call", 0.5), (2, "put", -0.5)):
        fill(path, "event", "buy", 2.0, kind=kind, jid=jid, spot=600.0, spy=500.0, delta=delta)
        fill(path, "event", "sell", 2.0, kind=kind, jid=jid, spot=600.0, spy=500.0, delta=delta)
    assert len(review.load_trades(path, "event", "event")) == 2


def test_an_open_trade_and_half_a_straddle_do_not_count(path):
    fill(path, "event", "buy", 2.0, kind="call", spot=600.0, spy=500.0, delta=0.5)
    fill(path, "event", "buy", 2.0, kind="put", spot=600.0, spy=500.0, delta=-0.5)
    fill(path, "event", "sell", 5.0, kind="call", spot=610.0, spy=505.0, delta=0.9)
    assert review.load_trades(path, "event", "event") == []


def test_a_trade_without_control_data_is_flagged_not_scored(path):
    fill(path, "momentum", "buy", 100.0, 10, spot=100.0, spy=500.0)
    fill(path, "momentum", "sell", 110.0, 10, spot=110.0)                       # SPY missing at the exit
    t = only(path, "momentum", "spy")
    assert t["excess_pct"] is None and t["pnl_pct"] == pytest.approx(2.0)


def test_a_review_only_sees_trades_closed_by_its_date(path):
    fill(path, "momentum", "buy", 100.0, 10, spot=100.0, spy=500.0)
    fill(path, "momentum", "sell", 110.0, 10, spot=110.0, spy=510.0, at="2026-12-20T16:00:00+00:00")
    assert review.load_trades(path, "momentum", "spy", as_of=date(2026, 12, 19)) == []
    assert len(review.load_trades(path, "momentum", "spy", as_of=date(2026, 12, 20))) == 1


def test_clusters_are_entry_days_for_the_coin_and_entry_weeks_for_the_rest(path):
    # 2026-12-08 02:00 UTC is still Monday the 7th in New York
    for at in ("2026-12-07T16:00:00+00:00", "2026-12-08T02:00:00+00:00", "2026-12-11T16:00:00+00:00"):
        fill(path, "gamma", "buy", 2.0, kind="call", at=at, spot=600.0, spy=500.0, own_ask=2.0, other_ask=2.0)
        fill(path, "gamma", "sell", 2.0, kind="call", at=at, spot=600.0, spy=500.0, own_bid=2.0, other_bid=2.0)
        fill(path, "momentum", "buy", 100.0, at=at, spot=100.0, spy=500.0)
        fill(path, "momentum", "sell", 100.0, at=at, spot=100.0, spy=500.0)
    days = [t["cluster"] for t in review.load_trades(path, "gamma", "coin")]
    weeks = [t["cluster"] for t in review.load_trades(path, "momentum", "spy")]
    assert days == ["2026-12-07", "2026-12-07", "2026-12-11"] and len(set(weeks)) == 1


# --- statistics ------------------------------------------------------------------

def made(excess, opened=START, every=7, pnl=None):
    """Trades with given excess, one cluster each, closing the day they open."""
    return [{"opened": opened + timedelta(days=every * i), "closed": opened + timedelta(days=every * i),
             "cluster": f"c{opened}{i}", "excess_pct": x, "pnl_pct": x if pnl is None else pnl, "pnl": 1.0 if
             (x if pnl is None else pnl) > 0 else -1.0} for i, x in enumerate(excess)]


def test_trades_in_one_cluster_are_added_together():
    trades = made([1.0, 2.0, 3.0])
    trades[1]["cluster"] = trades[0]["cluster"]
    s = review.stats(trades)
    assert (s["clusters"], s["mean"]) == (2, 3.0)              # {3, 3}


def test_the_t_statistic():
    s = review.stats(made([1.0, 2.0, 3.0, 4.0]))               # mean 2.5, sd 1.290994, se 0.645497
    assert s["t"] == pytest.approx(3.872983) and s["mean_without_best"] == pytest.approx(2.0)


def test_unscored_trades_count_towards_profit_but_not_towards_excess():
    s = review.stats(made([1.0, 2.0]) + [{**made([0.0])[0], "excess_pct": None, "pnl": -50.0, "cluster": "x"}])
    assert s["clusters"] == 2 and s["net"] == -48.0 and s["unscored"] == 1


def test_drawdown_is_measured_on_daily_closes_from_the_start_balance():
    assert review.max_drawdown([4500.0, 5500.0, 3850.0, 6000.0], 5000.0) == pytest.approx(0.30)
    assert review.max_drawdown([4000.0], 5000.0) == pytest.approx(0.20)


@pytest.mark.parametrize("k, bar", [(1, 2.0), (6, 2.0), (7, 2.0), (8, 2.0393), (20, 2.4477)])
def test_the_bar_rises_once_more_than_seven_agents_have_run(k, bar):
    assert review.bar(k) == pytest.approx(bar, abs=1e-4)


# --- verdicts ----------------------------------------------------------------------

GOOD = [0.5, 1.5] * 10                  # 20 clusters, mean 1.0, t about 8.7
BAD = [-x for x in GOOD]
FLAT = [1.0, -1.0] * 10


def verdict(trades, as_of, drawdown=0.0):
    return review.verdict(trades, start=START, as_of=as_of, drawdown=drawdown, k=6)["verdict"]


def test_no_verdict_on_profit_before_three_months():
    assert verdict(made(GOOD, every=2), date(2027, 1, 4)) == "health review only"
    assert verdict(made(BAD, every=2), date(2027, 3, 7)) == "health review only"


def test_a_drawdown_past_the_limit_retires_at_any_time():
    assert verdict([], date(2026, 12, 20), drawdown=0.301) == "retire"
    assert verdict([], date(2026, 12, 20), drawdown=0.30) == "health review only"


def test_too_few_clusters_carries_on_and_ends_as_not_enough_data():
    few = made(GOOD[:19], every=2)
    assert verdict(few, FIRST) == "carry on"
    assert verdict(few, FINAL) == "not enough data"


def test_a_good_record_is_a_candidate_at_the_first_verdict():
    assert verdict(made(GOOD, every=2), FIRST) == "candidate"


@pytest.mark.parametrize("trades", [
    made(FLAT, every=2),                                             # no edge
    made(GOOD, every=2, pnl=-1.0)],                                  # beats its control but loses money
    ids=["no edge", "loses money"])
def test_what_is_not_a_candidate_carries_on(trades):
    assert verdict(trades, FIRST) == "carry on"


@pytest.mark.parametrize("change, reason", [
    ({"clusters": 19}, "clusters"), ({"t": 1.99}, "t "), ({"mean": 0.0}, "mean excess"),
    ({"mean_without_best": 0.0}, "best cluster"), ({"net": 0.0}, "net profit")])
def test_each_candidate_condition_counts_on_its_own(change, reason):
    good = {"clusters": 20, "mean": 1.0, "t": 2.0, "mean_without_best": 0.5, "net": 10.0}
    assert review.candidate(good, 0.30, 2.0) == []
    failed = review.candidate({**good, **change}, 0.30, 2.0)
    assert len(failed) == 1 and reason in failed[0]
    assert "drawdown" in review.candidate(good, 0.301, 2.0)[0]


def test_a_clearly_bad_record_is_retired_at_the_first_verdict():
    assert verdict(made(BAD, every=2), FIRST) == "retire"


def test_passing_twice_with_twenty_new_clusters_confirms():
    later = made(GOOD, opened=FIRST + timedelta(days=1), every=2)
    assert verdict(made(GOOD, every=2) + later, FINAL) == "confirmed"


def test_nineteen_new_clusters_do_not_confirm():
    later = made(GOOD[:19], opened=FIRST + timedelta(days=1), every=2)
    assert verdict(made(GOOD, every=2) + later, FINAL) == "retire"


def test_new_clusters_must_be_positive_on_their_own():
    later = made([-0.1] * 20, opened=FIRST + timedelta(days=1), every=2, pnl=0.1)
    assert review.candidate(review.stats(made(GOOD, every=2) + later), 0.0, 2.0) == []    # pooled it still passes
    assert verdict(made(GOOD, every=2) + later, FINAL) == "retire"


def test_a_trade_opened_before_the_first_verdict_is_not_a_new_cluster():
    carried = made(GOOD, opened=FIRST - timedelta(days=1), every=0)
    for i, t in enumerate(carried):
        t["cluster"], t["closed"] = f"carried{i}", FIRST + timedelta(days=5)
    assert verdict(made(GOOD, every=2) + carried, FINAL) == "retire"


def test_good_only_at_the_final_verdict_is_not_confirmed():
    later = made(GOOD * 2, opened=FIRST + timedelta(days=1), every=2)
    assert verdict(later, FINAL) == "retire"


def test_review_dates_follow_the_first_paper_day():
    assert review.review_dates(START) == {"health": date(2027, 1, 4), "first": FIRST, "final": FINAL}


# --- what the report reads from the database ------------------------------------------

def test_the_paper_start_is_the_first_live_run_in_new_york(path):
    journal.start_run(path, "momentum", "dry_run")
    assert review.paper_start(path, "momentum") is None
    rid = journal.start_run(path, "momentum", "live")
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_runs SET started_at = '2026-12-08T02:00:00+00:00' WHERE id = ?", (rid,))
    assert review.paper_start(path, "momentum") == START


def test_only_agents_that_ran_on_paper_count_towards_k(path):
    journal.start_run(path, "momentum", "live")
    journal.start_run(path, "momentum-v2", "live")
    journal.start_run(path, "gamma", "dry_run")
    assert review.agents_ever(path) == 2


def test_account_return_and_spy_start_from_the_close_before_the_first_paper_day(path):
    for day, eq, spy in (("2026-12-04", 5000.0, 500.0), ("2026-12-07", 5100.0, 505.0), ("2026-12-08", 5250.0, 510.0)):
        ledger.record_close(path, "momentum", day, equity=eq, cash=eq, stale_marks=0, spy=spy)
    r = review.account_return(path, "momentum", START, date(2026, 12, 8), 5000.0)
    assert (r["agent_pct"], r["spy_pct"]) == pytest.approx((5.0, 2.0))


def test_the_report_says_so_before_any_paper_run(path):
    text = review.report(path, {"llm_agents": [{"name": "momentum", "control": "spy"}]}, date(2026, 12, 4))
    assert "momentum" in text and "not on paper yet" in text


def test_the_report_gives_a_verdict_per_agent(path):
    rid = journal.start_run(path, "momentum", "live")
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_runs SET started_at = '2026-12-07T15:00:00+00:00' WHERE id = ?", (rid,))
    fill(path, "momentum", "buy", 100.0, 10, spot=100.0, spy=500.0)
    fill(path, "momentum", "sell", 110.0, 10, spot=110.0, spy=510.0)
    text = review.report(path, {"llm_agents": [{"name": "momentum", "control": "spy"}]}, FIRST)
    assert "carry on" in text and "1 of 20 clusters" in text


# --- gate 1: the practice week -----------------------------------------------------------

GATE_CONFIG = {"market_hours": {"timezone": "America/New_York", "open": "09:30", "close": "16:00"},
               "market_half_days": ["2026-12-24"], "market_holidays": ["2026-12-25"],
               "llm_agents": [{"name": "momentum", "at": ["09:50", "15:20"], "max_tokens_per_day": 100}]}


def run_at(path, iso, status="ok", tokens=40, mode="dry_run"):
    rid = journal.start_run(path, "momentum", mode)
    journal.finish_run(path, rid, status, tokens_in=tokens)
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_runs SET started_at = ? WHERE id = ?", (iso, rid))
    return rid


def gate(path, a, b):
    return review.gate1(path, GATE_CONFIG, GATE_CONFIG["llm_agents"][0], a, b)


def test_gate1_counts_scheduled_wake_ups_and_the_ones_that_worked(path):
    run_at(path, "2026-12-07T14:50:30+00:00")                  # Monday 09:50 ET
    run_at(path, "2026-12-07T20:20:30+00:00", status="error")  # Monday 15:20 ET
    run_at(path, "2026-12-08T14:51:00+00:00")                  # Tuesday 09:50; 15:20 never ran
    g = gate(path, date(2026, 12, 7), date(2026, 12, 8))
    assert (g["scheduled"], g["ok"]) == (4, 2) and not g["wake_ups_pass"]


def test_two_runs_in_one_slot_count_once(path):
    run_at(path, "2026-12-07T14:50:30+00:00")
    run_at(path, "2026-12-07T15:10:00+00:00")
    assert gate(path, date(2026, 12, 7), date(2026, 12, 7))["ok"] == 1


def test_gate1_skips_weekends_holidays_and_slots_after_an_early_close(path):
    assert gate(path, date(2026, 12, 24), date(2026, 12, 27))["scheduled"] == 1      # only the 24th at 09:50


def test_gate1_checks_the_daily_token_cap(path):
    run_at(path, "2026-12-07T14:50:30+00:00", tokens=60)
    run_at(path, "2026-12-07T20:20:30+00:00", tokens=60)
    g = gate(path, date(2026, 12, 7), date(2026, 12, 7))
    assert g["max_tokens"] == 120 and not g["tokens_pass"] and g["wake_ups_pass"]


def test_gate1_flags_wake_ups_that_looked_nothing_up(path):
    for iso, status, lookups in (("2026-12-07T14:50:30+00:00", "ok", 0), ("2026-12-07T20:20:30+00:00", "ok", 3),
                                 ("2026-12-08T14:50:30+00:00", "error", 0), ("2026-12-08T20:20:30+00:00", "ok", None)):
        rid = run_at(path, iso, status=status)
        with storage.connect(path) as conn:
            conn.execute("UPDATE agent_runs SET lookups = ? WHERE id = ?", (lookups, rid))
    g = gate(path, date(2026, 12, 7), date(2026, 12, 8))
    assert g["blind"] == ["2026-12-07T14:50:30+00:00"]     # failed runs and runs from before the count don't qualify
    text = review.gate1_report(path, GATE_CONFIG, date(2026, 12, 7), date(2026, 12, 8))
    assert "1 wake-up(s) looked nothing up: 2026-12-07 09:50" in text
    clean = review.gate1_report(path, GATE_CONFIG, date(2026, 12, 9), date(2026, 12, 9))
    assert "looked nothing up" not in clean


def test_gate1_lists_dry_orders_for_the_hand_check(path):
    rid = run_at(path, "2026-12-07T14:50:30+00:00")
    jid = journal.add_entry(path, "momentum", rid, "open", "A thesis.", ticker="TSLA", evidence="A source.", stop=95)
    journal.attach_order(path, jid, {"status": "dry_run", "instrument": "TSLA", "side": "buy", "qty": 2, "price": 100.0})
    journal.attach_order(path, jid, {"status": "rejected", "rule": "x", "instrument": "TSLA"})
    g = gate(path, date(2026, 12, 7), date(2026, 12, 7))
    assert [(o["instrument"], o["stop"], o["evidence"]) for o in g["orders"]] == [("TSLA", 95.0, "A source.")]
