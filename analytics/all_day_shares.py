"""An all-day trend rule on the share itself: hold SPY/QQQ in the direction of a
move that has left the day's normal range, flat otherwise.

Spec (committed before any result):
docs/superpowers/specs/2026-12-22-all-day-shares-design.md. Time is minutes since
the 09:30 open; a check at minute m sees bars up to m-1 and fills at bar m's open.
Pure functions; research.py loads the bars and prints.
"""
import statistics
from collections import deque
from dataclasses import dataclass
from datetime import date

LOOKBACK = 14
FIRST_CHECK, LAST_CHECK, STEP, CLOSE = 30, 360, 30, 390
COST_BPS = 1.25                     # per side: $1 on $10,000 plus 0.25 of spread and slippage
STRESS_BPS = 2.25                   # the same on $5,000
COSTS = (0.0, 0.6, COST_BPS, STRESS_BPS)
PUBLISHED = date(2024, 5, 10)
END = date(2026, 12, 4)
T_PASS = 2.0


@dataclass
class Trade:
    side: int                       # 1 long, -1 short
    entry_minute: int
    exit_minute: int
    gross: float                    # return before costs, as a fraction


@dataclass
class Day:
    day: date
    trades: list
    open_to_close: float

    def net(self, bps: float) -> float:
        return sum(t.gross - 2 * bps / 10_000 for t in self.trades)


def known_prices(session) -> tuple[list, list]:
    """(price, vwap) known at minutes 0..390; a missing bar keeps the last price."""
    price, vwap = [session.bars[0].open], [session.bars[0].open]
    last, value, volume = price[0], 0.0, 0.0
    for m in range(CLOSE):
        bar = session.bars.get(m)
        if bar:
            last = bar.close
            value += (bar.high + bar.low + bar.close) / 3 * bar.volume
            volume += bar.volume
        price.append(last)
        vwap.append(value / volume if volume else last)
    return price, vwap


def _fill(session, minute: int, fallback: float) -> float:
    """The open of the bar starting at `minute`, or of the first one after it."""
    for m in range(minute, minute + 6):
        if m in session.bars:
            return session.bars[m].open
    return fallback


def wanted(price: float, vwap: float, upper: float, lower: float) -> int:
    if price > upper and price > vwap:
        return 1
    if price < lower and price < vwap:
        return -1
    return 0


def replay(sessions: list, step: int = STEP) -> list[Day]:
    """One Day per complete session with LOOKBACK complete sessions behind it.
    `sessions` oldest first; an incomplete one only supplies the previous close."""
    checks = range(FIRST_CHECK, LAST_CHECK + 1, step)
    moves: deque = deque(maxlen=LOOKBACK)           # one {minute: |move since open|} per session
    out, previous_close = [], None
    for session in sessions:
        if not session.complete():
            previous_close = session.last_close()
            continue
        price, vwap = known_prices(session)
        open_ = price[0]
        if len(moves) == LOOKBACK and previous_close:
            high, low = max(open_, previous_close), min(open_, previous_close)
            trades, side, entry, since = [], 0, 0.0, 0
            for m in checks:
                normal = statistics.fmean(day[m] for day in moves)
                want = wanted(price[m], vwap[m], high * (1 + normal), low * (1 - normal))
                if want == side:
                    continue
                fill = _fill(session, m, price[m])
                if side:
                    trades.append(Trade(side, since, m, side * (fill / entry - 1)))
                side, entry, since = want, fill, m
            if side:
                trades.append(Trade(side, since, CLOSE, side * (price[CLOSE] / entry - 1)))
            out.append(Day(session.day, trades, price[CLOSE] / open_ - 1))
        moves.append({m: abs(price[m] / open_ - 1) for m in checks})
        previous_close = session.last_close()
    return out


def verdict(mean: float, t: float, after: float, stress: float) -> str:
    """PASS / PROMISING / NO from the net daily mean and its t over the whole
    window, the net mean after publication, and the net mean at STRESS_BPS."""
    if mean <= 0 or after <= 0:
        return "NO"
    return "PASS" if t >= T_PASS and stress > 0 else "PROMISING"
