"""The day report: what went wrong today, without digging. Monday 2026-12-07,
slots 09:50 and 15:20 ET (14:50 and 20:20 UTC), close 16:00 ET."""
import sqlite3
from datetime import date, datetime, timezone

import pytest

import agent_review as cli
from analytics import agent_day
from storage import agent_journal as journal
from storage import agent_ledger as ledger
from storage import db as storage

DAY = date(2026, 12, 7)
AM, PM = "2026-12-07T14:50:30+00:00", "2026-12-07T20:20:30+00:00"
NIGHT = datetime(2026, 12, 7, 21, 30, tzinfo=timezone.utc)       # 16:30 ET
CONFIG = {"market_hours": {"timezone": "America/New_York", "open": "09:30", "close": "16:00"},
          "market_half_days": ["2026-12-24"], "market_holidays": ["2026-12-25"],
          "llm_agents": [{"name": "momentum", "at": ["09:50", "15:20"], "max_tokens_per_day": 100, "mode": "dry_run"}]}


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "t.db")
    storage.init_db(p)
    ledger.ensure_account(p, "momentum", 5000)
    return p


def run(path, at, status="ok", tokens=40, lookups=3, thinking=50, **kw):
    rid = journal.start_run(path, "momentum", "dry_run")
    if status != "running":
        journal.finish_run(path, rid, status, tokens_in=tokens, turns=5, lookups=lookups, thinking_tokens=thinking, **kw)
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_runs SET started_at = ? WHERE id = ?", (at, rid))
    return rid


def close(path, day="2026-12-07", stale=0):
    ledger.record_close(path, "momentum", day, equity=5000, cash=5000, stale_marks=stale, spy=700)


def look(path, now=NIGHT, day=DAY, log=(), price=lambda s: None, config=CONFIG):
    return agent_day.day_report(path, config, day, now, log_lines=log, price=price)


def order(path, instrument="MSFT", price=478.0, qty=1, stop=400.0, at=AM, status="dry_run"):
    rid = run(path, at)
    jid = journal.add_entry(path, "momentum", rid, "open", "A thesis.", ticker=instrument, stop=stop)
    journal.attach_order(path, jid, {"status": status, "instrument": instrument, "side": "buy", "qty": qty, "price": price})
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_journal SET at = ? WHERE id = ?", (at, jid))


def test_a_clean_day_says_so(path):
    run(path, AM), run(path, PM), close(path)
    text = look(path)
    assert text.splitlines()[0] == "Monday 2026-12-07 (as of 16:30 ET): all good"
    assert "momentum: wake-ups 2 of 2, 80 of 100 tokens" in text
    assert "09:50  ok" in text and "3 lookup(s)" in text and "thinking 50" in text


@pytest.mark.parametrize("bad, says", [
    (dict(lookups=0), "momentum 15:20: looked nothing up"),
    (dict(status="error", error="no result from the model"), "momentum 15:20: error - no result from the model"),
    (dict(status="timeout"), "momentum 15:20: timeout"),
    (dict(status="running"), "momentum 15:20: still running after 1h 9m"),
    (dict(tokens=61), "momentum: token cap broken, 101 of 100"),
])
def test_what_needs_attention_is_at_the_top(path, bad, says):
    run(path, AM), run(path, PM, **bad), close(path)
    lines = look(path).splitlines()
    assert lines[0].endswith("1 thing to look at") and lines[1].strip() == f"! {says}"


def test_a_run_in_progress_is_not_a_problem(path):
    run(path, AM), run(path, PM, status="running")
    now = datetime(2026, 12, 7, 20, 22, tzinfo=timezone.utc)
    assert "all good" in look(path, now=now).splitlines()[0]


def test_a_run_from_before_lookups_were_counted_is_not_called_blind(path):
    run(path, AM), run(path, PM, lookups=None, thinking=None), close(path)
    assert "all good" in look(path).splitlines()[0]


def test_a_missed_slot_is_reported_and_a_later_one_is_not(path):
    noon = datetime(2026, 12, 7, 17, 0, tzinfo=timezone.utc)
    text = look(path, now=noon)
    assert "! momentum 09:50: no wake-up" in text and "15:20  not due yet" in text
    assert "! momentum 15:20" not in text


def test_a_slot_gets_its_tick_before_it_counts_as_missed(path):
    just = datetime(2026, 12, 7, 14, 52, tzinfo=timezone.utc)          # 09:52, the runner ticks every minute
    assert "all good" in look(path, now=just).splitlines()[0]


def test_a_cap_skip_is_named_from_the_log(path):
    run(path, AM), close(path)
    local = datetime(2026, 12, 7, 20, 21, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S,000")
    log = [f"{local} INFO momentum: daily token cap reached, skipping"]
    assert "! momentum 15:20: skipped by the token cap" in look(path, log=log)
    assert "! momentum 15:20: no wake-up" in look(path, log=[l.replace("momentum", "gamma") for l in log])


def test_the_days_log_errors_are_listed_and_other_days_are_not(path):
    run(path, AM), run(path, PM), close(path)
    stamp = lambda h, d=7: datetime(2026, 12, d, h, 0, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S,000")
    log = [f"{stamp(18)} ERROR exit check failed", "Traceback (most recent call last):", f"{stamp(18, 4)} ERROR old",
           f"{stamp(18)} INFO fine", f"{stamp(19)} ERROR exit check failed"]
    text = look(path, log=log)
    assert "1 thing to look at" in text and "! log, 2 times: ERROR exit check failed" in text and "old" not in text


def test_a_bad_ticker_an_agent_asked_for_is_a_note_not_a_problem(path):
    run(path, AM), run(path, PM), close(path)
    at = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S,000")
    text = look(path, log=[f"{at} ERROR $PSTG: possibly delisted; no price data found  (period=6mo)"])
    assert "all good" in text.splitlines()[0]
    assert "Log notes:\n  1 time: ERROR $PSTG: possibly delisted; no price data found  (period=6mo)" in text


def test_a_day_that_has_not_started_is_not_called_good(path):
    early = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)                # 09:00 ET
    assert look(path, now=early).splitlines()[0].endswith("nothing due yet")
    run(path, AM)
    assert look(path, now=datetime(2026, 12, 7, 15, 0, tzinfo=timezone.utc)).splitlines()[0].endswith("all good")


def test_long_summaries_are_cut(path):
    run(path, AM, summary="S" * 300), run(path, PM, summary="short"), close(path)
    text = look(path)
    assert "S" * 109 + "\u2026" in text and "S" * 110 not in text and "- short" in text


def test_a_cap_skip_belongs_to_its_own_slot(path):
    at = datetime(2026, 12, 7, 14, 51, tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S,000")
    text = look(path, log=[f"{at} INFO momentum: daily token cap reached, skipping"])
    assert "! momentum 09:50: skipped by the token cap" in text and "! momentum 15:20: no wake-up" in text


def test_a_failed_wake_up_is_not_counted_as_done(path):
    run(path, AM), run(path, PM, status="error"), close(path)
    assert "momentum: wake-ups 1 of 2" in look(path)


def test_a_half_day_closes_at_one(path):
    half = date(2026, 12, 24)
    run(path, "2026-12-24T14:50:30+00:00")
    at = lambda h, m: datetime(2026, 12, 24, h, m, tzinfo=timezone.utc)
    assert "momentum: wake-ups 1 of 1" in look(path, day=half, now=at(17, 30))
    assert "no close recorded" not in look(path, day=half, now=at(17, 30))        # 12:30 ET
    assert "no close recorded" in look(path, day=half, now=at(18, 30))            # 13:30 ET


def test_the_close_row_is_only_expected_after_the_close(path):
    run(path, AM), run(path, PM)
    assert "! momentum: no close recorded" in look(path)
    assert "no close recorded" not in look(path, now=datetime(2026, 12, 7, 20, 40, tzinfo=timezone.utc))
    close(path, stale=2)
    assert "! momentum: the close used 2 stale price(s)" in look(path)


def test_agents_that_are_off_are_not_expected_to_run(path):
    cfg = {**CONFIG, "llm_agents": [CONFIG["llm_agents"][0] | {"mode": False}]}
    text = look(path, config=cfg)
    assert "all good" in text.splitlines()[0] and "momentum: off" in text


def test_a_day_without_a_session_is_said_plainly(path):
    assert look(path, day=date(2026, 12, 25)) == "Friday 2026-12-25: no session"
    assert look(path, day=date(2026, 12, 6)) == "Sunday 2026-12-06: no session"


def test_a_run_outside_every_slot_is_shown(path):
    run(path, "2026-12-07T14:40:00+00:00"), run(path, AM), run(path, PM), close(path)     # 09:40, by hand
    assert "09:40  ok" in look(path)


def test_rejections_are_listed(path):
    run(path, AM), run(path, PM), close(path)
    ledger.record_rejection(path, "momentum", "no_control_data", "SPY quote missing", {})
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_rejections SET at = ?", (AM,))
    text = look(path)
    assert "rejected 09:50 no_control_data: SPY quote missing" in text
    with storage.connect(path) as conn:
        assert conn.execute("SELECT seen FROM agent_rejections").fetchone()[0] == 0     # still unseen by the agent


def test_practice_trades_are_priced_now(path):
    order(path, qty=2), run(path, PM), close(path)
    assert "momentum buy 2 MSFT at 478.00 on 2026-12-07, stop 400.00: now 488.00, +20.00 (+2.1%)" in \
        look(path, price=lambda s: {"MSFT": 488.0}[s])
    assert "now 390.00, -176.00 (-18.4%), BELOW ITS STOP" in look(path, price=lambda s: 390.0)
    assert "MSFT at 478.00 on 2026-12-07, stop 400.00: no price now" in look(path)


def test_practice_options_and_rejected_orders_are_not_priced_as_shares(path):
    order(path, instrument="QQQ 2026-12-18 680C", price=5.7, stop=None)
    order(path, instrument="AAPL", status="rejected", at=PM)
    text = look(path, price=lambda s: 1 / 0)
    assert "QQQ 2026-12-18 680C at 5.70 on 2026-12-07, stop none: option, not priced here" in text
    assert "AAPL" not in text


def test_old_practice_trades_drop_out(path):
    order(path, at="2026-11-20T15:00:00+00:00")
    assert "MSFT" not in look(path, price=lambda s: 488.0)


def test_a_price_that_fails_does_not_break_the_report(path):
    order(path), run(path, PM), close(path)

    def broken(symbol):
        raise OSError("offline")
    assert "no price now" in look(path, price=broken)


def test_the_command_changes_nothing_and_defaults_to_today(path, monkeypatch, capsys, tmp_path):
    run(path, AM), close(path)
    monkeypatch.setattr(cli, "load_settings", lambda: CONFIG)
    monkeypatch.setattr(cli, "database_path", lambda c: path)
    monkeypatch.setattr(cli, "LOG_PATH", tmp_path / "missing.log")
    dump = lambda: "\n".join(sqlite3.connect(path).iterdump())
    before = dump()
    assert cli.main(["--day", "2026-12-07"]) == 0
    assert "momentum: wake-ups 1 of 2" in capsys.readouterr().out
    assert cli.main(["--day"]) == 0
    assert datetime.now(agent_day.ET).date().isoformat() in capsys.readouterr().out
    assert dump() == before


# --- leveraged ETFs decay when held for weeks (decided 2026-12-06: flag it) ---
def plan(path, ticker, hold_until, at=AM):
    rid = run(path, at)
    jid = journal.add_entry(path, "momentum", rid, "open", "A thesis.", ticker=ticker, stop=1.0,
                            hold_until=hold_until)
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_journal SET at = ? WHERE id = ?", (at, jid))


def test_a_leveraged_etf_planned_for_weeks_is_flagged(path):
    plan(path, "TQQQ", "2026-12-24"), run(path, PM), close(path)
    assert "  ! momentum: plans to hold TQQQ (3x, resets daily) until 2026-12-24" in look(path)


def test_a_short_leveraged_hold_or_a_plain_long_hold_is_not(path):
    plan(path, "TQQQ", "2026-12-11"), plan(path, "MSFT", "2027-02-05", at=PM), close(path)
    assert look(path).startswith("Monday 2026-12-07 (as of 16:30 ET): all good")


def test_a_leveraged_etf_held_for_over_a_week_is_flagged(path):
    run(path, AM), run(path, PM), close(path)
    ledger.record_fill(path, agent="momentum", instrument="SQQQ", asset="stock", symbol="SQQQ",
                       option_type=None, strike=None, expiration=None, multiplier=1, side="buy",
                       qty=5, price=20.0, fees=0.0, venue="sim")
    assert "all good" in look(path)                                   # opened today
    with storage.connect(path) as conn:
        conn.execute("UPDATE agent_positions SET opened_at = '2026-11-27T15:00:00+00:00'")
    assert "  ! momentum: has held SQQQ (3x, resets daily) since 2026-11-27" in look(path)
