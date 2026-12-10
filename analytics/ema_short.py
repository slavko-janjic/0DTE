"""Selling 0DTE options on the side of the 1-minute 200 EMA, replayed on real
option prices. Pre-registered in
docs/superpowers/specs/2026-12-10-ema-short-0dte-design.md - read that first;
this module only carries it out.

Minutes count from 09:30 (bar 0 = 09:30-09:31). A decision after bar m acts at
minute m + 1. Prices are Alpaca 1-minute trade VWAPs ({minute: vwap} per
(side, strike)), as cached by data/option_history.py.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from analytics.option_replay import nearest_strike

ALPHA = 2 / 201              # the 200-period EMA
LAST_ENTRY_BAR = 374         # decided at 15:44 -> last entry 15:45
FLAT_MINUTE = 380            # everything bought back at 15:50
GRACE = 5                    # a fill takes the first bar up to 5 minutes after the target minute
MAX_SKIPS = 3                # more skipped entries than this makes a ticker-day unusable
FLOOR = 2.23                 # the 12-test floor of the 2026-12-06 replay, kept (stricter)
COIN_SEED = 20261210
MARGIN_SHARE = 0.20          # naked short ATM option: 20% of the share value plus the premium


@dataclass
class Position:
    side: str                # "put" or "call" (always sold)
    strike: float
    entry_minute: int
    sell: float              # per share, after the half-spread
    exit_minute: int
    buy: float               # per share, after the half-spread
    fees: float

    @property
    def pnl(self) -> float:
        return (self.sell - self.buy) * 100 - self.fees


@dataclass
class DayResult:
    positions: list = field(default_factory=list)
    skips: int = 0           # entries with no option bar within GRACE
    fallbacks: int = 0       # buy-backs priced from an earlier bar

    @property
    def pnl(self) -> float:
        return sum(p.pnl for p in self.positions)

    @property
    def usable(self) -> bool:
        return bool(self.positions) and self.skips <= MAX_SKIPS


# --- the signal --------------------------------------------------------------------------

def ema_series(sessions) -> dict:
    """[(day, {minute: close})] oldest first -> {day: {minute: ema}}, one EMA run
    across all sessions (it carries from a session's last bar to the next's first)."""
    out, ema = {}, None
    for day, closes in sessions:
        out[day] = {}
        for minute in sorted(closes):
            close = closes[minute]
            ema = close if ema is None else ema + ALPHA * (close - ema)
            out[day][minute] = ema
    return out


def sides(closes: dict, emas: dict) -> dict:
    """{minute: 'above' | 'below'} after each bar; a tie keeps the previous side."""
    out, side = {}, None
    for minute in sorted(closes):
        close, ema = closes[minute], emas.get(minute)
        if ema is not None and close > ema:
            side = "above"
        elif ema is not None and close < ema:
            side = "below"
        if side is not None:
            out[minute] = side
    return out


def contracts_needed(closes: dict) -> set:
    """Calls and puts at every $1 strike from one below the day's lowest ATM strike
    to one above its highest, over the bars that can open a position."""
    strikes = [nearest_strike(c) for m, c in closes.items() if m <= LAST_ENTRY_BAR]
    if not strikes:
        return set()
    low, high = int(min(strikes)) - 1, int(max(strikes)) + 1
    return {(side, float(k)) for k in range(low, high + 1) for side in ("call", "put")}


# --- prices ------------------------------------------------------------------------------

def _fill(bars: dict, minute: int) -> tuple[int, float] | None:
    for t in range(minute, minute + GRACE + 1):
        if t in bars:
            return t, bars[t]
    return None


def _buy_back(bars: dict, minute: int) -> tuple[int, float, bool] | None:
    """(minute, price, used an earlier bar)."""
    hit = _fill(bars, minute)
    if hit:
        return hit[0], hit[1], False
    earlier = [t for t in bars if t < minute]
    if earlier:
        t = max(earlier)
        return t, bars[t], True
    return None


def margin(spot: float, premium: float) -> float:
    return MARGIN_SHARE * spot * 100 + premium * 100


# --- one session -------------------------------------------------------------------------

def simulate_day(closes: dict, emas: dict, legbars: dict, h: float, fees: float,
                 coin: random.Random | None = None) -> DayResult:
    """The strategy for one ticker-day. `coin` turns it into the random-side
    control: the same change times and strikes, the side drawn at each change."""
    result = DayResult()
    side_by_bar = sides(closes, emas)
    open_pos = None          # (side, strike, entry_minute, sell)
    last_side = None

    def close(at_minute):
        nonlocal open_pos
        side, strike, entry_minute, sell = open_pos
        hit = _buy_back(legbars.get((side, strike), {}), at_minute)
        if hit is None:                       # no bar at all after the entry: priced at entry
            exit_minute, price, earlier = at_minute, sell + h, True
        else:
            exit_minute, price, earlier = hit
            price += h
        result.fallbacks += earlier
        result.positions.append(Position(side, strike, entry_minute, sell, max(exit_minute, entry_minute),
                                         price, fees))
        open_pos = None

    for bar in sorted(side_by_bar):
        act = bar + 1
        if act >= FLAT_MINUTE:
            break
        side = side_by_bar[bar]
        if side == last_side:
            continue
        last_side = side
        if open_pos is not None:
            close(act)
        if bar > LAST_ENTRY_BAR:
            continue
        option = ("put" if side == "above" else "call") if coin is None else coin.choice(("put", "call"))
        strike = nearest_strike(closes[bar])
        hit = _fill(legbars.get((option, strike), {}), act)
        if hit is None:
            result.skips += 1
            continue
        open_pos = (option, strike, hit[0], hit[1] - h)
    if open_pos is not None:
        close(FLAT_MINUTE)
    return result


# --- verdict -----------------------------------------------------------------------------

def verdict(mean: float | None, t: float, every_year: bool, stress_mean: float | None) -> str:
    if mean is None:
        return "no data"
    if t <= -FLOOR:
        return "FAIL (reliably loses)"
    if mean <= 0:
        return "FAIL"
    if t >= FLOOR and every_year:
        return "PASS" if (stress_mean or 0) > 0 else "PASS (fragile)"
    return "INCONCLUSIVE"
