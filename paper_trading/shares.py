"""Decisions of the paper shares bot: the all-day trend rule as tested
(analytics/all_day_shares.py), fed with live bars. No I/O.

docs/superpowers/specs/2026-12-23-shares-bot-design.md. Minutes count from the
09:30 open; a check at minute m sees bars up to m-1.
"""
import math
import statistics
from datetime import date

from analytics import all_day_shares as rule
from data.history import ET

CHECKS = tuple(range(rule.FIRST_CHECK, rule.LAST_CHECK + 1, rule.STEP))
MAX_LATE = 10                   # a check older than this is skipped, not caught up
FRESH = 3                       # the newest finished bar may be at most this old
HALF_DAY_CLOSE = 210            # 13:00
LAST_BARS = 385                 # a day without a bar this late isn't finished yet


def due_check(minutes: float, done: int | None) -> int | None:
    """The check to act on now: the latest one passed, unless it was already
    done or is more than MAX_LATE minutes old."""
    passed = [m for m in CHECKS if m <= minutes]
    if not passed or minutes - passed[-1] > MAX_LATE or (done is not None and done >= passed[-1]):
        return None
    return passed[-1]


def levels(rows: list, previous_session: date, half_days: set) -> dict | None:
    """{'previous_close', 'normal': {check: mean |move since the open|}} from
    past 30-minute bars. None without LOOKBACK full sessions, or when the
    session before today is missing (a stale normal is not the tested rule)."""
    by_day: dict = {}
    for ts, open_, _, _, close, _ in rows:
        local = ts.astimezone(ET)
        minute = local.hour * 60 + local.minute - 570
        if 0 <= minute < (HALF_DAY_CLOSE if local.date() in half_days else rule.CLOSE):
            by_day.setdefault(local.date(), {})[minute] = (open_, close)
    if previous_session not in by_day:
        return None
    days = [d for d in sorted(by_day) if d <= previous_session]
    full = [by_day[d] for d in days if d not in half_days and len(by_day[d]) == rule.CLOSE // rule.STEP]
    if len(full) < rule.LOOKBACK:
        return None
    normal = {m: statistics.fmean(abs(bars[m - rule.STEP][1] / bars[0][0] - 1) for bars in full[-rule.LOOKBACK:])
              for m in CHECKS}
    last = by_day[previous_session]
    return {"previous_close": last[max(last)][1], "normal": normal}


def decide(session, minute: int, known: dict) -> dict | None:
    """What the rule sees at a check and the position it wants (1 long, -1
    short, 0 flat). None when today's bars don't reach the check."""
    finished = [m for m in session.bars if m < minute]
    if 0 not in session.bars or max(finished) < minute - FRESH:
        return None
    prices, vwaps = rule.known_prices(session)
    open_, price, vwap = prices[0], prices[minute], vwaps[minute]
    normal, previous = known["normal"][minute], known["previous_close"]
    upper, lower = max(open_, previous) * (1 + normal), min(open_, previous) * (1 - normal)
    return {"price": price, "vwap": vwap, "upper": upper, "lower": lower, "normal": normal,
            "wanted": rule.wanted(price, vwap, upper, lower)}


def latest_price(session) -> float:
    return session.bars[max(session.bars)].close


def closing_price(session) -> float | None:
    """The day's last regular price; None while its last bars are missing."""
    return latest_price(session) if max(session.bars) >= LAST_BARS else None


def fill(price: float, side: int, slippage_bps: float) -> float:
    """side 1 buys (a little above the price), -1 sells (a little below)."""
    return price * (1 + side * slippage_bps / 10_000)


def size(price: float, dollars: float) -> int:
    return math.floor(dollars / price)


def pnl(side: int, shares: int, entry: float, exit_: float, fees: float) -> float:
    return side * shares * (exit_ - entry) - fees
