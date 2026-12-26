"""Lab strategies retired in place on 2026-12-22 (config `retired: true`): no
new trades, but their honest-era record stays on the leaderboard."""
from config import load_settings

RETIRED = {"morning_gap", "morning_gap_itm", "morning_orb", "morning_orb_itm",
           "morning_trail_1030_itm", "morning_orb_1030_itm"}


def test_exactly_the_agreed_strategies_are_retired_in_place():
    lab = load_settings()["shadow_strategies"]
    assert {s["name"] for s in lab if s.get("retired")} == RETIRED


def test_no_agent_follows_a_retired_strategy():
    for agent in load_settings()["agents"]:
        follows = agent.get("follows") or []       # an autopilot copy follows none
        assert not RETIRED & set(follows if isinstance(follows, list) else [follows])
