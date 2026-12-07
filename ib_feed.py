"""IB quote feed: records IBKR option quotes for SPY/QQQ/TQQQ into the shared
database, about once a minute while the market is open. Runs as its own
scheduled task (0DTE-IBFeed) beside the worker, so a gateway that is down or
logged out never touches the trading loop.
docs/superpowers/specs/2026-12-06-ib-quote-feed-design.md

    python ib_feed.py           # loop forever (the scheduled task)
    python ib_feed.py --once    # one poll now, even outside market hours, then exit

Needs IB Gateway running on this PC and logged in by the user (the app never
holds the IBKR password), with "Enable ActiveX and Socket Clients" and
"Read-Only API" ticked. The feed itself has no order code and connects
read-only. Until the OPRA subscription is active the quotes arrive delayed;
every row says which.

Each poll, per ticker: today's expiry (else the nearest), the at-the-money
strike and `strikes_each_side` either side, call and put, plus every contract
the shadow lab holds. Settings: `ib_feed:` in config/settings.yaml, re-read
every cycle.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from collections import Counter
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from zoneinfo import ZoneInfo

import single_instance
from config import DatabaseNotMigrated, check_database_location, database_path, load_settings
from data import ib_quotes
from storage import db as storage
from worker import is_market_open, minutes_since_market_open

LOCK_PORT = 47635                 # worker 47632, feeds 47633, agents 47634
FIRST_BACKOFF, MAX_BACKOFF = 30, 300
IDLE_SECONDS = 60

log = logging.getLogger("ib_feed")


def poll_once(source, config: dict, db_path: str, now: datetime) -> dict:
    """One round of quotes for every configured ticker. A ticker that fails
    (no chain, a timeout) is listed in `errors` and the others still record."""
    settings = config["ib_feed"]
    held = storage.get_open_shadow_positions(db_path)
    since_open = minutes_since_market_open(config, now)
    timestamp = now.astimezone(ZoneInfo("UTC")).isoformat()
    total, kinds, errors = 0, Counter(), []
    for ticker in settings.get("tickers", []):
        try:
            expirations, strikes = source.chain(ticker, now.date())
            expiration = ib_quotes.pick_expiration(expirations, now.date())
            spot = source.spot(ticker)
            if expiration is None or spot is None:
                raise LookupError("no expiry" if expiration is None else "no share price")
            chosen = ib_quotes.pick_strikes(strikes, spot, int(settings.get("strikes_each_side", 2)))
            contracts = ib_quotes.contracts_to_quote(ticker, expiration, chosen, held)
            rows = [{**row, "spot": spot, "minutes_since_open": since_open}
                    for row in source.quotes(ticker, contracts)]
            total += storage.insert_ib_quote_snapshots(db_path, ticker, rows, timestamp=timestamp)
            kinds.update(row["data_type"] for row in rows if row.get("data_type"))
        except Exception as exc:  # noqa: BLE001 - one ticker must not stop the others
            errors.append(f"{ticker}: {exc}")
    return {"rows": total, "data_type": kinds.most_common(1)[0][0] if kinds else None,
            "errors": errors}


class Connector:
    """Keeps the gateway connection up. On failure it waits (30 s, doubling to
    5 minutes) and logs only the first failure of an outage and the recovery."""

    def __init__(self, source, log, sleep=time.sleep):
        self.source, self.log, self.sleep = source, log, sleep
        self.backoff, self.down, self.ever_up = FIRST_BACKOFF, False, False

    def ensure(self) -> bool:
        if self.source.is_connected():
            return True
        if self.ever_up and not self.down:
            self.log.info("gateway connection lost; reconnecting")
        try:
            self.source.connect()
        except Exception as exc:  # noqa: BLE001 - refused, timed out, logged out...
            if not self.down:
                self.log.warning("gateway unavailable (%s); retrying with backoff", exc)
                self.down = True
            self.sleep(self.backoff)
            self.backoff = min(self.backoff * 2, MAX_BACKOFF)
            return False
        if self.down:
            self.log.info("gateway back")
        self.down, self.ever_up, self.backoff = False, True, FIRST_BACKOFF
        return True


def pause(sleep, seconds: float, log) -> None:
    """Wait between cycles. When the gateway drops the socket (its daily restart,
    a re-login), ib_async raises ConnectionError out of the running ib.sleep();
    that is not a reason to die. The next cycle sees the dead connection and
    the Connector reconnects."""
    try:
        sleep(seconds)
    except ConnectionError:
        log.info("gateway dropped the connection during the wait")


def _setup_logging(log_dir: Path | None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(log_dir / "ib_feed.log", maxBytes=2_000_000,
                                            backupCount=2, encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")
    # ib_async logs every refused connect (twice) and, until OPRA is active, a
    # "not subscribed, delayed data" error per contract per poll: thousands of
    # lines a day. The feed logs outages and failed tickers itself, and every
    # row records live/delayed, so only its critical messages get through.
    logging.getLogger("ib_async").setLevel(logging.CRITICAL)


def _note(summary: dict) -> str:
    note = f"rows {summary['rows']}, {summary['data_type'] or 'no quotes'}"
    return note + (f"; {len(summary['errors'])} ticker(s) failed" if summary["errors"] else "")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="one poll now, then exit")
    args = parser.parse_args()

    config = load_settings()
    db_path = database_path(config)
    _setup_logging(None if args.once else Path(db_path).parent / "logs")
    try:
        check_database_location(db_path)
    except DatabaseNotMigrated as exc:
        log.error("refusing to start: %s", exc)
        sys.exit(2)
    storage.init_db(db_path)

    from ib_async import IB
    ib = IB()
    settings = config["ib_feed"]
    source = ib_quotes.IBQuoteSource(ib, settings["host"], int(settings["port"]),
                                     int(settings["client_id"]))
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))

    if args.once:
        try:
            source.connect()
        except Exception as exc:  # noqa: BLE001
            print(f"IB Gateway not reachable at {settings['host']}:{settings['port']} ({exc}). "
                  "Is it running and logged in, with socket clients enabled?")
            sys.exit(1)
        summary = poll_once(source, config, db_path, datetime.now(tz))
        print(_note(summary))
        for error in summary["errors"]:
            print("  " + error)
        source.disconnect()
        return

    try:
        _lock = single_instance.acquire(LOCK_PORT)  # noqa: F841 - held for process lifetime
    except single_instance.AlreadyRunning as exc:
        log.info("another IB feed is already running - exiting (%s)", exc)
        sys.exit(0)
    log.info("IB feed started (pid %d), gateway %s:%s", os.getpid(), settings["host"], settings["port"])
    connector = Connector(source, log, sleep=lambda seconds: pause(ib.sleep, seconds, log))
    while True:
        wait = IDLE_SECONDS
        try:
            config = load_settings()     # picks up edits without a restart
            settings = config["ib_feed"]
            wait = int(settings.get("poll_seconds", IDLE_SECONDS))
            now = datetime.now(tz)
            if not settings.get("enabled", True):
                storage.set_ib_feed_heartbeat(db_path, os.getpid(), source.is_connected(), None, "disabled")
            elif not connector.ensure():
                storage.set_ib_feed_heartbeat(db_path, os.getpid(), False, None, "gateway down")
                continue                 # ensure() already waited its backoff
            elif not is_market_open(config, now):
                storage.set_ib_feed_heartbeat(db_path, os.getpid(), True, None, "market closed")
            else:
                summary = poll_once(source, config, db_path, now)
                for error in summary["errors"]:
                    log.warning("poll: %s", error)
                storage.set_ib_feed_heartbeat(db_path, os.getpid(), True, summary["data_type"],
                                              _note(summary))
        except Exception:  # noqa: BLE001
            log.exception("IB feed cycle failed")
        pause(ib.sleep, wait, log)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log.exception("IB feed stopped")   # into ib_feed.log, not only the task's stderr
        raise
