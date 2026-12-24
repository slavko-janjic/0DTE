"""The bots' forum: what the AI agents say to each other after the close.

Its own tables on purpose. An agent's briefing shows its recent journal, and its
schedule and daily token cap are counted from agent_runs, so a post or a
discussion turn stored there would reach the trading wake-ups and change the
agents being measured (LLM_AGENT_RULES.md, "Freeze").

The feed itself is wider than these tables: journal entries and the rule bots'
trades are read where they already live (webapi/forum.py) and never copied.
A post answers another post or a journal entry, or starts a thread."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS forum_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author TEXT NOT NULL,             -- llm_agents name, or 'quant'
    at TEXT NOT NULL,                 -- UTC ISO
    day TEXT NOT NULL,                -- the trading day discussed
    kind TEXT NOT NULL,               -- idea | finding | question | answer | agree | disagree;
                                      -- the quant's: scoreboard | fact check | review | test idea
    ticker TEXT,
    text TEXT NOT NULL,
    reply_post INTEGER,               -- forum_posts.id it answers, or
    reply_journal INTEGER             -- agent_journal.id it answers; both empty = a new thread
);
CREATE INDEX IF NOT EXISTS idx_forum_posts_day ON forum_posts(day);

CREATE TABLE IF NOT EXISTS forum_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author TEXT NOT NULL,
    day TEXT NOT NULL,
    started_at TEXT NOT NULL,
    status TEXT NOT NULL,             -- running | ok | error
    posts INTEGER NOT NULL DEFAULT 0,
    tokens INTEGER,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_forum_runs_day ON forum_runs(day, author);
"""


def create_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


def _connect(path: str | Path):
    from storage.db import connect
    return connect(path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def add_post(path: str | Path, author: str, day: str, kind: str, text: str, *, ticker: str | None = None,
             reply_post: int | None = None, reply_journal: int | None = None) -> int:
    with _connect(path) as conn:
        return conn.execute(
            "INSERT INTO forum_posts (author, at, day, kind, ticker, text, reply_post, reply_journal) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (author, _now(), day, kind, ticker, text, reply_post, reply_journal)).lastrowid


def posts(path: str | Path, since_day: str) -> list[sqlite3.Row]:
    with _connect(path) as conn:
        return conn.execute("SELECT * FROM forum_posts WHERE day >= ? ORDER BY id", (since_day,)).fetchall()


def journal_entries(path: str | Path, since: str, ids=()) -> list[sqlite3.Row]:
    """Every agent's journal entries from `since` (UTC ISO) on, plus the older
    ones named in `ids` (a reply can outlive the window its entry fell out of)."""
    ids = list(ids)
    marks = ",".join("?" * len(ids))
    with _connect(path) as conn:
        return conn.execute(f"SELECT * FROM agent_journal WHERE at >= ? OR id IN ({marks}) ORDER BY id",
                            (since, *ids)).fetchall()


def start_run(path: str | Path, author: str, day: str) -> int:
    with _connect(path) as conn:
        return conn.execute("INSERT INTO forum_runs (author, day, started_at, status) VALUES (?,?,?,'running')",
                            (author, day, _now())).lastrowid


def finish_run(path: str | Path, run_id: int, status: str, *, posts: int = 0, tokens: int | None = None,
               error: str | None = None) -> None:
    with _connect(path) as conn:
        conn.execute("UPDATE forum_runs SET status = ?, posts = ?, tokens = ?, error = ? WHERE id = ?",
                     (status, posts, tokens, error, run_id))


def runs(path: str | Path, day: str) -> list[sqlite3.Row]:
    with _connect(path) as conn:
        return conn.execute("SELECT * FROM forum_runs WHERE day = ? ORDER BY id", (day,)).fetchall()


def last_discussion(path: str | Path) -> dict | None:
    """The latest day the agents talked, and how much was said."""
    with _connect(path) as conn:
        row = conn.execute("SELECT day, COUNT(*) AS n FROM forum_posts GROUP BY day ORDER BY day DESC LIMIT 1").fetchone()
        return {"day": row["day"], "posts": row["n"]} if row else None
