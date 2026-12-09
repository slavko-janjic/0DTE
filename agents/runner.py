"""One wake-up of one LLM agent: build its briefing, give it the desk tools,
let it think and act, and record the run.

Runs through the Claude Agent SDK on the Claude subscription of the Claude
Code CLI on this PC. Built-in tools are limited to WebSearch (capped per
wake-up by a hook); everything else is the desk server. No file, shell or
code tools, and nothing from this repo's settings is loaded.
"""
from __future__ import annotations

import asyncio
import logging
import tempfile
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from agents import prompts
from agents.desk import Desk
from agents.tools import build_server
from llm.client import lean_options
from broker import service
from storage import agent_journal as journal
from storage import digests as dstore
from agents.token_meter import TokenCapReached, TokenMeter, budget_decision

log = logging.getLogger("agents")
DEFAULT_MODEL = "sonnet"
# Always asked for, never left to the service's default: on 2026-12-01 the
# default stopped thinking between two wake-ups, with the same model id, and the
# agents journaled from the briefing without looking anything up.
DEFAULT_EFFORT = "xhigh"
DEFAULT_MAX_TURNS = 30
DEFAULT_TIMEOUT_S = 600
# Hard stop per wake-up, in the API-price dollars the SDK reports (a lean
# wake-up is ~$0.05). The daily token cap also ends a wake-up that reaches it
# (agents/token_meter.py).
DEFAULT_MAX_BUDGET_USD = 0.30
MODES = ("off", "dry_run", "live")
# Calls that fetch nothing new: they write, or repeat what the briefing already says.
NOT_LOOKUPS = ("write_journal", "place_order", "get_portfolio", "get_digest")


def summary_line(text: str | None) -> str | None:
    """The agent's closing summary: the last line that isn't a source link
    (after a web search the model ends with a Sources list)."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for line in reversed(lines):
        bare = line.lstrip("-* ").lower()
        if bare.startswith("[") or bare.startswith("sources") or bare.startswith("http"):
            continue
        return line.replace("**", "")[:500]
    return lines[-1].replace("**", "")[:500] if lines else None


def agent_mode(agent_cfg: dict) -> str:
    """The agent's mode, failing safe: YAML reads a bare `off` as False, and
    anything unrecognised counts as off. Only the exact word 'live' fills."""
    mode = agent_cfg.get("mode", "dry_run")
    return mode if isinstance(mode, str) and mode in MODES else "off"


async def _drive(desk: Desk, system: str, prompt: str, model: str, max_turns: int, timeout: float,
                 max_budget_usd: float = DEFAULT_MAX_BUDGET_USD, effort: str = DEFAULT_EFFORT):
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, HookMatcher, ResultMessage,
                                  SystemMessage, TextBlock, ToolUseBlock, UserMessage, query)
    server, tool_names = build_server(desk)

    async def websearch_gate(input_data, tool_use_id, context):
        if desk.use_deep_dive():
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": "No web searches left this wake-up."}}

    meter = getattr(desk, "meter", None)

    async def budget_gate(input_data, tool_use_id, context):
        return budget_decision(meter, (input_data or {}).get("tool_name", ""))

    # ignore_cleanup_errors: a wake-up stopped at the cap can end while the CLI still
    # holds the folder (Windows), and that must not replace the "capped" status.
    with tempfile.TemporaryDirectory(prefix="0dte-agent-", ignore_cleanup_errors=True) as empty:
        options = ClaudeAgentOptions(
            model=model, effort=effort, system_prompt=system, tools=["WebSearch"],
            allowed_tools=tool_names + ["WebSearch"], mcp_servers={"desk": server},
            max_turns=max_turns, max_budget_usd=max_budget_usd, cwd=empty, **lean_options(),
            hooks={"PreToolUse": [HookMatcher(matcher="WebSearch", hooks=[websearch_gate]),
                                  HookMatcher(matcher=None, hooks=[budget_gate])]})
        texts, result = [], None

        async def go():
            stream = query(prompt=prompt, options=options)
            try:
                async for msg in stream:
                    await on_message(msg)
            finally:
                await stream.aclose()

        async def on_message(msg):
            nonlocal result
            if isinstance(msg, AssistantMessage):
                texts.extend(b.text for b in msg.content if isinstance(b, TextBlock))
                for b in msg.content:
                    if isinstance(b, ToolUseBlock):
                        name = b.name.replace("mcp__desk__", "")
                        desk.lookups += name not in NOT_LOOKUPS
                        log.info("  %s tool %s %s", desk.agent, name, str(b.input)[:120])
                u = msg.usage or {}
                if meter is not None:
                    meter.add(getattr(msg, "message_id", None) or id(msg), u)
                    if meter.state == "over":
                        raise TokenCapReached(f"{meter.total} tokens this wake-up, {meter.allowance} allowed")
                if u:
                    log.info("  %s turn: in %s, cache read %s, cache write %s, out %s", desk.agent,
                             u.get("input_tokens"), u.get("cache_read_input_tokens"),
                             u.get("cache_creation_input_tokens"), u.get("output_tokens"))
            elif isinstance(msg, SystemMessage) and getattr(msg, "subtype", "") == "init":
                data = getattr(msg, "data", {}) or {}
                servers = [s.get("name") if isinstance(s, dict) else str(s) for s in data.get("mcp_servers", [])]
                log.info("  %s session: %d tools %s, mcp servers %s, skills %d", desk.agent,
                         len(data.get("tools", [])), [t for t in data.get("tools", []) if not str(t).startswith("mcp__desk")],
                         servers, len(data.get("skills", []) or []))
            elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
                for b in msg.content:
                    size = len(str(getattr(b, "content", "") or ""))
                    if size > 4000:
                        log.info("  %s big tool result: %d chars", desk.agent, size)
            elif isinstance(msg, ResultMessage):
                result = msg

        await asyncio.wait_for(go(), timeout)
    return result, texts


def _allowance(db_path: str, config: dict, agent_cfg: dict) -> int | None:
    """Tokens this wake-up may use: the daily cap minus what the agent used
    today (exchange time). None when the agent has no cap."""
    cap = agent_cfg.get("max_tokens_per_day")
    if not cap:
        return None
    tz = ZoneInfo(config.get("market_hours", {}).get("timezone", "America/New_York"))
    start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(cap) - journal.tokens_today(db_path, agent_cfg["name"], start.astimezone(timezone.utc).isoformat())


def run_agent(db_path: str, config: dict, agent_cfg: dict, mode: str | None = None, market=None,
              drive=_drive) -> dict:
    """Run one wake-up. mode: 'live' | 'dry_run' (default: the agent's config).
    Never raises; returns the run row's fields."""
    name = agent_cfg["name"]
    mode = mode or agent_mode(agent_cfg)
    if mode == "off":
        mode = "dry_run"           # an explicit --run of an off agent never fills
    model = agent_cfg.get("model", DEFAULT_MODEL)
    effort = agent_cfg.get("effort", DEFAULT_EFFORT)
    run_id = journal.start_run(db_path, name, mode)
    market = market or service.market_state(config)
    desk = Desk(db_path, config, agent_cfg, run_id, mode, market=market)
    desk.meter = TokenMeter(_allowance(db_path, config, agent_cfg))
    status, summary, error, res = "ok", None, None, None
    try:
        portfolio = desk.portfolio()
        system = prompts.system_prompt(config, agent_cfg)
        prompt = prompts.briefing(db_path, config, agent_cfg, portfolio, market, mode)
        res, texts = asyncio.run(drive(desk, system, prompt, model,
                                       agent_cfg.get("max_turns", DEFAULT_MAX_TURNS),
                                       agent_cfg.get("timeout_seconds", DEFAULT_TIMEOUT_S),
                                       agent_cfg.get("max_budget_usd", DEFAULT_MAX_BUDGET_USD), effort))
        if res is None:
            status, error = "error", "no result from the model"
        elif res.is_error:
            status, error = "error", str(res.result or res.subtype)[:500]
        final = (res.result if res is not None and res.result else (texts[-1] if texts else "")) or ""
        summary = summary_line(final)
    except TokenCapReached as exc:
        status, error = "capped", f"daily token cap reached mid-wake-up ({exc})"
    except asyncio.TimeoutError:
        status, error = "timeout", "wake-up ran past its time limit"
    except Exception as exc:  # noqa: BLE001
        status, error = "error", f"{type(exc).__name__}: {exc}"[:500]
    usage = dict(res.usage or {}) if res is not None else (desk.meter.usage() if desk.meter.total else {})
    tokens_in = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens",
                                                "cache_creation_input_tokens"))
    thinking = (usage.get("output_tokens_details") or {}).get("thinking_tokens")
    dstore.log_llm_usage(db_path, f"agent:{name}", model=model, usage=usage,
                         cost_usd=res.total_cost_usd if res is not None else None,
                         duration_ms=res.duration_ms if res is not None else None,
                         ok=status == "ok", error=error)
    journal.finish_run(db_path, run_id, status, summary=summary, orders=desk.orders_placed,
                       turns=res.num_turns if res is not None else None, tokens_in=tokens_in,
                       tokens_out=usage.get("output_tokens"),
                       cost_usd=res.total_cost_usd if res is not None else None, error=error,
                       model=", ".join(getattr(res, "model_usage", None) or {}) or None,
                       effort=effort, thinking_tokens=thinking, lookups=desk.lookups)
    log.info("%s (%s): %s, %d order(s), %s turns, tokens in %s (fresh %s, cache read %s, cache write %s) / out %s "
             "(thinking %s), %d lookup(s)%s",
             name, mode, status, desk.orders_placed, res.num_turns if res is not None else None, tokens_in,
             usage.get("input_tokens"), usage.get("cache_read_input_tokens"),
             usage.get("cache_creation_input_tokens"), usage.get("output_tokens"), thinking, desk.lookups,
             f" - {summary}" if summary else (f" - {error}" if error else ""))
    return {"run_id": run_id, "status": status, "summary": summary, "orders": desk.orders_placed,
            "tokens_in": tokens_in, "tokens_out": usage.get("output_tokens"), "error": error}
