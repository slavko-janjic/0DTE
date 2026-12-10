"""The token cap ends a wake-up instead of only refusing to start one.

2026-12-07: gamma's 13:00 wake-up started with about 91k tokens left under its
200k cap and used 113k (day total 222,299), failing Gate 1 condition 4. The
meter counts the wake-up's tokens as it runs: near the cap it lets the agent
only write its journal, at the cap it stops the wake-up."""
from types import SimpleNamespace

from agents.token_meter import TokenMeter, budget_decision
from agents.runner import run_agent
from storage import agent_journal as journal
from tests.test_agents_llm import AGENT, CONFIG, OPEN, make_db


def call(fresh=2, read=0, write=0, out=10):
    return {"input_tokens": fresh, "cache_read_input_tokens": read,
            "cache_creation_input_tokens": write, "output_tokens": out}


def test_one_api_call_counts_once_however_many_blocks_it_has():
    # The SDK repeats one call's usage on every content block (agents.log, 12-07).
    meter = TokenMeter(allowance=100_000)
    for out in (5, 5, 5, 40):                       # the last block carries the final output count
        meter.add("msg_1", call(read=2057, write=4493, out=out))
    meter.add("msg_2", call(read=6550, write=2851, out=8))
    assert meter.total == (2 + 2057 + 4493 + 40) + (2 + 6550 + 2851 + 8)
    assert meter.usage() == {"input_tokens": 4, "cache_read_input_tokens": 8607,
                             "cache_creation_input_tokens": 7344, "output_tokens": 48}


def test_states_ok_then_wrap_up_then_over():
    meter = TokenMeter(allowance=100_000, min_wrap_up=30_000)
    for i in range(5):
        meter.add(f"a{i}", call(read=9_988))         # 5 calls, 50k in all
    assert meter.state == "ok"
    meter.add("b", call(read=11_000))
    meter.add("c", call(read=10_000))                # 71k: inside the last 30k
    assert meter.state == "wrap_up"
    meter.add("d", call(read=29_000))
    assert meter.state == "over"


def test_wrap_up_room_grows_with_the_biggest_call():
    # Each call re-reads the whole context, so the room to finish is two of the
    # largest calls so far when that is more than the minimum.
    meter = TokenMeter(allowance=200_000, min_wrap_up=30_000)
    meter.add("a", call(read=25_000))
    meter.add("b", call(read=120_000))
    assert meter.biggest_call == 120_002 and meter.state == "wrap_up"   # 145k > 200k - 2 x 120k


def test_no_cap_means_no_meter_limits():
    meter = TokenMeter(allowance=None)
    meter.add("a", call(read=10_000_000))
    assert meter.state == "ok"


def test_while_wrapping_up_only_the_journal_is_allowed():
    meter = TokenMeter(allowance=100_000, min_wrap_up=30_000)
    assert budget_decision(meter, "mcp__desk__get_quote") == {}
    meter.add("a", call(read=80_000))
    for tool in ("mcp__desk__get_quote", "mcp__desk__place_order", "WebSearch"):
        out = budget_decision(meter, tool)["hookSpecificOutput"]
        assert out["permissionDecision"] == "deny" and "journal" in out["permissionDecisionReason"]
    assert budget_decision(meter, "mcp__desk__write_journal") == {}
    assert budget_decision(None, "mcp__desk__get_quote") == {}


def _stream(monkeypatch, messages, seen):
    import claude_agent_sdk as sdk

    async def query(prompt, options):
        seen.append(options)
        for i, (mid, usage) in enumerate(messages):
            seen.append(mid)
            yield sdk.AssistantMessage(content=[sdk.ToolUseBlock(id=str(i), name="mcp__desk__get_quote", input={})],
                                       model="claude-sonnet-5-5", usage=usage, message_id=mid)
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=2,
                                session_id="s", result="Stood aside.", total_cost_usd=0.01,
                                usage={"input_tokens": 10, "output_tokens": 20})
    monkeypatch.setattr(sdk, "query", query)
    monkeypatch.setattr("agents.desk.Desk.portfolio", lambda self, remark=True: {"cash": 5000})


def test_a_wake_up_stops_at_the_cap_and_records_what_it_used(tmp_path, monkeypatch):
    path, seen = make_db(tmp_path), []
    earlier = journal.start_run(path, "momentum", "dry_run")         # 30k already used today
    journal.finish_run(path, earlier, "ok", tokens_in=29_000, tokens_out=1_000)
    _stream(monkeypatch, [("m1", call(read=40_000)), ("m2", call(read=45_000)), ("m3", call(read=50_000))], seen)
    out = run_agent(path, CONFIG, AGENT | {"max_tokens_per_day": 100_000}, mode="dry_run", market=OPEN)
    assert out["status"] == "capped" and "token cap" in out["error"]
    assert "m3" not in seen                                          # stopped after m2: 85k of 70k left
    run = journal.recent_runs(path, "momentum")[0]
    assert (run["tokens_in"] or 0) + (run["tokens_out"] or 0) == 85_024


def test_the_gate_hook_is_installed_for_every_tool(tmp_path, monkeypatch):
    path, seen = make_db(tmp_path), []
    _stream(monkeypatch, [("m1", call(read=1_000))], seen)
    out = run_agent(path, CONFIG, AGENT | {"max_tokens_per_day": 100_000}, mode="dry_run", market=OPEN)
    assert out["status"] == "ok"
    matchers = seen[0].hooks["PreToolUse"]
    assert any(m.matcher is None for m in matchers)
