"""Counts a wake-up's tokens while it runs, so the daily cap can end it.

The cap in agent_runner only refuses to START a wake-up. On 2026-12-07 gamma's
13:00 wake-up started with about 91k tokens left and used 113k, so the day came
to 222,299 of 200,000 (Gate 1 condition 4 failed). The per-wake-up dollar limit
(`max_budget_usd`) didn't catch it: most of those tokens were cheap cache reads.

The meter adds up each API call's tokens as the messages stream in, counting the
same way the cap does (fresh + cache read + cache write input, plus output):
- "wrap_up" near the cap: the agent may only write its journal (budget_decision,
  used as a PreToolUse hook), then finish.
- "over" at the cap: the runner stops the wake-up.
The room left for wrapping up is two of the largest calls so far (each call
re-reads the whole context), and at least `min_wrap_up`.
"""
from __future__ import annotations

INPUT_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
USAGE_KEYS = INPUT_KEYS + ("output_tokens",)
MIN_WRAP_UP = 30_000
ALLOWED_WHILE_WRAPPING_UP = ("mcp__desk__write_journal",)


class TokenCapReached(Exception):
    """The wake-up reached its share of the daily token cap."""


class TokenMeter:
    def __init__(self, allowance: int | None, min_wrap_up: int = MIN_WRAP_UP):
        self.allowance, self.min_wrap_up = allowance, min_wrap_up
        self._calls: dict[str, dict] = {}

    def add(self, message_id, usage: dict | None) -> None:
        """One streamed message's usage. The SDK repeats a call's usage on every
        content block, so a call counts once, with its latest figures."""
        if not usage:
            return
        self._calls[str(message_id)] = {k: int(usage.get(k) or 0) for k in USAGE_KEYS}

    def usage(self) -> dict:
        return {k: sum(c[k] for c in self._calls.values()) for k in USAGE_KEYS}

    @property
    def total(self) -> int:
        return sum(self.usage().values())

    @property
    def biggest_call(self) -> int:
        return max((sum(c[k] for k in INPUT_KEYS) for c in self._calls.values()), default=0)

    @property
    def state(self) -> str:
        if self.allowance is None:
            return "ok"
        if self.total >= self.allowance:
            return "over"
        if self.total >= self.allowance - max(self.min_wrap_up, 2 * self.biggest_call):
            return "wrap_up"
        return "ok"


def budget_decision(meter: TokenMeter | None, tool_name: str) -> dict:
    """PreToolUse answer: {} lets the tool run; near the cap only the journal may."""
    if meter is None or meter.state == "ok" or tool_name in ALLOWED_WHILE_WRAPPING_UP:
        return {}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": "Today's token budget is nearly used up. No more lookups or orders: "
                                    "write your journal entry now with what you have, then finish."}}
