"""The LLM agents' reviews (LLM_AGENT_RULES.md). Reads the database, changes nothing.

    python agent_review.py                             # what the rules say today
    python agent_review.py --as-of 2027-03-08
    python agent_review.py --gate1 2026-12-02 2026-12-08   # the practice week
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime

from analytics import agent_review
from config import database_path, load_settings


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--as-of", type=date.fromisoformat, default=None)
    p.add_argument("--gate1", nargs=2, type=date.fromisoformat, metavar=("FROM", "TO"))
    args = p.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    config = load_settings()
    path = database_path(config)
    if args.gate1:
        print(agent_review.gate1_report(path, config, *args.gate1))
    else:
        print(agent_review.report(path, config, args.as_of or datetime.now(agent_review.ET).date()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
