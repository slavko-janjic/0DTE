import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import agent_runner
from agents import prompts
from agents.desk import Desk
from agents.runner import run_agent
from broker.risk import MarketState
from broker.venues import Fill
from storage import agent_journal as journal
from storage import agent_ledger as ledger
from storage import db as storage
from storage import digests as dstore
from storage import feeds as fstore

OPEN = MarketState(open=True, today="2026-11-30", minutes_to_close=200)
AGENT = {"name": "momentum", "label": "Momentum swing", "starting_balance": 5000,
         "persona": "momentum.md", "deep_dives_per_run": 2}
CONFIG = {"market_hours": {"timezone": "America/New_York"}, "feeds": {"watchlist": ["QQQ", "TSLA"]}}


class FakeVenue:
    name = "sim"
    def quote(self, o): return 100.0
    def mark(self, p): return 100.0
    def fees(self, o, qty=None): return 0.0
    def execute(self, o, price): return Fill(price=price, qty=o.qty, venue="sim")


class FakeMD:
    def get_current_price(self, s): return 110.0
    def get_daily_bars(self, s, period="5d"):
        idx = pd.date_range("2026-06-01", periods=120, freq="B")
        return pd.DataFrame({"Close": [50 + i * 0.5 for i in range(120)], "Volume": [1000] * 120}, index=idx)
    def get_expirations(self, s): return ["2026-12-18", "2027-01-15"]
    def get_option_chain(self, s, e):
        df = pd.DataFrame([{"strike": k, "bid": 1.0, "ask": 1.1, "impliedVolatility": 0.4,
                            "volume": 5, "openInterest": 50} for k in range(80, 141, 5)])
        return SimpleNamespace(spot=110.0, expiration=e, calls=df, puts=df)
    def enrich_with_greeks(self, c): return c


def make_db(tmp_path):
    path = str(tmp_path / "t.db")
    storage.init_db(path)
    return path


def desk(path, mode="live", run_id=None):
    run_id = run_id or journal.start_run(path, "momentum", mode)
    return Desk(path, CONFIG, AGENT, run_id, mode, market_data=FakeMD(), venue=FakeVenue(), market=OPEN)


def test_order_needs_journal_from_this_run(tmp_path):
    path = make_db(tmp_path)
    d = desk(path)
    assert d.place_order(999, "TSLA", "buy", 1)["rule"] == "journal_required"
    assert "error" in d.write_journal("open", "too short")
    assert "stop" in d.write_journal("open", "TSLA is trending up on volume, above both averages.",
                                     ticker="TSLA")["error"]
    jid = d.write_journal("open", "TSLA is trending up on volume, above both averages.", ticker="tsla",
                          stop=95, target=120, confidence=60)["journal_id"]
    other = desk(path)                       # a later wake-up can't reuse it
    assert other.place_order(jid, "TSLA", "buy", 1)["rule"] == "journal_required"
    r = d.place_order(jid, "TSLA", "buy", 5)
    assert r["status"] == "filled" and d.orders_placed == 1
    assert ledger.open_positions(path, "momentum")[0]["qty"] == 5
    assert '"filled"' in journal.get_entry(path, jid)["orders_json"]
    nid = d.write_journal("no_action", "Nothing else meets the trend criteria today.")["journal_id"]
    assert d.place_order(nid, "TSLA", "buy", 1)["rule"] == "journal_required"


def test_dry_run_checks_but_never_fills(tmp_path):
    path = make_db(tmp_path)
    d = desk(path, mode="dry_run")
    jid = d.write_journal("open", "QQQ trend intact, buying a small starter position.", ticker="QQQ",
                          stop=90)["journal_id"]
    r = d.place_order(jid, "QQQ", "buy", 5)
    assert r["status"] == "dry_run" and r["price"] == 100.0
    assert d.place_order(jid, "QQQ", "buy", 50)["rule"] == "max_position_size"
    assert ledger.open_positions(path, "momentum") == []
    assert ledger.unseen_rejections(path, "momentum") == []     # previews log nothing


def test_reading_tools(tmp_path):
    path = make_db(tmp_path)
    d = desk(path)
    assert d.quote("tsla")["price"] == 110.0
    h = d.price_history("TSLA", "6mo")
    assert h["last_close"] == 109.5 and h["sma50"] is not None and h["change_pct"]["5d"] > 0
    oc = d.option_chain("TSLA")
    assert oc["expiration"] == "2026-12-18" and len(oc["calls"]) == 13
    assert "No 'market' card" in d.digest("market")
    dstore.insert_digest(path, "market", "**Calm.**")
    assert "**Calm.**" in d.digest("market")
    fstore.insert_news_items(path, [{"id": "1", "source": "s", "title": "Tesla up",
                                     "published_at": datetime.now(timezone.utc).isoformat(),
                                     "tickers": ["TSLA"]}])
    assert d.ticker_buzz("TSLA")["news"][0]["title"] == "Tesla up"
    assert d.use_deep_dive() and d.use_deep_dive() and not d.use_deep_dive()


def test_prompts(tmp_path):
    path = make_db(tmp_path)
    sp = prompts.system_prompt({}, AGENT)
    assert "Momentum swing" in sp and "$5,000" in sp and "buy strength" in sp and "20% of equity" in sp
    ledger.record_rejection(path, "momentum", "max_position_size", "too big", {})
    dstore.insert_digest(path, "news", "**Fed holds.**")
    b = prompts.briefing(path, CONFIG, AGENT, {"cash": 5000}, OPEN, "dry_run",
                         now=datetime(2026, 11, 30, 10, 0, tzinfo=ZoneInfo("America/New_York")))
    assert "Monday 2026-11-30 10:00" in b and "DRY RUN" in b and "max_position_size: too big" in b
    assert "BRIEFING CARD: news" in b and "QQQ, TSLA" in b


def test_run_agent_records_run_and_usage(tmp_path, monkeypatch):
    path = make_db(tmp_path)

    async def fake_drive(desk_obj, *a):
        jid = desk_obj.write_journal("no_action", "No setup met the trend rules this morning.")["journal_id"]
        assert jid
        res = SimpleNamespace(is_error=False, result="Stood aside: nothing trending cleanly.",
                              usage={"input_tokens": 1000, "cache_read_input_tokens": 9000, "output_tokens": 500},
                              total_cost_usd=0.05, duration_ms=30000, num_turns=4, subtype="success")
        return res, []

    monkeypatch.setattr("agents.desk.Desk.portfolio", lambda self, remark=True: {"cash": 5000})
    out = run_agent(path, CONFIG, AGENT, mode="dry_run", market=OPEN, drive=fake_drive)
    assert out["status"] == "ok" and out["tokens_in"] == 10000
    run = journal.recent_runs(path, "momentum")[0]
    assert run["summary"] == "Stood aside: nothing trending cleanly." and run["turns"] == 4
    assert dstore.usage_summary(path)["agent:momentum"]["calls"] == 1

    async def broken(*a):
        raise RuntimeError("cli missing")
    assert run_agent(path, CONFIG, AGENT, mode="dry_run", market=OPEN, drive=broken)["status"] == "error"


def _fake_sdk(monkeypatch, blocks, seen):
    import claude_agent_sdk as sdk

    async def query(prompt, options):
        seen.append(options)
        yield sdk.AssistantMessage(content=[sdk.ToolUseBlock(id=str(i), name=n, input={})
                                            for i, n in enumerate(blocks)], model="claude-sonnet-5-5")
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=2,
                                session_id="s", result="Stood aside.", total_cost_usd=0.01,
                                usage={"input_tokens": 10, "output_tokens": 20,
                                       "output_tokens_details": {"thinking_tokens": 7}})
    monkeypatch.setattr(sdk, "query", query)
    monkeypatch.setattr("agents.desk.Desk.portfolio", lambda self, remark=True: {"cash": 5000})


def test_a_wake_up_asks_for_its_effort_and_records_thinking_and_lookups(tmp_path, monkeypatch):
    path, seen = make_db(tmp_path), []
    _fake_sdk(monkeypatch, ["mcp__desk__get_quote", "WebSearch", "mcp__desk__write_journal"], seen)
    run_agent(path, CONFIG, AGENT | {"effort": "high"}, mode="dry_run", market=OPEN)
    run = journal.recent_runs(path, "momentum")[0]
    assert seen[0].effort == "high"
    assert (run["status"], run["effort"], run["lookups"], run["thinking_tokens"]) == ("ok", "high", 2, 7)


def test_reading_back_the_briefing_is_not_a_lookup(tmp_path, monkeypatch):
    path, seen = make_db(tmp_path), []
    _fake_sdk(monkeypatch, ["mcp__desk__get_portfolio", "mcp__desk__get_digest", "mcp__desk__write_journal",
                            "mcp__desk__place_order"], seen)
    run_agent(path, CONFIG, AGENT, mode="dry_run", market=OPEN)
    assert journal.recent_runs(path, "momentum")[0]["lookups"] == 0


def test_effort_is_never_left_to_the_service_default(tmp_path, monkeypatch):
    # 2026-12-01: the default stopped thinking at all between two wake-ups
    path, seen = make_db(tmp_path), []
    _fake_sdk(monkeypatch, [], seen)
    run_agent(path, CONFIG, AGENT, mode="dry_run", market=OPEN)
    assert seen[0].effort == "xhigh"
    from config import load_settings
    assert {a["effort"] for a in load_settings()["llm_agents"]} == {"xhigh"}


def test_a_run_that_failed_before_the_model_answered_has_no_lookup_count(tmp_path, monkeypatch):
    path = make_db(tmp_path)

    async def broken(*a):
        raise RuntimeError("cli missing")
    monkeypatch.setattr("agents.desk.Desk.portfolio", lambda self, remark=True: {"cash": 5000})
    run_agent(path, CONFIG, AGENT, mode="dry_run", market=OPEN, drive=broken)
    run = journal.recent_runs(path, "momentum")[0]
    assert run["status"] == "error" and run["thinking_tokens"] is None


def test_run_columns_are_added_to_an_older_database(tmp_path):
    conn = sqlite3.connect(tmp_path / "old.db")
    conn.execute("CREATE TABLE agent_runs (id INTEGER PRIMARY KEY, agent TEXT NOT NULL, started_at TEXT NOT NULL, "
                 "finished_at TEXT, mode TEXT NOT NULL, status TEXT NOT NULL, model TEXT)")
    for _ in range(2):
        journal.create_tables(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_runs)")}
    conn.close()
    assert {"model", "effort", "lookups", "thinking_tokens"} <= cols


def test_due_agents_schedule_mode_and_cap(tmp_path):
    path = make_db(tmp_path)
    ny = ZoneInfo("America/New_York")
    cfg = {"market_hours": {"timezone": "America/New_York"}, "llm_agents": [
        {"name": "a", "at": ["10:00"], "mode": "dry_run"},
        {"name": "b", "at": ["10:00"], "mode": "off"},
        {"name": "c", "at": ["10:00"], "max_tokens_per_day": 100}]}
    now = datetime(2026, 11, 30, 10, 5, tzinfo=ny)
    assert [a["name"] for a in agent_runner.due_agents(path, cfg, now, market_open=True)] == ["a", "c"]
    assert agent_runner.due_agents(path, cfg, now, market_open=False) == []
    rid = journal.start_run(path, "c", "dry_run")
    journal.finish_run(path, rid, "ok", tokens_in=150)
    real_now = datetime.now(timezone.utc)
    assert agent_runner.over_token_cap(path, cfg, cfg["llm_agents"][2], real_now)
    assert not agent_runner.over_token_cap(path, cfg, cfg["llm_agents"][0], real_now)


def test_agents_page_payload(tmp_path):
    from webapi.llm_agents import agents_payload
    path = make_db(tmp_path)
    cfg = {**CONFIG, "llm_agents": [AGENT | {"mode": "dry_run", "at": ["09:50"]}]}
    assert agents_payload(path, cfg)["agents"][0]["book"] is None
    d = desk(path)
    jid = d.write_journal("open", "TSLA is trending up on volume, above both averages.", ticker="TSLA",
                          stop=95)["journal_id"]
    d.place_order(jid, "TSLA", "buy", 5)
    a = agents_payload(path, cfg)["agents"][0]
    assert a["book"]["positions"][0]["instrument"] == "TSLA"
    assert a["journal"][0]["orders"][0]["status"] == "filled"
    assert a["runs"][0]["status"] == "running" and a["schedule"] == ["09:50"]


def test_benchmark_counts_from_the_first_paper_day(tmp_path):
    # Decided 2026-12-03: "vs SPY" restarts on the day paper fills begin, not on
    # the day the book was created (11-26..11-30, a week of dry runs earlier).
    from datetime import date
    from webapi.llm_agents import benchmark_start
    path = make_db(tmp_path)
    ledger.ensure_account(path, "momentum", 5000)          # the book opens today
    acct = ledger.get_account(path, "momentum")
    created = benchmark_start(AGENT, acct)
    assert benchmark_start(AGENT | {"paper_from": "2026-12-09"}, acct) == date(2026, 12, 9)
    assert benchmark_start(AGENT | {"paper_from": date(2026, 12, 9)}, acct) == date(2026, 12, 9)  # bare YAML date
    assert created is not None and benchmark_start(AGENT, None) is None
    cfg = {**CONFIG, "llm_agents": [AGENT | {"mode": "live", "paper_from": "2026-12-09"}]}
    from webapi.llm_agents import agents_payload
    assert agents_payload(path, cfg)["agents"][0]["stats"]["since"] == "2026-12-09"


def test_scan_trends(tmp_path):
    d = desk(make_db(tmp_path))
    rows = d.scan_trends(["tsla", "TSLA", "QQQ"])
    assert [r["symbol"] for r in rows] == ["TSLA", "QQQ"]
    assert rows[0]["above_sma20"] is True and rows[0]["sma20_over_sma50"] is True
    assert "weekly_closes" not in d.price_history("TSLA", weekly=False)


def test_agents_overview_cards_and_trades(tmp_path):
    from webapi.llm_agents import agents_payload
    path = make_db(tmp_path)
    cfg = {**CONFIG, "llm_agents": [AGENT | {"mode": "live"}, {"name": "contrarian", "mode": "off"}]}
    d = desk(path)
    jid = d.write_journal("open", "TSLA is trending up on volume, above both averages.", ticker="TSLA",
                          stop=95)["journal_id"]
    d.place_order(jid, "TSLA", "buy", 5)
    jid = d.write_journal("close", "TSLA closed below its 20-day average; trend broken.", ticker="TSLA")["journal_id"]
    d.place_order(jid, "TSLA", "sell", 5)
    body = agents_payload(path, cfg)
    mom, con = body["agents"]
    assert mom["avatar"]["accessory"] == "visor" and con["avatar"]["accessory"] == "brow"
    assert con["mood"] == "asleep" and mom["mood"] == "neutral"
    assert mom["stats"]["trades"] == 2 and mom["stats"]["closed"] == 1
    assert [t["side"] for t in body["trades"]] == ["sell", "buy"]
    assert body["trades"][0]["realized"] == 0.0 and "trend broken" in body["trades"][0]["reason"]


def test_mode_fails_safe(tmp_path):
    from agents.runner import agent_mode
    assert agent_mode({"mode": False}) == "off"          # YAML's bare off
    assert agent_mode({"mode": "LIVE"}) == "off"
    assert agent_mode({}) == "dry_run" and agent_mode({"mode": "live"}) == "live"
    path = make_db(tmp_path)
    cfg = {"market_hours": {"timezone": "America/New_York"},
           "llm_agents": [{"name": "x", "at": ["10:00"], "mode": False}]}
    now = datetime(2026, 11, 30, 10, 5, tzinfo=ZoneInfo("America/New_York"))
    assert agent_runner.due_agents(path, cfg, now, market_open=True) == []


def test_summary_line_skips_sources():
    from agents.runner import summary_line
    text = "Stood aside: M straddle too pricey.\n\nSources:\n- [Kiplinger](https://x)\n- [MarketBeat](https://y)"
    assert summary_line(text) == "Stood aside: M straddle too pricey."
    assert summary_line("**Summary:** ok") == "Summary: ok" and summary_line("") is None


def test_token_cap_counts_the_next_run(tmp_path):
    path = make_db(tmp_path)
    agent = {"name": "c", "max_tokens_per_day": 200000}
    for t in (90000, 90000):
        rid = journal.start_run(path, "c", "dry_run")
        journal.finish_run(path, rid, "ok", tokens_in=t)
    assert agent_runner.over_token_cap(path, {}, agent, datetime.now(timezone.utc))   # 180k + ~90k > 200k


def _run_at(path, agent, started_at, tokens):
    rid = journal.start_run(path, agent, "dry_run")
    journal.finish_run(path, rid, "ok", tokens_in=tokens)
    conn = sqlite3.connect(path)
    conn.execute("UPDATE agent_runs SET started_at = ? WHERE id = ?", (started_at, rid))
    conn.commit()
    conn.close()


CAPPED = {"name": "c", "max_tokens_per_day": 200000}
CAP_NOW = datetime(2026, 12, 1, 20, 40, tzinfo=timezone.utc)


def test_token_cap_never_blocks_the_first_wake_up_of_the_day(tmp_path):
    # 2026-12-01: a single 663k run made the estimate exceed the cap by itself, so
    # the agent was refused at zero tokens, and refused runs never moved the estimate
    path = make_db(tmp_path)
    _run_at(path, "c", "2026-11-27T17:38:00+00:00", 662822)
    assert not agent_runner.over_token_cap(path, {}, CAPPED, CAP_NOW)


def test_token_cap_estimate_ignores_one_outlier(tmp_path):
    path = make_db(tmp_path)
    for at, tokens in (("2026-11-27T17:38:00+00:00", 662822), ("2026-11-30T14:55:00+00:00", 106737),
                       ("2026-11-30T20:40:00+00:00", 54017), ("2026-12-01T14:55:00+00:00", 60000)):
        _run_at(path, "c", at, tokens)
    assert not agent_runner.over_token_cap(path, {}, CAPPED, CAP_NOW)     # 60k + a median of 83k, not a mean of 221k


def test_token_cap_still_skips_a_run_that_would_overshoot(tmp_path):
    path = make_db(tmp_path)
    for at, tokens in (("2026-11-30T14:55:00+00:00", 106737), ("2026-11-30T20:40:00+00:00", 54017),
                       ("2026-12-01T14:55:00+00:00", 108428)):
        _run_at(path, "c", at, tokens)
    assert agent_runner.over_token_cap(path, {}, CAPPED, CAP_NOW)         # 108k + a median of 107k > 200k


def test_gamma_briefing_extra(tmp_path):
    path = make_db(tmp_path)
    storage.insert_signal_snapshot(path, "QQQ", "bullish", 60.0, 0.6, "Buy calls", {"t": 0.6}, spot_price=655.1)
    cfg = {**CONFIG, "tickers": ["QQQ"]}
    b = prompts.briefing(path, cfg, AGENT | {"briefing_extras": ["gamma"]}, {}, OPEN, "dry_run")
    assert "LIVE GAMMA" in b and '"spot": 655.1' in b
    assert "LIVE GAMMA" not in prompts.briefing(path, cfg, AGENT, {}, OPEN, "dry_run")
