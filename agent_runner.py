"""Runs the LLM agents (config `llm_agents`) at their scheduled times, as its
own scheduled task (0DTE-Agents) beside the worker and the feeds runner.

    python agent_runner.py                       # loop forever (the scheduled task)
    python agent_runner.py --run momentum        # one wake-up now, in the agent's mode
    python agent_runner.py --run momentum --dry-run   # one wake-up, never fills
    python agent_runner.py --forum               # hold the last session's discussion now

Each agent has a `mode`: off (never runs), dry_run (decides and journals;
orders are checked against live quotes and the risk gate but never filled),
or live (paper fills). Wake-up times are exchange time on trading days; a
daily token cap per agent (`max_tokens_per_day`) skips further runs once hit.

A watcher thread runs every minute beside the wake-ups: it enforces the stops
the agents wrote in their journals and records each book's close.

After the close the agents hold their daily discussion on the forum
(agents/forum.py), one turn each. It trades nothing and no member sees it while
trading.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import scheduling
import single_instance
from agents import forum
from agents.runner import agent_mode, run_agent
from broker import exits, service
from config import DatabaseNotMigrated, check_database_location, database_path, load_settings
from feeds import load_secrets
from storage import agent_journal as journal
from storage import agent_ledger as ledger
from storage import db as storage

LOG_PATH = Path(__file__).resolve().parent / "agents.log"
LOCK_PORT = 47634
TICK_SECONDS = 60
CLOSE_WINDOW_MINUTES = 5      # the daily close is marked through the session's last minutes
DEFAULT_TIMES = ["09:45", "11:00", "12:30", "14:00", "15:30"]

log = logging.getLogger("agents")


def llm_agents(config: dict) -> list[dict]:
    return [a for a in config.get("llm_agents") or [] if a.get("name")]


def find_agent(config: dict, name: str) -> dict | None:
    return next((a for a in llm_agents(config) if a["name"] == name), None)


def over_token_cap(db_path: str, config: dict, agent: dict, now: datetime) -> bool:
    """True when today's tokens plus one more typical wake-up (this agent's
    recent median, so one odd run doesn't count for days) would pass its daily
    cap - so a run that would overshoot is skipped, not only one that starts
    already over. The day's first wake-up is never refused on the estimate: an
    agent that can't run can't bring its own estimate down."""
    cap = agent.get("max_tokens_per_day")
    if not cap:
        return False
    tz = ZoneInfo(config.get("market_hours", {}).get("timezone", "America/New_York"))
    start = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    used = journal.tokens_today(db_path, agent["name"], start.astimezone(timezone.utc).isoformat())
    recent = [(r["tokens_in"] or 0) + (r["tokens_out"] or 0)
              for r in journal.recent_runs(db_path, agent["name"], limit=6) if r["tokens_in"]]
    return used > 0 and used + median(recent or [0]) > cap


def due_agents(db_path: str, config: dict, now: datetime, market_open=None) -> list[dict]:
    """Agents whose wake-up slot is due. Nobody wakes while the market is
    closed (e.g. slots after a half day's 13:00 close): a wake-up there can't
    trade and only spends tokens. `--run` ignores this."""
    if market_open is None:
        import worker
        market_open = worker.is_market_open(config, now.astimezone(ZoneInfo(
            config.get("market_hours", {}).get("timezone", "America/New_York"))))
    if not market_open:
        return []
    out = []
    for agent in llm_agents(config):
        if agent_mode(agent) == "off":
            continue
        times = agent.get("at") or config.get("llm_schedule", {}).get("default", DEFAULT_TIMES)
        if scheduling.slot_due(times, config, journal.last_run_started(db_path, agent["name"]), now) is None:
            continue
        if over_token_cap(db_path, config, agent, now):
            log.info("%s: daily token cap reached, skipping", agent["name"])
            continue
        out.append(agent)
    return out


def _spy_price() -> float | None:
    from data.market_data import get_current_price
    return get_current_price("SPY")


def watch_tick(db_path: str, config: dict, now: datetime, check=exits.check_exits, spy_price=_spy_price) -> None:
    """One minute of watching: enforce the agents' stops, and near the bell
    record every book's close."""
    market = service.market_state(config, now)
    if not market.open:
        return
    agents = llm_agents(config)
    try:
        check(db_path, config, agents, market=market)
    except Exception:  # noqa: BLE001
        log.exception("exit check failed")
    if market.minutes_to_close > CLOSE_WINDOW_MINUTES:
        return
    spy = spy_price()
    for agent in agents:
        try:
            ledger.ensure_account(db_path, agent["name"], agent.get("starting_balance", 5000))
            service.snapshot_close(db_path, config, agent["name"], market.today, spy)
        except Exception:  # noqa: BLE001
            log.exception("recording %s's close failed", agent["name"])


def _watch_forever(db_path: str) -> None:
    """Runs beside the wake-ups: a wake-up can take ten minutes, a stop can't."""
    while True:
        try:
            watch_tick(db_path, load_settings(), datetime.now(timezone.utc))
        except Exception:  # noqa: BLE001
            log.exception("watcher failed")
        time.sleep(TICK_SECONDS)


def _setup_logging(to_file: bool) -> None:
    handlers = [logging.StreamHandler(sys.stdout)]
    if to_file:
        handlers.append(RotatingFileHandler(LOG_PATH, maxBytes=2_000_000, backupCount=2, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--run", metavar="AGENT", help="one wake-up of this agent now, then exit")
    p.add_argument("--dry-run", action="store_true", help="with --run: never fill, whatever the config says")
    p.add_argument("--forum", action="store_true", help="hold the discussion about the last session now, then exit")
    args = p.parse_args()
    _setup_logging(to_file=not (args.run or args.forum))
    config = load_settings()
    db_path = database_path(config)
    try:
        check_database_location(db_path)
    except DatabaseNotMigrated as exc:
        log.error("refusing to start: %s", exc)
        sys.exit(2)
    storage.init_db(db_path)
    load_secrets(db_path)

    if args.run:
        agent = find_agent(config, args.run)
        if agent is None:
            print(f"no llm_agents entry named {args.run!r}")
            sys.exit(1)
        mode = "dry_run" if args.dry_run or agent_mode(agent) != "live" else "live"
        result = run_agent(db_path, config, agent, mode=mode)
        print(result)
        for e in reversed(journal.recent_entries(db_path, agent["name"], limit=10)):
            if e["run_id"] == result["run_id"]:
                print(f"\n[{e['action']} {e['ticker'] or ''}] {e['thesis']}"
                      + (f"\n  orders: {e['orders_json']}" if e["orders_json"] else ""))
        return

    if args.forum:
        import worker
        day = worker.last_completed_session(config)
        for agent in forum.speaking_order(config, day):
            print(forum.take_turn(db_path, config, agent, day))
        return

    try:
        _lock = single_instance.acquire(LOCK_PORT)  # noqa: F841
    except single_instance.AlreadyRunning as exc:
        log.info("another agent runner is already running - exiting (%s)", exc)
        sys.exit(0)
    log.info("agent runner started (pid %d): %s", os.getpid(),
             ", ".join(f"{a['name']}={agent_mode(a)}" for a in llm_agents(config)) or "no agents")
    threading.Thread(target=_watch_forever, args=(db_path,), daemon=True, name="exit-watcher").start()
    while True:
        try:
            config = load_settings()
            for agent in due_agents(db_path, config, datetime.now(timezone.utc)):
                run_agent(db_path, config, agent)
            while forum.run_due(db_path, config, datetime.now(timezone.utc)):
                pass
        except Exception:  # noqa: BLE001
            log.exception("agent cycle failed")
        time.sleep(TICK_SECONDS)


if __name__ == "__main__":
    main()
