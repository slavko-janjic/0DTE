"""One day of the LLM agents: what needs attention first, then every wake-up,
then the practice trades at current prices. Reads only, decides nothing.
Run it with `agent_review.py --day`.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from agents.runner import agent_mode
from analytics.agent_review import ET, _day, _rows, _slots
from broker.risk import leverage_of
from storage import agent_ledger as ledger

TRADE_DAYS = 14                          # how far back practice trades are listed
MISSED_AFTER = timedelta(minutes=15)     # a wake-up can wait for another agent's to finish
STUCK_AFTER = timedelta(minutes=15)      # the runner stops a wake-up at ten
SUMMARY_CHARS = 110
LEVERAGED_HOLD = timedelta(days=7)       # past this a daily-reset ETF drifts from its multiple
BAD_TICKER = re.compile(r"\$?\S+: possibly delisted|.*Quote not found for symbol")   # the agent's typo, not ours
LOG_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ (INFO|WARNING|ERROR|CRITICAL) (.*)")


def _time(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(ET)


def _log_of(day: date, lines) -> list[tuple[datetime, str, str]]:
    """The day's log lines as (exchange time, level, message). The log is in the PC's own time."""
    out = []
    for line in lines:
        m = LOG_LINE.match(line)
        if m:
            at = datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S").astimezone(ET)
            if at.date() == day:
                out.append((at, m[2], m[3].strip()))
    return out


def _short(text: str) -> str:
    return text if len(text) <= SUMMARY_CHARS else text[:SUMMARY_CHARS - 1] + "\u2026"


def _run_line(r) -> str:
    tokens = (r["tokens_in"] or 0) + (r["tokens_out"] or 0)
    known = lambda v: "?" if v is None else v
    return (f"    {_time(r['started_at']):%H:%M}  {r['status']:8} {known(r['lookups'])} lookup(s), "
            f"thinking {known(r['thinking_tokens'])}, {tokens:,} tokens, {r['orders']} order(s)"
            + (f" - {_short(r['summary'])}" if r["summary"] else ""))


def _run_problem(r, now: datetime) -> str | None:
    if r["status"] == "running":
        age = now - _time(r["started_at"])
        minutes = int(age.total_seconds() // 60)
        return f"still running after {minutes // 60}h {minutes % 60}m" if age > STUCK_AFTER else None
    if r["status"] != "ok":
        return r["status"] + (f" - {r['error']}" if r["error"] else "")
    return "looked nothing up" if r["lookups"] == 0 else None


def _leverage_problems(path, name: str, day: date) -> list[str]:
    """Leveraged ETFs reset daily, so over weeks they drift from their multiple
    of the index: flag a plan to hold one past a week, and a holding that has."""
    out = []
    for e in _rows(path, "SELECT * FROM agent_journal WHERE agent = ? AND action IN ('open', 'add') "
                         "AND hold_until IS NOT NULL ORDER BY id", (name,)):
        if _day(e["at"]) != day or leverage_of(e["ticker"] or "") == 1:
            continue
        if date.fromisoformat(e["hold_until"][:10]) > day + LEVERAGED_HOLD:
            out.append(f"{name}: plans to hold {e['ticker']} ({leverage_of(e['ticker']):g}x, resets daily) "
                       f"until {e['hold_until'][:10]}")
    for pos in ledger.open_positions(path, name):
        since = _day(pos["opened_at"])
        if pos["asset"] == "stock" and leverage_of(pos["symbol"]) != 1 and since < day - LEVERAGED_HOLD:
            out.append(f"{name}: has held {pos['symbol']} ({leverage_of(pos['symbol']):g}x, resets daily) "
                       f"since {since}")
    return out


def _agent(path, config: dict, cfg: dict, day: date, now: datetime, close: datetime, log) -> tuple[list, list]:
    name, problems = cfg["name"], []
    slots = _slots(config, cfg, day, day)
    runs = [r for r in _rows(path, "SELECT * FROM agent_runs WHERE agent = ? ORDER BY started_at", (name,))
            if _day(r["started_at"]) == day]
    entries, done = [], 0
    for r in runs:
        entries.append((_time(r["started_at"]), _run_line(r)))
        problem = _run_problem(r, now)
        if problem:
            at = max((s for s in slots if s <= _time(r["started_at"])), default=_time(r["started_at"]))
            problems.append(f"{name} {at:%H:%M}: {problem}")
    for i, slot in enumerate(slots):
        until = slots[i + 1] if i + 1 < len(slots) else slot.replace(hour=23, minute=59)
        mine = [r for r in runs if slot <= _time(r["started_at"]) < until]
        done += any(r["status"] == "ok" for r in mine)
        if mine:
            continue
        if now < slot + MISSED_AFTER:
            entries.append((slot, f"    {slot:%H:%M}  not due yet" if now < slot else f"    {slot:%H:%M}  due now"))
            continue
        capped = any(slot <= at < until and text.startswith(f"{name}: daily token cap reached") for at, _, text in log)
        why = "skipped by the token cap" if capped else "no wake-up"
        entries.append((slot, f"    {slot:%H:%M}  {why}"))
        problems.append(f"{name} {slot:%H:%M}: {why}")
    used, cap = sum((r["tokens_in"] or 0) + (r["tokens_out"] or 0) for r in runs), cfg.get("max_tokens_per_day")
    if cap and used > cap:
        problems.append(f"{name}: token cap broken, {used:,} of {cap:,}")
    problems += _leverage_problems(path, name, day)
    if now >= close:
        row = _rows(path, "SELECT * FROM agent_close WHERE agent = ? AND date = ?", (name, day.isoformat()))
        if not row:
            problems.append(f"{name}: no close recorded")
        elif row[0]["stale_marks"]:
            problems.append(f"{name}: the close used {row[0]['stale_marks']} stale price(s)")
    lines = [f"{name}: wake-ups {done} of {len(slots)}, {used:,}" + (f" of {cap:,}" if cap else "") + " tokens"]
    lines += [text for _, text in sorted(entries, key=lambda e: e[0])]
    lines += [f"    rejected {_time(r['at']):%H:%M} {r['rule']}: {r['detail']}"
              for r in _rows(path, "SELECT * FROM agent_rejections WHERE agent = ? ORDER BY id", (name,))
              if _day(r["at"]) == day]
    return problems, lines


def _practice(path, names: list[str], day: date, price) -> list[str]:
    lines, quotes = [], {}

    def now_price(symbol):
        if symbol not in quotes:
            try:
                quotes[symbol] = price(symbol)
            except Exception:  # noqa: BLE001 - a quote that fails must not cost the report
                quotes[symbol] = None
        return quotes[symbol]

    for e in _rows(path, "SELECT * FROM agent_journal WHERE orders_json IS NOT NULL ORDER BY id"):
        if e["agent"] not in names or not day - timedelta(days=TRADE_DAYS) <= _day(e["at"]) <= day:
            continue
        for o in json.loads(e["orders_json"]):
            if o.get("status") != "dry_run":
                continue
            stop = e["stop"]
            text = (f"  {e['agent']} {o['side']} {o['qty']} {o['instrument']} at {o['price']:.2f} on {_day(e['at'])}, "
                    f"stop {'none' if stop is None else f'{stop:.2f}'}: ")
            if " " in o["instrument"]:
                text += "option, not priced here"
            else:
                p = now_price(o["instrument"])
                if not p:
                    text += "no price now"
                else:
                    text += (f"now {p:.2f}, {(p - o['price']) * o['qty']:+.2f} ({p / o['price'] - 1:+.1%})"
                             + (", BELOW ITS STOP" if stop and p < stop else ""))
            lines.append(text)
    return lines


def day_report(path: str | Path, config: dict, day: date, now: datetime, *, log_lines=(), price) -> str:
    now = now.astimezone(ET)
    if day.weekday() >= 5 or day.isoformat() in set(config.get("market_holidays", [])):
        return f"{day:%A %Y-%m-%d}: no session"
    half = day.isoformat() in set(config.get("market_half_days", []))
    hh, mm = ("13:00" if half else config.get("market_hours", {}).get("close", "16:00")).split(":")
    close = datetime(day.year, day.month, day.day, int(hh), int(mm), tzinfo=ET)
    log = _log_of(day, log_lines)
    problems, body, names = [], [], []
    for cfg in config.get("llm_agents") or []:
        names.append(cfg["name"])
        if agent_mode(cfg) == "off":
            body += ["", f"{cfg['name']}: off"]
            continue
        bad, lines = _agent(path, config, cfg, day, now, close, log)
        problems += bad
        body += ["", *lines]
    errors, notes = Counter(), Counter()
    for _, level, text in log:
        if level in ("WARNING", "ERROR", "CRITICAL"):
            (notes if BAD_TICKER.match(text) else errors)[f"{level} {text[:200]}"] += 1
    times = lambda n: f"{n} time{'s' if n > 1 else ''}"
    problems += [f"log, {times(n)}: {text}" for text, n in errors.items()]
    due = [s for c in config.get("llm_agents") or [] if agent_mode(c) != "off" for s in _slots(config, c, day, day)]
    verdict = "nothing due yet" if not problems and due and now < min(due) else "all good" if not problems else f"{len(problems)} thing{'s' if len(problems) > 1 else ''} to look at"
    trades = _practice(path, names, day, price)
    return "\n".join([f"{day:%A %Y-%m-%d} (as of {now:%H:%M} ET): {verdict}", *(f"  ! {p}" for p in problems), *body,
                      *(["", f"Practice trades, last {TRADE_DAYS} days (never filled):", *trades] if trades else []),
                      *(["", "Log notes:", *(f"  {times(n)}: {t}" for t, n in notes.items())] if notes else [])])
