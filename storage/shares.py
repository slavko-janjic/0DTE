"""The paper shares bot's own tables (shares_bot.py): its trades, and one row per
check with what it saw, so the forward run can be compared with the tested rule.
Apart from the options lab: a share has no strike or expiry and no x100.
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS share_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot TEXT NOT NULL,
    ticker TEXT NOT NULL,
    day TEXT NOT NULL,                -- market date
    side INTEGER NOT NULL,            -- 1 long, -1 short
    shares INTEGER NOT NULL,
    entry_check INTEGER NOT NULL,     -- minutes since the open
    entry_time TEXT NOT NULL,         -- UTC ISO
    entry_price REAL NOT NULL,        -- slippage included
    status TEXT NOT NULL DEFAULT 'open',
    exit_time TEXT,
    exit_price REAL,
    exit_reason TEXT,                 -- faded, flip, close
    fees REAL,                        -- both orders
    pnl REAL                          -- dollars, net of fees
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_share_trades_open
    ON share_trades (bot, ticker) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS share_checks (
    bot TEXT NOT NULL,
    ticker TEXT NOT NULL,
    day TEXT NOT NULL,
    minute INTEGER NOT NULL,
    at TEXT NOT NULL,                 -- UTC ISO, when it was acted on
    price REAL, vwap REAL, upper REAL, lower REAL, normal REAL,
    held INTEGER NOT NULL,            -- position before
    wanted INTEGER NOT NULL,          -- position after
    quote REAL,                       -- latest price when acting, before slippage
    PRIMARY KEY (bot, ticker, day, minute)
);
"""


def create_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _connect(db_path: str | Path):
    from storage.db import connect
    return connect(db_path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def trades(db_path: str | Path, bot: str) -> list[sqlite3.Row]:
    """Every trade of a bot, oldest first."""
    with _connect(db_path) as conn:
        return conn.execute("SELECT * FROM share_trades WHERE bot = ? ORDER BY id", (bot,)).fetchall()


def open_trade(db_path: str | Path, bot: str, ticker: str) -> sqlite3.Row | None:
    with _connect(db_path) as conn:
        return conn.execute("SELECT * FROM share_trades WHERE bot = ? AND ticker = ? AND status = 'open'",
                            (bot, ticker)).fetchone()


def checks(db_path: str | Path, bot: str, ticker: str, day: date) -> list[sqlite3.Row]:
    with _connect(db_path) as conn:
        return conn.execute("SELECT * FROM share_checks WHERE bot = ? AND ticker = ? AND day = ? ORDER BY minute",
                            (bot, ticker, day.isoformat())).fetchall()


def _close(conn: sqlite3.Connection, closing: dict) -> None:
    conn.execute("""UPDATE share_trades SET status = 'closed', exit_time = ?, exit_price = ?, exit_reason = ?,
                    fees = ?, pnl = ? WHERE id = ? AND status = 'open'""",
                 (_now(), closing["price"], closing["reason"], closing["fees"], closing["pnl"], closing["id"]))


def close_trade(db_path: str | Path, closing: dict) -> None:
    """closing: {'id', 'price', 'reason', 'fees', 'pnl'}."""
    with _connect(db_path) as conn:
        _close(conn, closing)


def record_check(db_path: str | Path, bot: str, ticker: str, day: date, minute: int, seen: dict, held: int,
                 quote: float, closing: dict | None = None, opening: dict | None = None) -> None:
    """The check and the trades it caused, all or nothing. A check already
    recorded raises, so it can never trade twice."""
    with _connect(db_path) as conn:
        conn.execute("INSERT INTO share_checks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (bot, ticker, day.isoformat(), minute, _now(), seen["price"], seen["vwap"], seen["upper"],
                      seen["lower"], seen["normal"], held, seen["wanted"], quote))
        if closing:
            _close(conn, closing)
        if opening:
            conn.execute("""INSERT INTO share_trades (bot, ticker, day, side, shares, entry_check, entry_time,
                            entry_price) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                         (bot, ticker, day.isoformat(), opening["side"], opening["shares"], minute, _now(),
                          opening["price"]))
