"""The LLM agents' reviews (LLM_AGENT_RULES.md). Reads the database, changes nothing.

    python agent_review.py --day                       # today's health check, problems first
    python agent_review.py --day 2026-12-02
    python agent_review.py                             # what the rules say today
    python agent_review.py --as-of 2027-03-08
    python agent_review.py --gate1 2026-12-02 2026-12-08   # the practice week
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

from analytics import agent_day, agent_review
from config import database_path, load_settings

LOG_PATH = Path(__file__).resolve().parent / "agents.log"


def _log_lines() -> list[str]:
    """The agents' log with the part that was rotated away, oldest first."""
    lines = []
    for p in (LOG_PATH.with_name(LOG_PATH.name + ".1"), LOG_PATH):
        if p.exists():
            lines += p.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines


def _price(symbol: str) -> float | None:
    from data.market_data import get_current_price
    return get_current_price(symbol)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--as-of", type=date.fromisoformat, default=None)
    p.add_argument("--gate1", nargs=2, type=date.fromisoformat, metavar=("FROM", "TO"))
    p.add_argument("--day", nargs="?", const="today", metavar="DATE")
    args = p.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    config = load_settings()
    path = database_path(config)
    now = datetime.now(agent_review.ET)
    if args.day:
        day = now.date() if args.day == "today" else date.fromisoformat(args.day)
        print(agent_day.day_report(path, config, day, now, log_lines=_log_lines(), price=_price))
    elif args.gate1:
        print(agent_review.gate1_report(path, config, *args.gate1))
    else:
        print(agent_review.report(path, config, args.as_of or now.date()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
