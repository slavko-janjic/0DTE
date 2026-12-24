"""Plain names for the lab's strategies, so no page has to show a config key.

Display only: every table, config and research report keeps the key. A strategy
that isn't listed gets a readable version of its key rather than a blank."""
from __future__ import annotations

STRATEGY_NAMES = {
    "null_coin": "Coin flip",
    "null_call": "Always call",
    "null_put": "Always put",
    "signal_ungated": "Composite, no confidence gate",
    "autopilot_point": "Autopilot rule",
    "autopilot_lb": "Autopilot rule, strict gate",
    "morning_trail_1030": "Morning 10:30",
    "morning_trail_1030_itm": "Morning 10:30, in the money",
    "morning_orb_1030": "Range breakout 10:30",
    "morning_orb_1030_itm": "Range breakout 10:30, in the money",
    "morning_confirmed_1030": "Confirmed morning",
    "morning_gap": "Morning gap 10:00",
    "morning_gap_itm": "Morning gap 10:00, in the money",
    "morning_orb": "Range breakout 10:00",
    "morning_orb_itm": "Range breakout 10:00, in the money",
    "fomc_ramp_call": "Fed-day call",
    "fomc_ramp_put": "Fed-day put",
    "spy_technicals": "SPY technicals",
}


def strategy_name(key: str | None) -> str:
    if not key:
        return "—"
    if key in STRATEGY_NAMES:
        return STRATEGY_NAMES[key]
    words = key.replace("_", " ").strip()
    if words.startswith("inv "):
        words = words[4:] + ", inverted"
    return words[:1].upper() + words[1:]
